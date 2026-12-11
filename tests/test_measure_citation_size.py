"""scripts/measure_citation_size.py: what authors and references cost (#111).

Its numbers decide whether those fields ship, so the counts it scales by are
pinned on the fixtures, where they can be checked by eye.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "measure_citation_size.py"


def _script():
    spec = importlib.util.spec_from_file_location("measure_citation_size", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sample_counts_and_shares(loaded_con, tmp_path):
    from pubmed2db.export import export_json

    export_json(loaded_con, tmp_path / "json")
    loaded_con.execute("CHECKPOINT")
    loaded_con.close()
    m = _script().measure_sample(tmp_path / "test.duckdb", tmp_path / "json", tmp_path)

    # Five references on 1001's v1 and one on its v2, over four article versions.
    assert (m["article_versions"], m["reference_rows"]) == (4, 6)
    assert m["references_with_an_id"] == 5 / 6
    # Dropping text where there is an ID can only make the table smaller.
    sizes = list(m["table_bytes"].values())
    assert sizes[1] <= sizes[0]
    for share in m["field_shares"].values():
        assert 0 < share["raw"] < 1 and 0 < share["gzip"] < 1
    assert m["field_shares"]["all three"]["raw"] > m["field_shares"]["authors"]["raw"]


def test_resolution_judges_each_reference_by_its_curie(loaded_con, tmp_path):
    import duckdb

    loaded_con.close()
    # A stand-in for a full database: 9001 is current, and so is the record
    # whose PMCID 1001's v1 cites; the cited DOI is nobody's.
    full = tmp_path / "full.duckdb"
    con = duckdb.connect(str(full))
    con.execute(
        "CREATE TABLE latest_article AS SELECT * FROM (VALUES (9001, 'a'), (5, 'a')) t(pmid, source_file)"
    )
    con.execute(
        "CREATE TABLE article_id AS SELECT 5 AS pmid, 'a' AS source_file, "
        "'pmc' AS id_type, 'pmc6864381' AS id_value"
    )
    con.close()
    r = _script().measure_resolution(tmp_path / "test.duckdb", full, tmp_path)

    # PMID 9001 twice and 9999 once; the PMCID matches whatever its case.
    assert r == {
        "PMC": {"references": 1, "in_the_database": 1},
        "PMID": {"references": 3, "in_the_database": 2},
        "doi": {"references": 1, "in_the_database": 0},
    }


def test_measure_export_lists_runs_both_forms(loaded_db, tmp_path):
    """scripts/measure_export_lists.py backs export._LIST_AGGREGATES' comment;
    both forms have to run, on a database with references and without."""
    import json
    import subprocess
    import sys

    script = SCRIPT.parent / "measure_export_lists.py"
    out = subprocess.run(
        [sys.executable, str(script), str(loaded_db), "--scratch", str(tmp_path / "s")],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    rows = [json.loads(line) for line in out.splitlines()]
    assert [(r["aggregate"], r["outcome"]) for r in rows] == [
        ("_authors", "finished"),
        ("_authors", "finished"),
        ("_references", "finished"),
        ("_references", "finished"),
    ]
