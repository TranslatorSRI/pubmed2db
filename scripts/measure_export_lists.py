#!/usr/bin/env python
"""Measure the export's list aggregates built in one statement against built in PMID ranges.

``export._LIST_AGGREGATES`` (``authors``, and the references) are built one
PMID range at a time into temp tables before the export's COPY joins them,
because as CTEs of the COPY the authors aggregate alone ran a 2026 corpus out
of a 25.5 GiB memory limit. This runs each form on its own, each in a fresh
process so that its peak RSS is its own, and prints the time, the peak RSS and
whether it finished::

    uv run python scripts/measure_export_lists.py <a full build's pubmed.duckdb> \\
        --scratch data/scratch

The database is opened read-only. Any with ``author`` and ``latest_article``
will do, including one from before data model 1.0; the references are measured
too where it has ``article_reference``. DuckDB's memory limit is its default
(80% of RAM) unless ``--memory-limit`` is given. Each run writes the field,
gzipped, to ``--scratch``, and deletes it.
"""

from __future__ import annotations

import argparse
import json
import resource
import shutil
import subprocess
import sys
import time
from pathlib import Path

import duckdb


def run(db: Path, scratch: Path, name: str, chunks: int, memory_limit: str | None) -> dict:
    """Build one aggregate (``chunks`` 0: as a CTE of the COPY) and write it out."""
    from pubmed2db import export

    con = duckdb.connect()
    con.execute(f"ATTACH '{db}' AS f (READ_ONLY)")
    con.execute("USE f")
    con.execute(f"SET temp_directory = '{scratch / 'tmp'}'")
    con.execute("SET preserve_insertion_order = false")
    if memory_limit:
        con.execute(f"SET memory_limit = '{memory_limit}'")
    out = scratch / "out"
    shutil.rmtree(out, ignore_errors=True)
    start = time.monotonic()
    con.execute(
        "CREATE TEMP TABLE _latest_snapshot AS SELECT pmid, source_file FROM latest_article"
    )
    select = export._LIST_AGGREGATES[name]
    if chunks:
        export._LIST_AGGREGATE_CHUNKS = chunks
        export._materialize_lists(con, (name,))
        joined = name
    else:
        joined = f"({select.replace('{range}', 'true')})"
    try:
        con.execute(
            f"COPY (SELECT * FROM _latest_snapshot la LEFT JOIN {joined} l "
            "USING (pmid, source_file)) "
            f"TO '{out}' (FORMAT JSON, PER_THREAD_OUTPUT true, COMPRESSION 'gzip')"
        )
        outcome = "finished"
    except duckdb.Error as exc:
        outcome = str(exc).splitlines()[0][:200]
    shutil.rmtree(out, ignore_errors=True)
    return {
        "aggregate": name,
        "form": f"{chunks} PMID ranges" if chunks else "CTE of the COPY",
        "memory_limit": con.execute("SELECT current_setting('memory_limit')").fetchone()[0],
        "seconds": round(time.monotonic() - start),
        # ru_maxrss is bytes on macOS, KiB on Linux.
        "peak_rss_gib": round(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            / (2**30 if sys.platform == "darwin" else 2**20),
            1,
        ),
        "outcome": outcome,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("db", type=Path)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--memory-limit")
    parser.add_argument("--chunks", type=int, default=16)
    parser.add_argument("--one", nargs=2, metavar=("NAME", "CHUNKS"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.scratch.mkdir(parents=True, exist_ok=True)
    if args.one:
        name, chunks = args.one
        print(json.dumps(run(args.db, args.scratch, name, int(chunks), args.memory_limit)))
        return
    with duckdb.connect(str(args.db), read_only=True) as con:
        tables = {t for (t,) in con.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
    names = ["_authors"] + (["_references"] if "article_reference" in tables else [])
    for name in names:
        for chunks in (0, args.chunks):
            command = [sys.executable, __file__, str(args.db), "--scratch", str(args.scratch)]
            command += ["--one", name, str(chunks)]
            if args.memory_limit:
                command += ["--memory-limit", args.memory_limit]
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            died = (result.stderr.strip().splitlines() or [f"exit {result.returncode}"])[-1]
            print(result.stdout.strip() or died, flush=True)


if __name__ == "__main__":
    main()
