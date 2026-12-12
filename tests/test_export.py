"""Tests for the NDJSON export."""

from __future__ import annotations

import gzip
import json

import duckdb
import pytest


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("3", "Mar"),
        ("03", "Mar"),
        ("Mar", "Mar"),
        ("March", "Mar"),
        ("Sept", "Sep"),
        ("sep", "Sep"),
        # Approximate months pass through verbatim (issue #14). "Sep-Dec" is the
        # case the old 3-char prefix match silently truncated to "Sep".
        ("Sep-Dec", "Sep-Dec"),
        ("Jul-Aug", "Jul-Aug"),
        ("Spring", "Spring"),
        ("13", ""),  # a number that isn't a month is garbage, not a season
        (None, ""),
        ("", ""),
    ],
)
def test_normalize_month(raw, expected):
    from pubmed2db.export import normalize_month

    assert normalize_month(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1994 Sep-Dec", "Sep-Dec"),  # the DocumentMetadataAPI example, PMID:8000234
        ("1998 Spring", "Spring"),
        ("1978 Jul-Aug", "Jul-Aug"),
        ("1998 Dec-1999 Jan", "Dec-1999 Jan"),  # verbatim; we don't invent "Dec-Jan"
        ("  2001 Winter", "Winter"),
        ("1999-2000", ""),  # a year range has no month; not "-2000"
        ("n.d.", ""),
        ("Spring 1998", ""),  # year not leading; don't guess
        (None, ""),
        ("", ""),
    ],
)
def test_month_from_medline_date(raw, expected):
    from pubmed2db.export import _month_from_medline_date

    assert _month_from_medline_date(raw) == expected


@pytest.mark.parametrize(
    "label,args,expected",
    [
        # (year, month_or_season, day, medline_date) -> NCBI esummary's `pubdate`.
        ("PMID:30690000", ("2019", "Mar", "15", None), "2019 Mar 15"),
        # The same record, both ways PubMed serves it -- these MUST converge.
        ("PMID:8000234 via efetch <Season>", ("1994", "Sep-Dec", None, None), "1994 Sep-Dec"),
        ("PMID:8000234 via <MedlineDate>", (None, None, None, "1994 Sep-Dec"), "1994 Sep-Dec"),
        ("PMID:10188493 cross-year", (None, None, None, "1998 Dec-1999 Jan"), "1998 Dec-1999 Jan"),
        ("year only", ("2019", None, None, None), "2019"),
        ("numeric month normalizes", ("2019", "03", "15", None), "2019 Mar 15"),
        # The archival XML zero-pads the day and esummary does not. Verified
        # against live esummary: PMID:35504184 is <Day>01</Day> in efetch and
        # "2022 Aug 1" in pubdate. Most days below the tenth look like this.
        ("PMID:35504184 zero-padded day", ("2022", "Aug", "01", None), "2022 Aug 1"),
        ("no date at all", (None, None, None, None), ""),
    ],
)
def test_pub_date_matches_ncbi_pubdate(label, args, expected):
    """`pub_date` reproduces NCBI esummary's `pubdate` for every shape.

    That equivalence is the whole point of the field: the three parsed date
    fields cannot represent a cross-year range, and NCBI solved it by shipping
    one verbatim string alongside them. Expectations here are the real values
    esummary returns for those PMIDs.
    """
    from pubmed2db.export import pub_date

    assert pub_date(*args) == expected, label


def test_pub_month_prefers_the_column_over_the_medline_date():
    """The MedlineDate is a fallback, not an override."""
    from pubmed2db.export import pub_month

    assert pub_month("Mar", "1998 Spring") == "Mar"
    assert pub_month(None, "1994 Sep-Dec") == "Sep-Dec"
    assert pub_month("Sep-Dec", None) == "Sep-Dec"  # efetch's <Season> form
    assert pub_month(None, None) == ""


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1998 Spring", "1998"),
        ("1978 Jul-Aug", "1978"),
        ("1998 Dec-1999 Jan", "1998"),  # leading year wins on a cross-year range
        ("1999-2000", "1999"),
        ("  2001 Winter", "2001"),
        ("n.d.", ""),  # no year to recover
        ("Spring 1998", ""),  # year not leading; don't guess
        (None, ""),
        ("", ""),
    ],
)
def test_year_from_medline_date(raw, expected):
    from pubmed2db.export import _year_from_medline_date

    assert _year_from_medline_date(raw) == expected


def _open_shard(path):
    """Open a shard whichever way it was written -- gzip is the default now."""
    if path.name.endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8")
    return path.open(encoding="utf-8")


def _read_ndjson(paths):
    docs = []
    for path in paths:
        with _open_shard(path) as handle:
            docs.extend(json.loads(line) for line in handle)
    return {doc["id"]: doc for doc in docs}


def test_json_export_uses_spec_fields(loaded_con, tmp_path):
    from pubmed2db.export import export_json

    paths = export_json(loaded_con, tmp_path / "json")
    docs = _read_ndjson(paths)

    # Deleted PMID 1002 absent; latest version of 1001 present.
    assert set(docs) == {"PMID:1001", "PMID:1003"}

    one = docs["PMID:1001"]
    assert one == {
        "id": "PMID:1001",
        # v2's PMCID (PMC7654321), not v1's PMC1234567, and no `pii`. Sorted,
        # so uppercase "PMC:" precedes lowercase "doi:", with the PMID first.
        "identifiers": ["PMID:1001", "PMC:PMC7654321", "doi:10.1038/example1001"],
        "journal_name": "Nature",
        "journal_abbrev": "Nature",
        "article_title": "Revised title for article one.",
        "volume": "581",
        "issue": "7807",
        "pub_year": "2020",
        "pub_month": "Mar",
        "pub_day": "16",
        "pub_date": "2020 Mar 16",
        # v2's types, not v1's "Journal Article", in PubMed's (non-alphabetical)
        # order -- the order esummary's `pubtype` serves.
        "publication_types": [
            {"id": "MESH:D016422", "name": "Letter"},
            {"id": "MESH:D013485", "name": "Research Support, Non-U.S. Gov't"},
            {"id": "MESH:D016420", "name": "Comment"},
        ],
        "abstract": "The revised abstract for article one.",
        "authors": [{"name": "Jane Smith", "kind": "author", "orcid": ""}],
        # v2's one reference, as a PMID although it also has a PMCID and DOI.
        "reference_ids": ["PMID:9999"],
        "reference_citations": [],
    }


def test_curie_sql_is_derived_from_id_prefixes():
    """The exporter's CURIEs come from ID_PREFIXES, not a second hand-written list.

    `validate` rebuilds the CURIEs it expects from the same mapping, so a
    re-hardcoded `CASE`/`IN` in the SQL would let a new id type or a casing fix
    reach the validator alone — reporting every sampled record as a mismatch
    against a correct export.
    """
    from pubmed2db.export import _LATEST_METADATA_SQL, ID_PREFIXES, MESH_PREFIX

    for id_type, prefix in ID_PREFIXES.items():
        assert f"'{id_type}'" in _LATEST_METADATA_SQL
        assert f"'{prefix}:'" in _LATEST_METADATA_SQL
    assert f"'{MESH_PREFIX}:'" in _LATEST_METADATA_SQL


def test_docs_spell_pmc_ids_with_the_exported_prefix():
    """Every PMC ID example in the docs uses ID_PREFIXES' current prefix.

    The prefix waits on Translator (issue #33; biolink-model#1366, Babel#1044).
    When it is decided, the change is one value in ID_PREFIXES, and this test
    is what finds every doc example still written the old way.
    """
    import re
    from pathlib import Path

    from pubmed2db.export import ID_PREFIXES

    root = Path(__file__).resolve().parent.parent
    expected = f"{ID_PREFIXES['pmc']}:PMC"
    stale = [
        f"{name}: {m.group(0)}"
        # Not docs/data-model/Changelog.md: naming old spellings is its job.
        for name in (
            "README.md",
            "AGENTS.md",
            "FUTURE.md",
            "docs/data-model/README.md",
            "docs/data-model/Reference.md",
        )
        for m in re.finditer(r"\bPMC(?:ID)?:PMC", (root / name).read_text())
        if m.group(0) != expected
    ]
    assert not stale, f"PMC IDs are exported as {expected}…, but the docs say: {stale}"


def test_json_export_empty_string_not_null(loaded_con, tmp_path):
    from pubmed2db.export import export_json

    docs = _read_ndjson(export_json(loaded_con, tmp_path / "json"))
    three = docs["PMID:1003"]
    # No DOI or PMCID: the record still carries its own PMID, never null.
    assert three["identifiers"] == ["PMID:1003"]
    # MedlineDate-only article ("1998 Spring"): both the year and the season are
    # recovered from the free-text date. pub_day stays empty -- a season has no
    # single day, and the spec's own PMID:8000234 example leaves it blank.
    assert three["pub_year"] == "1998"
    assert three["pub_month"] == "Spring"
    assert three["pub_day"] == ""
    # ...and pub_date carries the MedlineDate whole, which is the one field
    # guaranteed to reproduce PubMed regardless of how the parts split up.
    assert three["pub_date"] == "1998 Spring"
    assert three["issue"] == ""
    assert three["abstract"] == ""
    # No <PublicationTypeList>: an empty list, like `identifiers`, never null.
    assert three["publication_types"] == []
    assert all(value is not None for value in three.values())


def test_json_sharding(loaded_con, tmp_path):
    """`shards` is a cap on writer threads, so it is a maximum, not a promise.

    DuckDB writes one file per thread that produced rows, and two fixture
    records will not occupy two threads -- what must hold is that no more than
    the requested number of shards appears and that no record is lost.
    """
    from pubmed2db.export import export_json

    before = loaded_con.execute("SELECT current_setting('threads')").fetchone()[0]
    paths = export_json(loaded_con, tmp_path / "json", shards=2)
    assert 1 <= len(paths) <= 2
    assert _read_ndjson(paths).keys() == {"PMID:1001", "PMID:1003"}
    # The thread cap applies to that COPY only; a later query gets the
    # connection's own parallelism back.
    assert loaded_con.execute("SELECT current_setting('threads')").fetchone()[0] == before


def test_json_export_replaces_a_previous_run(loaded_con, tmp_path):
    """A shard from an earlier run must not survive into this one's output.

    DuckDB appends to a per-thread output directory rather than clearing it, so
    a run that produces fewer files than its predecessor would otherwise leave
    stale records behind for `validate` (and the ingest) to read as current.
    """
    from pubmed2db.export import export_json

    out = tmp_path / "json"
    out.mkdir()
    # Written uncompressed on purpose: a run that flips --gzip must clear the
    # other form too, or both are left for `validate` to read as one export.
    stale = out / "pubmed_metadata_99.ndjson"
    stale.write_text(json.dumps({"id": "PMID:404"}) + "\n")

    paths = export_json(loaded_con, out)
    assert not stale.exists()
    assert _read_ndjson(paths).keys() == {"PMID:1001", "PMID:1003"}


def test_reexport_removes_stale_shards(loaded_con, tmp_path):
    """Shards from an earlier, wider (or gzipped) export must not survive: a
    consumer globbing the directory would read two exports at once."""
    from pubmed2db.export import export_json

    out = tmp_path / "json"
    export_json(loaded_con, out, shards=2)
    export_json(loaded_con, out, shards=1, gzip_output=True, overwrite=True)

    # The COPY writer names shards from FILENAME_PATTERN '{i}', so the exact
    # stem is DuckDB's business -- what matters is that exactly one shard is
    # left and it is the gzipped one this run wrote.
    survivors = sorted(
        path.name
        for path in out.iterdir()
        if path.name not in ("metadata.json", "SHA256SUMS", "schema.json")
    )
    assert len(survivors) == 1, survivors
    assert survivors[0].endswith(".ndjson.gz")


def test_writing_progress_line_renders(tmp_path, caplog):
    """The heartbeat only fires a minute into a real export, so it never runs in
    the suite -- and a mismatched %-format arg there would first surface partway
    through a production run. Render one line directly."""
    import logging
    import time

    from pubmed2db import export as ex

    out = tmp_path / "json"
    out.mkdir()
    (out / "pubmed_metadata_0.ndjson").write_bytes(b"x" * 4096)
    with caplog.at_level(logging.INFO, logger="pubmed2db.export"):
        ex._log_writing_progress(out, time.monotonic() - 5)

    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("writing:"))
    for fragment in (
        "GiB across 1 shard(s)",
        "MiB/s",
        "elapsed",
        "RSS",
        "VSZ",
        "node commit",
        "maps",
        "spill",
    ):
        assert fragment in line, line


def test_placeholder_looking_fields_survive_to_the_export(con, write_pubmed_gz, tmp_path):
    """A validation run flagged two records as exporting blank where Entrez has a
    value: a non-numeric `<Issue>Suppl</Issue>` and an `<ArticleTitle>` of the
    literal "[Not Available].". Neither is dropped anywhere in the pipeline."""

    from pubmed2db.export import export_json
    from pubmed2db.load import load_file

    load_file(con, write_pubmed_gz("pubmed25n0004"), kind="baseline")
    out = tmp_path / "json"
    export_json(con, out, shards=1)

    docs = _read_ndjson(sorted(out.glob("pubmed_metadata_*")))
    assert docs["PMID:10137601"]["issue"] == "Suppl"
    assert docs["PMID:10137601"]["volume"] == "3 Suppl"
    assert docs["PMID:28972331"]["article_title"] == "[Not Available]."


def test_exports_describe_themselves_in_metadata_json(loaded_con, tmp_path):
    """An export travels without its database: metadata.json carries the data
    model version, the corpus cutoff, the record count and a checksum per file."""
    from pubmed2db.datamodel import DATA_MODEL_VERSION
    from pubmed2db.export import export_json, file_sha256

    out = tmp_path / "json"
    files = export_json(loaded_con, out)
    meta = json.loads((out / "metadata.json").read_text())
    assert meta["data_model_version"] == DATA_MODEL_VERSION
    assert meta["format"] == "ndjson"
    # PMIDs 1001 and 1003; 1002 was deleted.
    assert meta["records"] == 2
    assert meta["corpus"]["cutoff_file"] == "pubmed25n0002.xml.gz"
    assert meta["database"]["data_model_version"] == DATA_MODEL_VERSION
    assert [(f["name"], f["sha256"]) for f in meta["files"]] == [
        (path.name, file_sha256(path)) for path in sorted(files)
    ]
    # The same hashes, as `sha256sum -c` reads them: "<hex>  <name>".
    assert (out / "SHA256SUMS").read_text().splitlines() == [
        f"{f['sha256']}  {f['name']}" for f in meta["files"]
    ]


def test_exports_describe_their_records_in_schema_json(loaded_con, write_pubmed_gz, tmp_path):
    """An export carries its own field list, as the database carries its
    comments (#72): a JSON Schema that a stock validator accepts every record
    against, with every field described, in the record's order."""
    from jsonschema import Draft202012Validator

    from pubmed2db.export import JSON_FIELDS, export_json, file_sha256
    from pubmed2db.load import load_file

    for name in ("pubmed25n0004", "pubmed25n0005"):
        load_file(loaded_con, write_pubmed_gz(name), kind="update")
    out = tmp_path / "json"
    files = export_json(loaded_con, out)
    schema = json.loads((out / "schema.json").read_text())

    Draft202012Validator.check_schema(schema)
    assert list(schema["properties"]) == list(JSON_FIELDS) == schema["required"]
    assert all(prop["description"] for prop in schema["properties"].values())
    assert schema["properties"]["publication_types"]["items"]["required"] == ["id", "name"]

    validator = Draft202012Validator(schema)
    docs = _read_ndjson(files)
    # The nested schemas are exercised, not just the strings.
    assert any(doc["publication_types"] for doc in docs.values())
    assert any(len(doc["identifiers"]) > 1 for doc in docs.values())
    for doc in docs.values():
        validator.validate(doc)
    # And it is not a schema that accepts anything: a null where the export
    # promises "" fails, as does a missing field.
    sample = next(iter(docs.values()))
    assert not validator.is_valid({**sample, "abstract": None})
    assert not validator.is_valid({k: v for k, v in sample.items() if k != "pub_date"})

    # metadata.json vouches for it under its own key, and SHA256SUMS stays
    # shards only, so `sha256sum -c` still passes for a consumer who never
    # downloads it (write_export_metadata says why).
    meta = json.loads((out / "metadata.json").read_text())
    assert meta["schema"]["name"] == "schema.json"
    assert meta["schema"]["sha256"] == file_sha256(out / "schema.json")
    assert "schema.json" not in {f["name"] for f in meta["files"]}
    assert "schema.json" not in (out / "SHA256SUMS").read_text()


def test_schema_json_refuses_a_type_it_cannot_describe():
    """A field of a new DuckDB type fails here, not in a schema.json that
    says the wrong thing about every record."""
    import duckdb

    from pubmed2db.export import _json_schema_type

    with pytest.raises(ValueError, match="BIGINT"):
        _json_schema_type(duckdb.sql("SELECT 1::BIGINT").types[0])


def test_a_failed_re_export_does_not_look_finished(loaded_con, tmp_path, monkeypatch):
    """metadata.json marks a finished export, so a re-export removes the old one
    before it writes anything: dying partway must not leave the mark behind."""
    from pubmed2db import export

    out = tmp_path / "json"
    export.export_json(loaded_con, out)
    monkeypatch.setattr(export, "write_export_metadata", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        export.export_json(loaded_con, out, overwrite=True)
    assert not (out / "metadata.json").exists()
    assert not (out / "SHA256SUMS").exists()


def test_export_progress_line_renders(loaded_con, tmp_path, monkeypatch, caplog):
    """The JSON export's progress branch only fires after 10 s of real work.

    That means it never executes in the suite, so a mismatched %-format arg there
    would first surface partway through a 20-minute production run. Force the
    interval to zero and assert the line actually renders.
    """
    import logging
    import time

    from pubmed2db import export as ex

    out = tmp_path / "json"
    out.mkdir()
    (out / "pubmed_metadata_0.ndjson").write_bytes(b"x" * 4096)
    with caplog.at_level(logging.INFO, logger="pubmed2db.export"):
        ex._log_writing_progress(out, time.monotonic() - 5)
        ex.export_json(loaded_con, tmp_path / "json")

    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("writing:"))
    for fragment in (
        "GiB across 1 shard(s)",
        "MiB/s",
        "elapsed",
        "RSS",
        "VSZ",
        "node commit",
        "maps",
        "spill",
    ):
        assert fragment in line, line


#: Month and MedlineDate spellings the two implementations must agree on --
#: the parametrized cases above plus the edges an index-based SQL lookup can
#: get wrong (0, out of range, whitespace, non-numeric) and a non-ASCII spelling
#: (Python's `str.isalpha()` is Unicode-aware; RE2's `[A-Za-z]` would not be).
#:
#: The tab/newline cases are not decoration either: SQL `trim()` strips spaces
#: only while Python's `.strip()` strips all whitespace, so " 3 " alone passed
#: while "\tMar" gave "Mar" from the function and "" from the export. `parse`
#: stores `findtext("Month")` verbatim, so a `<Month>` spanning a line does
#: reach here.
_MONTH_INPUTS = [
    "3",
    "03",
    " 3 ",
    "Mar",
    "March",
    "Sept",
    "SEPTEMBER",
    "sep",
    "Spring",
    "Sep-Dec",
    "Winter",
    "Frühling",
    "13",
    "0",
    "99999999999999999999",
    "",
    "  ",
    None,
    "\tMar",
    "3\n",
    "\n3",
    "\r\nMarch\t",
    "\t\n",
    "\tSep-Dec",
    "²",
    "١٢",
    "3²",
    # Unicode whitespace at the *edges*: `.strip()` removes it and
    # an ASCII-only SQL trim does not, which is the half of the
    # whitespace bug the first fix left open.
    "\xa0Mar",
    "Mar\u2003",
    "\xa03",
    "\u2003",
]
#: The non-ASCII and vertical-tab separators are the cases the pinning test
#: could not previously reach: every entry used a plain space, so it could not
#: see that RE2's `\s` is `[\t\n\f\r ]` while Python's includes `\v` and
#: Unicode spaces. The `"²"`/`"١٢"` month entries above are the matching pair —
#: `isdigit()` admits both, `int()` parses only one, and SQL's `[0-9]+` neither.
_MEDLINE_INPUTS = [
    "1998 Spring",
    "1994 Sep-Dec",
    "1978 Jul-Aug",
    "1998 September",
    "1998 Dec-1999 Jan",
    "1999-2000",
    "1998\xa0Spring",
    "1998\x0bSpring",
    "1998\u2003Sep-Dec",
    # ...and at the edges, where a blank-vs-not answer decides
    # which branch of _PUB_DATE_SQL runs at all.
    "\xa01998 Spring",
    "1998 Spring\u2003",
    "\xa0",
    "\u2003\xa0",
    "  2001 Winter",
    "n.d.",
    "Spring 1998",
    "12345",
    "",
    None,
]


def test_pub_month_sql_matches_python(con):
    """The export builds pub_month in SQL; `validate` builds efetch's side with
    the Python function. If they disagree, every record the export normalizes
    reads as a mismatch against PubMed.

    The full cross product, not each input alone: the SQL falls through from the
    column to the MedlineDate, so the two sources interact.
    """
    import itertools

    from pubmed2db.export import _PUB_MONTH_SQL, pub_month

    rows = list(itertools.product(_MONTH_INPUTS, _MEDLINE_INPUTS))
    got = _twin_rows(con, _PUB_MONTH_SQL, ["pub_month", "medline_date"], rows)
    for (month, medline), value in zip(rows, got):
        assert value == pub_month(month, medline), f"{month=!r} {medline=!r}"


#: Years and days to pair with the month/MedlineDate lists above. Kept small --
#: the pub_date parity test is a 4-way cross product.
#: Both carry Unicode whitespace at an edge: every entry here used to be ASCII,
#: which is why the twins could disagree on a trailing `\u2003` with the cross
#: product still green.
_YEAR_INPUTS = ["2019", "", "  ", None, "\xa02019", "2019\u2003"]
_DAY_INPUTS = ["15", "", None, "\n15", "15\xa0", "01", "005", "0", "1a"]


def _twin_rows(con, sql: str, columns: list[str], rows: list[tuple]) -> list:
    """Evaluate a twin SQL expression once per row, in a single query.

    One `con.execute` per combination turns the 4-way `pub_date` product into
    ~17k round trips and 50s of suite time; registering the inputs as one table
    and projecting the expression over it is the same assertions in under a
    second. The column names are the ones the expressions reference (`la.*`).
    """
    import pyarrow as pa

    table = pa.table(
        {
            name: pa.array([row[i] for row in rows], type=pa.string())
            for i, name in enumerate(columns)
        }
    )
    con.register("_twin_inputs", table)
    try:
        return [r[0] for r in con.execute(f"SELECT {sql} FROM _twin_inputs la").fetchall()]
    finally:
        con.unregister("_twin_inputs")


def test_pub_date_sql_matches_python(con):
    """Same twin contract as pub_month, over all four date inputs.

    A 4-way cross product because `pub_date` switches on the MedlineDate and
    assembles from the other three, so a disagreement can hide in any pairing --
    notably an absent month leaving a double space in one implementation but not
    the other.
    """
    import itertools

    from pubmed2db.export import _PUB_DATE_SQL, pub_date

    rows = list(itertools.product(_YEAR_INPUTS, _MONTH_INPUTS, _DAY_INPUTS, _MEDLINE_INPUTS))
    got = _twin_rows(con, _PUB_DATE_SQL, ["pub_year", "pub_month", "pub_day", "medline_date"], rows)
    for (year, month, day, medline), value in zip(rows, got):
        assert value == pub_date(year, month, day, medline), (
            f"{year=!r} {month=!r} {day=!r} {medline=!r}"
        )


def test_a_day_without_a_usable_month_is_dropped(con):
    """ "2019 15" reads as a date and is not one.

    `normalize_month` blanks an out-of-range number, and `_MONTH_INPUTS` shows
    those reach the export. Floating the day up next to the year would hand the
    consumer this field exists for a plausible wrong answer; NCBI's own
    `sortpubdate` drops precision in the same situation.
    """
    from pubmed2db.export import _PUB_DATE_SQL, pub_date

    rows = [("2019", bad, "15", None) for bad in ("13", "0", "", None)]
    got = _twin_rows(con, _PUB_DATE_SQL, ["pub_year", "pub_month", "pub_day", "medline_date"], rows)
    for row, value in zip(rows, got):
        assert value == "2019", row
        assert pub_date(*row) == "2019", row

    # ...and a usable month keeps it, including an approximate one.
    keeps = [("2019", "Mar", "15", None), ("2019", "Sep-Dec", "15", None)]
    got = _twin_rows(
        con, _PUB_DATE_SQL, ["pub_year", "pub_month", "pub_day", "medline_date"], keeps
    )
    assert got == ["2019 Mar 15", "2019 Sep-Dec 15"]
    assert [pub_date(*row) for row in keeps] == got


def test_pub_year_sql_matches_year_from_medline_date(con):
    """Same contract for the MedlineDate year fallback."""
    from pubmed2db.export import _PUB_YEAR_SQL, _year_from_medline_date

    rows = [(None, raw) for raw in _MEDLINE_INPUTS]
    got_all = _twin_rows(con, _PUB_YEAR_SQL, ["pub_year", "medline_date"], rows)
    for raw, got in zip(_MEDLINE_INPUTS, got_all):
        assert got == _year_from_medline_date(raw), f"medline_date={raw!r}"


def test_json_export_writes_utf8_not_escapes(loaded_con, tmp_path):
    """Non-ASCII must reach the file as UTF-8, not as \\uXXXX escapes.

    The Python writer said so explicitly (`ensure_ascii=False`); DuckDB's JSON
    writer does it by default, which is a behavior nothing else here would
    notice changing.
    """
    from pubmed2db.export import export_json

    loaded_con.execute(
        "UPDATE article SET article_title = 'Étude sur les protéines — a test' WHERE pmid = 1003"
    )
    paths = export_json(loaded_con, tmp_path / "json")
    raw = b"".join(gzip.decompress(p.read_bytes()) for p in paths)
    assert "Étude sur les protéines — a test".encode() in raw
    assert rb"\u00c9" not in raw.lower()  # not json.dumps(ensure_ascii=True)'s form
    assert _read_ndjson(paths)["PMID:1003"]["article_title"].startswith("Étude")


def test_export_duration_covers_the_snapshot_not_just_the_copy(loaded_con, tmp_path, caplog):
    """slurm/README.md tells operators to size --time from this line.

    Materializing `_latest_snapshot` is a window function over the whole
    `article` table -- the reason export memory scales with the database -- and
    with the sort gone it is plausibly the dominant phase. A clock started after
    it understates the job it is used to size.

    Pinned by ordering rather than by timing: the clock must be read before the
    snapshot statement runs, which a wall-clock assertion could only show
    flakily on a fixture this small.
    """
    import logging

    from pubmed2db import export as ex

    events: list[str] = []
    real_clock, real_execute = ex.time.monotonic, loaded_con.execute

    def watched_clock():
        events.append("clock")
        return real_clock()

    # DuckDB's `execute` is read-only on the connection, so watch it from a
    # proxy rather than by patching the object.
    class Watched:
        def __getattr__(self, name):
            return getattr(loaded_con, name)

        def execute(self, sql, *args, **kwargs):
            if "_latest_snapshot AS SELECT" in sql:
                events.append("snapshot")
            return real_execute(sql, *args, **kwargs)

    monkey = pytest.MonkeyPatch()
    monkey.setattr(ex.time, "monotonic", watched_clock)
    try:
        with caplog.at_level(logging.INFO, logger="pubmed2db.export"):
            ex.export_json(Watched(), tmp_path / "json")
    finally:
        monkey.undo()

    assert "snapshot" in events, events
    assert events.index("clock") < events.index("snapshot"), events
    assert any(r.getMessage().startswith("exported ") for r in caplog.records)


def test_the_heartbeat_survives_a_shard_vanishing(tmp_path):
    """DuckDB writes this directory while the heartbeat reads it, so a shard can
    disappear between the glob and the stat. Taking the thread down there would
    leave a 20-minute export silent -- the failure it exists to prevent."""
    from pubmed2db import export as ex
    from pubmed2db.util import size_bytes

    out = tmp_path / "json"
    out.mkdir()
    present = out / "pubmed_metadata_0.ndjson"
    present.write_bytes(b"x" * 2048)
    ghost = out / "pubmed_metadata_1.ndjson"
    ghost.write_bytes(b"y" * 2048)

    real_glob = ex._shard_paths

    def racing(directory):
        paths = real_glob(directory)
        ghost.unlink()  # vanishes between the glob and the stat
        return paths

    ex._shard_paths = racing
    try:
        assert size_bytes(ex._shard_paths(out)) == 2048
    finally:
        ex._shard_paths = real_glob


def test_the_heartbeat_thread_never_dies_on_an_error(tmp_path, caplog, monkeypatch):
    """Any escape kills the thread and silences the run, so the loop swallows."""
    import logging
    import threading

    from pubmed2db import export as ex

    def boom(*_args):
        raise RuntimeError("stat storm")

    monkeypatch.setattr(ex, "_log_writing_progress", boom)
    monkeypatch.setattr(ex, "_PROGRESS_INTERVAL_S", 0.01)

    stop = threading.Event()
    with caplog.at_level(logging.WARNING, logger="pubmed2db.export"):
        thread = threading.Thread(target=ex._log_while_writing, args=(tmp_path, stop, 0.0))
        thread.start()
        threading.Event().wait(0.05)
        still_running = thread.is_alive()
        stop.set()
        thread.join(timeout=2)

    assert still_running, "the heartbeat died on the first error"
    assert not thread.is_alive()
    assert any("could not log export progress" in r.getMessage() for r in caplog.records)


def test_a_damaged_gzip_shard_fails_to_decompress(loaded_con, tmp_path):
    """Why metadata.json's hashes are documented as identity, not integrity:
    gzip already catches damage. That holds only while DuckDB writes each shard
    as a single gzip member. A multi-member file truncated at a member boundary
    is still valid gzip, just shorter, and only the record count would notice."""
    import gzip
    import zlib

    from pubmed2db.export import export_json

    (shard,) = export_json(loaded_con, tmp_path / "json", shards=1)
    data = shard.read_bytes()

    members, rest = 0, data
    while rest:
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        decompressor.decompress(rest)
        rest = decompressor.unused_data
        members += 1
    assert members == 1

    with pytest.raises(EOFError):
        gzip.decompress(data[:-1])
    flipped = bytearray(data)
    flipped[len(data) // 2] ^= 0x01
    with pytest.raises((gzip.BadGzipFile, zlib.error)):
        gzip.decompress(bytes(flipped))


def test_sha256sums_verifies_with_the_standard_tool(loaded_con, tmp_path):
    """The file exists for consumers without a JSON parser, so check it with the
    tool they would use: `sha256sum` (GNU) or `shasum -a 256` (macOS)."""
    import shutil
    import subprocess

    from pubmed2db.export import export_json

    out = tmp_path / "json"
    export_json(loaded_con, out)
    tool = (
        ["sha256sum"]
        if shutil.which("sha256sum")
        else ["shasum", "-a", "256"]
        if shutil.which("shasum")
        else None
    )
    if tool is None:
        pytest.skip("no sha256sum or shasum on this machine")
    checked = subprocess.run([*tool, "-c", "SHA256SUMS"], cwd=out, capture_output=True, text=True)
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_a_finished_export_is_refused_without_overwrite(loaded_con, tmp_path):
    """A finished export is the only local copy of its build until it is archived.

    The guard lives in the export itself, not only in 05-export.sbatch, so
    `pubmed2db export` run by hand cannot delete it either (#24).
    """
    from pubmed2db.export import export_json

    out = tmp_path / "json"
    export_json(loaded_con, out)
    before = sorted(p.name for p in out.iterdir())
    with pytest.raises(FileExistsError, match="archive_build"):
        export_json(loaded_con, out)
    assert sorted(p.name for p in out.iterdir()) == before
    export_json(loaded_con, out, overwrite=True)
    # A partial export (no metadata.json: a run that died) is swept unasked.
    (out / "metadata.json").unlink()
    export_json(loaded_con, out)


class _RecordingConnection:
    """A DuckDB connection that records each statement and can fail one.

    DuckDB's connection attributes are read-only, so a failure in the middle of
    `export_json` is injected by wrapping the connection rather than patching it.
    """

    def __init__(self, con, fail_on: str | None = None, error: Exception | None = None):
        self._con = con
        self._fail_on = fail_on
        self._error = error
        self.statements: list[str] = []

    def execute(self, sql, *args, **kwargs):
        self.statements.append(sql)
        if self._fail_on is not None and sql.lstrip().startswith(self._fail_on):
            raise self._error
        return self._con.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._con, name)


_REFUSED = "Out of Memory Error: Failed to allocate block of 263176 bytes (bad allocation)"


@pytest.mark.parametrize("fail_on", ["CREATE OR REPLACE TEMP TABLE _latest_snapshot", "COPY"])
def test_an_out_of_memory_error_logs_the_memory_figures_and_propagates(
    loaded_con, tmp_path, caplog, fail_on
):
    """The 192G run died a minute after its last heartbeat line, with nothing
    to say what the node's commit charge was (#42). Either memory-heavy
    statement failing now logs the figures, and the error still ends the run."""
    import logging

    import duckdb

    from pubmed2db.export import export_json

    con = _RecordingConnection(loaded_con, fail_on, duckdb.OutOfMemoryException(_REFUSED))
    threads_before = loaded_con.execute("SELECT current_setting('threads')").fetchone()[0]
    with caplog.at_level(logging.ERROR, logger="pubmed2db.export"):
        with pytest.raises(duckdb.OutOfMemoryException):
            export_json(con, tmp_path / "json", shards=1)

    (line,) = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    for fragment in ("RSS", "VSZ", "node commit", "maps", "spill", "A refused allocation"):
        assert fragment in line, line
    after = loaded_con.execute("SELECT current_setting('threads')").fetchone()[0]
    assert after == threads_before


class _FailingRestore(_RecordingConnection):
    """Also fails to put insertion order back, as a connection DuckDB has
    invalidated after a refused allocation would."""

    broken = False

    def execute(self, sql, *args, **kwargs):
        if self.broken and sql.startswith("SET preserve_insertion_order = true"):
            self.statements.append(sql)
            raise duckdb.ConnectionException("connection invalidated")
        try:
            return super().execute(sql, *args, **kwargs)
        except duckdb.OutOfMemoryException:
            self.broken = True
            raise


def test_a_failed_restore_neither_hides_the_out_of_memory_error_nor_skips_the_rest(
    loaded_con, tmp_path, caplog
):
    """The figures are logged before the settings are restored, the caller still
    gets the out-of-memory error, and the settings after the one that failed
    (threads, pinned to --shards) are restored anyway."""
    import logging

    from pubmed2db.export import export_json

    threads_before = loaded_con.execute("SELECT current_setting('threads')").fetchone()[0]
    con = _FailingRestore(loaded_con, "COPY", duckdb.OutOfMemoryException(_REFUSED))
    with caplog.at_level(logging.WARNING, logger="pubmed2db.export"):
        with pytest.raises(duckdb.OutOfMemoryException):
            export_json(con, tmp_path / "json", shards=1)

    messages = [r.getMessage() for r in caplog.records]
    logged = next(i for i, m in enumerate(messages) if m.startswith("DuckDB ran out of memory"))
    warned = next(i for i, m in enumerate(messages) if m.startswith("could not restore"))
    assert logged < warned
    after = loaded_con.execute("SELECT current_setting('threads')").fetchone()[0]
    assert after == threads_before


def test_a_failed_restore_after_a_clean_block_is_raised(loaded_con):
    """With nothing else to report, a setting that cannot be restored is the error."""
    from pubmed2db.export import _duckdb_settings

    threads_before = loaded_con.execute("SELECT current_setting('threads')").fetchone()[0]
    con = _FailingRestore(loaded_con)
    con.broken = True
    with pytest.raises(duckdb.ConnectionException):
        with _duckdb_settings(con, preserve_insertion_order=False, threads=1):
            pass
    after = loaded_con.execute("SELECT current_setting('threads')").fetchone()[0]
    assert after == threads_before


def test_a_memory_limit_error_is_not_blamed_on_overcommit(loaded_con, tmp_path, caplog):
    """DuckDB's own limit names itself; the overcommit hint is only for a refusal."""
    import logging

    import duckdb

    from pubmed2db.export import export_json

    error = duckdb.OutOfMemoryException(
        "Out of Memory Error: could not allocate block of size 256.0 KiB (1.0 GiB/1.0 GiB used)"
    )
    con = _RecordingConnection(loaded_con, "COPY", error)
    with caplog.at_level(logging.ERROR, logger="pubmed2db.export"):
        with pytest.raises(duckdb.OutOfMemoryException):
            export_json(con, tmp_path / "json", shards=1)

    (line,) = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert "node commit" in line
    assert "overcommit" not in line


def test_the_export_drops_insertion_order_for_its_heavy_statements_and_restores_it(
    loaded_con, tmp_path
):
    """Both corpus-sized statements run unordered, as DuckDB's own OOM message
    suggests and nothing downstream needs; the connection gets its settings back."""
    from pubmed2db.export import export_json

    def settings():
        return loaded_con.execute(
            "SELECT current_setting('preserve_insertion_order'), current_setting('threads'), "
            "current_setting('allocator_flush_threshold'), "
            "current_setting('allocator_bulk_deallocation_flush_threshold')"
        ).fetchone()

    before = settings()
    con = _RecordingConnection(loaded_con)
    export_json(con, tmp_path / "json", shards=1)
    assert settings() == before

    statements = [" ".join(sql.split()) for sql in con.statements]
    unordered = "SET preserve_insertion_order = false"
    for heavy in ("CREATE OR REPLACE TEMP TABLE _latest_snapshot", "COPY"):
        index = next(i for i, sql in enumerate(statements) if sql.startswith(heavy))
        last_set = max(
            i for i, sql in enumerate(statements[:index]) if "preserve_insertion_order =" in sql
        )
        assert statements[last_set] == unordered, (heavy, statements[last_set])
    assert "SET threads = 1" in statements


def test_the_export_holds_allocator_memory_for_its_heavy_statements(loaded_con, tmp_path):
    """Both corpus-sized statements run with DuckDB's allocator flushes raised
    out of reach (#42), and the connection's own thresholds come back after."""
    from pubmed2db.export import export_json

    before = loaded_con.execute(
        "SELECT current_setting('allocator_flush_threshold'), "
        "current_setting('allocator_bulk_deallocation_flush_threshold')"
    ).fetchone()
    con = _RecordingConnection(loaded_con)
    export_json(con, tmp_path / "json", shards=1)

    statements = [" ".join(sql.split()) for sql in con.statements]
    for setting in ("allocator_flush_threshold", "allocator_bulk_deallocation_flush_threshold"):
        for heavy in ("CREATE OR REPLACE TEMP TABLE _latest_snapshot", "COPY"):
            index = next(i for i, sql in enumerate(statements) if sql.startswith(heavy))
            last_set = max(
                i for i, sql in enumerate(statements[:index]) if sql.startswith(f"SET {setting} =")
            )
            assert statements[last_set] == f"SET {setting} = '1TB'", (heavy, statements[last_set])
    after = loaded_con.execute(
        "SELECT current_setting('allocator_flush_threshold'), "
        "current_setting('allocator_bulk_deallocation_flush_threshold')"
    ).fetchone()
    assert after == before


def test_references_export_one_curie_each_and_text_only_without_one(con, write_pubmed_gz, tmp_path):
    """PMID before PMC before DOI, duplicates kept, and text only where no ID is given."""
    from pubmed2db.export import export_json
    from pubmed2db.load import load_file

    load_file(con, write_pubmed_gz("pubmed25n0001"), kind="baseline")
    doc = _read_ndjson(export_json(con, tmp_path / "json"))["PMID:1001"]
    assert doc["reference_ids"] == [
        "PMID:9001",
        "doi:10.1000/nopmid",
        "PMID:9001",
        "PMC:PMC6864381",
    ]
    assert doc["reference_citations"] == ["Smith J. A book. 1999."]


def test_an_author_pubmed_marks_erroneous_is_not_exported(loaded_con, tmp_path):
    """`ValidYN="N"` is PubMed saying the name is not an author's."""
    from pubmed2db.export import export_json

    loaded_con.execute("UPDATE author SET valid = false WHERE pmid = 1001")
    doc = _read_ndjson(export_json(loaded_con, tmp_path / "json"))["PMID:1001"]
    assert doc["authors"] == []


def test_the_list_aggregates_do_not_depend_on_their_chunks(loaded_con, tmp_path, monkeypatch):
    """`authors` and the references are built one PMID range at a time; a
    record must come out the same whichever range, or how many, it falls in."""
    from pubmed2db import export as ex

    def export(chunks: int) -> dict:
        monkeypatch.setattr(ex, "_LIST_AGGREGATE_CHUNKS", chunks)
        return _read_ndjson(ex.export_json(loaded_con, tmp_path / str(chunks), shards=1))

    one = export(1)
    assert one["PMID:1001"]["reference_ids"], one  # something to lose
    assert export(1000) == one


def test_a_database_without_article_reference_exports_read_only(loaded_db, tmp_path):
    """A 1.0 database, or a 1.1.0 one written before references were stored,
    opened read-only as the CLI opens it for `export`: no `article_reference`
    and no `n_references`. Its records export `[]`, and metadata.json says
    why rather than letting `[]` read as "cites nothing"."""
    import duckdb

    from pubmed2db.export import export_json

    raw = duckdb.connect(str(loaded_db))
    raw.execute("DROP VIEW latest_article_reference")
    raw.execute("DROP TABLE article_reference")
    raw.execute("ALTER TABLE source_file DROP COLUMN n_references")
    raw.close()

    con = duckdb.connect(str(loaded_db), read_only=True)
    try:
        docs = _read_ndjson(export_json(con, tmp_path / "json"))
    finally:
        con.close()
    assert docs["PMID:1001"]["reference_ids"] == []
    assert docs["PMID:1001"]["authors"]  # the rest of the record is there
    metadata = json.loads((tmp_path / "json" / "metadata.json").read_text())
    assert metadata["corpus"]["files_without_references"] == 2
