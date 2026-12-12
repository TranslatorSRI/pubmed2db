"""Tests for the self-driven XML parser."""

from __future__ import annotations

import pytest


def test_parses_all_articles_and_raw_dates(write_pubmed_gz):
    from pubmed2db.parse import parse_file

    parsed = parse_file(write_pubmed_gz("pubmed25n0001"))
    by_pmid = {pa.pubmed: pa for pa in parsed.articles}
    assert set(by_pmid) == {1001, 1002, 1003}

    # Full date preserved verbatim (month kept as "Mar", not collapsed to a number).
    full = by_pmid[1001]
    assert (full.pub_year, full.pub_month, full.pub_day) == ("2020", "Mar", "15")
    assert full.medline_date is None
    assert full.pmid_version == 1

    # Year-only date: month/day absent (None), not defaulted to January/1.
    year_only = by_pmid[1002]
    assert (year_only.pub_year, year_only.pub_month, year_only.pub_day) == ("2019", None, None)

    # MedlineDate-only article keeps the free-text date and has no Year.
    medline = by_pmid[1003]
    assert medline.pub_year is None
    assert medline.medline_date == "1998 Spring"


def test_season_is_read_as_the_month():
    """`<Season>` shares the month's slot -- the DTD makes the two exclusive.

    Inline XML rather than a fourth fixture article, which would ripple through
    the record counts asserted in test_export, test_cli and test_validate. This
    is the form efetch serves PMID:8000234 in (issue #14); dropping it exported
    an empty pub_month.
    """
    from lxml import etree

    from pubmed2db.parse import _raw_pubdate

    element = etree.fromstring(
        "<PubmedArticle><MedlineCitation><Article><Journal><JournalIssue>"
        "<PubDate><Year>1994</Year><Season>Sep-Dec</Season></PubDate>"
        "</JournalIssue></Journal></Article></MedlineCitation></PubmedArticle>"
    )
    assert _raw_pubdate(element) == ("1994", "Sep-Dec", None, None)


def test_extracts_rich_fields(write_pubmed_gz):
    from pubmed2db.parse import parse_file

    parsed = parse_file(write_pubmed_gz("pubmed25n0001"))
    article = next(pa.article for pa in parsed.articles if pa.pubmed == 1001)

    assert [(t.label, t.text) for t in article.abstract] == [
        ("BACKGROUND", "First section of the abstract."),
        ("RESULTS", "Second section of the abstract."),
    ]
    assert article.journal.nlm_catalog_id == "0410462"


def test_mesh_headings_are_read_from_the_xml(write_pubmed_gz):
    """UI, PubMed's own name, major flag and qualifiers, in document order."""
    from pubmed2db.parse import MeshHeading, MeshQualifier, parse_file

    parsed = parse_file(write_pubmed_gz("pubmed25n0001"))
    article = next(pa for pa in parsed.articles if pa.pubmed == 1001)
    assert article.mesh_headings == [
        MeshHeading("D000818", "Animals", False, []),
        MeshHeading("D006801", "Humans", True, [MeshQualifier("Q000235", "genetics", False)]),
    ]


def test_mesh_headings_keep_pubmeds_text_and_skip_a_descriptor_without_a_ui():
    """Neither shape occurs in 2026 files; both are where upstream's model moved.

    pubmed-downloader 0.1.0 drops a qualifier with no text and rewrites an ID
    taken from a MeshHeading URI; neither should reach our tables.
    """
    from lxml import etree

    from pubmed2db.parse import MeshHeading, MeshQualifier, _mesh_headings

    element = etree.fromstring(
        "<PubmedArticle><MedlineCitation><MeshHeadingList>"
        '<MeshHeading URI="https://id.nlm.nih.gov/mesh/D000820Q000453">'
        "<DescriptorName>Animal Diseases</DescriptorName></MeshHeading>"
        '<MeshHeading><DescriptorName UI="D006801">Humans</DescriptorName>'
        '<QualifierName UI="Q000235" MajorTopicYN="Y"></QualifierName></MeshHeading>'
        "</MeshHeadingList></MedlineCitation></PubmedArticle>"
    )
    assert _mesh_headings(element) == [
        MeshHeading("D006801", "Humans", False, [MeshQualifier("Q000235", None, True)]),
    ]


def test_article_ids_exclude_reference_ids(write_pubmed_gz):
    from pubmed2db.parse import parse_file

    parsed = parse_file(write_pubmed_gz("pubmed25n0001"))
    article = next(pa for pa in parsed.articles if pa.pubmed == 1001)

    # The article's own IDs only -- not the DOI of the reference it cites, and
    # not its own PMID (already the `pmid` column).
    assert set(article.article_ids) == {
        ("doi", "10.1038/example1001"),
        ("pmc", "PMC1234567"),
    }
    # Upstream's `.//ArticleIdList/ArticleId` descends into ReferenceList and
    # picks up the cited reference's DOI. When this stops holding, upstream has
    # fixed it and _article_ids can go. See FUTURE.md.
    assert ("doi", "10.1000/nopmid") in {(x.prefix, x.identifier) for x in article.article.xrefs}


def test_publication_types_keep_names_and_pubmed_order(write_pubmed_gz):
    """Upstream's `type_mesh_ids` sorts the UIs and drops the names; ours keeps
    both in document order, which is the order esummary's `pubtype` serves --
    here deliberately not alphabetical by name or by UI."""
    from pubmed2db.parse import parse_file

    parsed = parse_file(write_pubmed_gz("pubmed25n0002"))
    article = next(pa for pa in parsed.articles if pa.pubmed == 1001)

    assert article.publication_types == [
        ("D016422", "Letter"),
        ("D013485", "Research Support, Non-U.S. Gov't"),
        ("D016420", "Comment"),
    ]
    assert article.article.type_mesh_ids == ["D013485", "D016420", "D016422"]  # upstream


def test_publication_types_skip_an_entry_without_a_ui():
    from lxml import etree

    from pubmed2db.parse import _publication_types

    element = etree.fromstring(
        "<PubmedArticle><MedlineCitation><Article><PublicationTypeList>"
        '<PublicationType UI="D016454"> Review </PublicationType>'
        "<PublicationType>Orphan</PublicationType>"
        "</PublicationTypeList></Article></MedlineCitation></PubmedArticle>"
    )
    assert _publication_types(element) == [("D016454", "Review")]


def test_references_keep_every_id_and_the_text(write_pubmed_gz):
    """Each Reference in order, duplicates kept, with its IDs and its citation text.

    A cited PMCID gets its PMC prefix (real files write `IdType="pmcid"` without
    it), and inline markup in the text is flattened.
    """
    from pubmed2db.parse import Reference, parse_file

    parsed = parse_file(write_pubmed_gz("pubmed25n0001"))
    article = next(pa for pa in parsed.articles if pa.pubmed == 1001)
    assert article.references == [
        Reference(9001, None, None, "Prior work, et al."),
        Reference(None, None, "10.1000/nopmid", "A reference with no PMID."),
        Reference(9001, None, None, "Duplicate of the first."),
        Reference(None, "PMC6864381", None, "Only in PMC."),
        Reference(None, None, None, "Smith J. A book. 1999."),
    ]
    # Upstream still finds nothing, because it searches MedlineCitation for a
    # ReferenceList that PubMed nests under PubmedData. When this starts
    # failing, upstream has fixed it. See FUTURE.md.
    assert article.article.cites_pubmed_ids == []

    v2 = next(
        pa for pa in parse_file(write_pubmed_gz("pubmed25n0002")).articles if pa.pubmed == 1001
    )
    assert v2.references == [
        Reference(9999, "PMC9999999", "10.9999/not-our-doi", "Some cited paper.")
    ]


@pytest.mark.parametrize(
    ("text", "pmid"),
    [("9001", 9001), ("9" * 18, int("9" * 18)), ("9" * 19, None), ("²", None), ("12a", None)],
)
def test_a_cited_pmid_is_kept_only_if_it_fits_a_bigint(text, pmid):
    """A cited ID BIGINT cannot hold failed the file's whole batch, and `²`,
    which `str.isdigit` accepts, failed the citing article in `int()`."""
    from pubmed2db.parse import _cited_pmid

    assert _cited_pmid(text) == pmid


def test_article_ids_exclude_cited_references(write_pubmed_gz):
    """A cited reference's ArticleIdList must not become the article's own.

    Upstream's `_extract_article` searches `.//ArticleIdList/ArticleId` under
    `PubmedData`, which also matches `ReferenceList/Reference/ArticleIdList`;
    `parse._article_ids` anchors to the direct child instead. This covers the
    update file, where v2 carries a *different* PMCID than v1.
    """
    from pubmed2db.parse import parse_file

    parsed = parse_file(write_pubmed_gz("pubmed25n0002"))
    article = next(pa for pa in parsed.articles if pa.pubmed == 1001)

    assert set(article.article_ids) == {
        ("doi", "10.1038/example1001"),
        ("pmc", "PMC7654321"),
        ("pii", "S0140-6736(20)30183-5"),
    }
    # The cited paper's identifiers are absent, and so is our own PMID.
    assert not any(value.startswith("10.9999/") for _, value in article.article_ids)
    assert not any(id_type == "pubmed" for id_type, _ in article.article_ids)


def test_collects_delete_citation(write_pubmed_gz):
    from pubmed2db.parse import parse_file

    parsed = parse_file(write_pubmed_gz("pubmed25n0002"))
    assert parsed.deleted_pmids == [1002]
    assert [pa.pubmed for pa in parsed.articles] == [1001]
    assert parsed.articles[0].pmid_version == 2


def test_articles_dropped_by_the_extractor_are_counted(write_pubmed_gz, monkeypatch):
    """Upstream returns None (rather than raising) for e.g. an empty
    <ArticleTitle>; those must show up in n_failed, not vanish silently."""
    from pubmed2db import parse

    monkeypatch.setattr(parse, "_extract_article", lambda *a, **k: None)
    parsed = parse.parse_file(write_pubmed_gz("pubmed25n0001"))

    assert parsed.articles == []
    assert parsed.n_failed > 0


def test_book_records_are_counted_not_dropped_silently(write_pubmed_gz, caplog, tmp_path):
    """PubmedBookArticle shares the file per the DTD; we parse journal citations
    only, so the skip has to be visible (see issue #27)."""
    import gzip

    from pubmed2db.parse import parse_file

    src = write_pubmed_gz("pubmed25n0001")
    with gzip.open(src, "rt", encoding="utf-8") as handle:
        xml = handle.read()
    book = (
        "<PubmedBookArticle><BookDocument><PMID Version='1'>9001</PMID>"
        "<ArticleTitle>A chapter</ArticleTitle></BookDocument></PubmedBookArticle>"
    )
    dst = tmp_path / "pubmed25n0003.xml.gz"
    with gzip.open(dst, "wt", encoding="utf-8") as handle:
        handle.write(xml.replace("</PubmedArticleSet>", book + "</PubmedArticleSet>"))

    with caplog.at_level("WARNING"):
        parsed = parse_file(dst)

    assert 9001 not in {a.pubmed for a in parsed.articles}
    assert "skipped 1 PubmedBookArticle record(s)" in caplog.text


def test_deletions_and_articles_each_parse_without_the_other(write_pubmed_gz, tmp_path):
    """Streaming reads the three record kinds in one pass, so a file holding a
    DeleteCitation and no articles (a real shape for an update file) must still
    yield its deletions, and one with articles and no DeleteCitation none."""
    import gzip

    from pubmed2db.parse import parse_file

    xml = (
        "<?xml version='1.0'?><PubmedArticleSet><DeleteCitation>"
        "<PMID Version='1'>1002</PMID><PMID Version='1'>1003</PMID>"
        "</DeleteCitation></PubmedArticleSet>"
    )
    dst = tmp_path / "pubmed25n0009.xml.gz"
    with gzip.open(dst, "wt", encoding="utf-8") as handle:
        handle.write(xml)

    parsed = parse_file(dst)
    assert parsed.articles == []
    assert parsed.deleted_pmids == [1002, 1003]
    assert parsed.n_failed == 0 and parsed.n_book_records == 0

    # pubmed25n0001 has articles and no <DeleteCitation>.
    articles_only = parse_file(write_pubmed_gz("pubmed25n0001"))
    assert articles_only.articles
    assert articles_only.deleted_pmids == []


@pytest.mark.parametrize("name", ["renamed.xml.GZ", "renamed.tmp", "plain.xml"])
def test_compression_is_read_from_the_content_not_the_name(write_pubmed_gz, tmp_path, name):
    """`etree.parse` let libxml2 sniff for gzip, so a gzipped file parsed under
    any name; `iterparse` on a file object decompresses nothing, and choosing by
    extension would fail such a file at byte 0. `open_xml` sniffs the magic
    bytes instead, so a renamed gzip file and a plain one both parse."""
    import gzip
    import shutil

    from pubmed2db.parse import parse_file

    src = write_pubmed_gz("pubmed25n0001")
    dst = tmp_path / name
    if name.startswith("plain"):
        with gzip.open(src, "rb") as handle:
            dst.write_bytes(handle.read())
    else:
        shutil.copyfile(src, dst)

    assert [a.pubmed for a in parse_file(dst).articles] == [
        a.pubmed for a in parse_file(src).articles
    ]


def test_gzip_is_detected_when_the_filesystem_returns_short_reads(write_pubmed_gz, monkeypatch):
    """`BufferedReader.peek` makes at most one raw read, so on a filesystem
    that returns a byte at a time it saw only `\\x1f` and fed the compressed
    bytes to the XML parser. `open_xml` reads the magic bytes instead, which
    keeps reading until it has both."""
    import io

    from pubmed2db import parse

    class OneByteAtATime(io.RawIOBase):
        def __init__(self, data):
            self._data = io.BytesIO(data)

        def readable(self):
            return True

        def seekable(self):
            return True

        def seek(self, offset, whence=io.SEEK_SET):
            return self._data.seek(offset, whence)

        def tell(self):
            return self._data.tell()

        def readinto(self, buffer):
            chunk = self._data.read(min(1, len(buffer)))
            buffer[: len(chunk)] = chunk
            return len(chunk)

    src = write_pubmed_gz("pubmed25n0001")
    data = src.read_bytes()
    assert len(io.BufferedReader(OneByteAtATime(data)).peek(2)) == 1  # the trap

    monkeypatch.setattr(
        parse, "open", lambda path, mode: io.BufferedReader(OneByteAtATime(data)), raising=False
    )
    assert parse.parse_file(src).articles


def test_bytes_after_the_gzip_stream_fail_the_file(write_pubmed_gz, tmp_path):
    """libxml2 ignored junk after the gzip stream and loaded the file; Python's
    `gzip` raises. Kept on purpose (`open_xml` says why): such a file is not
    the one NCBI published, so it is retried rather than loaded."""
    import gzip

    from pubmed2db.parse import parse_file

    dst = tmp_path / "pubmed25n0009.xml.gz"
    dst.write_bytes(write_pubmed_gz("pubmed25n0001").read_bytes() + b"garbage!!")
    with pytest.raises(gzip.BadGzipFile):
        parse_file(dst)


def test_iter_records_yields_direct_children_of_the_root_only():
    """`iterparse`'s `tag=` matches at any depth, but `root.findall` (which the
    streaming replaced) matched the root's children only. A nested match must
    be neither yielded nor pruned: pruning its "earlier siblings" would delete
    the start of the enclosing record before that record was read. Inside a
    record it is that record's content, so it is not counted either; only one
    no record will read is (the next test)."""
    import io
    from collections import Counter

    from pubmed2db.parse import iter_records

    xml = b"<Set><R><a/><R><b/></R><c/></R><x/><R><d/></R></Set>"
    nested = Counter()
    records = iter_records(io.BytesIO(xml), "R", nested=nested)
    seen = [[child.tag for child in el] for el in records]
    assert seen == [["a", "R", "c"], ["d"]]
    assert nested == {}


def test_iter_records_can_yield_nested_matches_for_a_recovered_parse():
    """With `recover=True`, an unclosed element in one record puts every later
    record inside it. `yield_nested` reads those too, and prunes nothing
    around them, so the enclosing record keeps its own children: a loop that
    pruned around them (as `main`'s serial-catalog parse did) read the nested
    records and lost the enclosing one's ID."""
    import io
    from collections import Counter

    from pubmed2db.parse import iter_records

    xml = (
        b"<Set><R><id>1</id><X></R>"  # <X> is never closed
        b"<R><id>2</id></R><R><id>3</id></R></Set>"
    )
    strict = iter_records(io.BytesIO(xml), "R", recover=True)
    assert [el.findtext("id") for el in strict] == ["1"]
    nested = Counter()
    recovered = iter_records(io.BytesIO(xml), "R", nested=nested, yield_nested=True, recover=True)
    assert [el.findtext("id") for el in recovered] == ["2", "3", "1"]
    assert nested == {"R": 2}  # counted though read, so the caller can say it was repaired


def test_iter_records_frees_nested_matches_only_outside_a_record():
    """A nested match inside an element of another tag is cleared once counted,
    so a wrapper round a file's records does not hold them all; one inside a
    record is part of that record and is left whole for the caller, and is
    not counted: no record is lost, so the caller has nothing to report."""
    import io
    from collections import Counter

    from pubmed2db.parse import iter_records

    xml = b"<Set><W><R><a/></R></W><R><b/><R><c/></R></R></Set>"
    nested = Counter()
    record = next(iter_records(io.BytesIO(xml), "R", nested=nested))
    wrapper = record.getparent()[0]  # not pruned until the caller resumes
    assert wrapper.tag == "W"
    assert len(wrapper[0]) == 0  # the <R> under <W> was cleared
    assert [child.tag for child in record] == ["b", "R"]
    assert record[1][0].tag == "c"  # the <R> inside a record was not
    assert nested == {"R": 1}


def test_unrecognized_top_level_records_are_counted_and_logged(tmp_path, caplog):
    """Only the three tags the DTD allows are read as records. Anything else
    directly under the root, before, between or after them, is skipped,
    counted by tag and named in a warning, not mistaken for a deletion; and
    the same tag nested inside a record is not counted at all, nor is a
    record tag there, which does not fail the file. The file holds an article
    (empty, so it fails to parse, but it is one), since unknown elements beside
    deletions or book records alone fail."""
    import gzip
    import logging

    from pubmed2db.parse import parse_file

    xml = (
        "<?xml version='1.0'?><PubmedArticleSet>"
        "<!-- a comment is not a record -->"
        "<Mystery><PMID>7</PMID></Mystery>"
        "<DeleteCitation><PMID Version='1'>1002</PMID></DeleteCitation>"
        "<Mystery/><PubmedArticle><DeleteCitation><PMID>9</PMID></DeleteCitation>"
        "</PubmedArticle><PubmedBookArticle/><Other/>"
        "<DeleteCitation><PMID Version='1'>1003<Mystery/></PMID></DeleteCitation>"
        "<Mystery/>"
        "</PubmedArticleSet>"
    )
    dst = tmp_path / "pubmed25n0009.xml.gz"
    with gzip.open(dst, "wt", encoding="utf-8") as handle:
        handle.write(xml)

    with caplog.at_level(logging.WARNING, logger="pubmed2db.parse"):
        parsed = parse_file(dst)
    assert parsed.deleted_pmids == [1002, 1003]
    assert parsed.n_book_records == 1
    assert parsed.unrecognized_elements == {"Mystery": 3, "Other": 1}
    assert "skipped 4 top-level element(s)" in caplog.text
    assert "Mystery ×3, Other ×1" in caplog.text


@pytest.mark.parametrize(
    ("body", "message"),
    [
        pytest.param(
            "<Wrapper><DeleteCitation><PMID Version='1'>1001</PMID></DeleteCitation>"
            "<PubmedBookArticle/><PubmedBookArticle/></Wrapper>"
            "<DeleteCitation><PMID Version='1'>1002</PMID></DeleteCitation>",
            r"3 record\(s\) nested inside another element rather than directly under "
            r"the root \(PubmedBookArticle ×2, DeleteCitation ×1\); 1 top-level "
            r"element\(s\) of a kind the parser does not know \(Wrapper ×1\), and 1 "
            r"record\(s\) it can read",
            id="a wrapper, beside a record it can read",
        ),
        pytest.param(
            "<PubmedArticleV2><PMID>1</PMID></PubmedArticleV2>"
            "<PubmedArticleV2><PMID>2</PMID></PubmedArticleV2>",
            r"2 top-level element\(s\) of a kind the parser does not know "
            r"\(PubmedArticleV2 ×2\), and 0 record\(s\) it can read",
            id="only records it does not know",
        ),
        pytest.param(
            "<PubmedArticleV2><PMID>1</PMID></PubmedArticleV2>"
            "<DeleteCitation><PMID Version='1'>1002</PMID></DeleteCitation>",
            r"1 top-level element\(s\) of a kind the parser does not know "
            r"\(PubmedArticleV2 ×1\), and 1 record\(s\) it can read",
            id="renamed articles beside a deletion",
        ),
        pytest.param(
            "<PubmedArticleV2><PMID>1</PMID></PubmedArticleV2>"
            "<PubmedArticleV2><PMID>2</PMID></PubmedArticleV2>"
            "<PubmedBookArticle/>",
            r"2 top-level element\(s\) of a kind the parser does not know "
            r"\(PubmedArticleV2 ×2\), and 1 record\(s\) it can read",
            id="renamed articles beside a book record",
        ),
        pytest.param(
            "<PubmedArticleV2><PMID>1</PMID></PubmedArticleV2>",
            r"1 top-level element\(s\) of a kind the parser does not know",
            id="renamed articles alone",
        ),
    ],
)
def test_a_file_whose_records_cannot_be_reached_fails(tmp_path, body, message):
    """Records nested inside a new wrapper, or under a renamed tag, would load
    as an empty (or short) file, be marked processed and never be retried.
    So the file fails instead, naming what it found, and stays pending."""
    import gzip

    from pubmed2db.parse import UnknownFileFormatError, parse_file

    dst = tmp_path / "pubmed25n0009.xml.gz"
    with gzip.open(dst, "wt", encoding="utf-8") as handle:
        handle.write(f"<?xml version='1.0'?><PubmedArticleSet>{body}</PubmedArticleSet>")
    with pytest.raises(UnknownFileFormatError, match=message):
        parse_file(dst)


def test_a_record_tag_without_a_branch_fails_loudly(tmp_path, monkeypatch):
    """`iter_records` counts every tag outside `_RECORD_TAGS` itself, so
    `parse_file`'s last branch is reached only by a tag added to
    `_RECORD_TAGS` and not handled: a bug, which must not pass as a count."""
    import gzip

    from pubmed2db import parse

    monkeypatch.setattr(parse, "_RECORD_TAGS", (*parse._RECORD_TAGS, "NewKind"))
    dst = tmp_path / "pubmed25n0009.xml.gz"
    with gzip.open(dst, "wt", encoding="utf-8") as handle:
        handle.write("<?xml version='1.0'?><PubmedArticleSet><NewKind/></PubmedArticleSet>")
    with pytest.raises(AssertionError, match="no branch for <NewKind>"):
        parse.parse_file(dst)


def test_a_known_file_has_no_unrecognized_elements(write_pubmed_gz, caplog):
    from pubmed2db.parse import parse_file

    for stem in ("pubmed25n0001", "pubmed25n0002"):
        parsed = parse_file(write_pubmed_gz(stem))
        assert parsed.unrecognized_elements == {}
    assert "does not know" not in caplog.text
