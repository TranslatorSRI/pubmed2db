"""End-to-end CLI tests that avoid the network."""

from __future__ import annotations

import gzip
import json
import subprocess
import sys

import pytest
from click.testing import CliRunner

from pubmed2db.cli import main
from pubmed2db.datamodel import DATA_MODEL_VERSION


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    """Run the CLI in a fresh subprocess.

    `pubmed_downloader`'s pystow module paths are fixed at import time from
    ``PYSTOW_HOME``; running in-process via `CliRunner` would pick up whatever
    value another already-imported test set first. A subprocess gives each
    invocation its own fresh import, matching a real invocation.
    """
    return subprocess.run(
        [sys.executable, "-m", "pubmed2db.cli", *args],
        capture_output=True,
        text=True,
    )


def test_cli_export_json(tmp_path, loaded_db):
    db_path = loaded_db

    out_dir = tmp_path / "out"
    result = CliRunner().invoke(
        main,
        ["--db", str(db_path), "export", "--format", "json", "--out", str(out_dir)],
    )
    assert result.exit_code == 0, result.output

    # No --gzip flag: shards are compressed by default.
    docs = {}
    for path in out_dir.glob("*.ndjson.gz"):
        with gzip.open(path, "rt") as handle:
            for line in handle:
                doc = json.loads(line)
                docs[doc["id"]] = doc
    assert set(docs) == {"PMID:1001", "PMID:1003"}
    assert docs["PMID:1001"]["pub_month"] == "Mar"


def test_cli_export_defaults_to_json_and_refuses_parquet(tmp_path, loaded_db):
    """--format stays, so existing command lines run, but JSON is all it takes.
    The Parquet export's command lines, --all and --latest among them, fail
    naming the removal rather than an unknown option."""
    out_dir = tmp_path / "json"
    result = CliRunner().invoke(main, ["--db", str(loaded_db), "export", "--out", str(out_dir)])
    assert result.exit_code == 0, result.output
    assert (out_dir / "metadata.json").exists()

    for args in (["--format", "parquet", "--all"], ["--format", "parquet"], ["--latest"]):
        result = CliRunner().invoke(
            main, ["--db", str(loaded_db), "export", *args, "--out", str(tmp_path / "pq")]
        )
        assert result.exit_code == 2, args
        assert "Parquet export was removed" in result.output, args
        assert "FORMAT PARQUET" in result.output, args
    assert not (tmp_path / "pq").exists()


def test_cli_load_without_download_errors(tmp_path):
    """`load` with nothing downloaded fails with a message pointing at download."""
    result = CliRunner().invoke(
        main,
        ["--data-dir", str(tmp_path), "--db", str(tmp_path / "cli.duckdb"), "load"],
    )
    assert result.exit_code != 0
    assert "download" in result.output.lower()


def test_cli_export_without_load_errors(tmp_path):
    """`export` before any load fails with a message pointing at load."""
    from pubmed2db.db import connect

    db_path = tmp_path / "cli.duckdb"
    connect(db_path).close()  # empty (schema only) database

    result = CliRunner().invoke(
        main,
        ["--db", str(db_path), "export", "--format", "json", "--out", str(tmp_path / "out")],
    )
    assert result.exit_code != 0
    assert "load" in result.output.lower()


def test_cli_status_reports_pipeline_state(loaded_db):
    """`status` runs read-only and reports each step's state."""
    db_path = loaded_db

    result = CliRunner().invoke(main, ["--db", str(db_path), "status"])
    assert result.exit_code == 0, result.output
    assert "Download:" in result.output
    assert "Load:" in result.output
    assert "latest document(s)" in result.output
    assert "Export:    ready" in result.output


def test_cli_status_flags_files_never_checked_for_unknown_elements(loaded_db):
    """A file loaded before data model 1.1 has no `n_unrecognized`, so the
    skip count beside it cannot cover it; `status` says so instead of
    letting the count read as a check of the whole corpus."""
    from pubmed2db.db import connect

    db_path = loaded_db
    result = CliRunner().invoke(main, ["--db", str(db_path), "status"])
    assert "not checked for unrecognized elements" not in result.output
    assert "references are missing" not in result.output

    con = connect(db_path)
    con.execute(
        "UPDATE source_file SET n_unrecognized = NULL, n_references = NULL "
        "WHERE file_name = 'pubmed25n0001.xml.gz'"
    )
    con.close()

    result = CliRunner().invoke(main, ["--db", str(db_path), "status"])
    assert result.exit_code == 0, result.output
    assert (
        "1 file(s) loaded before data model 1.1 not checked for unrecognized elements"
        in result.output
    )
    assert "1 file(s) loaded before article_reference existed" in result.output


def test_cli_status_reports_unrecognized_elements_on_their_own_line(loaded_db):
    """Unknown elements mean PubMed changed its file format, so `status`
    reports them apart from the routine skips instead of adding them in."""
    from pubmed2db.db import connect

    db_path = loaded_db
    con = connect(db_path)
    con.execute(
        "UPDATE source_file SET n_failed = 5, n_unrecognized = 2"
        " WHERE file_name = 'pubmed25n0001.xml.gz'"
    )
    con.close()

    result = CliRunner().invoke(main, ["--db", str(db_path), "status"])
    assert result.exit_code == 0, result.output
    assert "5 record(s) skipped while parsing" in result.output
    assert "2 unrecognized element(s) skipped while parsing" in result.output
    assert "file format may have changed" in result.output


def test_cli_status_leaves_an_older_database_as_it_was(tmp_path):
    """`status` opens a database read-only (#94). Opened to write, a database
    on an older minor data model is upgraded, one way: the release that wrote
    it then refuses it, so checking which release a patch belongs to
    (docs/Releases.md) would have decided it. It reports such a database as
    it stands, its data model beside the one this code writes, and reads
    every file as never checked for unknown elements, as a migrated one does."""
    import hashlib

    import duckdb

    from pubmed2db.datamodel import DATA_MODEL_VERSION
    from pubmed2db.db import connect

    path = tmp_path / "old.duckdb"
    connect(path).close()
    raw = duckdb.connect(str(path))
    raw.execute(
        "INSERT INTO source_file (file_name, kind, year_yy, file_number, file_order_key,"
        " downloaded_at, processed_at, n_articles, n_failed, n_book_records)"
        " VALUES ('pubmed25n0001.xml.gz', 'baseline', 25, 1, 25000001, now(), now(), 3, 0, 0)"
    )
    raw.execute("ALTER TABLE source_file DROP COLUMN n_unrecognized")
    raw.execute("UPDATE pubmed2db_metadata SET value = '1.0.0' WHERE key = 'data_model_version'")
    raw.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    result = CliRunner().invoke(main, ["--db", str(path), "status"])
    assert result.exit_code == 0, result.output
    assert f"Data model: 1.0.0; this pubmed2db writes {DATA_MODEL_VERSION}" in result.output
    assert "1 file(s) loaded before data model 1.1 not checked" in result.output
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["old.duckdb"]  # no WAL either


def test_cli_status_initializes_a_database_with_no_tables(tmp_path):
    """A DuckDB file with no tables yet (one a first run left before
    `schema.sql` ran, or one made by hand) has nothing to upgrade, so `status`
    opens it to write and reports an empty pipeline, as it did before it
    opened databases read-only (#94), not a missing `source_file` table."""
    import duckdb

    path = tmp_path / "empty.duckdb"
    duckdb.connect(str(path)).close()

    result = CliRunner().invoke(main, ["--db", str(path), "status"])
    assert result.exit_code == 0, result.output
    assert "Load:      0 of 0 downloaded file(s) loaded" in result.output


def test_cli_status_names_a_lock_held_by_another_process(tmp_path):
    """A running `load` holds the database's lock, and `status` is how
    docs/Releases.md has an operator read the data model, so it says so in one
    line (DuckDB's own names the holder's PID) rather than a traceback. The
    lock is per process, so a second one has to hold it."""
    import subprocess
    import sys

    from pubmed2db.db import connect

    path = tmp_path / "locked.duckdb"
    connect(path).close()
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import duckdb, sys; con = duckdb.connect(sys.argv[1]); "
            "print('ready', flush=True); sys.stdin.read()",
            str(path),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "ready"
        result = CliRunner().invoke(main, ["--db", str(path), "status"])
    finally:
        holder.stdin.close()
        holder.wait(timeout=30)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert f"PID {holder.pid}" in result.output
    assert "another process" in result.output


def test_cli_status_names_the_data_model(loaded_db):
    from pubmed2db.datamodel import DATA_MODEL_VERSION

    result = CliRunner().invoke(main, ["--db", str(loaded_db), "status"])
    assert f"Data model: {DATA_MODEL_VERSION}\n" in result.output


def test_cli_status_flags_a_second_baseline_year(loaded_db):
    """A new baseline year stores every PMID twice; `status` should say so."""
    from pubmed2db.db import connect, register_source_file

    db_path = loaded_db
    con = connect(db_path)
    register_source_file(con, "pubmed25n0001.xml.gz", kind="baseline")
    con.close()

    result = CliRunner().invoke(main, ["--db", str(db_path), "status"])
    assert "baseline years" not in result.output

    con = connect(db_path)
    register_source_file(con, "pubmed26n0001.xml.gz", kind="baseline")
    con.close()

    result = CliRunner().invoke(main, ["--db", str(db_path), "status"])
    assert "2 baseline years present (2025, 2026)" in result.output
    assert "only 2026 is exported" in result.output


def test_record_run_roundtrip(tmp_path):
    """`record_run` stamps a step and `last_run` reads it back."""
    from pubmed2db.db import connect, record_run
    from pubmed2db.status import last_run

    con = connect(tmp_path / "rr.duckdb")
    assert last_run(con, "journals") is None
    record_run(con, "journals")
    first = last_run(con, "journals")
    assert first is not None
    record_run(con, "journals")  # upsert, not duplicate
    assert last_run(con, "journals") >= first
    assert con.execute("SELECT count(*) FROM pipeline_run").fetchone()[0] == 1


def test_connect_applies_duckdb_tuning(tmp_path):
    """`connect` passes `threads`/`memory_limit`/`temp_directory` to DuckDB."""
    from pubmed2db.db import connect

    spill = tmp_path / "spill"
    con = connect(tmp_path / "tuned.duckdb", threads=2, temp_directory=spill, memory_limit="1GB")
    try:
        assert con.execute("SELECT current_setting('threads')").fetchone()[0] == 2
        assert con.execute("SELECT current_setting('temp_directory')").fetchone()[0] == str(spill)
        # DuckDB reports the limit back in its own units ("953.6 MiB" for 1GB).
        assert _as_bytes(_setting(con, "memory_limit")) == pytest.approx(10**9, rel=0.01)
    finally:
        con.close()


def test_cli_threads_and_temp_dir_options(tmp_path, loaded_db):
    """The group-level DuckDB tuning options reach the connection."""
    db_path = loaded_db

    result = CliRunner().invoke(
        main,
        [
            "--db",
            str(db_path),
            "--threads",
            "2",
            "--memory-limit",
            "1GB",
            "--temp-dir",
            str(tmp_path / "spill"),
            "status",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Export:    ready" in result.output


def _setting(con, name: str) -> str:
    return con.execute(f"SELECT current_setting('{name}')").fetchone()[0]


#: DuckDB reports a size in whichever unit fits, and the *default* limit is
#: sized from the machine — on a large-memory cluster node that is TiB, so a
#: GiB-only ladder turns this test into a KeyError on exactly the hardware it
#: is written for.
_UNITS = {"bytes": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4, "PiB": 1024**5}


def _as_bytes(value: str) -> float:
    """Parse DuckDB's '953.6 MiB' / '12.7 GiB' back into a number."""
    number, unit = value.split()
    return float(number) * _UNITS[unit]


def test_connect_memory_limit_is_below_the_default(tmp_path):
    """An explicit limit must actually shrink the default, not sit alongside it.

    The cap is derived from the observed default rather than hard-coded. DuckDB
    sizes that default from the cgroup (#36), so a fixed 1GB is only below it on
    a machine with enough memory -- in a small container the default itself can
    be under a gigabyte and the comparison inverts, failing a run in which
    memory_limit was applied perfectly correctly.
    """
    from pubmed2db.db import connect

    default_con = connect(tmp_path / "default.duckdb")
    try:
        default = _as_bytes(_setting(default_con, "memory_limit"))
    finally:
        default_con.close()

    wanted = default / 2
    capped_con = connect(tmp_path / "capped.duckdb", memory_limit=f"{int(wanted)}B")
    try:
        capped = _as_bytes(_setting(capped_con, "memory_limit"))
    finally:
        capped_con.close()

    # The property under test: the explicit limit *replaces* the default.
    assert capped < default
    # And lands near what was asked for -- a sanity band, not a round-trip.
    # DuckDB does not echo this setting back verbatim: it reports a 6.2 GiB
    # request as "6.1 GiB" and a 1GB one as "953.6 MiB", so an exact comparison
    # fails on the value the machine happens to hand it.
    assert capped == pytest.approx(wanted, rel=0.05)


def test_cli_rejects_a_non_positive_limit(tmp_path):
    """`--limit 0` must not fall through to a full-corpus download."""
    result = CliRunner().invoke(
        main, ["--db", str(tmp_path / "cli.duckdb"), "download", "--limit", "0"]
    )
    assert result.exit_code != 0
    assert "--limit" in result.output


def test_cli_load_scans_download_directory(staged_download):
    """`load` with no explicit files finds them via its pystow directory scan."""
    db_path = staged_download / "cli.duckdb"
    result = _run_cli("--data-dir", str(staged_download), "--db", str(db_path), "load")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Loaded 2 file(s); 2 local file(s) checked." in result.stdout

    from pubmed2db.db import connect

    con = connect(db_path)
    try:
        assert con.execute("SELECT count(*) FROM article").fetchone()[0] > 0
    finally:
        con.close()


def test_cli_export_json_no_gzip(staged_download):
    """`export --no-gzip` opts out of the default compression, writing plain NDJSON."""
    db_path = staged_download / "cli.duckdb"
    load_result = _run_cli("--data-dir", str(staged_download), "--db", str(db_path), "load")
    assert load_result.returncode == 0, load_result.stdout + load_result.stderr

    out_dir = staged_download / "out"
    result = _run_cli(
        "--db", str(db_path), "export", "--format", "json", "--out", str(out_dir), "--no-gzip"
    )
    assert result.returncode == 0, result.stdout + result.stderr

    assert not list(out_dir.glob("*.ndjson.gz"))
    paths = list(out_dir.glob("*.ndjson"))
    assert paths
    docs = [json.loads(line) for path in paths for line in path.open()]
    assert {doc["id"] for doc in docs} == {"PMID:1001", "PMID:1003"}


def test_cli_export_warns_when_journals_missing(tmp_path, write_pubmed_gz):
    """`export` proceeds but warns when the journal dimension is empty."""
    from pubmed2db.db import connect
    from pubmed2db.load import load_file

    db_path = tmp_path / "cli.duckdb"
    con = connect(db_path)
    load_file(con, write_pubmed_gz("pubmed25n0001"), kind="baseline")  # articles, no journals
    con.close()

    out_dir = tmp_path / "out"
    result = CliRunner().invoke(
        main,
        ["--db", str(db_path), "export", "--format", "json", "--out", str(out_dir)],
    )
    assert result.exit_code == 0, result.output
    assert "journals" in result.output.lower()
    assert list(out_dir.glob("*.ndjson.gz"))  # export still happened


def test_cli_export_then_validate_needs_no_flags(staged_download):
    """The default export is gzipped, and `validate` must read it as-is.

    Compression is only a safe default if the checker downstream does not have
    to be told about it -- so this runs the two commands exactly as the docs
    do, with no --gzip on one side and nothing on the other.
    """
    db_path = staged_download / "cli.duckdb"
    assert (
        _run_cli("--data-dir", str(staged_download), "--db", str(db_path), "load").returncode == 0
    )

    out_dir = staged_download / "out"
    export = _run_cli("--db", str(db_path), "export", "--format", "json", "--out", str(out_dir))
    assert export.returncode == 0, export.stdout + export.stderr
    assert list(out_dir.glob("*.ndjson.gz"))

    validate = _run_cli("--db", str(db_path), "validate", str(out_dir), "--offline")
    assert validate.returncode == 0, validate.stdout + validate.stderr
    assert "Validation PASS" in validate.stdout
    assert "2 record(s)" in validate.stdout
    # The export's metadata.json was found and checked, and the report says
    # which data model the export follows.
    report = json.loads((out_dir / "validation_report.json").read_text())
    assert report["data_model_version"] == DATA_MODEL_VERSION
    assert any(
        c["name"] == "export-metadata" and c["status"] == "pass" for c in report["checks_run"]
    )


def test_cli_rejects_a_non_positive_shard_count(tmp_path):
    """`--shards 0` is a usage error, not a traceback out of export_json."""
    result = CliRunner().invoke(
        main,
        [
            "--db",
            str(tmp_path / "cli.duckdb"),
            "export",
            "--format",
            "json",
            "--out",
            str(tmp_path / "out"),
            "--shards",
            "0",
        ],
    )
    assert result.exit_code != 0
    assert "--shards" in result.output


def test_cli_update_survives_a_failed_journal_refresh(staged_download, monkeypatch):
    """A journal-overview outage must not throw away a completed download and
    skip the load -- `update` is documented for scheduled runs."""
    from pathlib import Path

    from pubmed2db import download, load

    files = [
        (path, "baseline" if path.parent.name == "baseline" else "update")
        for path in Path(staged_download).glob("pubmed/*/*.xml.gz")
    ]
    monkeypatch.setattr(download, "local_files", lambda: files)
    monkeypatch.setattr(download, "sync", lambda con, **kwargs: [])

    def boom(con):
        raise RuntimeError("NLM unreachable")

    monkeypatch.setattr(load, "load_journals", boom)

    db_path = staged_download / "cli.duckdb"
    result = CliRunner().invoke(main, ["--db", str(db_path), "update"])
    assert result.exit_code == 0, result.output
    assert "Journal refresh failed" in result.output

    from pubmed2db.db import connect

    con = connect(db_path)
    assert con.execute("SELECT count(*) FROM article").fetchone()[0] > 0
    con.close()


def test_cli_download_reports_failed_files(tmp_path, monkeypatch):
    """Files that failed to download are an error, not a traceback: the step
    exits non-zero (so an afterok chain stops) and names what to retry."""
    from pubmed2db import download

    def partial(con, **kwargs):
        raise download.DownloadError("1 file(s) failed to download: pubmed25n0001.xml.gz")

    monkeypatch.setattr(download, "sync", partial)
    result = CliRunner().invoke(main, ["--db", str(tmp_path / "cli.duckdb"), "download"])
    assert result.exit_code == 1
    assert "Error: 1 file(s) failed to download: pubmed25n0001.xml.gz" in result.output
    assert "Traceback" not in result.output


#: The three group-level DuckDB knobs, and the environment variable each reads.
#: `show_envvar=True` is what puts these names in `--help`; --memory-limit
#: originally spelled its own out in prose instead, which is a second copy that
#: can drift from the `envvar=` argument beside it.
DUCKDB_KNOBS = [
    ("--threads", "PUBMED2DB_THREADS"),
    ("--temp-dir", "PUBMED2DB_DUCKDB_TEMP_DIR"),
    ("--memory-limit", "PUBMED2DB_DUCKDB_MEMORY_LIMIT"),
]


@pytest.mark.parametrize("option,envvar", DUCKDB_KNOBS)
def test_duckdb_knobs_advertise_their_env_var(option, envvar):
    """`--help` names each knob's environment variable, via click not prose."""
    result = CliRunner().invoke(main, ["--help"])
    assert result.exit_code == 0, result.output
    assert option in result.output
    # click wraps help to the terminal width, so "[env var:" and the name can
    # land on different lines. Collapse whitespace before matching.
    flattened = " ".join(result.output.split())
    # click renders these as "[env var: NAME; ...]" only when show_envvar is set.
    assert f"env var: {envvar}" in flattened


def test_env_var_names_are_written_down_once():
    """No knob repeats its env var in the help *text* as well as the marker.

    Two copies in one help string is what this replaced; the `[env var: ...]`
    marker click generates is the single source.
    """
    result = CliRunner().invoke(main, ["--help"])
    for _option, envvar in DUCKDB_KNOBS:
        assert result.output.count(envvar) == 1, (
            f"{envvar} appears more than once in --help; the click marker "
            "should be its only mention"
        )


def test_every_command_logs_the_duckdb_settings_it_runs_with(tmp_path, caplog):
    """What DuckDB actually runs with, not what was asked for.

    With no limit passed these are what it derived from the Slurm cgroup, so a
    cluster log records the probe docs/Memory.md asks to keep re-taking; with one
    passed, they confirm it took.
    """
    import logging

    with caplog.at_level(logging.INFO, logger="pubmed2db.cli"):
        result = CliRunner().invoke(
            main,
            ["--db", str(tmp_path / "x.duckdb"), "--memory-limit", "1GB", "status"],
        )
    assert result.exit_code == 0, result.output
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("DuckDB ")]
    # DuckDB reports its limit in binary units: 1GB is 953.6 MiB.
    assert "memory_limit=953.6 MiB" in line
    assert "threads=" in line
    assert f"temp_directory={tmp_path / 'x.duckdb'}.tmp" in line


def test_version_is_pyprojects():
    """`__version__` is read from the installed metadata, so it is pyproject's;
    it sat at a hand-copied 0.1.0 through two releases before that."""
    import tomllib
    from pathlib import Path

    from pubmed2db import __version__

    pyproject = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text())
    assert __version__ == pyproject["project"]["version"]


def test_cli_stage_then_load(staged_download):
    """`stage` then `load`, both flag-free, is the pipeline's shape from v1.3:
    the shards are consumed and the registry reads as a direct load's would."""
    db_path = staged_download / "cli.duckdb"
    data = ("--data-dir", str(staged_download), "--db", str(db_path))
    result = _run_cli(*data, "stage", "--workers", "2")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Staged 2 file(s); 2 local file(s) checked." in result.stdout
    assert (staged_download / "stage" / "pubmed25n0001").is_dir()

    result = _run_cli(*data, "load")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Loaded 2 file(s); 2 local file(s) checked." in result.stdout
    assert "fresh shard(s) found" in result.stderr
    assert not (staged_download / "stage" / "pubmed25n0001").exists()

    # A second stage has nothing to do: the database says both are loaded.
    result = _run_cli(*data, "stage")
    assert "Staged 0 file(s)" in result.stdout, result.stdout + result.stderr

    from pubmed2db.db import connect

    con = connect(db_path)
    try:
        assert con.execute("SELECT count(*) FROM latest_article").fetchone()[0] == 2  # 1002 deleted
        assert (
            con.execute(
                "SELECT count(*) FROM source_file WHERE processed_at IS NOT NULL"
            ).fetchone()[0]
            == 2
        )
    finally:
        con.close()


def test_cli_load_no_stage_ignores_shards(staged_download):
    db_path = staged_download / "cli.duckdb"
    data = ("--data-dir", str(staged_download), "--db", str(db_path))
    assert _run_cli(*data, "stage", "--workers", "1").returncode == 0
    result = _run_cli(*data, "load", "--no-stage")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Loaded 2 file(s)" in result.stdout
    assert "fresh shard(s)" not in result.stderr
    assert (staged_download / "stage" / "pubmed25n0001").is_dir()


def test_connect_checkpoint_threshold_replaces_the_default(tmp_path):
    """The setting that stops every file's COMMIT from checkpointing reaches
    DuckDB, and the group option carries it (the load step passes it by env)."""
    from pubmed2db.db import connect

    con = connect(tmp_path / "default.duckdb")
    try:
        default = _as_bytes(_setting(con, "checkpoint_threshold"))
    finally:
        con.close()
    con = connect(tmp_path / "big.duckdb", checkpoint_threshold="4GB")
    try:
        assert _as_bytes(_setting(con, "checkpoint_threshold")) > default
    finally:
        con.close()

    result = _run_cli(
        "--db", str(tmp_path / "cli.duckdb"), "--checkpoint-threshold", "2GB", "status"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "checkpoint_threshold=1.8 GiB" in result.stderr or "checkpoint_threshold=2" in (
        result.stderr
    )


def test_cli_stage_runs_beside_a_process_holding_the_database(staged_download):
    """`stage` only reads the database to skip loaded files; another process
    holding its lock (a running `load`) means staging every file, not a crash."""
    from pubmed2db.db import connect

    db_path = staged_download / "cli.duckdb"
    holder = connect(db_path)  # this process holds the lock, as `load` would
    try:
        result = _run_cli("--data-dir", str(staged_download), "--db", str(db_path), "stage")
    finally:
        holder.close()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "staging every file" in result.stderr
    assert "Staged 2 file(s)" in result.stdout


def test_cli_load_removes_the_shards_it_leaves_unused(staged_download):
    """`--keep-stage` keeps every shard; without it, `load` removes the ones
    for files already up to date, which nothing would otherwise delete."""
    db_path = staged_download / "cli.duckdb"
    args = ("--data-dir", str(staged_download), "--db", str(db_path))
    stage_dir = staged_download / "stage"
    assert _run_cli(*args, "stage").returncode == 0
    result = _run_cli(*args, "load", "--keep-stage")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len([p for p in stage_dir.iterdir() if p.is_dir()]) == 2
    result = _run_cli(*args, "load")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "removed 2 shard(s)" in result.stderr
    assert not any(stage_dir.iterdir())


def test_cli_stage_warns_on_a_partial_failure_and_fails_on_a_total_one(staged_download):
    """`load` parses any file without a shard, so one file failing to stage
    must not fail the step (and cancel the chained `load` with it). Every file
    failing is the stage itself broken, and still fails."""
    db_path = staged_download / "cli.duckdb"
    args = ("--data-dir", str(staged_download), "--db", str(db_path))
    broken = staged_download / "pubmed" / "updates" / "pubmed25n0003.xml.gz"
    broken.write_bytes(b"\x1f\x8b garbage")

    result = _run_cli(*args, "stage")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Staged 2 file(s)" in result.stdout
    assert "1 file(s) failed to stage; `load` will parse them itself" in result.stderr

    load = _run_cli(*args, "load")
    assert "Loaded 2 file(s)" in load.stdout  # from the two shards
    assert load.returncode != 0 and "pubmed25n0003.xml.gz" in load.stderr  # parsed, refused

    for path in (staged_download / "pubmed").rglob("pubmed25n000[12].xml.gz"):
        path.unlink()
    result = _run_cli(*args, "stage", "--force")
    assert result.returncode != 0
    assert "every file failed to stage (1)" in result.stderr
