"""Command-line interface for pubmed2db."""

from __future__ import annotations

import logging
import os
from contextlib import closing
from pathlib import Path

import click
import duckdb

from . import __version__
from .datamodel import IncompatibleDatabase
from .db import connect

log = logging.getLogger(__name__)


def _load_local(
    con,
    *,
    force: bool,
    require_files: bool,
    stage_dir: str | None = None,
    files_per_txn: int | None = None,
    keep_stage: bool = False,
) -> None:
    """Load every downloaded file, reporting the counts the CLI prints.

    Scans the download directories rather than one sync's results, so files
    downloaded by an earlier run aren't skipped. Shared by `load` and `update`,
    which differ only in whether an empty directory is an error. Files with a
    fresh shard under ``stage_dir`` (from `pubmed2db stage`) are inserted from
    it; the rest are parsed here. Then, unless ``keep_stage``, shards nothing
    will insert are removed (`stage.prune`).
    """
    from .download import local_files
    from .load import DEFAULT_FILES_PER_TXN, load_files
    from .stage import find_shards, prune

    files = local_files()
    if require_files and not files:
        raise click.ClickException("No downloaded files found; run `pubmed2db download` first.")
    shards = find_shards(stage_dir, [path for path, _ in files]) if stage_dir else {}
    loaded, failed = load_files(
        con,
        files,
        force=force,
        shards=shards,
        files_per_txn=files_per_txn or DEFAULT_FILES_PER_TXN,
        keep_shards=keep_stage,
    )
    if stage_dir and not keep_stage:
        prune(stage_dir, [path for path, _ in files], con)
    click.echo(f"Loaded {loaded} file(s); {len(files)} local file(s) checked.")
    if failed:
        raise click.ClickException(f"{len(failed)} file(s) failed to load: {', '.join(failed)}")


def _stage_local(ctx: click.Context, *, workers: int | None, force: bool) -> None:
    """Stage every downloaded file that needs it, for the `stage` command.

    A file that fails to stage is a warning, not a failed step: `load` parses
    any file without a shard itself, so failing here would only cancel the
    chained `load` (Slurm's ``afterok``) that would have handled it. If no
    file stages at all, the step fails: that is the stage itself broken (an
    unwritable stage directory, say), and a `load` left to parse the whole
    corpus serially would take a day.
    """
    from .download import local_files
    from .stage import default_workers, stage_files

    files = local_files()
    if not files:
        raise click.ClickException("No downloaded files found; run `pubmed2db download` first.")
    # Read-only, and only to skip files already loaded: the workers never
    # touch the database. A database that is not there yet means stage it all,
    # and so does one that cannot be opened: another process (a running
    # `load`) holding its lock is a duckdb.IOException, not a ClickException.
    con = None
    if Path(ctx.obj["db"]).is_file():
        try:
            con = _connect(ctx, read_only=True)
        except (click.ClickException, duckdb.Error) as exc:
            log.warning("cannot read %s (%s); staging every file", ctx.obj["db"], exc)
    try:
        staged, failed = stage_files(
            files,
            stage_dir=ctx.obj["stage_dir"],
            workers=workers or default_workers(),
            force=force,
            con=con,
        )
    finally:
        if con is not None:
            con.close()
    click.echo(f"Staged {staged} file(s); {len(files)} local file(s) checked.")
    if failed and not staged:
        raise click.ClickException(
            f"every file failed to stage ({len(failed)}): {', '.join(failed)}"
        )
    if failed:
        click.echo(
            f"Warning: {len(failed)} file(s) failed to stage; `load` will parse them "
            f"itself: {', '.join(failed)}",
            err=True,
        )


def _sync_options(f):
    """Shared ``--baseline/--updates/--limit/--verify`` options for ``download``
    and ``update``, which both call :func:`pubmed2db.download.sync`."""
    f = click.option(
        "--verify/--no-verify", default=True, help="Verify downloaded files against MD5."
    )(f)
    f = click.option(
        "--limit",
        type=click.IntRange(min=1),
        default=None,
        help="Only sync the newest N files (testing).",
    )(f)
    f = click.option("--updates/--no-updates", default=True, help="Sync update files.")(f)
    f = click.option("--baseline/--no-baseline", default=True, help="Sync baseline files.")(f)
    return f


@click.group()
@click.version_option(__version__)
@click.option(
    "--data-dir",
    default="data",
    show_default=True,
    envvar="PUBMED2DB_DATA_DIR",
    show_envvar=True,
    help="Root directory for downloaded PubMed files and the database.",
)
@click.option(
    "--db",
    default=None,
    show_default=False,
    envvar="PUBMED2DB_DB",
    show_envvar=True,
    help="Path to the DuckDB database (default: <data-dir>/pubmed.duckdb).",
)
@click.option(
    "--threads",
    type=click.IntRange(min=1),
    default=None,
    envvar="PUBMED2DB_THREADS",
    show_envvar=True,
    help=(
        "Cap DuckDB's thread pool (default: the Slurm allocation's "
        "--cpus-per-task, or the machine's core count off a cluster). Rarely "
        "needed; use it to leave a busy node headroom."
    ),
)
@click.option(
    "--temp-dir",
    default=None,
    envvar="PUBMED2DB_DUCKDB_TEMP_DIR",
    show_envvar=True,
    help=(
        "Where DuckDB spills when a query exceeds memory (point at local "
        "scratch for large exports)."
    ),
)
@click.option(
    "--memory-limit",
    default=None,
    envvar="PUBMED2DB_DUCKDB_MEMORY_LIMIT",
    show_envvar=True,
    help=(
        "Cap DuckDB's buffer pool, e.g. '48GB' (default: ~76% of a Slurm "
        "allocation, which leaves only the remaining quarter for the parsed "
        "records and the Arrow batch)."
    ),
)
@click.option(
    "--checkpoint-threshold",
    default=None,
    envvar="PUBMED2DB_DUCKDB_CHECKPOINT_THRESHOLD",
    show_envvar=True,
    help=(
        "WAL size at which a COMMIT also checkpoints, e.g. '4GB' (default: DuckDB's "
        "16 MiB, which makes every file's COMMIT a checkpoint)."
    ),
)
@click.option(
    "--stage-dir",
    default=None,
    envvar="PUBMED2DB_STAGE_DIR",
    show_envvar=True,
    help="Where `stage` writes per-file Parquet shards (default: <data-dir>/stage).",
)
@click.option("-v", "--verbose", is_flag=True, help="Enable verbose logging.")
@click.pass_context
def main(
    ctx: click.Context,
    data_dir: str,
    db: str | None,
    threads: int | None,
    temp_dir: str | None,
    memory_limit: str | None,
    checkpoint_threshold: str | None,
    stage_dir: str | None,
    verbose: bool,
) -> None:
    """Download, store, and export PubMed abstracts."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Set PYSTOW_HOME before any pubmed_downloader import so its module paths
    # resolve under data_dir rather than ~/.data.
    os.environ["PYSTOW_HOME"] = str(Path(data_dir).resolve())
    ctx.ensure_object(dict)
    ctx.obj["db"] = db or str(Path(data_dir) / "pubmed.duckdb")
    ctx.obj["stage_dir"] = stage_dir or str(Path(data_dir) / "stage")
    ctx.obj["threads"] = threads
    ctx.obj["temp_dir"] = temp_dir
    ctx.obj["memory_limit"] = memory_limit
    ctx.obj["checkpoint_threshold"] = checkpoint_threshold
    ctx.obj["verbose"] = verbose


def _connect(ctx: click.Context, *, read_only: bool = False):
    """Open the database with the group-level DuckDB tuning options applied.

    Logs what DuckDB actually runs with, which is not always what was asked
    for: with no limit passed, ``memory_limit`` and ``threads`` are what it
    derived from the Slurm cgroup, so every step that sets none (download,
    journals, validate) records the cgroup probe docs/Memory.md asks to re-take.
    """
    try:
        con = connect(
            ctx.obj["db"],
            threads=ctx.obj["threads"],
            temp_directory=ctx.obj["temp_dir"],
            memory_limit=ctx.obj["memory_limit"],
            checkpoint_threshold=ctx.obj["checkpoint_threshold"],
            read_only=read_only,
        )
    except IncompatibleDatabase as exc:
        raise click.ClickException(f"{ctx.obj['db']}: {exc}") from exc
    except duckdb.IOException as exc:
        # Most often the lock a running load, update or export holds; DuckDB's
        # message names the holder's PID. stage and validate catch this and
        # carry on without the database.
        hint = (
            "\nanother process has it open; wait for it to finish."
            if "lock" in str(exc).lower()
            else ""
        )
        raise click.ClickException(f"{ctx.obj['db']}: {exc}{hint}") from exc
    memory_limit, threads, temp_directory, checkpoint_threshold = con.execute(
        "SELECT current_setting('memory_limit'), current_setting('threads'), "
        "current_setting('temp_directory'), current_setting('checkpoint_threshold')"
    ).fetchone()
    log.info(
        "DuckDB %s: memory_limit=%s, threads=%s, temp_directory=%s, checkpoint_threshold=%s",
        duckdb.__version__,
        memory_limit,
        threads,
        temp_directory,
        checkpoint_threshold,
    )
    return con


def _sync(con, **options) -> list:
    """Run `download.sync`, reporting files that failed as a CLI error.

    The rest were still fetched and registered, so a re-run only retries the
    failures; the non-zero exit stops a Slurm chain loading a partial corpus.
    """
    from .download import DownloadError, sync

    try:
        return sync(con, **options)
    except DownloadError as exc:
        raise click.ClickException(str(exc)) from exc


@main.command()
@_sync_options
@click.pass_context
def download(
    ctx: click.Context, baseline: bool, updates: bool, limit: int | None, verify: bool
) -> None:
    """Download baseline/update files and record MD5 checksums."""
    with closing(_connect(ctx)) as con:
        results = _sync(con, baseline=baseline, updates=updates, limit=limit, verify=verify)
        click.echo(f"Synced {len(results)} file(s).")


@main.command()
@click.pass_context
def journals(ctx: click.Context) -> None:
    """Refresh the journal dimension from J_Entrez.txt and NLM's serial catalog."""
    from .load import load_journals

    with closing(_connect(ctx)) as con:
        n = load_journals(con)
        click.echo(f"Loaded {n} journals.")


_WORKERS_OPTION = click.option(
    "--workers",
    type=click.IntRange(min=1),
    default=None,
    envvar="PUBMED2DB_STAGE_WORKERS",
    show_envvar=True,
    help="Files parsed at once (default: the Slurm allocation's --cpus-per-task, or every CPU).",
)


@main.command()
@_WORKERS_OPTION
@click.option("--force", is_flag=True, help="Re-stage files even if already loaded or staged.")
@click.pass_context
def stage(ctx: click.Context, workers: int | None, force: bool) -> None:
    """Parse downloaded files in parallel into Parquet shards for `load`.

    Writes one directory per file under --stage-dir, which `load` inserts in
    bulk and deletes. Files already loaded and up to date are skipped, as are
    files with a fresh shard. No database is written here, so this step can
    use every CPU of an allocation while `load` keeps the single writer.
    """
    _stage_local(ctx, workers=workers, force=force)


@main.command()
@click.option("--force", is_flag=True, help="Reload files even if already up to date.")
@click.option(
    "--files-per-txn",
    type=click.IntRange(min=1),
    default=None,
    help="Staged files per transaction (default: 50).",
)
@click.option("--no-stage", is_flag=True, help="Ignore staged shards; parse every file here.")
@click.option(
    "--keep-stage",
    is_flag=True,
    help="Leave shards in place: those just loaded, and those for files already up to date.",
)
@click.option(
    "--no-preserve-insertion-order",
    is_flag=True,
    help=(
        "Let DuckDB reorder rows within a transaction for a parallel insert. Nothing "
        "downstream reads insertion order, but a file's rows then stop being contiguous, "
        "which is what keeps a reload's DELETE cheap; measure before adopting."
    ),
)
@click.pass_context
def load(
    ctx: click.Context,
    force: bool,
    files_per_txn: int | None,
    no_stage: bool,
    keep_stage: bool,
    no_preserve_insertion_order: bool,
) -> None:
    """Parse downloaded files into the database (full history).

    Loads article data only. Files staged by `pubmed2db stage` are inserted
    from their shards, in groups; the rest are parsed one at a time. Run
    `pubmed2db journals` to (re)load the journal dimension used at export
    time, or `pubmed2db update` to do everything.
    """
    with closing(_connect(ctx)) as con:
        if no_preserve_insertion_order:
            con.execute("SET preserve_insertion_order = false")
        _load_local(
            con,
            force=force,
            require_files=True,
            stage_dir=None if no_stage else ctx.obj["stage_dir"],
            files_per_txn=files_per_txn,
            keep_stage=keep_stage,
        )


_PARQUET_REMOVED = (
    "The Parquet export was removed in v1.2 (FUTURE.md says how to restore it). "
    "DuckDB writes any table out directly: "
    "COPY latest_article TO 'article.parquet' (FORMAT PARQUET)."
)


@main.command()
# Hidden, and accepted only to be refused with _PARQUET_REMOVED: JSON is the
# only format now, so `--format json` (the Slurm script's) still runs, and the
# Parquet export's command lines fail naming the removal rather than an option.
@click.option("--format", "fmt", type=click.Choice(["json", "parquet"]), hidden=True)
@click.option("--latest", "--all", "parquet_flag", is_flag=True, hidden=True)
@click.option("--out", required=True, type=click.Path(file_okay=False), help="Output directory.")
@click.option(
    "--shards",
    type=click.IntRange(min=1),
    default=None,
    help=(
        "Maximum number of NDJSON shards (default: one per DuckDB "
        "thread). DuckDB writes one file per writer thread, so this also caps "
        "the export's write parallelism; a small dataset may use fewer."
    ),
)
@click.option(
    "--gzip/--no-gzip",
    "gzip_output",
    default=True,
    show_default=True,
    help=(
        "Gzip each shard as it's written. NDJSON compresses ~4-5x, and "
        "`validate` reads either form without being told which."
    ),
)
@click.option(
    "--overwrite",
    is_flag=True,
    help=(
        "Replace a finished export (one with a metadata.json) in OUT. Without "
        "it, archive that export first with scripts/archive_build.py."
    ),
)
@click.pass_context
def export(
    ctx: click.Context,
    fmt: str | None,
    parquet_flag: bool,
    out: str,
    shards: int | None,
    gzip_output: bool,
    overwrite: bool,
) -> None:
    """Export the latest version of every abstract to sharded NDJSON."""
    if fmt == "parquet" or parquet_flag:
        raise click.UsageError(_PARQUET_REMOVED)
    from .export import export_json
    from .status import export_readiness
    from .util import peak_rss_gib

    with closing(_connect(ctx)) as con:
        error, warnings = export_readiness(con)
        if error:
            raise click.ClickException(error)
        for warning in warnings:
            click.echo(f"Warning: {warning}", err=True)

        if ctx.obj.get("verbose"):
            # Surfaces DuckDB's own progress bar for the long COPY queries below,
            # giving feedback even within a single large table's export.
            con.execute("PRAGMA enable_progress_bar")

        click.echo(f"Starting JSON export to {out}...")
        try:
            paths = export_json(
                con, out, shards=shards, gzip_output=gzip_output, overwrite=overwrite
            )
        except FileExistsError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Wrote {len(paths)} file(s) to {out} (peak RSS {peak_rss_gib():.1f} GiB).")


@main.command()
@click.argument("directory", type=click.Path(exists=True, file_okay=False))
@click.option(
    "--previous-report",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Prior validation_report.json to compare coverage against.",
)
@click.option(
    "--previous-manifest",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Prior pmids.txt.gz manifest; reports which PMIDs disappeared since that export.",
)
@click.option(
    "--manifest",
    "manifest",
    type=click.Path(dir_okay=False),
    default=None,
    help="Write this export's sorted PMID manifest here (gzipped), for a "
    "later run to diff against with --previous-manifest. Skipped "
    "when the run fails, so a bad export cannot become the next "
    "run's baseline.",
)
@click.option(
    "--sample-size",
    type=int,
    default=15,
    show_default=True,
    help="Records sampled PER SHARD for API field validation, so the "
    "total is this times the shard count. Since the JSON export "
    "writes one shard per writer thread, that count follows the "
    "export's allocation rather than being fixed — the report's "
    "'N/shard x M shards' line says what a given run actually "
    "checked.",
)
@click.option(
    "--drop-sample",
    type=int,
    default=10,
    show_default=True,
    help="Dropped PMIDs sampled for deletion confirmation.",
)
@click.option(
    "--seed", type=int, default=0, show_default=True, help="Seed for reproducible sampling."
)
@click.option(
    "--abstract-threshold",
    type=float,
    default=0.90,
    show_default=True,
    help="Minimum abstract similarity ratio before it counts as a mismatch.",
)
@click.option(
    "--online/--offline",
    default=True,
    show_default=True,
    help="Run the Entrez API checks, or offline structure/DB checks only.",
)
@click.option(
    "--api-key",
    default=None,
    envvar="NCBI_API_KEY",
    help="NCBI API key (raises the rate limit to 10 req/s).",
)
@click.option(
    "--email",
    default=None,
    envvar="NCBI_EMAIL",
    help="Contact email sent to NCBI, per their usage etiquette.",
)
@click.option(
    "--entrez-low",
    type=float,
    default=0.95,
    show_default=True,
    help="Lower bound of the acceptable exported/Entrez fraction. "
    "Widen for a partial export (e.g. a --limit test run).",
)
@click.option(
    "--entrez-high",
    type=float,
    default=1.05,
    show_default=True,
    help="Upper bound of the acceptable exported/Entrez fraction.",
)
@click.option(
    "--out",
    type=click.Path(dir_okay=False),
    default=None,
    help="Report path (default: <directory>/validation_report.json).",
)
@click.option("--fail-on-warn", is_flag=True, help="Exit non-zero on warnings too.")
@click.pass_context
def validate(
    ctx: click.Context,
    directory: str,
    previous_report: str | None,
    previous_manifest: str | None,
    manifest: str | None,
    sample_size: int,
    drop_sample: int,
    seed: int,
    abstract_threshold: float,
    online: bool,
    api_key: str | None,
    email: str | None,
    entrez_low: float,
    entrez_high: float,
    out: str | None,
    fail_on_warn: bool,
) -> None:
    """Validate a directory of exported NDJSON shards and write a report.

    Writes a pretty-printed validation_report.json alongside the export whose
    leading errors/warnings arrays are empty when everything checks out. Exits
    non-zero on errors (add --fail-on-warn to also fail on warnings). The DuckDB
    database is used when present; pass --offline to skip all network checks.
    """
    from .status import articles_loaded
    from .validate import format_summary, run_validation, write_report

    export_dir = Path(directory)
    out_path = Path(out) if out else export_dir / "validation_report.json"

    # Use the database only if it already exists and has articles loaded; never
    # create it here, and leave DB-derived sections blank when it is unavailable.
    con = None
    db_path = Path(ctx.obj["db"])
    if db_path.exists():
        # Read-only: validate only reads, so it must not need the write lock
        # (another job may hold it) or a writable mount.
        try:
            candidate = _connect(ctx, read_only=True)
        except (click.ClickException, duckdb.Error) as exc:
            # The checks that need it are optional, and the export can be
            # validated without them: a database from another data model, or
            # one locked by a running load, is a reason to skip those, not to
            # refuse the whole run.
            message = exc.message if isinstance(exc, click.ClickException) else str(exc)
            click.echo(f"Warning: not using the database: {message}", err=True)
        else:
            if articles_loaded(candidate):
                con = candidate
            else:
                candidate.close()

    try:
        if online and not email:
            click.echo(
                "Warning: no --email/NCBI_EMAIL set; NCBI asks that API callers "
                "identify themselves.",
                err=True,
            )
        report = run_validation(
            export_dir,
            con=con,
            previous_report=Path(previous_report) if previous_report else None,
            previous_manifest=Path(previous_manifest) if previous_manifest else None,
            manifest_out=Path(manifest) if manifest else None,
            sample_size=sample_size,
            drop_sample=drop_sample,
            seed=seed,
            abstract_threshold=abstract_threshold,
            online=online,
            api_key=api_key,
            email=email,
            entrez_low=entrez_low,
            entrez_high=entrez_high,
        )
    finally:
        if con is not None:
            con.close()

    write_report(report, out_path)
    click.echo(format_summary(report))
    click.echo(f"Report written to {out_path}")

    if report["status"] == "fail":
        ctx.exit(1)
    if report["status"] == "warn" and fail_on_warn:
        ctx.exit(2)


def _fmt_ts(ts: object) -> str:
    """Render a timestamp for the status report, or 'never' if missing."""
    # Timestamps are TIMESTAMPTZ, read back in DuckDB's session zone; name it.
    return ts.strftime("%Y-%m-%d %H:%M %Z").rstrip() if ts is not None else "never"


@main.command()
@click.pass_context
def status(ctx: click.Context) -> None:
    """Report what's been downloaded, loaded, and is ready to export."""
    from .datamodel import DATA_MODEL_VERSION, stored_version
    from .status import corpus_provenance, export_readiness, summarize

    # Read-only, so checking a database never changes it (#94). A writing open
    # runs schema.sql, which upgrades a database on an older minor data model,
    # one way: the release that wrote it then refuses it. A database that is
    # not there yet is still created, as before: it has nothing to upgrade.
    # Nor does one with no tables (check_compatible accepts that, and a first
    # run can leave one), so it is reopened to write and gets its schema,
    # rather than failing below on a missing source_file.
    con = _connect(ctx, read_only=Path(ctx.obj["db"]).is_file())
    if stored_version(con) is None:
        con.close()
        con = _connect(ctx)
    with closing(con):
        stored = stored_version(con)
        s = summarize(con)
        pct = (
            f"{100 * s['loaded_files'] / s['downloaded_files']:.1f}%"
            if s["downloaded_files"]
            else "n/a"
        )

        click.echo(f"Database:  {ctx.obj['db']}")
        if stored == DATA_MODEL_VERSION:
            click.echo(f"Data model: {stored}")
        else:
            click.echo(
                f"Data model: {stored}; this pubmed2db writes {DATA_MODEL_VERSION}, so its "
                "first writing command upgrades the database, and older releases then "
                "refuse it"
            )
        click.echo(
            f"Download:  {s['downloaded_files']} of {s['known_files']} known file(s) "
            f"downloaded ({s['baseline_files']} baseline, {s['update_files']} update)"
        )
        click.echo(f"           last download: {_fmt_ts(s['last_download'])}")
        if len(s["baseline_years"]) > 1:
            years = ", ".join(f"20{y:02d}" for y in s["baseline_years"])
            click.echo(
                f"           {len(s['baseline_years'])} baseline years present ({years}); "
                f"only 20{s['baseline_years'][-1]:02d} is exported"
            )
            click.echo(
                "           the older year(s) are dead weight — see the README's "
                '"Re-running after a gap"'
            )
        click.echo(
            f"Journals:  {s['journals']} loaded; last refresh: {_fmt_ts(s['journals_refreshed'])}"
        )
        click.echo(
            f"Load:      {s['loaded_files']} of {s['downloaded_files']} downloaded "
            f"file(s) loaded ({pct})"
        )
        if s["pending_files"]:
            click.echo(
                f"           {s['pending_files']} file(s) downloaded but not loaded "
                "→ run `pubmed2db load`"
            )
        click.echo(f"           last load: {_fmt_ts(s['last_load'])}")
        provenance = corpus_provenance(con)
        if provenance["cutoff_file"]:
            posted = provenance["cutoff_published_at"]
            click.echo(
                f"           cutoff: {provenance['cutoff_file']}"
                + (
                    f", posted by NCBI {posted} (build name {provenance['build_name']})"
                    if posted
                    else " (posting time unknown)"
                )
            )
        if s["skipped_records"]:
            # Records the loader could not store: extractor rejections plus book
            # citations. Kept visible because they are otherwise invisible —
            # they never become rows, so no count downstream is short.
            click.echo(f"           {s['skipped_records']} record(s) skipped while parsing")
        if s["unrecognized_elements"]:
            # A line of its own, never added to the one above: those skips are
            # routine, and this one means PubMed changed its file format.
            click.echo(
                f"           {s['unrecognized_elements']} unrecognized element(s) skipped "
                "while parsing: PubMed's file format may have changed "
                "(`source_file.n_unrecognized` names the files)"
            )
        if s["files_without_unrecognized_count"]:
            # Loaded before data model 1.1: the count above cannot include
            # their unknown elements, so don't let it read as a full check.
            click.echo(
                f"           {s['files_without_unrecognized_count']} file(s) loaded before "
                "data model 1.1 not checked for unrecognized elements "
                "(`load --force` re-parses them)"
            )
        if s["files_without_references"]:
            click.echo(
                f"           {s['files_without_references']} file(s) loaded before "
                "article_reference existed, so their records' references are missing "
                "(`load --force` re-parses them)"
            )
        click.echo(
            f"           {s['article_versions']} article version(s); "
            f"{s['latest_documents']} latest document(s)"
        )

        error, warnings = export_readiness(con)
        if error:
            click.echo(f"Export:    blocked — {error}")
        elif warnings:
            click.echo(f"Export:    ready, but: {'; '.join(warnings)}")
        else:
            click.echo("Export:    ready")


@main.command()
@_sync_options
@_WORKERS_OPTION
@click.option("--force", is_flag=True, help="Reload files even if already up to date.")
@click.pass_context
def update(
    ctx: click.Context,
    baseline: bool,
    updates: bool,
    limit: int | None,
    verify: bool,
    workers: int | None,
    force: bool,
) -> None:
    """Download, refresh journals, stage, and load — for scheduled runs."""
    from .load import load_journals

    with closing(_connect(ctx)) as con:
        results = _sync(con, baseline=baseline, updates=updates, limit=limit, verify=verify)
        click.echo(f"Synced {len(results)} file(s).")
        # The journal refresh is the least critical of the three steps: don't
        # let an NLM outage throw away a completed download and skip the
        # load. The previous journal dimension stays in place.
        try:
            n = load_journals(con)
            click.echo(f"Loaded {n} journals.")
        except Exception as exc:  # noqa: BLE001 - any failure here is non-fatal
            click.echo(f"Journal refresh failed ({exc}); keeping the existing journals.", err=True)
        # Stage before loading, with this connection answering which files
        # need it; the workers themselves never open the database.
        from .download import local_files
        from .stage import default_workers, stage_files

        files = local_files()
        if files:
            staged, failed = stage_files(
                files,
                stage_dir=ctx.obj["stage_dir"],
                workers=workers or default_workers(),
                force=force,
                con=con,
            )
            click.echo(f"Staged {staged} file(s).")
            if failed:  # the load below parses them itself
                click.echo(
                    f"Warning: {len(failed)} file(s) failed to stage; parsing them in the "
                    f"load instead: {', '.join(failed)}",
                    err=True,
                )
        _load_local(con, force=force, require_files=False, stage_dir=ctx.obj["stage_dir"])


if __name__ == "__main__":
    main()
