#!/usr/bin/env python
"""Measure what authors and reference lists add to the database and the NDJSON export (#111).

Two inputs, because each answers what the other cannot:

- **A full database and its export** (``--full-db``, ``--full-export``): the
  ``author`` table is already there in every pubmed2db database, so the
  ``authors`` field is measured exactly, over every current record. It also
  gives the corpus's article versions, which a per-version table multiplies
  by. Any database with ``author`` and ``latest_article`` will do, including
  one from before data model 1.0; it is opened read-only.
- **A sample database and its export** (``--sample-db``, ``--sample-export``),
  loaded and exported by code that stores ``article_reference``: files spread
  through the baseline, because the newest files carry many more references
  than the corpus does (``docs/UnstoredElements.md``). It gives the bytes per
  reference row, references per article version, and each new field's share
  of an exported record, which the full figures are scaled by.

Given both, it also counts how many of the sample's cited IDs name a current
record of the full database: how often a ``reference_ids`` CURIE can be
followed to a record in the same export, which is what decides whether a
reference with an ID needs its text too.

Build the sample this way (about 720 MB of downloads; ``data/`` is gitignored)::

    uv run python scripts/measure_elements.py --fetch 24 \\
        --fetch-dir data/citation-sample/pubmed/baseline
    uv run pubmed2db --data-dir data/citation-sample load --no-stage
    uv run pubmed2db --data-dir data/citation-sample journals
    uv run pubmed2db --data-dir data/citation-sample export --out data/citation-sample/json
    uv run python scripts/measure_citation_size.py \\
        --sample-db data/citation-sample/pubmed.duckdb \\
        --sample-export data/citation-sample/json \\
        --full-db <a full build's pubmed.duckdb> --full-export <its json/>

``--full-export`` must be an export from before these fields (a build before
data model 1.1): the full figures are what they would add to it.

The database sizes are of each table copied alone into a new DuckDB file and
checkpointed, so they include DuckDB's compression and not the rest of the
database. The export shares are of the records re-serialized with and without
the fields, then gzipped, so they compare like with like.
"""

from __future__ import annotations

import argparse
import gzip
import json
import tempfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb

#: The fields #111 adds, by what they come from.
GROUPS = {
    "authors": ("authors",),
    "references": ("reference_ids", "reference_citations"),
}
GROUPS["all three"] = GROUPS["authors"] + GROUPS["references"]

#: The database variants measured: the table as stored; with text only where a
#: reference has no ID; with no text at all, and the text alone, keyed, as a
#: second file would hold it (the split on #111); and mesh_heading, the largest
#: table before it.
_HAS_ID = "(cited_pmid IS NOT NULL OR cited_pmcid IS NOT NULL OR cited_doi IS NOT NULL)"
DB_VARIANTS = {
    "article_reference, text for every reference": "SELECT * FROM article_reference",
    "article_reference, text only without an ID": (
        "SELECT * REPLACE (CASE WHEN " + _HAS_ID + " THEN NULL ELSE citation END AS citation) "
        "FROM article_reference"
    ),
    "article_reference, IDs only": "SELECT * EXCLUDE (citation) FROM article_reference",
    "citation text alone, in a second file": (
        "SELECT pmid, source_file, position, citation FROM article_reference"
    ),
    "mesh_heading, for scale": "SELECT * FROM mesh_heading",
}


def gib(n: float) -> str:
    return f"{n / 2**30:.1f} GiB"


def raw_bytes(path: Path) -> int:
    """Decompressed size of a gzip file, by reading it (``gzip -l`` wraps at 4 GiB)."""
    total = 0
    with gzip.open(path, "rb") as f:
        while chunk := f.read(1 << 22):
            total += len(chunk)
    return total


def shards(export_dir: Path) -> list[Path]:
    return sorted(export_dir.glob("pubmed_metadata_*.ndjson.gz"))


def export_bytes(export_dir: Path) -> tuple[int, int]:
    """(gzip, raw) bytes of an export's shards."""
    files = shards(export_dir)
    with ThreadPoolExecutor() as pool:  # zlib releases the GIL
        raw = sum(pool.map(raw_bytes, files))
    return sum(f.stat().st_size for f in files), raw


def table_bytes(con: duckdb.DuckDBPyConnection, select: str, scratch: Path) -> int:
    """Bytes one table adds to a DuckDB file of its own, after a checkpoint."""
    empty, path = scratch / "empty.duckdb", scratch / "table.duckdb"
    for p in (empty, path):
        p.unlink(missing_ok=True)
    duckdb.connect(str(empty)).close()
    con.execute(f"ATTACH '{path}' AS m")
    con.execute(f"CREATE TABLE m.t AS {select}")
    con.execute("CHECKPOINT m")
    con.execute("DETACH m")
    return path.stat().st_size - empty.stat().st_size


def field_shares(export_dir: Path) -> dict[str, dict[str, float]]:
    """Each group's share of the export's raw and gzip bytes, from the records themselves."""
    variants = {"with": (), **{f"without {g}": fields for g, fields in GROUPS.items()}}
    sizes = {name: [0, zlib.compressobj(6, zlib.DEFLATED, 31)] for name in variants}
    gz = dict.fromkeys(variants, 0)
    for path in shards(export_dir):
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                record = json.loads(line)
                for name, dropped in variants.items():
                    kept = {k: v for k, v in record.items() if k not in dropped}
                    data = (
                        json.dumps(kept, ensure_ascii=False, separators=(",", ":")) + "\n"
                    ).encode()
                    sizes[name][0] += len(data)
                    gz[name] += len(sizes[name][1].compress(data))
    for name in variants:
        gz[name] += len(sizes[name][1].flush())
    raw_with, gz_with = sizes["with"][0], gz["with"]
    return {
        g: {
            "raw": 1 - sizes[f"without {g}"][0] / raw_with,
            "gzip": 1 - gz[f"without {g}"] / gz_with,
        }
        for g in GROUPS
    }


def measure_full(db: Path, export_dir: Path | None, scratch: Path, chunks: int = 16) -> dict:
    # In memory with the database attached read-only, so the temp table below
    # has somewhere to go.
    con = duckdb.connect()
    con.execute(f"ATTACH '{db}' AS full_db (READ_ONLY)")
    con.execute("USE full_db")
    con.execute(f"SET temp_directory = '{scratch}'")
    con.execute("SET preserve_insertion_order = false")
    # The current versions, once: latest_article is a window over every version.
    con.execute("CREATE TEMP TABLE cur AS SELECT pmid, source_file FROM latest_article")
    out = {
        "article_versions": con.execute("SELECT count(*) FROM article").fetchone()[0],
        "current_records": con.execute("SELECT count(*) FROM cur").fetchone()[0],
        "mesh_heading_rows": con.execute("SELECT count(*) FROM mesh_heading").fetchone()[0],
        "database_bytes": db.stat().st_size,
        "authors_gzip_bytes": 0,
        "authors_raw_bytes": 0,
    }
    # The export's own expression (export._JSON_FIELDS "authors"), over every
    # current record, one PMID range at a time: in one query, the list()
    # aggregate over all 227M author rows ran out of a 25.5 GiB memory limit.
    top = con.execute("SELECT max(pmid) + 1 FROM cur").fetchone()[0]
    step = -(-top // chunks)
    for i in range(chunks):
        lo, hi = i * step, (i + 1) * step
        authors = scratch / f"authors_{i}.ndjson.gz"
        con.execute(f"""
            COPY (
                SELECT COALESCE(a.authors, []::STRUCT(name VARCHAR, kind VARCHAR, orcid VARCHAR)[])
                    AS authors
                FROM cur
                LEFT JOIN (
                    SELECT pmid, source_file, list(
                        {{'name': COALESCE(name, ''), 'kind': kind, 'orcid': COALESCE(orcid, '')}}
                        ORDER BY position) AS authors
                    FROM author au
                    WHERE pmid >= {lo} AND pmid < {hi} AND valid IS NOT FALSE
                      AND EXISTS (SELECT 1 FROM cur
                                  WHERE cur.pmid = au.pmid AND cur.source_file = au.source_file)
                    GROUP BY pmid, source_file
                ) a USING (pmid, source_file)
                WHERE cur.pmid >= {lo} AND cur.pmid < {hi}
            ) TO '{authors}' (FORMAT JSON, COMPRESSION gzip)
        """)
        out["authors_gzip_bytes"] += authors.stat().st_size
        out["authors_raw_bytes"] += raw_bytes(authors)
        authors.unlink()
    con.close()
    # Each line is {"authors":[...]}; in a record it is ,"authors":[...], one byte fewer.
    out["authors_raw_bytes"] -= out["current_records"]
    if export_dir:
        out["export_gzip_bytes"], out["export_raw_bytes"] = export_bytes(export_dir)
    return out


def measure_resolution(sample_db: Path, full_db: Path, scratch: Path) -> dict:
    """How many of the sample's cited IDs name a current record of the full database.

    Each reference is judged by the CURIE the export gives it (PMID, else
    PMCID, else DOI), against the full database's current records and their
    own PMCIDs and DOIs (DOIs case-folded).
    """
    con = duckdb.connect()
    con.execute(f"ATTACH '{sample_db}' AS s (READ_ONLY)")
    con.execute(f"ATTACH '{full_db}' AS f (READ_ONLY)")
    con.execute(f"SET temp_directory = '{scratch}'")
    con.execute("CREATE TEMP TABLE cur AS SELECT pmid, source_file FROM f.latest_article")
    con.execute("""
        CREATE TEMP TABLE ids AS
        SELECT id_type, lower(id_value) AS v FROM f.article_id SEMI JOIN cur USING (pmid, source_file)
        WHERE id_type IN ('pmc', 'doi')
    """)
    rows = con.execute(f"""
        SELECT kind, count(*), count(*) FILTER (WHERE found) FROM (
            SELECT
                CASE WHEN cited_pmid IS NOT NULL THEN 'PMID'
                     WHEN cited_pmcid IS NOT NULL THEN 'PMC' ELSE 'doi' END AS kind,
                CASE WHEN cited_pmid IS NOT NULL THEN cited_pmid IN (SELECT pmid FROM cur)
                     WHEN cited_pmcid IS NOT NULL
                         THEN lower(cited_pmcid) IN (SELECT v FROM ids WHERE id_type = 'pmc')
                     ELSE lower(cited_doi) IN (SELECT v FROM ids WHERE id_type = 'doi') END AS found
            FROM s.article_reference WHERE {_HAS_ID}
        ) GROUP BY kind ORDER BY kind
    """).fetchall()
    con.close()
    return {kind: {"references": n, "in_the_database": found} for kind, n, found in rows}


def measure_sample(db: Path, export_dir: Path, scratch: Path) -> dict:
    # In memory, with the sample attached read-only, so table_bytes can attach
    # a file to write: a read-only connection opens every attachment read-only.
    con = duckdb.connect()
    con.execute(f"ATTACH '{db}' AS sample (READ_ONLY)")
    con.execute("USE sample")
    out = {
        "article_versions": con.execute("SELECT count(*) FROM article").fetchone()[0],
        "reference_rows": con.execute("SELECT count(*) FROM article_reference").fetchone()[0],
        "mesh_heading_rows": con.execute("SELECT count(*) FROM mesh_heading").fetchone()[0],
        "references_with_an_id": con.execute(
            f"SELECT count(*) FILTER (WHERE {_HAS_ID}) / count(*) FROM article_reference"
        ).fetchone()[0],
        "table_bytes": {name: table_bytes(con, sql, scratch) for name, sql in DB_VARIANTS.items()},
    }
    con.close()
    out["export_gzip_bytes"], out["export_raw_bytes"] = export_bytes(export_dir)
    out["field_shares"] = field_shares(export_dir)
    return out


def report(sample: dict, full: dict | None) -> None:
    refs_per_version = sample["reference_rows"] / sample["article_versions"]
    print(
        f"Sample: {sample['article_versions']:,} article versions, "
        f"{sample['reference_rows']:,} references ({refs_per_version:.1f} per version, "
        f"{sample['references_with_an_id']:.1%} with a PMID, PMCID or DOI)."
    )
    print("\nDatabase, bytes per row in the sample, and scaled to the full database:")
    for name, size in sample["table_bytes"].items():
        rows = sample["mesh_heading_rows"] if name.startswith("mesh") else sample["reference_rows"]
        per_row = size / rows
        line = f"  {name}: {per_row:.1f} B/row"
        if full:
            full_rows = (
                full["mesh_heading_rows"]
                if name.startswith("mesh")
                else refs_per_version * full["article_versions"]
            )
            line += f"; {full_rows / 1e6:,.0f}M rows, about {gib(per_row * full_rows)}"
        print(line)
    if full:
        print(
            f"  (the full database is {gib(full['database_bytes'])}, "
            f"{full['article_versions']:,} article versions)"
        )
    print("\nNDJSON, each group's share of an exported record in the sample:")
    for group, share in sample["field_shares"].items():
        print(f"  {group}: {share['raw']:.1%} of raw bytes, {share['gzip']:.1%} of gzip bytes")
    if full and "resolution" in full:
        print("\nThe sample's cited IDs that name a current record of the full database:")
        for kind, r in full["resolution"].items():
            n, found = r["references"], r["in_the_database"]
            print(f"  {kind}: {found:,} of {n:,} ({found / n:.1%}); {n - found:,} not")
    if full and "export_gzip_bytes" in full:
        gz, raw = full["export_gzip_bytes"], full["export_raw_bytes"]
        print(f"\nThe full export without these fields: {gib(gz)} gzip, {gib(raw)} raw.")
        print(
            f"  authors, measured: +{gib(full['authors_gzip_bytes'])} gzip "
            f"(+{full['authors_gzip_bytes'] / gz:.0%}), +{gib(full['authors_raw_bytes'])} raw "
            f"(+{full['authors_raw_bytes'] / raw:.0%})"
        )
        for group, share in sample["field_shares"].items():
            # A share s of the new total means the old total grows by s / (1 - s).
            g, r = share["gzip"] / (1 - share["gzip"]), share["raw"] / (1 - share["raw"])
            print(
                f"  {group}, scaled from the sample: +{gib(gz * g)} gzip (+{g:.0%}), "
                f"+{gib(raw * r)} raw (+{r:.0%})"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--sample-db", type=Path, required=True)
    parser.add_argument("--sample-export", type=Path, required=True)
    parser.add_argument("--full-db", type=Path)
    parser.add_argument(
        "--full-export", type=Path, help="that database's export, made before these fields"
    )
    parser.add_argument("--json", type=Path, help="also write the measurements here")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        sample = measure_sample(args.sample_db, args.sample_export, scratch)
        if args.json:  # the full measurement takes the longest; keep this half if it fails
            args.json.write_text(json.dumps({"sample": sample, "full": None}, indent=2) + "\n")
        full = measure_full(args.full_db, args.full_export, scratch) if args.full_db else None
        if full:
            full["resolution"] = measure_resolution(args.sample_db, args.full_db, scratch)
    if args.json:
        args.json.write_text(json.dumps({"sample": sample, "full": full}, indent=2) + "\n")
    report(sample, full)


if __name__ == "__main__":
    main()
