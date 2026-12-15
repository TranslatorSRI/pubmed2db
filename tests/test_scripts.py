"""The between-runs helpers in scripts/: archive a build, prepare a fresh database.

Both move or delete tens of gigabytes of operator data, so they are run here as
the operator runs them (as subprocesses, by path) against a data directory laid
out the way the pipeline leaves one, and the assertions are on what is left.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
ARCHIVE = REPO_ROOT / "scripts" / "archive_build.py"
FRESH = REPO_ROOT / "scripts" / "fresh_database.py"


def run(
    script: Path, *args: str, stdin: str = "", env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        input=stdin,
        env={**os.environ, **env} if env else None,
    )


def _touch_at(path: Path, when: float, content: str = "") -> None:
    path.write_text(content)
    os.utime(path, (when, when))


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """A data directory after download, load, export and validate have run.

    Times are explicit: the previous build's validation report predates this
    export's metadata.json, and this build's does not, which is how the script
    tells them apart.
    """
    now = time.time()
    data = tmp_path / "data"
    export = data / "json"
    export.mkdir(parents=True)
    for i in range(2):
        _touch_at(export / f"pubmed_metadata_{i}.ndjson.gz", now - 600, "shard")
    _touch_at(export / "SHA256SUMS", now - 500, "x  pubmed_metadata_0.ndjson.gz\n")
    _touch_at(
        export / "metadata.json",
        now - 500,
        json.dumps(
            {
                "records": 2,
                "corpus": {"build_name": "2026oct19", "cutoff_file": "pubmed26n1700.xml.gz"},
            }
        ),
    )

    manifests = data / "manifests"
    manifests.mkdir()
    _touch_at(manifests / "pmids-20260926.txt.gz", now - 10_000, "old")
    _touch_at(
        manifests / "validation_report-20260926.json",
        now - 10_000,
        json.dumps(
            {
                "status": "warn",
                "inputs": {
                    "export_dir": str(export),
                    "manifest_written": str(manifests / "pmids-20260926.txt.gz"),
                },
            }
        ),
    )
    _touch_at(manifests / "pmids-20261020.txt.gz", now - 100, "new")
    _touch_at(
        manifests / "validation_report-20261020.json",
        now - 100,
        json.dumps(
            {
                "status": "warn",
                "inputs": {
                    "export_dir": str(export),
                    "manifest_written": str(manifests / "pmids-20261020.txt.gz"),
                },
            }
        ),
    )

    logs = data / "logs"
    logs.mkdir()
    _touch_at(logs / "pubmed2db-load-100.out", now - 20_000, "previous build")
    _touch_at(logs / "pubmed2db-load-200.out", now - 700, "this build")
    _touch_at(logs / "pubmed2db-export-201.out", now - 600, "this build")
    _touch_at(logs / "submit.log", now - 50, "all of them")

    previous = data / "builds" / "2026sep26" / "logs"
    previous.mkdir(parents=True)
    _touch_at(previous / "pubmed2db-load-100.out", now - 20_000, "previous build")

    # An empty registry: archiving refuses without the source_file.csv it dumps.
    from pubmed2db.db import connect

    connect(data / "pubmed.duckdb").close()
    return data


# --------------------------------------------------------------------------- #
# archive_build.py
# --------------------------------------------------------------------------- #


def test_archive_moves_the_export_and_gathers_its_evidence(data_dir: Path) -> None:
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 0, result.stderr
    dest = data_dir / "builds" / "2026oct19"

    # Shards and metadata at the top level, as published on stars.
    assert not (data_dir / "json").exists()
    assert (dest / "pubmed_metadata_0.ndjson.gz").is_file()
    assert (dest / "metadata.json").is_file()
    assert (dest / "SHA256SUMS").is_file()

    # This build's report and manifest, copied; the chain stays where it was.
    assert (dest / "manifests" / "validation_report-20261020.json").is_file()
    assert (dest / "manifests" / "pmids-20261020.txt.gz").is_file()
    assert not (dest / "manifests" / "validation_report-20260926.json").exists()
    assert (data_dir / "manifests" / "pmids-20261020.txt.gz").is_file()
    assert (data_dir / "manifests" / "validation_report-20261020.json").is_file()

    # Only the logs newer than the last archived build's, and not submit.log.
    assert sorted(p.name for p in (dest / "logs").iterdir()) == [
        "pubmed2db-export-201.out",
        "pubmed2db-load-200.out",
    ]
    assert (data_dir / "logs" / "pubmed2db-load-200.out").is_file()

    assert "rsync -a" in result.stdout and "2026oct19" in result.stdout


def test_archive_refuses_an_unfinished_export(data_dir: Path) -> None:
    (data_dir / "json" / "metadata.json").unlink()
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 1
    assert "metadata.json" in result.stderr
    assert (data_dir / "json" / "pubmed_metadata_0.ndjson.gz").is_file()


def test_archive_refuses_to_replace_an_archived_build(data_dir: Path) -> None:
    (data_dir / "builds" / "2026oct19").mkdir()
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 1
    assert "already exists" in result.stderr
    assert (data_dir / "json" / "metadata.json").is_file()


def test_archive_refuses_an_unvalidated_export_unless_told(data_dir: Path) -> None:
    (data_dir / "manifests" / "validation_report-20261020.json").unlink()
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 1
    assert "validate" in result.stderr
    assert (data_dir / "json" / "metadata.json").is_file()

    result = run(ARCHIVE, "--data-dir", str(data_dir), "--without-validation")
    assert result.returncode == 0, result.stderr
    dest = data_dir / "builds" / "2026oct19"
    assert (dest / "metadata.json").is_file()
    assert not (dest / "manifests").exists()


def test_archive_refuses_a_failed_validation(data_dir: Path) -> None:
    report = data_dir / "manifests" / "validation_report-20261020.json"
    content = json.loads(report.read_text())
    content["status"] = "fail"
    report.write_text(json.dumps(content))
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 1
    assert "failed validation" in result.stderr
    # export refuses the finished export too, so the way out has to be named.
    assert "--overwrite" in result.stderr and "EXPORT_OVERWRITE=1" in result.stderr


def _set_generated_by(data_dir: Path, generated_by: str, last_loaded_by: str | None = None) -> None:
    meta = data_dir / "json" / "metadata.json"
    when = meta.stat().st_mtime  # keep it older than the report
    content = {**json.loads(meta.read_text()), "generated_by": generated_by}
    if last_loaded_by:
        content["database"] = {"last_loaded_by": last_loaded_by}
    _touch_at(meta, when, json.dumps(content))


def test_archive_refuses_a_dirty_export_unless_told(data_dir: Path) -> None:
    """No commit describes code with uncommitted changes, so it is not published."""
    _set_generated_by(data_dir, "v1.3.0-dirty")
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 1
    assert "v1.3.0-dirty" in result.stderr and "--allow-dirty" in result.stderr
    assert "EXPORT_OVERWRITE=1" in result.stderr
    assert "load --force" not in result.stderr
    assert (data_dir / "json" / "metadata.json").is_file()

    result = run(ARCHIVE, "--data-dir", str(data_dir), "--allow-dirty")
    assert result.returncode == 0, result.stderr
    assert "Don't tag or publish 2026oct19" in result.stdout
    assert "git tag" not in result.stdout and "rsync" not in result.stdout


def test_archive_says_a_dirty_load_needs_a_reload(data_dir: Path) -> None:
    """Exporting again from a clean checkout leaves the rows uncommitted code loaded."""
    _set_generated_by(data_dir, "v1.3.0-dirty", last_loaded_by="v1.3.0-dirty")
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 1
    assert "load --force" in result.stderr

    _set_generated_by(data_dir, "v1.3.0", last_loaded_by="v1.3.0-dirty")
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 0, result.stderr
    assert "database.last_loaded_by is v1.3.0-dirty" in result.stdout
    assert "load --force" in result.stdout
    assert "No data-build tag" not in result.stdout and "rsync" not in result.stdout


@pytest.mark.parametrize(
    ("generated_by", "expected"),
    [
        # A build from a version tag: the tag already names the commit.
        ("v1.3.0", "No data-build tag: generated_by is v1.3.0"),
        # From a commit after one, or with no version tag behind it: tag that commit.
        (
            "v1.3.0-7-gaa2b666",
            'git tag -a 2026oct19 aa2b666 -m "pubmed2db used to create 2026oct19"',
        ),
        ("fca8601", "git tag -a 2026oct19 fca8601 "),
        # An installed copy reports __version__, which names no commit.
        ("1.3.0", "generated_by (1.3.0) names no commit"),
    ],
)
def test_archive_says_whether_the_build_needs_a_tag(
    data_dir: Path, generated_by: str, expected: str
) -> None:
    """docs/Releases.md, "Data builds between releases"."""
    _set_generated_by(data_dir, generated_by)
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 0, result.stderr
    assert expected in result.stdout


def test_archive_judges_the_newest_report_by_time_not_name(data_dir: Path) -> None:
    """A hand run's undated --out must not hide a later dated report that failed."""
    manifests = data_dir / "manifests"
    now = time.time()
    rerun = json.loads((manifests / "validation_report-20261020.json").read_text())
    _touch_at(manifests / "validation_report-rerun.json", now - 200, json.dumps(rerun))
    rerun["status"] = "fail"
    _touch_at(manifests / "validation_report-20261020.json", now - 100, json.dumps(rerun))
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 1
    assert "validation_report-20261020.json says this export failed" in result.stderr


def test_archive_needs_a_name_when_the_cutoff_was_never_synced(data_dir: Path) -> None:
    meta = data_dir / "json" / "metadata.json"
    when = meta.stat().st_mtime  # keep it older than the report
    _touch_at(meta, when, json.dumps({"corpus": {"build_name": None}}))
    assert run(ARCHIVE, "--data-dir", str(data_dir)).returncode == 1
    result = run(ARCHIVE, "--data-dir", str(data_dir), "--name", "2026octNN")
    assert result.returncode == 0, result.stderr
    assert (data_dir / "builds" / "2026octNN" / "metadata.json").is_file()


def test_archive_dumps_the_source_file_registry(data_dir: Path) -> None:
    """The MD5 NCBI published lives only in the database, which a rebuild wipes."""
    from contextlib import closing

    from pubmed2db.db import connect, register_source_file

    with closing(connect(data_dir / "pubmed.duckdb")) as con:
        register_source_file(con, "pubmed26n0001.xml.gz", kind="baseline", published_md5="abc123")
        register_source_file(con, "pubmed26n1700.xml.gz", kind="update")
        # Synced after the export: not part of the build whose cutoff is 1700.
        register_source_file(con, "pubmed26n1701.xml.gz", kind="update")
        con.execute("UPDATE source_file SET processed_at = now()")
        # Downloaded but never loaded: before the cutoff, and still not in the build.
        register_source_file(con, "pubmed26n1650.xml.gz", kind="update")
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 0, result.stderr
    csv = (data_dir / "builds" / "2026oct19" / "source_file.csv").read_text()
    assert csv.splitlines()[0].startswith("file_name,kind,")
    assert "pubmed26n0001.xml.gz,baseline" in csv and "abc123" in csv
    assert "pubmed26n1700.xml.gz" in csv and "pubmed26n1701.xml.gz" not in csv
    assert "pubmed26n1650.xml.gz" not in csv
    assert "left 1 file(s) after the cutoff" in result.stdout
    assert "left 1 file(s) the database never loaded" in result.stdout
    assert "pubmed.duckdb HOST:" in result.stdout


def test_archive_refuses_without_the_source_file_registry(data_dir: Path) -> None:
    """A database it cannot read (a running load holds it) stops the archive."""
    (data_dir / "pubmed.duckdb").write_text("held by another process")
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 1
    assert "--without-source-file" in result.stderr
    assert (data_dir / "json" / "metadata.json").is_file()
    assert sorted(p.name for p in (data_dir / "builds").iterdir()) == ["2026sep26"]

    result = run(ARCHIVE, "--data-dir", str(data_dir), "--without-source-file")
    assert result.returncode == 0, result.stderr
    dest = data_dir / "builds" / "2026oct19"
    assert (dest / "metadata.json").is_file() and not (dest / "source_file.csv").exists()


def test_archive_takes_only_this_runs_logs(data_dir: Path) -> None:
    """The previous build's logs stay out even when that build archived none.

    Its archived metadata.json and report still say when it ended, and its
    validate log, written after its report, predates this export.
    """
    now = time.time()
    previous = data_dir / "builds" / "2026sep26"
    for log in (previous / "logs").iterdir():
        log.unlink()
    (previous / "logs").rmdir()
    _touch_at(previous / "metadata.json", now - 12_000, "{}")
    logs = data_dir / "logs"
    _touch_at(logs / "pubmed2db-validate-101.out", now - 9_000, "previous build")
    _touch_at(logs / "pubmed2db-validate-202.out", now - 50, "this build")
    _touch_at(logs / "pubmed2db-download-300.out", now - 10, "the next run")
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in (data_dir / "builds" / "2026oct19" / "logs").iterdir()) == [
        "pubmed2db-export-201.out",
        "pubmed2db-load-200.out",
        "pubmed2db-validate-202.out",
    ]


@pytest.mark.parametrize("first_archive", [False, True])
def test_archive_keeps_the_load_log_of_a_build_exported_again(
    data_dir: Path, first_archive: bool
) -> None:
    """The refused export's passing report is not the end of the previous build."""
    now = time.time()
    if first_archive:
        shutil.rmtree(data_dir / "builds")
    meta = data_dir / "json" / "metadata.json"
    loaded_at = datetime.fromtimestamp(now - 650, UTC).isoformat()
    content = {**json.loads(meta.read_text()), "database": {"last_loaded_at": loaded_at}}
    _touch_at(meta, now - 500, json.dumps({**content, "generated_by": "v1.3.0-dirty"}))
    assert run(ARCHIVE, "--data-dir", str(data_dir)).returncode == 1

    # Exported and validated again, the next day: a new dated report.
    _touch_at(meta, now - 60, json.dumps({**content, "generated_by": "v1.3.0"}))
    report = data_dir / "manifests" / "validation_report-20261020.json"
    _touch_at(
        data_dir / "manifests" / "validation_report-20261021.json", now - 20, report.read_text()
    )
    _touch_at(data_dir / "logs" / "pubmed2db-export-203.out", now - 60, "this build, again")
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in (data_dir / "builds" / "2026oct19" / "logs").iterdir()) == [
        "pubmed2db-export-201.out",
        "pubmed2db-export-203.out",
        "pubmed2db-load-200.out",
    ]


def test_archive_reads_reports_from_an_overridden_manifest_dir(data_dir: Path) -> None:
    """config.sh lets MANIFEST_DIR move; validate's reports go with it."""
    elsewhere = data_dir.parent / "elsewhere"
    (data_dir / "manifests").rename(elsewhere)
    result = subprocess.run(
        [sys.executable, str(ARCHIVE), "--data-dir", str(data_dir)],
        capture_output=True,
        text=True,
        env={**os.environ, "MANIFEST_DIR": str(elsewhere)},
    )
    assert result.returncode == 0, result.stderr
    assert (
        data_dir / "builds" / "2026oct19" / "manifests" / "validation_report-20261020.json"
    ).is_file()


def test_archive_says_when_it_finds_no_logs(data_dir: Path) -> None:
    """An sbatch file submitted by hand logs to data/logs, not $DATA_DIR/logs."""
    logs = data_dir.parent / "submitdir-logs"
    (data_dir / "logs").rename(logs)
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert "pass --logs-dir" in result.stdout
    assert not (data_dir / "builds" / "2026oct19" / "logs").exists()


def test_archive_takes_logs_from_logs_dir(data_dir: Path) -> None:
    logs = data_dir.parent / "submitdir-logs"
    (data_dir / "logs").rename(logs)
    result = run(ARCHIVE, "--data-dir", str(data_dir), "--logs-dir", str(logs))
    assert result.returncode == 0, result.stderr
    assert (data_dir / "builds" / "2026oct19" / "logs" / "pubmed2db-load-200.out").is_file()


def test_archive_recovers_from_a_run_that_died_before_the_move(data_dir: Path) -> None:
    """A staging directory left behind neither blocks a re-run nor hides its logs."""
    stale = data_dir / "builds" / ".2026oct19.incoming"
    (stale / "logs").mkdir(parents=True)
    _touch_at(stale / "logs" / "pubmed2db-export-201.out", time.time(), "staged")
    result = run(ARCHIVE, "--data-dir", str(data_dir))
    assert result.returncode == 0, result.stderr
    dest = data_dir / "builds" / "2026oct19"
    assert not stale.exists()
    assert sorted(p.name for p in (dest / "logs").iterdir()) == [
        "pubmed2db-export-201.out",
        "pubmed2db-load-200.out",
    ]


# --------------------------------------------------------------------------- #
# fresh_database.py
# --------------------------------------------------------------------------- #


@pytest.fixture
def two_years(data_dir: Path) -> Path:
    """Two baseline years on disk, a database with a WAL, and no finished export."""
    (data_dir / "json" / "metadata.json").unlink()
    for kind in ("baseline", "updates"):
        d = data_dir / "pubmed" / kind
        d.mkdir(parents=True)
        for name in ("pubmed25n0001.xml.gz", "pubmed25n1500.xml.gz", "pubmed26n0001.xml.gz"):
            (d / name).write_text(name)
        (d / "stray.txt").write_text("not a pubmed file")
    (data_dir / "pubmed.duckdb").write_text("db")
    (data_dir / "pubmed.duckdb.wal").write_text("wal")
    (data_dir / "pubmed2db" / "serfile").mkdir(parents=True)
    (data_dir / "pubmed2db" / "serfile" / "serfilebase.2026.xml").write_text("catalog")
    return data_dir


def _listing(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


def test_fresh_database_moves_the_old_year_and_deletes_the_database(two_years: Path) -> None:
    before = _listing(two_years)
    result = run(FRESH, "--data-dir", str(two_years), "--keep-year", "2026", "--yes")
    assert result.returncode == 0, result.stderr
    after = _listing(two_years)

    # Last year's files are kept, outside the two directories load globs.
    for kind in ("baseline", "updates"):
        assert f"pubmed-archive/2025/{kind}/pubmed25n0001.xml.gz" in after
        assert f"pubmed-archive/2025/{kind}/pubmed25n1500.xml.gz" in after
        assert f"pubmed/{kind}/pubmed25n0001.xml.gz" not in after
        assert f"pubmed/{kind}/pubmed26n0001.xml.gz" in after
        assert f"pubmed/{kind}/stray.txt" in after
    assert "pubmed.duckdb" not in after and "pubmed.duckdb.wal" not in after

    # Everything else is exactly as it was.
    untouched = {
        p for p in before if p.startswith(("manifests/", "logs/", "builds/", "pubmed2db/"))
    }
    assert untouched and untouched <= after
    assert "serial catalog unavailable" in result.stdout
    assert "drops_retired_upstream" in result.stdout


def test_fresh_database_clears_spill_files_from_a_configured_temp_dir(
    two_years: Path, tmp_path: Path
) -> None:
    """DUCKDB_TEMP_DIR may be shared: only DuckDB's own files go, not the directory."""
    temp = tmp_path / "scratch-tmp"
    temp.mkdir()
    (temp / "duckdb_temp_storage_S32K-0.tmp").write_text("spill")
    (temp / "someone-elses.txt").write_text("keep")
    result = subprocess.run(
        [sys.executable, str(FRESH), "--data-dir", str(two_years), "--keep-year", "2026", "--yes"],
        capture_output=True,
        text=True,
        env={**os.environ, "DUCKDB_TEMP_DIR": str(temp)},
    )
    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in temp.iterdir()) == ["someone-elses.txt"]
    assert "1 DuckDB spill file(s)" in result.stdout


def test_fresh_database_follows_data_dir_from_the_environment(
    two_years: Path, tmp_path: Path
) -> None:
    """As the Slurm config and archive_build.py do: never a stale ./data instead."""
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "data").mkdir(parents=True)
    (elsewhere / "data" / "pubmed.duckdb").write_text("a stale database")
    result = subprocess.run(
        [sys.executable, str(FRESH), "--keep-year", "2026", "--yes"],
        capture_output=True,
        text=True,
        cwd=elsewhere,
        env={**os.environ, "DATA_DIR": str(two_years)},
    )
    assert result.returncode == 0, result.stderr
    assert not (two_years / "pubmed.duckdb").exists()
    assert (two_years / "pubmed-archive" / "2025").is_dir()
    assert (elsewhere / "data" / "pubmed.duckdb").is_file()


def test_fresh_database_refuses_while_a_finished_export_is_unarchived(two_years: Path) -> None:
    (two_years / "json" / "metadata.json").write_text("{}")
    before = _listing(two_years)
    result = run(FRESH, "--data-dir", str(two_years), "--keep-year", "2026", "--yes")
    assert result.returncode == 1
    assert "archive_build.py" in result.stderr
    assert _listing(two_years) == before


def test_fresh_database_asks_first(two_years: Path) -> None:
    before = _listing(two_years)
    result = run(FRESH, "--data-dir", str(two_years), "--keep-year", "2026", stdin="n\n")
    assert result.returncode == 0, result.stderr
    assert "move 4 file(s)" in result.stdout
    assert "Nothing changed." in result.stdout
    assert _listing(two_years) == before


def test_fresh_database_with_one_year_moves_nothing(two_years: Path) -> None:
    for kind in ("baseline", "updates"):
        for p in (two_years / "pubmed" / kind).glob("pubmed25n*"):
            p.unlink()
    result = run(FRESH, "--data-dir", str(two_years), "--keep-year", "2026", "--yes")
    assert result.returncode == 0, result.stderr
    assert "nothing to move" in result.stdout
    assert not (two_years / "pubmed-archive").exists()
    assert not (two_years / "pubmed.duckdb").exists()
    assert (two_years / "pubmed" / "baseline" / "pubmed26n0001.xml.gz").is_file()


def test_fresh_database_at_the_year_boundary_moves_the_only_year_on_disk(two_years: Path) -> None:
    """The README runs this *before* `submit.sh all` downloads the new baseline.

    So at the boundary the newest year on disk is the superseded one, and
    keeping it would load both years into the fresh database.
    """
    result = run(FRESH, "--data-dir", str(two_years), "--keep-year", "2027", "--yes")
    assert result.returncode == 0, result.stderr
    assert "not downloaded yet" in result.stdout
    for kind in ("baseline", "updates"):
        assert not list((two_years / "pubmed" / kind).glob("pubmed2*"))
        assert (two_years / "pubmed-archive" / "2026" / kind / "pubmed26n0001.xml.gz").is_file()


def test_fresh_database_reads_the_year_from_ncbi(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util

    import requests

    spec = importlib.util.spec_from_file_location("fresh_database", FRESH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Listing:
        text = '<a href="pubmed26n0001.xml.gz">x</a> <a href="pubmed26n1334.xml.gz.md5">'

        def raise_for_status(self) -> None:
            pass

    monkeypatch.setattr(requests, "get", lambda url, timeout: Listing())
    assert module.ncbi_baseline_year() == 26


def test_fresh_database_without_an_answer_refuses_cleanly(two_years: Path) -> None:
    """Under sbatch or cron stdin is empty: a refusal, not an EOFError traceback."""
    before = _listing(two_years)
    result = run(FRESH, "--data-dir", str(two_years), "--keep-year", "2026")
    assert result.returncode == 1
    assert "--yes" in result.stderr and "Traceback" not in result.stderr
    assert _listing(two_years) == before


def test_fresh_database_checks_an_overridden_export_dir(two_years: Path) -> None:
    elsewhere = two_years.parent / "exports"
    elsewhere.mkdir()
    (elsewhere / "metadata.json").write_text("{}")
    result = subprocess.run(
        [sys.executable, str(FRESH), "--data-dir", str(two_years), "--keep-year", "2026", "--yes"],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "EXPORT_DIR": str(elsewhere)},
    )
    assert result.returncode == 1
    assert str(elsewhere) in result.stderr
    assert (two_years / "pubmed.duckdb").exists()


# --------------------------------------------------------------------------- #
# The docs that point at the README's "Between runs" section
# --------------------------------------------------------------------------- #


def test_the_between_runs_section_exists_where_the_docs_point() -> None:
    """Three files link the section by anchor; renaming the heading breaks all three silently."""
    heading = "### Between runs: what to keep, archive and delete"
    anchor = "#between-runs-what-to-keep-archive-and-delete"
    assert heading in (REPO_ROOT / "README.md").read_text()
    for name in ("README.md", "slurm/README.md", "docs/Releases.md"):
        assert anchor in (REPO_ROOT / name).read_text(), name


def test_fresh_database_clears_the_stage_directory(two_years: Path) -> None:
    """Shards were cut for the registry being deleted; a fresh `load` would
    otherwise insert them all before it had decided anything."""
    stage = two_years / "stage"
    (stage / "pubmed26n0001").mkdir(parents=True)
    (stage / "pubmed26n0001" / "manifest.json").write_text("{}")
    result = run(FRESH, "--data-dir", str(two_years), "--keep-year", "2026", "--yes")
    assert result.returncode == 0, result.stderr
    assert not stage.exists()
    assert f"delete {stage}" in result.stdout

    # An overridden stage directory is the one that goes.
    elsewhere = two_years / "elsewhere"
    (elsewhere / "pubmed26n0001").mkdir(parents=True)
    (two_years / "pubmed.duckdb").write_text("db")
    result = run(
        FRESH,
        "--data-dir",
        str(two_years),
        "--keep-year",
        "2026",
        "--yes",
        env={"STAGE_DIR": str(elsewhere)},
    )
    assert result.returncode == 0, result.stderr
    assert not elsewhere.exists()
