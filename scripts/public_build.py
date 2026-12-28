#!/usr/bin/env python
"""Cut the public copy of an archived build: the same records, without the abstracts.

NLM warns that some PubMed abstracts may be protected by copyright
(https://ftp.ncbi.nlm.nih.gov/pubmed/README.txt), and Babel, which reads the
public builds, does not use them. Which fields are public is decided field by
field in ``export._JSON_FIELDS``, where a new field has no default.

    uv run python scripts/public_build.py data/builds/2026dec16   # -> data/public/2026dec16/

It takes a build directory laid out as ``archive_build.py`` leaves it, or a
downloaded copy of one, and writes:

- each shard under its own name, with only the public fields;
- ``metadata.json``: the full build's, with the new files' checksums, the
  ``omitted_fields``, the SHA-256 of the ``metadata.json`` it was cut from
  (``derived_from``) and the ``notice`` NLM's terms ask for;
- ``SHA256SUMS``, and ``schema.json`` without the omitted fields when the full
  build has one (data model 1.1 on);
- ``manifests/validation_report-*.json``, under its own name but reduced to the
  status and the record counts. The full report quotes abstracts that differ
  from PubMed's and holds the operator's paths, so it is rebuilt from a list of
  what to keep, never copied. Babel reads which shards to download from it;
- ``source_file.csv``, unchanged.

Nothing else is copied: no database, which holds every abstract, and no PMID
list, which the records repeat.

It is derived from a finished build, rather than exported beside it, so that
both copies are certain to hold the same records, one validation covers both,
and a build of any earlier release from data model 1.0 on can be cut from
``main``. It checks every shard against the full build's SHA-256, and the
records it wrote against the counts in ``metadata.json`` and the validation
report. Everything is written to ``.<build>.incoming/`` and renamed at the end,
so a directory without a leading dot is always complete.
"""

from __future__ import annotations

import argparse
import gzip
import json
import multiprocessing
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from pubmed2db.export import (
    CHECKSUMS_FILE,
    JSON_FIELDS,
    METADATA_FILE,
    PUBLIC_JSON_FIELDS,
    SCHEMA_FILE,
    file_sha256,
)

README = Path(__file__).resolve().parent.parent / "docs" / "published" / "babel" / "README.txt"

NOTICE = (
    "Source: National Library of Medicine (NLM). This is a snapshot, and does not reflect "
    "the most current data available from NLM. Not affiliated with or endorsed by NLM. "
    "Terms: https://ftp.ncbi.nlm.nih.gov/pubmed/README.txt"
)

_KNOWN = frozenset(JSON_FIELDS)
_PUBLIC = frozenset(PUBLIC_JSON_FIELDS)


class PublicBuildError(Exception):
    """The build cannot be cut, for a reason to show without a traceback."""


def cut_shard(source: Path, dest: Path, sha256: str) -> tuple[int, set[str]]:
    """Write ``source``'s public fields to ``dest``; return its record count and what was left out.

    A field this code does not know is an error, not dropped or kept: the build
    came from newer code, where someone has decided whether it is public.
    """
    if file_sha256(source) != sha256:
        raise PublicBuildError(f"{source} does not match its SHA-256 in {METADATA_FILE}")
    records, omitted = 0, set()
    with (
        gzip.open(source, "rb") as lines,
        dest.open("wb") as raw,
        # No name or time in the header, so cutting a build twice gives the same bytes.
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=6, mtime=0) as out,
    ):
        for line in lines:
            record = json.loads(line)
            if not record.keys() <= _KNOWN:
                raise PublicBuildError(
                    f"{source}: record {records + 1} has fields this checkout does not know "
                    f"({', '.join(sorted(record.keys() - _KNOWN))}); use the code that wrote it, or newer"
                )
            omitted |= record.keys() - _PUBLIC
            public = {name: value for name, value in record.items() if name in _PUBLIC}
            # DuckDB's own spelling, so an untouched field keeps its bytes.
            out.write(json.dumps(public, ensure_ascii=False, separators=(",", ":")).encode())
            out.write(b"\n")
            records += 1
    return records, omitted


def read_report(build_dir: Path) -> tuple[str, dict]:
    """The build's validation report: its file name, and only what the public copy keeps."""
    found = sorted((build_dir / "manifests").glob("validation_report-*.json"))
    if len(found) != 1:
        raise PublicBuildError(
            f"expected one validation_report-*.json in {build_dir / 'manifests'}, found {len(found)}"
        )
    report = json.loads(found[0].read_text())
    if report.get("status") not in ("pass", "warn"):
        raise PublicBuildError(
            f"{found[0]} has status {report.get('status')!r}, so don't publish it"
        )
    structure = report["checks"]["structure"]
    return found[0].name, {
        "status": report["status"],
        "generated_at": report.get("generated_at"),
        "data_model_version": report.get("data_model_version"),
        "note": (
            "A summary. Validation ran on the full build, before the fields in metadata.json's "
            "omitted_fields were removed; the record counts were checked again afterwards."
        ),
        "checks": {
            "structure": {
                "records_total": structure["records_total"],
                "records_by_shard": structure["records_by_shard"],
            }
        },
    }


def cut_build(build_dir: Path, out: Path, workers: int) -> dict:
    """Write the public copy of ``build_dir`` into the empty directory ``out``; return its metadata."""
    metadata_path = build_dir / METADATA_FILE
    if not metadata_path.is_file():
        raise PublicBuildError(
            f"{metadata_path} does not exist: not a finished build from data model 1.0 on"
        )
    metadata = json.loads(metadata_path.read_text())
    if "omitted_fields" in metadata:
        raise PublicBuildError(f"{build_dir} is already a public build")
    for key, code in (
        ("generated_by", metadata.get("generated_by")),
        ("database.last_loaded_by", metadata.get("database", {}).get("last_loaded_by")),
    ):
        if code and code.endswith("-dirty"):
            raise PublicBuildError(
                f"{metadata_path}: {key} is {code}, so no commit describes the code that "
                "built it and it should not be published"
            )
    report_name, report = read_report(build_dir)
    expected = report["checks"]["structure"]["records_by_shard"]
    shards = {entry["name"]: entry["sha256"] for entry in metadata["files"]}
    if set(shards) != set(expected):
        raise PublicBuildError(
            f"{METADATA_FILE} lists the shards {sorted(shards)}, but {report_name} lists {sorted(expected)}"
        )
    if not_gzipped := [name for name in shards if not name.endswith(".ndjson.gz")]:
        raise PublicBuildError(f"only gzipped shards can be cut, not {', '.join(not_gzipped)}")

    names = sorted(shards)
    omitted: set[str] = set()
    counts: dict[str, int] = {}
    with ProcessPoolExecutor(
        max_workers=min(workers, len(names)), mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        futures = [
            pool.submit(cut_shard, build_dir / name, out / name, shards[name]) for name in names
        ]
        try:
            for name, future in zip(names, futures, strict=True):
                counts[name], left_out = future.result()
                omitted |= left_out
                print(f"  {name}: {counts[name]:,} records", flush=True)
        except BaseException:
            pool.shutdown(wait=True, cancel_futures=True)
            raise
    if counts != expected or sum(counts.values()) != metadata["records"]:
        raise PublicBuildError(
            f"read {counts}, but {report_name} says {expected} and {METADATA_FILE} says "
            f"{metadata['records']} in all"
        )

    metadata["omitted_fields"] = [name for name in JSON_FIELDS if name in omitted]
    metadata["derived_from"] = {"name": METADATA_FILE, "sha256": file_sha256(metadata_path)}
    metadata["notice"] = NOTICE
    metadata["files"] = [
        {"name": name, "bytes": (out / name).stat().st_size, "sha256": file_sha256(out / name)}
        for name in names
    ]
    (out / CHECKSUMS_FILE).write_text(
        "".join(f"{entry['sha256']}  {entry['name']}\n" for entry in metadata["files"])
    )
    metadata.pop("schema", None)
    if (build_dir / SCHEMA_FILE).is_file():
        schema = json.loads((build_dir / SCHEMA_FILE).read_text())
        schema["properties"] = {k: v for k, v in schema["properties"].items() if k in _PUBLIC}
        schema["required"] = [name for name in schema["required"] if name in _PUBLIC]
        path = out / SCHEMA_FILE
        path.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n")
        metadata["schema"] = {
            "name": path.name,
            "bytes": path.stat().st_size,
            "sha256": file_sha256(path),
        }
    (out / "manifests").mkdir()
    (out / "manifests" / report_name).write_text(json.dumps(report, indent=2) + "\n")
    if (build_dir / "source_file.csv").is_file():
        shutil.copy2(build_dir / "source_file.csv", out / "source_file.csv")
    (out / METADATA_FILE).write_text(json.dumps(metadata, indent=2) + "\n")
    return metadata


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("build_dir", type=Path, help="The full build, e.g. data/builds/2026dec16.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(os.environ.get("DATA_DIR") or "data") / "public",
        help="Where public builds go, one directory each (default: $DATA_DIR/public, else data/public).",
    )
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    parser.add_argument(
        "--workers",
        type=int,
        default=cpus or 1,
        help="Shards to cut at once (default: every CPU this process may use, %(default)s).",
    )
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers must be at least 1")

    build = args.build_dir.resolve().name
    dest = args.out_dir / build
    if dest.exists():
        print(f"error: {dest} already exists; remove it to cut it again", file=sys.stderr)
        sys.exit(1)
    incoming = args.out_dir / f".{build}.incoming"
    if incoming.exists():
        shutil.rmtree(incoming)  # left by a run that was killed
    incoming.mkdir(parents=True)

    start = time.monotonic()
    try:
        metadata = cut_build(args.build_dir, incoming, args.workers)
        incoming.rename(dest)
    except PublicBuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
    finally:
        shutil.rmtree(incoming, ignore_errors=True)
    shutil.copyfile(README, args.out_dir / "README.txt")

    size = sum(entry["bytes"] for entry in metadata["files"])
    print(
        f"Wrote {metadata['records']:,} records without {', '.join(metadata['omitted_fields'])} "
        f"to {dest} ({size / 1e9:.1f} GB) in {time.monotonic() - start:.0f} s."
    )
    print("To publish it, with the README beside it:")
    print(f"  rsync -a --exclude '.*' {args.out_dir}/ HOST:/var/babel/pubmed2db/")


if __name__ == "__main__":
    main()
