"""Pipeline readiness checks derived from the database's own state.

The steps (``download → journals``, then ``load``, then ``export``) are connected
not by a separate "step X ran" flag but by inspecting ground truth: the
``source_file`` registry's ``downloaded_at``/``processed_at`` watermarks and
whether the data tables are populated. Deriving readiness this way means a check
can never disagree with the data it guards (e.g. claim a load happened after the
tables were wiped). The CLI turns these into actionable errors/warnings.
"""

from __future__ import annotations

from datetime import UTC, datetime

import duckdb

from .db import NEEDS_LOAD_SQL


def articles_loaded(con: duckdb.DuckDBPyConnection) -> bool:
    """Whether any article version has been loaded (i.e. ``load`` has run)."""
    return bool(con.execute("SELECT EXISTS(SELECT 1 FROM article)").fetchone()[0])


def journals_loaded(con: duckdb.DuckDBPyConnection) -> bool:
    """Whether the journal dimension is populated (i.e. ``journals`` has run)."""
    return bool(con.execute("SELECT EXISTS(SELECT 1 FROM journal)").fetchone()[0])


def pending_file_count(con: duckdb.DuckDBPyConnection) -> int:
    """Number of downloaded files not yet loaded (or re-downloaded since loading).

    This is the registry-wide form of :func:`pubmed2db.load.needs_load`: a file is
    pending if it was downloaded but never processed, or downloaded again after
    its last load (a changed published MD5).
    """
    return con.execute(
        f"SELECT count(*) FILTER (WHERE {NEEDS_LOAD_SQL}) FROM source_file"
    ).fetchone()[0]


def load_gaps(con: duckdb.DuckDBPyConnection) -> list[str]:
    """Files inside the loaded range that this database never loaded.

    PubMed numbers each year's files without gaps (the baseline from 1, its
    updatefiles continuing above it), so within a year every number between the
    first and last file loaded should be loaded too. A missing one is an update
    file that failed to download or to load, and its ``DeleteCitation`` never
    reached ``deleted_pmid``. A file registered but not loaded below the cutoff
    counts as well, which covers the end of a year that a later year followed.
    Files past the cutoff are not gaps: ``pending_file_count`` reports those.
    """
    rows = con.execute(
        """
        WITH loaded AS (
            SELECT year_yy, file_number, file_order_key FROM source_file
            WHERE processed_at IS NOT NULL
        ),
        span AS (
            SELECT year_yy, unnest(range(min(file_number), max(file_number) + 1)) AS file_number
            FROM loaded GROUP BY year_yy
        )
        SELECT year_yy, file_number FROM span
        WHERE (year_yy, file_number) NOT IN (SELECT (year_yy, file_number) FROM loaded)
        UNION
        SELECT year_yy, file_number FROM source_file
        WHERE processed_at IS NULL
          AND file_order_key < (SELECT max(file_order_key) FROM loaded)
        ORDER BY year_yy, file_number
        """
    ).fetchall()
    return [f"pubmed{yy:02d}n{number:04d}.xml.gz" for yy, number in rows]


def last_run(con: duckdb.DuckDBPyConnection, step: str) -> datetime | None:
    """When ``step`` was last recorded in ``pipeline_run`` (or ``None``)."""
    row = con.execute("SELECT last_run_at FROM pipeline_run WHERE step = ?", [step]).fetchone()
    return row[0] if row else None


def export_readiness(con: duckdb.DuckDBPyConnection) -> tuple[str | None, list[str]]:
    """Whether ``export`` can run: ``(blocking error or None, warnings)``.

    Shared by the ``export`` and ``status`` commands so their verdicts can't
    drift apart.
    """
    if not articles_loaded(con):
        return "No articles loaded; run `pubmed2db load` first.", []
    warnings = []
    pending = pending_file_count(con)
    if pending:
        warnings.append(
            f"{pending} downloaded file(s) not yet loaded; "
            "run `pubmed2db load` to include them in the export."
        )
    if not journals_loaded(con):
        warnings.append(
            "journal table is empty, so journal names will be blank; "
            "run `pubmed2db journals` to populate them."
        )
    return None, warnings


def _registry(con: duckdb.DuckDBPyConnection) -> str:
    """``source_file`` as this code reads it, for a database opened read-only.

    `status` and `export` open a database read-only (#94), so one on an older
    minor data model, or written before a column joined 1.1, keeps the shape
    it was written in: a 1.0 database has no ``n_unrecognized`` or
    ``n_references``. Supplying a missing column as NULL reads it exactly as a
    migrated database does, where every file loaded before the column existed
    has NULL there. A later minor version that adds a column these queries
    read needs the same here.
    """
    have = {
        name
        for (name,) in con.execute(
            "SELECT column_name FROM duckdb_columns() WHERE table_name = 'source_file'"
        ).fetchall()
    }
    missing = [c for c in ("n_unrecognized", "n_references") if c not in have]
    if not missing:
        return "source_file"
    nulls = ", ".join(f"CAST(NULL AS INTEGER) AS {c}" for c in missing)
    return f"(SELECT *, {nulls} FROM source_file)"


def summarize(con: duckdb.DuckDBPyConnection) -> dict:
    """Collect a read-only snapshot of pipeline state for the ``status`` command.

    Download and load figures are derived from the ``source_file`` registry; the
    journal refresh time comes from ``pipeline_run`` (it has no other timestamp).
    """
    registry = _registry(con)
    (
        known,
        downloaded,
        baseline,
        update,
        last_download,
        loaded_files,
        last_load,
        skipped_records,
        unrecognized,
        unrecognized_uncounted,
        references_unloaded,
        baseline_years,
    ) = con.execute(
        f"""
        SELECT
            count(*),
            count(*) FILTER (WHERE downloaded_at IS NOT NULL),
            -- Filtered on downloaded_at so these read as a breakdown of the
            -- downloaded count they're printed next to, not of known files.
            count(*) FILTER (WHERE kind = 'baseline' AND downloaded_at IS NOT NULL),
            count(*) FILTER (WHERE kind = 'update' AND downloaded_at IS NOT NULL),
            max(downloaded_at),
            count(*) FILTER (WHERE processed_at IS NOT NULL),
            max(processed_at),
            coalesce(sum(n_failed), 0) + coalesce(sum(n_book_records), 0),
            -- Kept out of the sum above: rejections and book records are
            -- routine, whereas any unknown element means PubMed changed its
            -- file format, and added in it would read as a few more skips.
            coalesce(sum(n_unrecognized), 0),
            -- Loaded before data model 1.1, so never checked for unknown
            -- elements: the sum above skips them, and this keeps its 0 from
            -- reading as "checked, none found".
            count(*) FILTER (WHERE processed_at IS NOT NULL AND n_unrecognized IS NULL),
            -- Loaded before article_reference existed: their records export
            -- `[]` for references, the same as a record that cites nothing.
            count(*) FILTER (WHERE processed_at IS NOT NULL AND n_references IS NULL),
            -- More than one baseline year on disk means a new baseline landed:
            -- every PMID is stored twice and only the newest year is exported.
            list_sort(list(DISTINCT year_yy) FILTER (
                WHERE kind = 'baseline' AND downloaded_at IS NOT NULL
            ))
        FROM {registry} AS source_file
        """
    ).fetchone()
    pending_files = pending_file_count(con)

    article_versions, latest_documents, journals = con.execute(
        """
        SELECT
            (SELECT count(*) FROM article),
            -- Counting the view looks expensive — it is a window over the whole
            -- `article` table — so this has already been "optimized" once into a
            -- group-by over (pmid, file_order_key) anti-joined against
            -- deleted_pmid. Don't: measured on 5-6M rows the two are within
            -- noise (DuckDB prunes the view's projection, and the window was the
            -- faster of the two), and the rewrite leaves a second copy of the
            -- latest-version rule to keep in step with schema.sql.
            (SELECT count(*) FROM latest_article),
            (SELECT count(*) FROM journal)
        """
    ).fetchone()

    return {
        "known_files": known,
        "downloaded_files": downloaded,
        "baseline_files": baseline,
        "update_files": update,
        "baseline_years": baseline_years or [],
        "last_download": last_download,
        "loaded_files": loaded_files,
        "pending_files": pending_files,
        "last_load": last_load,
        "skipped_records": skipped_records,
        "unrecognized_elements": unrecognized,
        "files_without_unrecognized_count": unrecognized_uncounted,
        "files_without_references": references_unloaded,
        "article_versions": article_versions,
        "latest_documents": latest_documents,
        "journals": journals,
        "journals_refreshed": last_run(con, "journals"),
    }


def build_name(cutoff_published_at: datetime | None) -> str | None:
    """A data build's name: the UTC date NCBI posted its cutoff file, as ``2026sep24``.

    `docs/Releases.md` tags builds with this. The cutoff fixes what a build
    contains, whereas the day its export happened to finish depends on how long
    the cluster queue took. Builds before data model 1.0 (``2026aug21``,
    ``2026sep26``) were named the old way. ``None`` when the posting time is
    unknown, for a cutoff file that was never synced by `download`.
    """
    from .export import _MONTH_ABBR  # locale-independent, unlike strftime("%b")

    if cutoff_published_at is None:
        return None
    day = cutoff_published_at.astimezone(UTC)
    return f"{day.year}{_MONTH_ABBR[day.month - 1].lower()}{day.day:02d}"


def corpus_provenance(con: duckdb.DuckDBPyConnection) -> dict:
    """What a build contains, derived from the ``source_file`` registry (#57).

    Its **cutoff** is the last file it loaded: the next file in PubMed's
    sequence belongs to the next build. ``cutoff_published_at`` is when NCBI
    posted that file (``None`` for a file that was never synced by `download`,
    e.g. one copied in by rsync), which is a better date to name a build by than
    the day its export happened to finish: ``build_name`` is that date, as the
    build's tag.

    Derived on demand rather than stored, like the rest of this module, so it
    cannot disagree with what was actually loaded. `status` prints it and
    `export` writes it into ``metadata.json`` beside the shards.
    """
    registry = _registry(con)
    (
        first,
        last,
        published,
        files,
        baseline_year,
        articles,
        deletions,
        failed,
        books,
        unrecognized,
        unrecognized_uncounted,
        references_unloaded,
    ) = con.execute(
        f"""
        SELECT
            arg_min(file_name, file_order_key),
            arg_max(file_name, file_order_key),
            arg_max_null(published_at, file_order_key),
            count(*),
            max(year_yy) FILTER (WHERE kind = 'baseline'),
            sum(n_articles),
            sum(n_deletions),
            sum(n_failed),
            sum(n_book_records),
            sum(n_unrecognized),
            count(*) FILTER (WHERE n_unrecognized IS NULL),
            count(*) FILTER (WHERE n_references IS NULL)
        FROM {registry} AS source_file
        WHERE processed_at IS NOT NULL
        """
    ).fetchone()
    return {
        "build_name": build_name(published),
        "baseline_year": None if baseline_year is None else 2000 + baseline_year,
        "first_file": first,
        "cutoff_file": last,
        # In UTC, not the session's zone: this lands in a file other people read.
        "cutoff_published_at": (
            None if published is None else published.astimezone(UTC).isoformat()
        ),
        "files_loaded": files,
        "article_versions_loaded": articles or 0,
        "deletions_loaded": deletions or 0,
        "records_failed": failed or 0,
        "book_records_skipped": books or 0,
        # A sum over the files that were counted, so a 0 means "none found"
        # only when the next field is 0 too. Files loaded before data model
        # 1.1 have no count until `load --force`; reporting them as 0 told
        # consumers a migrated corpus had been checked when only its newest
        # files had. The total is kept rather than nulled, because a non-zero
        # count from the newest files is the format-change signal it exists for.
        "unrecognized_elements_skipped": unrecognized or 0,
        "files_without_unrecognized_count": unrecognized_uncounted,
        # Files whose records were loaded before article_reference existed, so
        # their references are not in the database or the export: `[]` there
        # means "not loaded", not "cites nothing". Complete only when 0.
        "files_without_references": references_unloaded,
    }
