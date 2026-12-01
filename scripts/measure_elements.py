#!/usr/bin/env python
"""Count the PubMed elements pubmed2db does not store, in real PubMed files.

"Should we store ``KeywordList``?" and "how big would a reference table be?"
are questions about the corpus, and the answers that reached the docs before
this script were one article's (the "~444 references" of #71). This reads the
archival XML, the same files ``load`` reads, and reports for each file and for
all of them together:

- the share of records carrying each element nothing stores (``KeywordList``,
  ``ChemicalList``, ``SupplMeshList``, ``CommentsCorrectionsList``,
  ``DataBankList``, ``ReferenceList``), beside ``MeshHeadingList`` and
  ``Abstract``, which are stored, for scale;
- the rows each would add to a table (one per keyword, per reference, ...);
- what the references carry (a PMID, only a DOI, or neither) and where the
  ``ReferenceList`` sits, which FUTURE.md's reference-bug TODO asks about;
- ``MedlineCitation``'s ``@Status`` and ``@IndexingMethod``, which say whether
  a record without MeSH headings is waiting for them or will never get any.

    uv run python scripts/measure_elements.py data/pubmed/baseline/pubmed26n*.xml.gz

**Pick files spread across the baseline, not the ones `download --limit N`
leaves.** Baseline files run in PMID order, oldest first, and ``--limit``
takes the newest (the listing is sorted newest-first), so those
files describe the last year or two: keywords are two to three times as common
there as in the corpus, and MeSH headings a quarter as common. Every baseline file but the last
holds the same number of records, so the pooled figures over evenly spaced
files estimate the corpus. ``--fetch 8`` downloads that many evenly spaced
files of the newest baseline into ``--fetch-dir`` and measures them.

This counts rows as PubMed wrote them, once per record. The database keeps
every version of a record, so a per-version table holds more rows than this
by however often records are revised.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from lxml import etree

from pubmed2db.parse import iter_records, open_xml
from pubmed2db.util import download_file

BASELINE_URL = "https://ftp.ncbi.nlm.nih.gov/pubmed/baseline/"

#: Elements a record either carries or does not, as paths under PubmedArticle.
_PRESENCE = {
    "Abstract": "MedlineCitation/Article/Abstract",
    "MeshHeadingList": "MedlineCitation/MeshHeadingList",
    "KeywordList": "MedlineCitation/KeywordList",
    "ChemicalList": "MedlineCitation/ChemicalList",
    "SupplMeshList": "MedlineCitation/SupplMeshList",
    "CommentsCorrectionsList": "MedlineCitation/CommentsCorrectionsList",
    "DataBankList": "MedlineCitation/Article/DataBankList",
}

#: What a table of each would hold one row of, as paths under PubmedArticle.
_ROWS = {
    "MeshHeading": "MedlineCitation/MeshHeadingList/MeshHeading",
    "Keyword": "MedlineCitation/KeywordList/Keyword",
    "Chemical": "MedlineCitation/ChemicalList/Chemical",
    "SupplMeshName": "MedlineCitation/SupplMeshList/SupplMeshName",
    "CommentsCorrections": "MedlineCitation/CommentsCorrectionsList/CommentsCorrections",
    "AccessionNumber": (
        "MedlineCitation/Article/DataBankList/DataBank/AccessionNumberList/AccessionNumber"
    ),
}


def measure_record(element: etree._Element, tally: Counter[str]) -> None:
    """Add one ``<PubmedArticle>`` to ``tally``."""
    tally["records"] += 1
    has = {name: element.find(path) is not None for name, path in _PRESENCE.items()}
    for name, present in has.items():
        tally[f"has:{name}"] += present
    # The records a MeSH lookup cannot find, and whether anything else says
    # what they are about.
    if not has["MeshHeadingList"]:
        tally["has:Abstract, no MeshHeadingList"] += has["Abstract"]
        tally["has:KeywordList, no MeshHeadingList"] += has["KeywordList"]
    for name, path in _ROWS.items():
        tally[f"rows:{name}"] += len(element.findall(path))

    citation = element.find("MedlineCitation")
    if citation is not None:
        tally[f"status:{citation.get('Status')}"] += 1
        tally[f"indexing:{citation.get('IndexingMethod') or '(none given)'}"] += 1
        # NOTNLM keywords are the authors'; the other owners (PIP, KIE, NASA,
        # ...) are indexing vocabularies NLM took in from elsewhere.
        for keywords in citation.iterfind("KeywordList"):
            tally[f"keyword-owner:{keywords.get('Owner')}"] += len(keywords.findall("Keyword"))
        for name in citation.iterfind("SupplMeshList/SupplMeshName"):
            tally[f"suppl:{name.get('Type')}"] += 1
        for link in citation.iterfind("CommentsCorrectionsList/CommentsCorrections"):
            tally[f"link:{link.get('RefType')}"] += 1
            # Without a PMID the other article is known only by its RefSource
            # text, and the link cannot be a row joining two records.
            tally["linked-by:PMID" if link.find("PMID") is not None else "linked-by:text"] += 1

    # A ReferenceList can hold another (a titled section of the references),
    # so the lists are found at any depth and the references counted once.
    references = list(element.iter("Reference"))
    if references:
        tally["has:ReferenceList"] += 1
        tally["rows:Reference"] += len(references)
        tally["max:Reference"] = max(tally["max:Reference"], len(references))
        under = {
            ancestor.tag
            for ancestor in references[0].iterancestors()
            if ancestor.tag in ("PubmedData", "MedlineCitation")
        }
        tally[f"reflist-under:{'+'.join(sorted(under)) or '(elsewhere)'}"] += 1
    for reference in references:
        types = {i.get("IdType") for i in reference.iterfind("ArticleIdList/ArticleId")}
        if "pubmed" in types:
            tally["ref:with a PMID"] += 1
        elif "doi" in types:
            tally["ref:DOI but no PMID"] += 1
        elif types:
            tally["ref:other IDs only"] += 1
        else:
            tally["ref:citation text only"] += 1


def measure_file(path: Path) -> Counter[str]:
    """Tally every ``<PubmedArticle>`` in one PubMed file."""
    tally: Counter[str] = Counter()
    with open_xml(path) as handle:
        for element in iter_records(handle, "PubmedArticle"):
            measure_record(element, tally)
    return tally


def pool(tallies: list[Counter[str]]) -> Counter[str]:
    """Sum per-file tallies; a ``max:`` key takes the largest, not the sum."""
    total: Counter[str] = Counter()
    for tally in tallies:
        for key, value in tally.items():
            total[key] = max(total[key], value) if key.startswith("max:") else total[key] + value
    return total


def _share(part: int, whole: int) -> str:
    return f"{100 * part / whole:5.1f}%" if whole else "    -"


def render(tally: Counter[str], *, title: str) -> str:
    """One tally as text: presence, rows per record, then the breakdowns."""
    records = tally["records"]
    lines = [f"{title}: {records:,} records"]
    for key in sorted(k for k in tally if k.startswith("has:")):
        lines.append(f"  {_share(tally[key], records)}  {key[4:]}")
    lines.append("  rows a table would hold, and per record:")
    for key in sorted(k for k in tally if k.startswith("rows:")):
        per_record = tally[key] / records if records else 0
        lines.append(f"  {tally[key]:>12,}  {per_record:6.2f}  {key[5:]}")
    with_list = tally["has:ReferenceList"]
    if with_list:
        mean = tally["rows:Reference"] / with_list
        lines.append(
            f"  references per record that has any: mean {mean:.1f}, max {tally['max:Reference']:,}"
        )
    for prefix, label, whole in (
        ("ref:", "references", tally["rows:Reference"]),
        ("reflist-under:", "ReferenceList sits under", with_list),
        ("status:", "MedlineCitation/@Status", records),
        ("indexing:", "MedlineCitation/@IndexingMethod", records),
        ("keyword-owner:", "keywords by KeywordList/@Owner", tally["rows:Keyword"]),
        ("suppl:", "SupplMeshName/@Type", tally["rows:SupplMeshName"]),
        ("link:", "CommentsCorrections/@RefType", tally["rows:CommentsCorrections"]),
        ("linked-by:", "CommentsCorrections name the other article by", None),
    ):
        keys = sorted((k for k in tally if k.startswith(prefix)), key=lambda k: -tally[k])
        if keys:
            whole = whole if whole is not None else sum(tally[k] for k in keys)
            lines.append(f"  {label}:")
            lines.extend(
                f"    {_share(tally[k], whole)}  {tally[k]:>11,}  {k[len(prefix) :]}" for k in keys
            )
    return "\n".join(lines)


def evenly_spaced(names: list[str], count: int) -> list[str]:
    """``count`` of ``names``, spread from the first to the one before the last.

    The last baseline file is the only short one, so it is left out: the
    files chosen then hold the same number of records each, and pooling them
    weights every part of the PMID range alike.
    """
    full = sorted(names)[:-1] or sorted(names)
    if count >= len(full):
        return full
    if count == 1:
        return [full[len(full) // 2]]
    step = (len(full) - 1) / (count - 1)
    return [full[round(i * step)] for i in range(count)]


def fetch_spread(count: int, directory: Path) -> list[Path]:
    """Download ``count`` evenly spaced files of the newest baseline, unless already there."""
    import requests

    listing = requests.get(BASELINE_URL, timeout=60)
    listing.raise_for_status()
    names = sorted(set(re.findall(r"pubmed\d\dn\d{4}\.xml\.gz(?!\.)", listing.text)))
    if not names:
        raise SystemExit(f"no baseline files listed at {BASELINE_URL}")
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in evenly_spaced(names, count):
        path = directory / name
        if not path.exists():
            download_file(BASELINE_URL + name, path)
        paths.append(path)
    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0], formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("files", nargs="*", type=Path, help="PubMed XML files (.xml or .xml.gz)")
    parser.add_argument(
        "--fetch", type=int, metavar="N", help="download N evenly spaced baseline files first"
    )
    parser.add_argument(
        "--fetch-dir",
        type=Path,
        default=Path("data/measure"),
        help="where --fetch puts them (default: data/measure, which load does not read)",
    )
    parser.add_argument("--json", type=Path, help="also write every tally to this file as JSON")
    parser.add_argument("--per-file", action="store_true", help="print each file, not only all")
    args = parser.parse_args(argv)

    files = list(args.files)
    if args.fetch:
        files += fetch_spread(args.fetch, args.fetch_dir)
    if not files:
        parser.error("give PubMed files to measure, or --fetch N")

    tallies = {}
    for path in files:
        tallies[path.name] = measure_file(path)
        print(f"read {path.name}: {tallies[path.name]['records']:,} records", file=sys.stderr)
        if args.per_file:
            print(render(tallies[path.name], title=path.name), end="\n\n")
    total = pool(list(tallies.values()))
    print(render(total, title=f"all {len(files)} file(s)"))
    if args.json:
        args.json.write_text(json.dumps({"files": tallies, "all": total}, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
