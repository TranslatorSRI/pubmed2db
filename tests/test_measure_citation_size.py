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
