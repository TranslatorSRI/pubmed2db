"""Parse PubMed XML files into structured records.

We drive the XML iteration ourselves (rather than using
``pubmed_downloader.iterate_process_*``) for two reasons:

1. We reuse the `pubmed_downloader library
   <https://github.com/cthoyt/pubmed-downloader>`_'s
   :func:`pubmed_downloader.api._extract_article` for the rich record (authors,
   MeSH, grants, citations, history, ...), called with all grounders ``None``
   so no heavy ``pyobo``/``orcid`` lookups happen.
2. In the same pass we capture what that library's pipeline drops or gets
   wrong: the *raw* ``PubDate`` components (so ``MedlineDate``-only and
   partial dates survive with full fidelity), ``<DeleteCitation>`` PMIDs
   (needed for latest-version selection), and the article's own IDs (see
   :func:`_article_ids`). Publication types and MeSH headings are read here
   too, because upstream's model of them loses names or order, or rewrites
   their IDs (:func:`_publication_types`, :func:`_mesh_headings`).

The reference list is read here too (:func:`_references`), since upstream looks
for it in the wrong place.
"""

from __future__ import annotations

import contextlib
import gzip
import logging
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

from lxml import etree
from pubmed_downloader.api import Article, _extract_article

logger = logging.getLogger(__name__)


class MeshQualifier(NamedTuple):
    """A ``<QualifierName>``: its UI, its text and ``MajorTopicYN``, as PubMed wrote them."""

    ui: str | None
    name: str | None
    major: bool


class MeshHeading(NamedTuple):
    """A ``<MeshHeading>``: its descriptor's UI, text and ``MajorTopicYN``, and its qualifiers."""

    ui: str
    name: str | None
    major: bool
    qualifiers: list[MeshQualifier]


@dataclass
class ParsedArticle:
    """A ``pubmed_downloader`` :class:`Article` plus the fields we extract ourselves."""

    article: Article
    pmid_version: int | None = None
    #: Raw ``PubDate`` children, preserved verbatim. ``pub_month`` holds
    #: ``<Month>`` *or* ``<Season>`` (``"Mar"``, ``"03"``, ``"Sep-Dec"``), which
    #: the DTD makes mutually exclusive; ``medline_date`` holds free-text dates
    #: like ``"1998 Spring"``.
    pub_year: str | None = None
    pub_month: str | None = None
    pub_day: str | None = None
    medline_date: str | None = None
    #: ``(id_type, id_value)`` for the article itself; see :func:`_article_ids`
    #: for why we don't use the upstream ``Article.xrefs``.
    article_ids: list[tuple[str, str]] = field(default_factory=list)
    #: ``(mesh_ui, name)`` in PubMed's order; see :func:`_publication_types` for
    #: why we don't use the upstream ``Article.type_mesh_ids``.
    publication_types: list[tuple[str, str]] = field(default_factory=list)
    #: In PubMed's order; see :func:`_mesh_headings` for why we don't use the
    #: upstream ``Article.headings``.
    mesh_headings: list[MeshHeading] = field(default_factory=list)
    #: The ``<ReferenceList>``, in PubMed's order; see :func:`_references`.
    references: list[Reference] = field(default_factory=list)

    @property
    def pubmed(self) -> int:
        """The PMID."""
        return self.article.pubmed


@dataclass
class ParsedFile:
    """The result of parsing one PubMed XML file."""

    articles: list[ParsedArticle] = field(default_factory=list)
    deleted_pmids: list[int] = field(default_factory=list)
    n_failed: int = 0
    n_book_records: int = 0
    #: Top-level elements ``parse_file`` does not know, by tag, in a file that
    #: also held records it does. The DTD allows none, so anything here means
    #: PubMed has changed its file format. (A file holding such elements and no
    #: ``<PubmedArticle>``, or known ones nested inside an element that is not
    #: a record, is not returned at all: :func:`parse_file` raises
    #: :class:`UnknownFileFormatError`.)
    unrecognized_elements: dict[str, int] = field(default_factory=dict)

    @property
    def n_unrecognized(self) -> int:
        """Top-level elements skipped as unknown: ``source_file.n_unrecognized``."""
        return sum(self.unrecognized_elements.values())


class UnknownFileFormatError(ValueError):
    """A PubMed file whose records the parser cannot reach.

    Raised rather than returning an empty or partial :class:`ParsedFile`,
    because ``load`` would record that as the file's contents and mark it
    processed: it would never be retried, and its records would never load.
    Raising leaves it pending, like a damaged file, and fails the ``load`` run.
    """


_PUBDATE_PATH = "MedlineCitation/Article/Journal/JournalIssue/PubDate"


def _raw_pubdate(element: etree._Element) -> tuple[str | None, ...]:
    pub_date = element.find(_PUBDATE_PATH)
    if pub_date is None:
        return (None, None, None, None)
    return (
        pub_date.findtext("Year"),
        # The DTD makes these mutually exclusive -- PubDate is
        # ``((Year, ((Month, Day?) | Season)?) | MedlineDate)`` -- so a season
        # ("Sep-Dec", "Winter") can share the month's column instead of needing
        # one of its own, and a schema migration with it. The export passes it
        # through verbatim; see ``export.normalize_month``.
        pub_date.findtext("Month") or pub_date.findtext("Season"),
        pub_date.findtext("Day"),
        pub_date.findtext("MedlineDate"),
    )


#: The article's *own* ``ArticleIdList`` — a direct child of ``PubmedData``, and
#: the path Babel reads (``createcompendia/publications.py``).
_ARTICLE_ID_PATH = "PubmedData/ArticleIdList/ArticleId"


def _article_ids(element: etree._Element) -> list[tuple[str, str]]:
    """``(id_type, id_value)`` pairs for the article itself.

    We can't use ``Article.xrefs``: upstream collects
    ``PubmedData.findall(".//ArticleIdList/ArticleId")``, and that ``.//``
    descends into ``<ReferenceList>``, so every *cited* reference's DOI/PMID is
    attributed to the citing article — one observed record (PMID:41136637)
    picked up 426 DOIs that were not its own. The direct path above takes only
    the article's own ``<ArticleIdList>``. See FUTURE.md.

    The ``pubmed`` entry is dropped: it just restates the ``pmid`` column.
    """
    return [
        (article_id.get("IdType"), article_id.text.strip())
        for article_id in element.findall(_ARTICLE_ID_PATH)
        if article_id.get("IdType") not in (None, "pubmed")
        and article_id.text
        and article_id.text.strip()
    ]


#: The article's publication types. Exact rather than ``.//``, for the reason
#: `_ARTICLE_ID_PATH` is: a descendant search is how two upstream fields ended up
#: reading another record's data.
_PUBLICATION_TYPE_PATH = "MedlineCitation/Article/PublicationTypeList/PublicationType"


def _publication_types(element: etree._Element) -> list[tuple[str, str]]:
    """``(mesh_ui, name)`` pairs, in document order.

    We can't use ``Article.type_mesh_ids``: upstream keeps only the UI and
    *sorts* it, losing both the name ("Review" is what a consumer filters on)
    and PubMed's order — which is not alphabetical (``Letter, Research
    Support…, Comment``) and is exactly the order esummary's ``pubtype``
    serves. The DTD requires ``UI``; an entry without one is skipped rather
    than stored as a type nothing can join on.
    """
    return [
        (ui, (pt.text or "").strip())
        for pt in element.findall(_PUBLICATION_TYPE_PATH)
        if (ui := (pt.get("UI") or "").strip())
    ]


_MESH_HEADING_PATH = "MedlineCitation/MeshHeadingList/MeshHeading"


def _mesh_headings(element: etree._Element) -> list[MeshHeading]:
    """The article's MeSH headings, in document order, as PubMed wrote them.

    Upstream's ``Heading`` is a model we would otherwise read the UI and name
    through, and it moves: 0.1.0 renamed its fields and runs every descriptor
    ID through ``_ground_mesh`` (prefix stripping, cutting at ``Q``), and drops
    a qualifier with no text where 0.0.14 rejected the article. None of that
    changed a value on real data (four 2026 files loaded identically under
    both versions), but the next release could, silently. Reading the elements
    here pins ``mesh_heading``/``mesh_qualifier`` to the XML, as the column
    comments say they are, and keeps the names PubMed's own (AGENTS.md: MeSH
    labels are per record, never looked up).

    Text is kept verbatim, ``None`` when the element is empty. A heading
    without ``DescriptorName/@UI``, which the DTD requires, is skipped rather
    than stored as a descriptor nothing can join on. ``MajorTopicYN``
    defaults to ``N``, as the DTD declares. Upstream still parses the headings
    inside ``_extract_article``, so an article it rejects is rejected before
    this runs.
    """
    headings = []
    for heading in element.iterfind(_MESH_HEADING_PATH):
        descriptor = heading.find("DescriptorName")
        if descriptor is None or not (ui := descriptor.get("UI")):
            continue
        headings.append(
            MeshHeading(
                ui=ui,
                name=descriptor.text,
                major=descriptor.get("MajorTopicYN", "N") == "Y",
                qualifiers=[
                    MeshQualifier(
                        ui=q.get("UI"), name=q.text, major=q.get("MajorTopicYN", "N") == "Y"
                    )
                    for q in heading.iterfind("QualifierName")
                ],
            )
        )
    return headings


class Reference(NamedTuple):
    """One ``<ReferenceList>/<Reference>``: the IDs PubMed gives for the cited work, and its text."""

    pmid: int | None
    pmcid: str | None
    doi: str | None
    citation: str | None


def _references(element: etree._Element) -> list[Reference]:
    """The works the article cites, in document order, duplicates kept.

    Searches the whole ``PubmedArticle``: PubMed puts ``<ReferenceList>``
    under ``<PubmedData>``, where upstream's ``Article.cites_pubmed_ids`` never
    looks (it searches ``MedlineCitation``, and is always empty on real data;
    see FUTURE.md). ``.//`` also takes a ``ReferenceList`` nested in another.

    A ``pubmed`` ID is kept only if it is ASCII digits that fit
    ``article_reference.cited_pmid``'s BIGINT (:func:`_cited_pmid`). PubMed writes a cited
    PMCID as ``IdType="pmcid"``, often without its ``PMC`` prefix (``6864381``),
    where an article's own is ``IdType="pmc"`` with it; both are read, and the
    prefix is added so the value reads as ``article_id``'s does. The first ID of
    each type wins. ``<Citation>`` is kept verbatim, inline markup flattened.
    """
    references = []
    for ref in element.iterfind(".//ReferenceList/Reference"):
        ids: dict[str, str] = {}
        for article_id in ref.iterfind("ArticleIdList/ArticleId"):
            text = (article_id.text or "").strip()
            if text:
                ids.setdefault(article_id.get("IdType") or "", text)
        pmid = ids.get("pubmed")
        pmcid = ids.get("pmcid") or ids.get("pmc")
        if pmcid and not pmcid.upper().startswith("PMC"):
            pmcid = "PMC" + pmcid
        citation_tag = ref.find("Citation")
        # Verbatim, inline markup (<i>, <sup>) flattened, as the article's own text is.
        citation = None if citation_tag is None else "".join(citation_tag.itertext())
        references.append(
            Reference(
                pmid=_cited_pmid(pmid),
                pmcid=pmcid,
                doi=ids.get("doi"),
                citation=citation or None,
            )
        )
    return references


def _cited_pmid(text: str | None) -> int | None:
    """A cited ``pubmed`` ID as an integer, or ``None`` if it is not one.

    Publisher-supplied, so anything can be there. ``str.isdigit`` alone is not
    enough: it accepts ``²``, which ``int`` then refuses, losing the citing
    article, and any length, which the file's Arrow batch then refuses at
    BIGINT, losing the whole file. 18 digits always fit.
    """
    if text and text.isascii() and text.isdigit() and len(text) <= 18:
        return int(text)
    return None


def _pmid_version(element: etree._Element) -> int | None:
    pmid_tag = element.find("MedlineCitation/PMID")
    if pmid_tag is None:
        return None
    version = pmid_tag.get("Version")
    return int(version) if version else None


#: The top-level children of ``PubmedArticleSet`` that `parse_file` reads. The
#: DTD is ``((PubmedArticle | PubmedBookArticle)+, DeleteCitation?)``.
_RECORD_TAGS = ("PubmedArticle", "PubmedBookArticle", "DeleteCitation")

_GZIP_MAGIC = b"\x1f\x8b"


@contextlib.contextmanager
def open_xml(path: str | Path) -> Iterator[BinaryIO]:
    """Open an XML file for reading, decompressing it if its *content* is gzip.

    ``etree.parse`` let libxml2 decide, and libxml2 sniffs the bytes, so a
    gzipped file parsed whatever its name. ``iterparse`` on a file object does
    no decompression at all, and choosing by extension would turn a renamed
    file (``.GZ``, a temp name in a script) into an ``XMLSyntaxError`` at byte
    0. Reading the two magic bytes keeps the old behaviour, with one open of
    the file (each one a metadata round trip on a network filesystem). They
    are ``read`` and the file rewound, not ``peek``-ed: ``peek`` makes at most
    one raw read and can return a single byte, and a gzip file mistaken for
    plain XML fails at byte 0. ``read(n)`` keeps reading until it has ``n``.

    A damaged gzip file now fails in Python's ``gzip`` (``EOFError`` for a
    truncated one, ``gzip.BadGzipFile`` or ``zlib.error`` for a corrupt one)
    rather than as libxml2's ``XMLSyntaxError``. Python's reader is also
    stricter than libxml2's: bytes after the gzip stream that are not another
    gzip member raise ``gzip.BadGzipFile``, where libxml2 ignored them and
    loaded the file. That is kept on purpose. Such a file is not the one NCBI
    published (its MD5 would not match), so it is retried, not loaded.
    """
    with open(path, "rb") as raw:
        magic = raw.read(len(_GZIP_MAGIC))
        raw.seek(0)
        if magic == _GZIP_MAGIC:
            # GzipFile leaves a file object it was given open; `raw`'s `with`
            # closes it.
            with gzip.GzipFile(fileobj=raw, mode="rb") as unzipped:
                yield unzipped
        else:
            yield raw


def iter_records(
    source: str | BinaryIO,
    tag: str | tuple[str, ...],
    *,
    unrecognized: Counter[str] | None = None,
    nested: Counter[str] | None = None,
    yield_nested: bool = False,
    **iterparse_kwargs: Any,
) -> Iterator[etree._Element]:
    """Stream the ``tag`` children of the document root, discarding each after use.

    Each element is yielded complete (at its end event) and cleared once the
    caller resumes, along with any earlier siblings still under the root
    (whitespace, comments, elements of other tags). So the tree holds the
    current record, plus whatever top-level elements of other tags came since
    the last one: those are removed only when the next record arrives, and
    one that is never followed by a record (a wrapper round the rest of the
    file) is held until the end. Both the PubMed files and NLM's serial
    catalog are read this way, which is why it lives in one place.

    Only **direct children of the root** are yielded, as ``root.findall(tag)``
    found them. ``iterparse``'s ``tag=`` matches at any depth, and pruning
    "earlier siblings" of a nested match would delete parts of the record
    enclosing it before that record was read. The DTDs forbid such nesting
    today; this keeps a future one from silently truncating records. A nested
    match inside a *record* is left whole, as part of that record; one inside
    an element of another tag is cleared, since nothing will read it, so a
    wrapper of records does not grow with the records it holds.

    ``nested``, if given, counts by tag the nested matches no record will
    read, so the caller can say so: those inside an element of another tag
    and, with ``yield_nested``, every nested match, since each is yielded as
    a record of its own. One inside a record, without ``yield_nested``, is
    that record's content and is not counted.

    ``yield_nested=True`` is for a parse with ``recover=True``, where nesting
    is libxml2's repair of a malformed file rather than a format change: an
    unclosed element in one record puts every record after it inside that
    one. Skipping them would lose the rest of the file without a word, so
    they are yielded and cleared, but nothing around them is pruned; the
    enclosing record is then read whole, minus its cleared nested records.

    ``unrecognized``, if given, counts the root's *other* element children by
    tag. ``tag=`` filters in C, so those never reach Python as events; they
    are counted as the pruning removes them, and at the end for any after the
    last record, which costs nothing per record. Filtering in Python instead
    would mean an event for each of a file's millions of elements.
    """
    tags = {tag} if isinstance(tag, str) else set(tag)

    def note(node: etree._Element) -> None:
        # Comments and processing instructions have a non-str tag.
        if unrecognized is not None and isinstance(node.tag, str) and node.tag not in tags:
            unrecognized[node.tag] += 1

    context = etree.iterparse(source, events=("end",), tag=tag, **iterparse_kwargs)
    for _event, element in context:
        parent = element.getparent()
        if parent is None:
            continue  # the root itself
        if parent.getparent() is not None:  # nested
            if yield_nested:
                if nested is not None:
                    nested[element.tag] += 1
                yield element
                element.clear(keep_tail=True)
            else:
                top = parent
                while top.getparent().getparent() is not None:
                    top = top.getparent()
                if top.tag not in tags:  # inside a record, it is that record's to read
                    if nested is not None:
                        nested[element.tag] += 1
                    element.clear(keep_tail=True)
            continue
        yield element
        element.clear(keep_tail=True)
        while element.getprevious() is not None:
            note(parent[0])
            del parent[0]
    if context.root is not None:
        for child in context.root:
            note(child)


def _parse_article(element: etree._Element, path: str | Path, result: ParsedFile) -> None:
    """Read one ``<PubmedArticle>`` into ``result``, counting one that is rejected."""
    try:
        article = _extract_article(
            element,
            ror_grounder=None,
            mesh_grounder=None,
            author_grounder=None,
        )
    except (ValueError, KeyError) as exc:
        logger.warning("skipping article in %s: %s", path, exc)
        result.n_failed += 1
        return
    if article is None:
        # Upstream returns None rather than raising for an empty
        # <ArticleTitle> or a missing <MedlineJournalInfo> — both real in
        # PubMed. Count them, or they vanish from n_articles unremarked.
        logger.warning("skipping article in %s: extractor returned None", path)
        result.n_failed += 1
        return
    year, month, day, medline_date = _raw_pubdate(element)
    result.articles.append(
        ParsedArticle(
            article=article,
            pmid_version=_pmid_version(element),
            pub_year=year,
            pub_month=month,
            pub_day=day,
            medline_date=medline_date,
            article_ids=_article_ids(element),
            publication_types=_publication_types(element),
            mesh_headings=_mesh_headings(element),
            references=_references(element),
        )
    )


def parse_file(path: str | Path) -> ParsedFile:
    """Parse a (gzipped) PubMed XML file into a :class:`ParsedFile`.

    The file is streamed with :func:`iter_records`, so the process holds the
    parsed records but never the document tree. ``etree.parse`` kept the whole
    tree alive while every record was built, though every extractor works on
    one ``<PubmedArticle>`` at a time (#25). Measured on pubmed26n1333
    (30,000 articles), the file ``slurm/README.md`` cites, first on
    2026-10-21 and again on 2026-11-17 against this code: peak RSS 3.66 GiB
    holding the tree and 1.07 GiB streaming, and the parse 6.4 s holding the
    tree and 6.2 s streaming, so reading the gzip through Python rather
    than libxml2's zlib costs nothing visible. #25's own figures (a ~1.2 GiB
    tree in a ~2.2 GiB peak) came from pubmed26n0005, whose older records are
    smaller: the tree grows with the records, not only with their count. The
    saving is paid once per process today, and would be once per *worker* if
    files were parsed in parallel (#68).

    The three record kinds are read in one pass, in document order, so a file
    with a ``<DeleteCitation>`` and no articles, or the reverse, parses the
    same as before. Any other top-level element is skipped, counted in
    ``unrecognized_elements`` and named in a warning, rather than read as one of
    the three.

    Two shapes raise :class:`UnknownFileFormatError` instead, because the file
    would otherwise load as fewer records than it holds, be marked processed,
    and never be retried: one of the three kinds nested inside an element that
    is not a record (a wrapper PubMed has added), and unknown top-level
    elements in a file with no ``<PubmedArticle>`` (an article tag PubMed has
    renamed). One of the three inside a record is that record's content, and
    raises nothing. Only a ``<PubmedArticle>`` counts against the second:
    update files usually carry a ``<DeleteCitation>``, and a few files a
    ``<PubmedBookArticle>``, which this parser skips, so either beside 30,000
    renamed articles would otherwise turn the format change into a warning. An
    unknown element beside articles we do read stays a warning: those articles
    load, and only the unknown kind is missed.

    A damaged file raises: ``XMLSyntaxError`` for bad XML, and the ``gzip``
    errors :func:`open_xml` lists for a bad compressed stream.
    """
    result = ParsedFile()
    unrecognized: Counter[str] = Counter()
    nested: Counter[str] = Counter()
    n_records = 0
    n_articles = 0  # PubmedArticle only: the one kind this parser loads
    with open_xml(path) as handle:
        records = iter_records(handle, _RECORD_TAGS, unrecognized=unrecognized, nested=nested)
        for element in records:
            n_records += 1
            if element.tag == "PubmedArticle":
                n_articles += 1
                _parse_article(element, path, result)
            elif element.tag == "PubmedBookArticle":
                # Bookshelf citations share these files per the DTD. We parse
                # journal citations only; say how many records that skipped
                # rather than dropping them silently — the count is what
                # issue #27 needs to decide whether to support them.
                result.n_book_records += 1
            elif element.tag == "DeleteCitation":
                for pmid_tag in element.findall("PMID"):
                    if pmid_tag.text and pmid_tag.text.strip().isdigit():
                        result.deleted_pmids.append(int(pmid_tag.text.strip()))
            else:
                # iter_records yields only _RECORD_TAGS, and counts every other
                # tag itself, so this is a tag added there without a branch
                # here: a bug to fix, not a record to count.
                raise AssertionError(f"parse_file has no branch for <{element.tag}>")

    def tally(counts: Counter[str]) -> str:
        return ", ".join(f"{tag} ×{n}" for tag, n in counts.most_common())

    if nested or (unrecognized and not n_articles):
        found = []
        if nested:
            found.append(
                f"{nested.total()} record(s) nested inside another element rather "
                f"than directly under the root ({tally(nested)})"
            )
        if unrecognized:
            found.append(
                f"{unrecognized.total()} top-level element(s) of a kind the parser "
                f"does not know ({tally(unrecognized)})"
            )
        raise UnknownFileFormatError(
            f"{path}: {'; '.join(found)}, and {n_records} record(s) it can read. "
            "PubMed's file format may have changed; the file is not loaded, so "
            "it is retried once the parser reads the new format"
        )
    result.unrecognized_elements = dict(unrecognized)

    if result.n_book_records:
        logger.warning(
            "%s: skipped %d PubmedBookArticle record(s); book citations are not parsed (see #27)",
            path,
            result.n_book_records,
        )
    if result.n_failed:
        logger.warning("%s: %d article(s) failed to parse and were skipped", path, result.n_failed)
    if unrecognized:
        logger.warning(
            "%s: skipped %d top-level element(s) of a kind the parser does not know (%s); "
            "PubMed's file format may have changed",
            path,
            unrecognized.total(),
            tally(unrecognized),
        )

    return result
