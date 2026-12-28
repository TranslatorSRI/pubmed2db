"""scripts/public_build.py: what a public build must hold, and must never hold.

Run as the operator runs it, on a real export of the fixtures laid out as
``archive_build.py`` leaves a build.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from pubmed2db.export import JSON_FIELDS, PUBLIC_JSON_FIELDS, export_json

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "public_build.py"
REPORT = "manifests/validation_report-20261216.json"
#: In the fixtures' abstract for PMID 1001, and nowhere else in its record.
ABSTRACT_TEXT = "revised abstract"


@pytest.fixture
def build(loaded_con, tmp_path: Path) -> Path:
    """A full build whose validation report quotes an abstract and names a user."""
    build = tmp_path / "builds" / "2026dec16"
    export_json(loaded_con, build, shards=1)
    metadata = json.loads((build / "metadata.json").read_text())
    # A checkout with uncommitted changes stamps -dirty, which is refused.
    metadata["generated_by"] = metadata["database"]["last_loaded_by"] = "v1.3.0"
    (build / "metadata.json").write_text(json.dumps(metadata))
    (build / "manifests").mkdir()
    (build / "manifests" / "pmids-20261216.txt.gz").write_bytes(b"pmids")
    mismatch = {
        "pmid": 1001,
        "field": "abstract",
        "exported": f"The {ABSTRACT_TEXT}.",
        "entrez": "",
    }
    report = {
        "status": "warn",
        "generated_at": "2026-12-16T16:20:30-0500",
        "data_model_version": metadata["data_model_version"],
        "inputs": {"export_dir": "/scratch/someone/data/json"},
        "checks": {
            "structure": {
                "records_total": metadata["records"],
                "records_by_shard": {
                    p.name: len(_records(p)) for p in sorted(build.glob("pubmed_metadata_*"))
                },
            },
            "field_validation": {"mismatches": [mismatch]},
        },
    }
    (build / REPORT).write_text(json.dumps(report))
    (build / "source_file.csv").write_text("file_name\npubmed25n0001.xml.gz\n")
    (build / "pubmed.duckdb").write_text(ABSTRACT_TEXT)
    (build / "logs").mkdir()
    (build / "logs" / "pubmed2db-load-1.out").write_text("SLURMD_NODENAME=node1")
    return build


def _records(shard: Path) -> list[dict]:
    with gzip.open(shard, "rt") as lines:
        return [json.loads(line) for line in lines]


def _run(build: Path) -> tuple[subprocess.CompletedProcess[str], Path]:
    public = build.parent.parent / "public"
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(build), "--out-dir", str(public)],
        capture_output=True,
        text=True,
    )
    return result, public


def _edit_json(path: Path, **changes) -> None:
    path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))


def test_only_the_abstract_is_withheld() -> None:
    """Changing this list changes what anyone can download: do it on purpose."""
    assert set(JSON_FIELDS) - set(PUBLIC_JSON_FIELDS) == {"abstract"}


def test_the_public_build_is_the_full_one_without_abstracts(build: Path) -> None:
    result, public = _run(build)
    assert result.returncode == 0, result.stderr
    dest = public / "2026dec16"
    assert sorted(str(p.relative_to(public)) for p in public.rglob("*") if p.is_file()) == [
        "2026dec16/SHA256SUMS",
        f"2026dec16/{REPORT}",
        "2026dec16/metadata.json",
        "2026dec16/pubmed_metadata_0.ndjson.gz",
        "2026dec16/schema.json",
        "2026dec16/source_file.csv",
        "README.txt",
    ]

    full = _records(build / "pubmed_metadata_0.ndjson.gz")
    abstracts = [record.pop("abstract") for record in full]
    assert any(ABSTRACT_TEXT in abstract for abstract in abstracts)
    assert _records(dest / "pubmed_metadata_0.ndjson.gz") == full

    # No abstract text or operator's path anywhere, the report included.
    for path in dest.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            content = gzip.decompress(content) if path.suffix == ".gz" else content
            assert ABSTRACT_TEXT.encode() not in content, path
            assert b"someone" not in content, path
    assert "--exclude '.*'" in result.stdout and "HOST:/var/babel/pubmed2db/" in result.stdout


def test_an_untouched_field_keeps_its_bytes(build: Path) -> None:
    """Consumers can compare the copies as text, not only as parsed JSON."""
    _, public = _run(build)
    name = "pubmed_metadata_0.ndjson.gz"
    full = gzip.decompress((build / name).read_bytes()).splitlines()
    cut = gzip.decompress((public / "2026dec16" / name).read_bytes()).splitlines()
    assert len(full) == len(cut) > 0
    for before, after in zip(full, cut, strict=True):
        assert before.startswith(after.removesuffix(b"}") + b',"abstract":')


def test_the_public_metadata_describes_the_public_files(build: Path) -> None:
    _, public = _run(build)
    dest = public / "2026dec16"
    full = json.loads((build / "metadata.json").read_text())
    metadata = json.loads((dest / "metadata.json").read_text())

    assert metadata["omitted_fields"] == ["abstract"]
    assert "Source: National Library of Medicine" in metadata["notice"]
    digest = hashlib.sha256((build / "metadata.json").read_bytes()).hexdigest()
    assert metadata["derived_from"] == {"name": "metadata.json", "sha256": digest}
    for key in ("data_model_version", "records", "generated_by", "corpus", "database"):
        assert metadata[key] == full[key]

    sums = dict(line.split("  ")[::-1] for line in (dest / "SHA256SUMS").read_text().splitlines())
    assert sums == {entry["name"]: entry["sha256"] for entry in metadata["files"]}
    for entry in (*metadata["files"], metadata["schema"]):
        content = (dest / entry["name"]).read_bytes()
        assert entry["sha256"] == hashlib.sha256(content).hexdigest()
        assert entry["bytes"] == len(content)

    schema = json.loads((dest / "schema.json").read_text())
    assert list(schema["properties"]) == schema["required"] == list(PUBLIC_JSON_FIELDS)


def test_the_public_report_keeps_what_babel_reads(build: Path) -> None:
    """Babel takes the shard list and per-shard counts from the report, at the
    path the full build has it, and refuses one whose status is `fail`."""
    _, public = _run(build)
    full = json.loads((build / REPORT).read_text())
    report = json.loads((public / "2026dec16" / REPORT).read_text())
    assert report["status"] == "warn"
    assert report["checks"] == {"structure": full["checks"]["structure"]}


def test_a_build_without_schema_json_is_cut_without_one(build: Path) -> None:
    """The data model 1.0 builds, 2026dec16 among them, have none."""
    (build / "schema.json").unlink()
    result, public = _run(build)
    assert result.returncode == 0, result.stderr
    assert not (public / "2026dec16" / "schema.json").exists()
    assert "schema" not in json.loads((public / "2026dec16" / "metadata.json").read_text())


def _no_metadata(build: Path) -> None:
    (build / "metadata.json").unlink()


def _no_report(build: Path) -> None:
    (build / REPORT).unlink()


def _failed_report(build: Path) -> None:
    _edit_json(build / REPORT, status="fail")


def _wrong_count(build: Path) -> None:
    _edit_json(build / "metadata.json", records=3)


def _dirty(build: Path) -> None:
    _edit_json(build / "metadata.json", generated_by="v1.3.0-dirty")


def _already_public(build: Path) -> None:
    _edit_json(build / "metadata.json", omitted_fields=["abstract"])


def _rewrite_shard(build: Path, content: bytes) -> str:
    shard = build / "pubmed_metadata_0.ndjson.gz"
    shard.write_bytes(gzip.compress(content))
    return hashlib.sha256(shard.read_bytes()).hexdigest()


def _another_builds_shard(build: Path) -> None:
    _rewrite_shard(build, b'{"id":"PMID:1"}\n')


def _unknown_field(build: Path) -> None:
    sha256 = _rewrite_shard(build, b'{"id":"PMID:1","full_text":"All of it."}\n')
    files = [{"name": "pubmed_metadata_0.ndjson.gz", "sha256": sha256}]
    _edit_json(build / "metadata.json", files=files)


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (_no_metadata, "not a finished build"),
        (_no_report, "expected one validation_report"),
        (_failed_report, "status 'fail'"),
        (_wrong_count, "says 3 in all"),
        (_dirty, "v1.3.0-dirty"),
        (_already_public, "already a public build"),
        (_another_builds_shard, "does not match its SHA-256"),
        (_unknown_field, "full_text"),
    ],
)
def test_a_build_it_refuses_leaves_nothing_behind(build: Path, damage, message: str) -> None:
    damage(build)
    result, public = _run(build)
    assert result.returncode == 1
    assert message in result.stderr and "Traceback" not in result.stderr
    assert list(public.iterdir()) == []


def test_it_does_not_replace_a_public_build(build: Path) -> None:
    _run(build)
    result, public = _run(build)
    assert result.returncode == 1 and "already exists" in result.stderr
    assert (public / "2026dec16" / "metadata.json").is_file()
