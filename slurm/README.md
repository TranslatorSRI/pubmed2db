# Running pubmed2db on Slurm

Notes for running the loader and the export on the HPC cluster that Babel also uses (see
[Babel's slurm/README](https://github.com/NCATSTranslator/Babel/blob/main/slurm/README.md)).

## TL;DR

[`docs/RunChecklist.md`](../docs/RunChecklist.md) is the checklist for before
and after a run; this is the run itself.

Each pipeline step is an `sbatch` script in this directory, sized from the
measurements below. Submit them one at a time and read each log before starting
the next:

```bash
export NCBI_EMAIL=you@example.org     # required by validate; NCBI_API_KEY optional

./slurm/submit.sh download
./slurm/submit.sh journals
./slurm/submit.sh stage
./slurm/submit.sh load
./slurm/submit.sh export
./slurm/submit.sh validate
```

Or chain the whole pipeline and walk away — each step is submitted with
`--dependency=afterok` on the one before, so a failure cancels the rest:

```bash
./slurm/submit.sh all
./slurm/submit.sh --dry-run all       # print the sbatch commands without submitting
```

Logs land in `data/logs/pubmed2db-<step>-<jobid>.out`. Between steps,
`uv run pubmed2db status` reports what has been downloaded, loaded and is ready
to export, which is the quickest way to confirm a step did what you expected.

**Between runs**, archive the finished export first:
`uv run python scripts/archive_build.py` moves `data/json` to
`data/builds/<build>/` with its validation report and manifest. These logs stay
where they are: they name the node and your paths, and builds are published.
`export` refuses to run while `data/json/metadata.json` exists
(`EXPORT_OVERWRITE=1` to replace it anyway), and `submit.sh` refuses to submit
a plan that includes `export` until then, so `all` does not spend a download
and a load first. The README's
["Between runs"](../README.md#between-runs-what-to-keep-archive-and-delete)
has the full inventory of what persists.

**Starting over from a fresh database** (say at a new baseline year) is
`uv run python scripts/fresh_database.py`: it moves every year's XML but the
baseline NCBI serves now out of the download cache, where `load` would otherwise parse it straight back
in, and deletes the database. A fresh database then needs `journals` as well
as `load`, because the journal dimension lives in the database; `all` includes
it. Before `export`, grep the
`journals` log for `serial catalog unavailable`. On a fresh database that
warning means every journal's years are NULL, and since the step still exits 0,
`afterok` lets an `all` chain carry on into `export` regardless. Re-running
`journals` alone fixes it. The README's "`load --force` or a fresh database?"
has the rest.

> **The `#SBATCH` headers in those scripts are the source of truth for what each
> step requests.** This file explains *why* each figure is what it is and records
> the runs it came from; it deliberately no longer repeats the flags, so a
> changed profile is a one-file edit. `slurm/config.sh` holds the settings shared
> across steps (data directory, shard count, DuckDB caps, NCBI credentials).

| Step | Script | Shape |
| --- | --- | --- |
| `download` | `01-download.sbatch` | small, network-bound, long |
| `journals` | `02-journals.sbatch` | small, network-bound |
| `stage` | `03-stage.sbatch` | CPU-bound and parallel: every core of the allocation, ~1 GiB each |
| `load` | `04-load.sbatch` | the single writer; memory-capped |
| `export` | `05-export.sbatch` | the big one; whole-corpus, memory is the constraint |
| `validate` | `06-validate.sbatch` | small, needs internet, writes the PMID manifest |

`validate` passes a dated `--manifest` on every run: it is the only record of
*which* PMIDs an export contained, and the next run cannot diff against a
manifest nobody wrote (#32). The script picks the newest earlier manifest as
`--previous-manifest` automatically. A run that *fails* writes no manifest, so a
truncated export cannot become the next run's baseline.
The chain survives a fresh database: the first run after one warns
`drops_retired_upstream` for the PMIDs PubMed retired between the previous build
and the new baseline (the new database never loaded those deletions, so
`validate` asks PubMed instead), and still writes its manifest.

## The scripts

```text
slurm/
  config.sh            settings shared across steps; every value overridable from the environment
  01-download.sbatch   \
  02-journals.sbatch    |
  03-stage.sbatch       |  one step each. The #SBATCH headers are the only place
  04-load.sbatch        |  an allocation is written down.
  05-export.sbatch      |
  06-validate.sbatch   /
  submit.sh            submits one step, several, or `all` chained with --dependency=afterok
```

Each script `cd`s to `$SLURM_SUBMIT_DIR` and sources `config.sh`, so **submit
from the repository root**. `submit.sh` checks that for you, creates the log
directory (sbatch refuses to start when it is missing, with an error that does
not name the path), and refuses to submit a chain ending in an online `validate`
when `NCBI_EMAIL` is unset — better than discovering it after the load has run.

Override anything for one submission without editing a file:

```bash
SHARDS=32 ./slurm/submit.sh export
DATA_DIR=/scratch/$USER/pubmed ./slurm/submit.sh all
VALIDATE_OFFLINE=1 ./slurm/submit.sh validate
```

Steps remain ordinary scripts: `sbatch slurm/04-load.sbatch` works, and so does
running the `uv run` line inside one directly on an interactive node. One catch
if you bypass `submit.sh`: `#SBATCH --output` is a static directive, so it
cannot follow a `DATA_DIR` you overrode — a bare `sbatch` writes its log under
`data/logs/` whatever `DATA_DIR` says, and fails outright if that directory does
not exist. `submit.sh` passes `--output` on the command line (which overrides
the directive) and creates the directory first, which is why it is the
recommended entry point rather than a convenience.

## Running `stage`: parallel parse to Parquet shards

`stage` parses every downloaded file that `load` has not yet inserted, as many
at once as `STAGE_WORKERS` (the allocation's `--cpus-per-task`), and writes
one directory of Parquet shards per file under `STAGE_DIR` for `04-load.sbatch`
to insert in bulk. It opens the database read-only, only to ask which files
need loading; the workers never touch it. That is the whole reason it is a
separate step: DuckDB has a single writer, so the serial `load` spent a day
parsing files one at a time in the same process that inserted them (#68).

Memory is per worker. On a laptop the parse of a 30,000-article baseline
file peaks at ~1.1 GiB now that it streams the XML (#25; it was 3.7 GiB with
the whole tree), and a worker at ~1.6 GiB with the Arrow tables it writes. On
the cluster the same size of file took a worker to 1.8–2.4 GiB, the top of
that range on a worker's *first* file, so it is not growth across files
(2026nov25, below). Budget 3 GiB per worker: 48G for 16. Each `staged` line
in the log carries its worker's peak RSS, a high-water mark over every file
that worker has parsed, since workers live for the whole run; read the next
run's `--mem` off those, and watch whether a full run's later files climb
above this run's, which had at most two files per worker. Read `--time` off
the progress line's `s/file`, which is per *completed* file across all
workers.

Workers on the cluster slow each other down. With 16 running, each parsed
290–430 articles/s (a 30,000-article file in 70–105 s), against ~2,150
articles/s of CPU on a laptop. That is not the cluster's single-stream
speed: the serial `load` parsed *and* inserted such a file in ~30 s on an
empty database, so 16 at once cost each worker 2–3.5x. Whether that is the
shared filesystem the XML and shards live on, memory bandwidth or
hyperthreaded CPUs has not been measured; fewer workers might lose little.
At this run's rate across the job, ~4,300 articles/s including the idle tail,
the whole corpus (48.3M article versions) is ~3 h on 16 workers; at the
steady-state rate with every worker busy, ~2 h. Either fits the 4 h limit,
but measure it on the first full stage.

The shards are transient: `load` deletes each one as its transaction commits,
then any it had no use for (a file already loaded, or no longer downloaded),
so `STAGE_DIR` holds at most the files staged and not yet loaded (budget
roughly the size of the XML it was cut from until the first run measures it).
`scripts/fresh_database.py` deletes the directory with the database.

A file that fails to stage (a parse error, a worker the OOM killer took)
does not fail the job: `load` parses any file without a shard itself, and
failing here would only make `afterok` cancel it. The `stage` log names the
files, and they cost `load` their serial parse time. The job fails only if
no file stages at all, which means the stage itself is broken.

**Run table.** Locally only so far (2026-10-21, a 12-core laptop, 20
baseline files from `download --limit 20`, the same 20 in both rows):

| Run | Workers | Files | Wall | CPU | Worker peak RSS | Shards on disk |
| --- | --- | --- | --- | --- | --- | --- |
| `stage` | 4 | 20 (574,989 articles) | 1m 20s | 4m 27s | 1.6 GiB | 514 MB (~26 MB/file, XML ~30 MB/file) |
| `load` from those shards | 1 (8 DuckDB threads) | 20 | **5 s** | 14 s | 2.0 GiB | deleted as loaded |
| `load --no-stage`, serial | 1 | 20 | 3m 15s | 3m 14s | 2.7 GiB | |

The two loads gave identical tables, compared with `EXCEPT ALL` both ways
over all 19.25M rows and the registry. The staged insert ran 0.2 s/file in
groups of 10 (`loaded 10 staged file(s): delete 0.01s · insert 1.88s ...`);
the serial run is the parse, at ~10 s/file on a machine also running a
benchmark.

**On the cluster** so far only partial runs, each continuing the previous
build's database with the update files posted since, on a `compute` node with
16 workers: the 2026nov25 build (v1.3, commit `9628791`, `--mem=32G`) and the
2026dec07 and 2026dec16 builds (both `v1.3.0`, `--mem=48G`):

| Run | Workers | Files | Wall | Per worker | Worker peak RSS | Parent peak RSS |
| --- | --- | --- | --- | --- | --- | --- |
| `stage` (2026nov25) | 16 | 26 (537,325 articles) | 2m 04s (4.8 s/file) | 30,000 articles in 70–105 s | 0.4–2.4 GiB (1.8–2.4 for 30,000-article files) | 0.2 GiB |
| `stage` (2026dec07) | 16 | 12 (225,053 articles) | 38 s (3.2 s/file) | 4,555–24,128 articles, all finished in 9–38 s | 0.5–1.6 GiB | 0.2 GiB |
| `stage` (2026dec16) | 16 | 9 (179,975 articles) | 37 s (4.1 s/file) | 11,661–24,638 articles, all finished in 15–37 s | 0.8–1.6 GiB | 0.2 GiB |

No file failed to stage in any of them. The two December builds had fewer
files than workers, so every file ran at once and the wall time is the slowest
file's. A from-scratch run, every worker on a 30,000-article baseline file, is
the measurement still missing (#68).

## Running `load`: how much memory? (`--mem`)

**Short answer: `04-load.sbatch` asks for a generous allocation and caps DuckDB's
buffer pool below it. Measured on two full loads, the process settles at that
cap plus ~5–6 GiB: everything above our own working set is DuckDB's cache, and
it fills whatever it is given.**

The loader holds one file at a time (that file's parsed records + the Arrow
batch), then inserts it and moves on. *Our* footprint does not grow with the
number of files or the size of the database. It used to include the file's
whole lxml tree, which `parse_file` kept alive for nothing (#25): streaming
the file instead took the parse of a 30,000-article baseline file from a
3.66 GiB peak to 1.07 GiB (pubmed26n1333, measured 2026-10-21 and again
2026-11-17), so the "~5–6 GiB on top" below, measured before that change, is
now an overestimate. All three full-load rows in the table predate it.

DuckDB's footprint does grow. It runs in the same process and caches ever more of a growing
database, so its buffer pool is what makes a long load's RSS climb run-long —
until the pool is full, after which RSS is flat:

| Run | `LOAD_MEMORY_LIMIT` | RSS plateau | Peak RSS | Plateau reached |
| --- | --- | --- | --- | --- |
| 2026-08-20 | 32GB | ~35–37 GiB | 38.2 GiB | ~file 1,000 of 1,595 |
| 2026-09-25 | 48GB (the default) | ~51–53 GiB | 53.3 GiB | ~file 1,200 of 1,636 |
| 2026-10-21 | 48GB | ~51–53 GiB | 53.6 GiB | not recorded |

All under `--mem=64G`, all from an empty database. The 16 GB of extra limit
bought 15 GiB of extra peak, so the growing half is DuckDB's pool and it is
bounded by the limit; ours is the ~5–6 GiB on top. The rate did not move
between the two (46.4 vs 47.3 s/file), so neither limit was low enough to spill.

`LOAD_MEMORY_LIMIT` in `slurm/config.sh` caps that pool. DuckDB's default is
already ~76% of `--mem`, and everything else the loader holds counts against
the same `--mem`; how much the cap buys back (for the load, little) is in
[`docs/Memory.md` → "What DuckDB takes from the allocation"](../docs/Memory.md#what-duckdb-takes-from-the-allocation).

The scripts pass it per-invocation (`env PUBMED2DB_DUCKDB_MEMORY_LIMIT=… uv run
…`) rather than exporting it, and that detail matters if you run a step by hand:
it is a group-level setting every subcommand reads, so a shell-wide value
silently caps a later export at the load's much smaller figure.

### Reading the logged numbers

Each file logs both memory figures, and the difference between them is the
point (the seconds before them are the next section's):

```text
INFO pubmed2db.load: loaded pubmed26n1201.xml.gz: 30000 articles, 0 deletions, 0 failed to parse, 0 book record(s) skipped, 0 unrecognized element(s) skipped (parse 2.1s, build 0.9s, delete 0.1s, insert 30.4s, commit 12.0s; RSS 12.4 GiB, peak 42.1 GiB)
```

- **`RSS`** is what the process holds *right now*. It can fall. This is the one
  to watch for genuine growth.
- **`peak`** is `ru_maxrss`, a high-water mark that **only ever rises**. Logged
  once per file it is the maximum over the whole run so far, *not* that file's
  footprint. A climbing `peak` on its own is therefore not evidence of a leak —
  it is what a high-water mark does.

So a run that reaches `peak 42.1 GiB` by file 1201 hit 42 GiB *at some point*;
whether it is still there is what `RSS` tells you.

What a healthy full load looks like, from the 2026-09-25 run: `RSS` climbs
steadily from 2.6 GiB, reaches the limit-plus-~5 GiB plateau around file 1,200,
and holds there (51–53 GiB) for the remaining 400 files, while `peak` sits a
GiB or two above it. That climb is DuckDB filling its buffer pool, and the
plateau is the cap binding. Two things would be worth a look:

- **`RSS` still climbing after the plateau should have arrived**, or above
  `LOAD_MEMORY_LIMIT` + ~8 GiB: the growth is in the memory DuckDB's limit does
  *not* govern: one file's parsed records and its Arrow batch. Neither should
  grow from file to file (since #25 the loader no longer holds each file's
  whole tree), so growth there is a leak worth an issue. Lowering the limit
  will not touch it; it only buys spilling.
- **`s/file` collapsing** at the point `RSS` plateaus: the limit is low enough
  that DuckDB is spilling to `--temp-dir`. Neither 32GB nor 48GB did.

(The 42.1 GiB reading above was the first full load's, taken before DuckDB was
known to read the cgroup and blamed on a node-sized default that did not exist.
The two measured runs explain it: a 64G allocation gives DuckDB a ~48 GiB
default, and 42 GiB by file 1,201 is that pool still filling.)

(`RSS` reads `/proc`, so it shows `n/a` on macOS. That only affects local
development; on the cluster it is always available.)

## Running `load`: how long? (`--time`)

**Short answer: a from-scratch load of the whole corpus is a day, and it gets
slower as the database grows — not because anything is wrong.**

**Measured on full loads from an empty database, `--mem=64G`, one core:**

| Run | Files | Wall time | Average | `LOAD_MEMORY_LIMIT` | Peak RSS |
| --- | --- | --- | --- | --- | --- |
| 2026-08-20 | 1,595 (1,334 baseline + 261 update) | 20h 32m | 46.4 s/file | 32GB | 38.2 GiB |
| 2026-09-25 | 1,636 (1,334 baseline + 302 update) | 21h 29m | 47.3 s/file | 48GB | 53.3 GiB |
| 2026-10-21 | 1,690 (1,334 baseline + 356 update) | 25h 53m | 55.2 s/file | 48GB | 53.6 GiB |

The 2026-10-21 load was the first on data model 1.0 and on pubmed-downloader
0.1.0, and it was 17% slower per file than September's for 3% more files. It
was already slower at the start (~36 s/file over its first 42 files, against
~30 over September's first 200), so the database's size does not explain it
alone. Nothing has been measured to say whether the cause is the new schema,
the new parser or the node. The build that used it, 2026nov08, topped up
with the 31 update files posted since in 41m 02s (79 s/file, the first file
included start-up).

The average hides the shape. By stretch of the 2026-09-25 run (baseline files
are a full 30,000 articles each; update files average ~20,000):

| Files | s/file | Articles/s |
| --- | --- | --- |
| 1–200 | 30 | ~1,000 |
| 200–600 | 35 | ~860 |
| 600–800 | 47 | ~640 |
| 800–1,000 | 56 | ~540 |
| 1,000–1,334 (rest of the baseline) | ~65 | ~460 |
| 1,335–1,636 (update files) | 41–57 | ~380 |

The rate follows the size of the database, not the memory limit: it was already
falling before `RSS` reached its plateau and did not change when it got there,
and the two runs — with different limits — landed within 2% of each other. The
"~5–6 s/file" figure that used to be quoted here came from
`scripts/benchmark_load.py` on a handful of files against a small database,
which is the one regime a corpus load never sees. Overlapping parse with insert
(#26) is where the remaining per-file time is.

Which part of a file's time grows is on its `loaded` line (example in
[Reading the logged numbers](#reading-the-logged-numbers)), at the default log
level. `parse` is reading the XML and `build` is turning it into rows and Arrow
tables: both are Python, and should stay flat. The rest is DuckDB's: `delete` is
the per-file `DELETE ... WHERE source_file = ?` over every versioned table,
`insert` the `INSERT` statements (plus the one-row registry upsert), and
`commit` the `COMMIT`, which is also where DuckDB checkpoints. With `-v` a
`timing` line follows, with the registry apart and the three slowest tables.

The 24h limit that ran the 2026-09-25 load was 90% used, and each month's
update files add ~50 files to the count, so `04-load.sbatch` asked for 36h,
and still does until the first staged run is measured. The serial
2026-10-21 load used 72% of that, and would have overrun the old 24h.

**Where the time goes, measured locally (2026-10-21).** The serial loader's
phases were timed separately (`loaded` lines carry each phase's seconds;
`DEBUG` lines break the insert down by table) while
`scripts/benchmark_load.py --synthetic 400` grew a database to 26 GB on a
laptop SSD by reloading five real baseline files under made-up names:

| Database | delete | insert | commit | DuckDB total | per file |
| --- | --- | --- | --- | --- | --- |
| empty | 0.00 s | 0.45 s | 0.10 s | 0.55 s | + ~7 s parse |
| 6.7 GB | 0.03 s | 0.43 s | 0.39 s | 0.85 s | |
| 13 GB | 0.05 s | 0.39 s | 0.38 s | 0.82 s | |
| 26 GB | 0.09 s | 0.44 s | 0.38 s | 0.91 s | |

So DuckDB's own work on a 30,000-article file is under a second and barely
grows: the per-file `DELETE ... WHERE source_file = ?` is pruned by zone maps
(0.14 s on the 76 GB 2026-09-25 database's 379M-row `mesh_heading`), and the
commit, where DuckDB checkpoints, plateaus. The same run with each candidate
setting, as the mean per file over the 400 synthetic files:

| Setting | delete | insert | commit | DuckDB per file | final file |
| --- | --- | --- | --- | --- | --- |
| defaults | 0.05 s | 0.47 s | 0.43 s | 0.95 s | 26.3 GiB |
| `--checkpoint-threshold 4GB` | 0.05 s | 0.25 s | 0.10 s | **0.40 s** | 23.9 GiB |
| `--files-per-txn 20` | 0.07 s | 0.37 s | 0.06 s | 0.49 s | 26.2 GiB |
| `--no-preserve-insertion-order` | 0.05 s | 0.27 s | 0.45 s | 0.78 s | 26.3 GiB |
| `--skip-delete` | 0 | 0.26 s | 0.44 s | 0.69 s | 26.3 GiB |

The last column is the main database file alone, without the `.wal` beside
it, which the benchmark has since started counting: under the 4GB threshold up
to that much more can sit in the WAL, so that row's smaller file is not a
measured saving.

Two of those are now in the code: the load sets the checkpoint threshold
(`LOAD_CHECKPOINT_THRESHOLD`, below), and a file the registry has never
loaded skips its DELETEs, since having deleted in a transaction makes the
inserts after it slower and a fresh load has nothing to delete (which retired
`--skip-delete`: a synthetic file now skips them without it). Groups of
files per transaction are what the staged load does anyway. The cluster's 30 s/file on an
empty database and ~65 s at the end of the baseline are therefore its
environment, not the insert. That is also why the parse was moved out rather
than the insert tuned: with the insert this cheap, parallelizing the parse and
committing fewer, larger transactions is what is left.

**On the cluster, at full corpus size (2026nov25).** The first staged load
on the cluster bore that out. It continued the 2026nov08 database (48.3M
article versions, 41.5M latest documents once loaded) with the 26 update files
posted since, all in one group:

| Build | Files | How | Load wall | Per file | Peak RSS |
| --- | --- | --- | --- | --- | --- |
| 2026nov08 (v1.2) | 31 (n1691–n1721) | serial, parse included | 41m 02s | 79 s (first file 6.6 min) | 13.1 GiB |
| 2026nov25 (v1.3) | 26 (n1722–n1747) | staged, one group | **16 s**, after a 2m 04s `stage` | 0.6 s | 2.2 GiB |
| 2026dec07 (`v1.3.0`) | 12 (n1748–n1759) | staged, one group | 9 s, after a 38 s `stage` | 0.8 s | 1.2 GiB |
| 2026dec16 (`v1.3.0`) | 9 (n1760–n1768) | staged, one group | 5 s, after a 37 s `stage` | 0.6 s | 1.2 GiB |

```text
loaded 26 staged file(s): delete 0.01s · insert 15.16s (abstract_text 2.89, article 2.15, mesh_qualifier 1.88) · registry 0.16s · commit 0.68s
loaded 12 staged file(s): delete 0.00s · insert 7.95s (abstract_text 1.50, article 0.97, mesh_heading 0.94) · registry 0.08s · commit 1.36s
```

So DuckDB's cost on the cluster, in one group at full size, was 0.6 s/file,
close to the laptop's 0.4 s. What grew in the serial loader, from 30 to
~65 s/file, was not the parse, which does not depend on the database's size.
The leading candidate is its transaction per file, which checkpointed on
every file at DuckDB's default threshold, where the staged load commits once
a group with a 4GB threshold. This run cannot separate the two; a
`load --no-stage` of a few files at full size, with its per-phase `loaded`
lines, would. `delete` is near
zero because none of the 26 files had been loaded before. v1.2's 6.6-minute
first file did not recur in either step: `stage`'s first file finished in
8.6 s and `load`'s one group in 16 s.

`load --no-preserve-insertion-order` saved ~0.2 s/file of insert locally; at
0.6 s/file all told, that is a few minutes of a full load, not worth a
measured reload.

Since v1.3 `load` inserts staged files `LOAD_FILES_PER_TXN` (50) per
transaction, and its progress line counts staged files; the rate to size the
next `--time` from is that line's `s/file`. Don't guess the next run's limit —
the progress line reports the rate and the elapsed time to date, which is
exactly what scales:

```text
INFO pubmed2db.load: progress: 1000/1636 files this run, 636 remaining · 40.4 s/file · elapsed 11h 13m · ~7h 08m to go
```

Multiply the *late-run* `s/file` (~65 for a baseline file) by the total file
count for the next `--time`, and compare `elapsed` against what you asked for.
A rate far above that, or one that collapses at a fixed point, means DuckDB is
spilling (see `--temp-dir`) or the memory limit is so low that it thrashes. A
killed load resumes from the last completed file, so running over costs a
resubmit, not the work.

## Monitoring memory and runtime

Three independent ways, in rough order of convenience:

1. **The progress log lines** — per file for `load` (current RSS, high-water
   peak, rate, elapsed and ETA), once a minute with an ETA for the JSON export.
   The simplest in-process signal,
   no Slurm tooling needed, and the only one of the three available on the cluster.
   Every step's log also opens with what it ran with. First comes a block from
   `config.sh`'s `log_run_settings`: `git describe` of the checkout, the Slurm
   job and allocation, and each setting after overrides (never the NCBI
   credentials). Then each command logs one
   `DuckDB <version>: memory_limit=…, threads=…, temp_directory=…` line, giving
   the values DuckDB actually uses. The download, journals and validate steps
   pass no limit, so their lines are the cgroup-derived defaults. That is the
   probe [`docs/Memory.md`](../docs/Memory.md#what-duckdb-takes-from-the-allocation)
   asks to re-take, taken on every run. `submit.sh` appends
   one line per job it submits to `data/logs/submit.log`: the time, the
   commit, the command as typed and the job id. That is the one thing no step
   log sees.

2. **`sstat` while it runs** / **`sacct` after** — live or historical MaxRSS:

   ```bash
   sstat -j <jobid> --format=JobID,MaxRSS,MaxVMSize        # running job
   sacct -j <jobid> --format=JobID,JobName,MaxRSS,Elapsed,State,ReqMem  # finished
   ```

3. **`/usr/bin/time -v`** (what Babel does) — captures `Maximum resident set
   size` and wall time to stderr, independent of Slurm accounting:

   ```bash
   # Wrap the `uv run` line inside the relevant sbatch script, or interactively:
   srun --mem=... /usr/bin/time -v uv run pubmed2db load
   ```

> **Note:** `seff` is **not installed on the cluster**, and `sacct`'s
> `MaxRSS`/`MaxVMSize` came back empty for the export job 145739: the cluster
> does not appear to gather per-job memory figures, so use the logged numbers.
> Long interactive runs are easiest inside `screen` with a log:
> `screen -L -Logfile data/logs/$(date +%Y%b%d).log`.

## Running `export`

**Short answer: `./slurm/submit.sh export`, as its own job. Memory is the
constraint here, not time — the JSON export is fast.**

Unlike the load, export is a *whole-corpus* operation, so its memory scales with
the size of the database rather than with the largest input file:

- `export_json` first materializes `latest_article` into a temp table
  (`_latest_snapshot`) — a window function over the entire `article` table.
- The export query then joins that against a `string_agg` of every abstract.

Neither step can be done a file at a time, which is why the numbers are an order
of magnitude above the loader's.

**Observed on full JSON exports of the whole corpus, under `--mem=256G` unless
noted:**

| Run | Documents | Shards | `EXPORT_MEMORY_LIMIT` | Peak RSS | Wall time |
| --- | --- | --- | --- | --- | --- |
| Earlier | — | 16 | default | 199.6 GiB | "a few hours" (before progress logging; never timed) |
| 2026-07-30 | 40,901,984 | 16 | default | 201.1 GiB | 23m 13s, ≈30k documents/s |
| 2026-08-05 | 40,923,261 | 16 | default | 201.0 GiB | 18m 06s, ≈38k documents/s |
| 2026-08-21 | 40,990,218 | 8, gzip | 160GB | **153.3 GiB** | **12m 03s**, ≈57k documents/s |
| 2026-09-26 | 41,153,516 | 8, gzip | 200GB | 191.9 GiB | 13m 14s, ≈52k documents/s |
| 2026-10-22, `--mem=192G` | 41,271,245 | 8, gzip | 160GB | failed: 152.2 GiB, then refused at 68.1 GiB | 6m 41s (refused; see below) |
| 2026-11-09 | 41,371,020 | 8, gzip | 160GB | failed: 154.3 GiB, then refused at 67.9 GiB | 6m 03s (same) |
| 2026-11-09, allocator held | 41,371,020 | 8, gzip | 160GB | 205.1 GiB | 15m 00s, ≈46k documents/s |
| 2026-11-25 (2026nov25), allocator held | 41,454,204 | 8, gzip | 160GB | 204.4 GiB | 15m 41s, ≈44k documents/s |
| 2026-11-26, DuckDB's half of the hold only (#80) | 41,454,204 | 8, gzip | 160GB | failed: 155.6 GiB, then refused at 53.7 GiB | ~5m 10s (same) |
| 2026-12-08 (2026dec07), allocator held | 41,516,744 | 8, gzip | 160GB | 204.9 GiB | 16m 10s, ≈43k documents/s |
| 2026-12-16 (2026dec16), allocator held | 41,564,916 | 8, gzip | 160GB | 205.7 GiB | 16m 03s, ≈43k documents/s |

The first three predate the `COPY`-based writer (see "What changed" below); the
rest are it. Read the pair together: DuckDB's peak tracks the buffer-pool
limit it is given, not what the query needs — 40 GB more limit bought 38 GiB
more peak and a slightly *slower* run — so `config.sh` now sets `160GB`, the
lower of the two measured values. `--mem=256G` is the allocation both ran
under, and the one `05-export.sbatch` asks for again. The first two v1.2-branch
runs, at 192G and at 256G, failed on a refused allocation that a headroom
calculation does not cover. The third held freed memory instead of returning
it and finished, but its peak sits ~55 GiB above the buffer limit, so it needs
the 256G. Why it holds memory, and what would let it stop (#80), is in
[`docs/Memory.md` → "A refused allocation"](../docs/Memory.md#a-refused-allocation-bad-allocation).

For the record, the 2026-08-05 run on the cluster was submitted as `srun --mem=256G
--cpus-per-task=8 --time=02:00:00` (12:14:50 started, 12:32:56 finished) — kept
here as the provenance of the numbers above, not as a command to copy;
`05-export.sbatch` is what to run. The 2026-08-21 and 2026-09-26 runs were
`./slurm/submit.sh all`, the first with `EXPORT_MEMORY_LIMIT=160GB` set by hand.

Time is the cheap dimension: `05-export.sbatch` asks for an hour against a
measured 12–16 minutes. Expect the first ~5 minutes to log `0.0 GiB across 0
shard(s)` while RSS climbs. That is the `COPY`'s join and `string_agg`
materializing before the first shard opens, not the `_latest_snapshot` window:
job 155264 built the snapshot and counted it in 17 seconds (the `starting JSON
export` line's timestamp, against the heartbeat's elapsed time).

### What changed (and what to record next run)

The export used to serialize every document in a single Python loop and sort the
whole corpus by PMID first. Both are gone: DuckDB now writes the NDJSON itself
(`COPY ... FORMAT JSON`, one file per writer thread) and the query has no
`ORDER BY`. On a 2M-document copy of the database, same machine, same query:

| | Wall time | Rate |
| --- | --- | --- |
| Python loop + `ORDER BY` | 112.9s | 17.7k docs/s |
| `COPY`, no sort | **35.5s** | **56.2k docs/s** |

Both wrote byte-identical record sets (2M rows, `EXCEPT` in both directions
returns nothing). On the cluster the rewrite came out at 12–13 minutes for the
whole corpus against 18–23 before (table above), and the peak moved from a
fixed ~201 GiB to whatever the buffer-pool limit allows — which is what let
`EXPORT_MEMORY_LIMIT` be lowered. Whether `--mem` itself can come down is
still open (#42).

Because the whole export is one statement, there are no per-batch progress
lines any more; a heartbeat logs output size and current RSS once a minute
instead, and `-v` additionally enables DuckDB's own progress bar. From the
2026-09-26 run:

```text
INFO pubmed2db.export: starting JSON export: 41153516 document(s) to at most 8 shard(s) in data/json (gzip)
INFO pubmed2db.export: writing: 0.0 GiB across 0 shard(s) · 0 MiB/s · elapsed 4m 21s · RSS 157.0 GiB
INFO pubmed2db.export: writing: 8.8 GiB across 8 shard(s) · 16 MiB/s · elapsed 9m 27s · RSS 144.4 GiB
INFO pubmed2db.export: exported 41153516 documents to 8 shard(s) in data/json in 13m 14s (peak RSS 191.9 GiB)
```

Notes on the knobs:

- **`--shards N` is a maximum, and it *is* the write parallelism.** DuckDB
  writes one file per writer thread, so `--shards` caps the thread count for
  that statement; a run can produce fewer files than asked for, never more.
  Match it to `--cpus-per-task` rather than to the ingest's ideal file count —
  the two are the same number now, and `config.sh` derives `SHARDS` from
  `SLURM_CPUS_PER_TASK` so they stay matched without anyone remembering to.
  Setting it by hand still wins, but note what it costs: `export_json` runs
  `SET threads = $SHARDS` for the statement, so a `SHARDS` above the allocation
  oversubscribes the step that gets OOM-killed, and one set deliberately below
  it is also the only way `--shards` interacts with a group-level `--threads` —
  the `SET` overrides it for the duration of the COPY.
- **`--sample-size` is per shard, so `06-validate.sbatch` derives it from a
  target total.** `validate` samples that many records from *each* shard, and
  since the export writes one shard per writer thread the shard count follows
  `--cpus-per-task`. Left alone, halving the export's allocation would halve how
  many records the next `validate` compares against Entrez without either flag
  changing. The script divides `VALIDATE_SAMPLE_TOTAL` (240 by default, what the
  pre-2026 runs sampled as 15 × 16) by the shards actually on disk, so runs stay
  comparable across allocations; set it empty to pass nothing and take the CLI's
  own per-shard default. The report still says what a run checked —
  `(240 records sampled: 30/shard x 8 shards, seed 0)` — and that line, not the
  flag, is the one to read.
- **Shards are gzipped by default.** `--gzip` is on unless you pass
  `--no-gzip`; compression happens as each shard is written (no separate
  re-read pass) and costs CPU rather than memory. A full corpus lands at
  roughly 12 GiB rather than 52, which is the same reduction in what the next
  `validate` has to read back — and `validate` needs no flag to read it.
- **CPUs now help the writing too.** DuckDB parallelizes the snapshot, the
  `string_agg` and — since the `COPY` rewrite — the JSON serialization across
  cores, which is where the 3x came from. `--cpus-per-task 8` is what the
  measured runs used; more cores should now buy more throughput rather than
  idling behind a single Python thread. Those runs did *not* pass `--threads`
  and did not need to: DuckDB reads the cgroup, so the pool was already the 8
  CPUs asked for. Treat `--threads` as a way to run below your allocation on a
  busy node, not as something the export needs.
- **Run `export` in a separate `srun` from `load`.** `update` deliberately does
  not chain into it, and sizing one job for both means paying the export's memory
  for the load's several hours.
- **Grab the memory before the run, not during.** Slurm will not grow `--mem`
  mid-job, so an under-requested export gets OOM-killed partway through with
  nothing to show for it.

## Running `validate`

**Short answer: `./slurm/submit.sh validate`, as its own job right after the
export, on a node that can reach the internet. Its allocation is a small
fraction of the export's — `validate` never touches `latest_article`.**

```bash
export NCBI_EMAIL=you@example.org     # NCBI_API_KEY too, if you have one
./slurm/submit.sh validate
```

`06-validate.sbatch` handles the manifest bookkeeping that
`drops_since_previous` needs: it writes this run's PMID set to
`data/manifests/pmids-<today>.txt.gz` and passes the newest *earlier* manifest as
`--previous-manifest`. The first run after adopting this reports `skip` — it has
nothing to compare against yet — and the run after it is the first that can
actually catch a silent drop (#32).

Two details are load-bearing, and both were bugs before they were features.
Today's manifest is excluded from the `--previous-manifest` search **by base
name**, not by comparing paths as strings: `MANIFEST_DIR` is overridable, and a
trailing slash on it makes `data/manifests//pmids-…` and `data/manifests/pmids-…`
the same file but never string-equal — enough to make a same-day re-run diff
against itself and report zero drops. And `validate` skips the manifest write
entirely when the run status is `fail`: a truncated or half-written export
yields a short PMID set, and adopting that as the baseline makes the *next* run
report the recovered corpus as "N added" while the real drops go unnoticed. A
`warn` run still writes one, because the usual warning is "Entrez was
unreachable", which says nothing about the PMID set the shard read built.

**The script also moves the report.** `validate` on its own writes
`validation_report.json` into the export directory; `06-validate.sbatch` passes
`--out data/manifests/validation_report-<today>.json` instead, so it lands beside
the manifest it belongs with. Same reasoning as the manifest: the next `export`
republishes the export directory, so a report left there would outlive the
corpus it describes while still looking current — and one fixed name would be
overwritten by the next run, leaving nothing to pass as `--previous-report`.
Running `validate` by hand keeps the default location.

**And feeds the newest earlier one back**, by the same rule the manifest uses:
archiving dated reports while never passing one back would leave the
`vs-previous` coverage check reporting `skip` on every run this script launches,
however many had piled up. Unlike the manifest, a *failed* run's report is still
eligible — `vs-previous` compares coverage percentages rather than absolute
counts, so a short export surfaces as a drift warning on the next run rather
than as a silent pass, and the dated report it came from is right there to
check.

**The API key is handed over as an environment variable, never as `--api-key`.**
`argv` is world-readable through `ps` on a shared node, and the CLI's option
already declares `envvar="NCBI_API_KEY"`, so the two are equivalent to `click`
and only one of them leaks. It is exported only when non-empty: exported empty,
`click` sees `""` — a key that is present but blank — instead of nothing at all.
`NCBI_EMAIL` stays an explicit flag; it is contact details, not a credential.

Set `VALIDATE_OFFLINE=1` for a node without egress, and `VALIDATE_FAIL_ON_WARN=1`
to make warnings non-zero too — but not on a corpus run expecting a clean pass.
The `month-format` check warns there by design: `pub_month` passes PubMed's
odder `MedlineDate` shapes through verbatim, so a correct corpus export reports
`WARN`, not `PASS`. Expect about **0.5% of records**: 221,000 of 41,371,020 on
2026-11-09, and 220,122 of 41,153,516 when the 2026-09-26 database was
recounted with the export's own `pub_month`. A sample of two recent files had
suggested ~0.02%, but older records carry far more `MedlineDate`s. In the
September recount, the shapes were a day range (`"Dec 23-30"`, 38%), a spaced
range (`"Nov - Dec"`, 21%), a range with a day (`"Jul-Aug 01"`, 13%), a slash
range (`"Nov/Dec"`, 13%), a range across months with days (`"Jan 29-Feb 4"`)
and the cross-year `"Dec-1999 Jan"` (2%). A count far from 0.5% is the thing
to look into. See #43.

It reads the *export*, not the database: every line of every shard is
`json.loads`-ed once (gzipped shards are decompressed on the fly), and the only
thing held for the whole run is a Python set of every exported PMID. The DuckDB
connection is opened only if the database exists and has articles, and is used
for counts and a `deleted_pmid` sample, so the group-level `--memory-limit`
matters far less here than it does for `load`.

**Measured on full-corpus runs:**

| Run | Records | Shards | Wall time | Peak RSS |
| --- | --- | --- | --- | --- |
| earlier (no API key) | 40,901,984 | 16 | 10m 51s | 5.2 GiB |
| 2026-08-05 (API key) | 40,923,261 | 16, 52.0 GiB | **7m 57s** | **5.182 GiB** |
| 2026-08-21 (API key) | 40,990,218 | 8 gzip, 15.4 GiB | 25m 47s | 5.184 GiB |
| 2026-09-26 (API key, `--previous-manifest`) | 41,153,516 | 8 gzip, 15.7 GiB | 28m 37s | 8.802 GiB |
| 2026-11-09 (API key, no previous manifest found) | 41,371,020 | 8 gzip, 15.9 GiB | 30m 10s | 5.249 GiB |
| 2026-11-09 re-run (API key, `--previous-manifest`) | 41,371,020 | 8 gzip, 15.9 GiB | 30m 42s | 8.925 GiB |
| 2026-11-26, 2026nov25 (API key, `--previous-manifest`) | 41,454,204 | 8 gzip, 15.9 GiB | 31m 52s | 8.5 GiB |
| 2026-12-08, 2026dec07 (API key, `--previous-manifest`) | 41,516,744 | 8 gzip, 15.9 GiB | 31m 47s | 8.5 GiB |
| 2026-12-16, 2026dec16 (API key, `--previous-manifest`) | 41,564,916 | 8 gzip, 16.0 GiB | 31m 29s | 8.7 GiB |

The script's allocation is roughly 2× the larger peak, which is the margin to
keep when passing `--previous-manifest`: that manifest is read into a second
PMID set of comparable size, and it is what took the 2026-09-26 run from 5.2 to
8.8 GiB. The two 2026-11-09 runs, on the same export without and then with a
previous manifest, measured it directly: 5.2 GiB, then 8.9. Both figures are
in every report (`duration`, `peak_rss_gib`) — size the next run from those,
not from this note. (The 2026-08-05 run was submitted
with `--mem=256G --time=06:00:00`, copied from the export. It used 2% of that
memory and 2% of the time; there is no reason to hold a big node for this job.)

Nearly all of it is one thing: **the shard read** — 7m 38s of the 7m 57s on
16 uncompressed shards, 26m 26s of the 28m 37s on 8 gzipped ones. Every Entrez
check together takes ~20 seconds. The read is a single-threaded `json.loads`
per line — 89k records/s uncompressed, ~26k records/s through gzip — so if this
job ever needs to be faster, that pass is the only place worth touching
(issue #13). The gzip default (~4× smaller shards) is paid for here, at ~3.5×
the read time.

The log tells you the same while it runs. The start line confirms what was picked
up before any of the slow work (the key itself is never logged, here or in the
report), the shard read reports progress once a minute, and each phase after it
is announced — which is what distinguishes "still reading shards" from "hung on
an NCBI call", since only the first is local:

```text
INFO pubmed2db.validate: starting validation: 16 shard(s) in data/json, 52.0 GiB · database available · online with an NCBI API key (10 req/s)
INFO pubmed2db.validate: reading shards (structure check)...
INFO pubmed2db.validate: progress: 21,667,845 record(s), shard 9/16, 52.2% of 52.0 GiB read · elapsed 4m 00s · RSS 1.7 GiB · ~3m 39s remaining
INFO pubmed2db.validate: read 40,923,261 record(s) in 7m 38s (peak RSS 4.3 GiB)
INFO pubmed2db.validate: checking coverage...
INFO pubmed2db.validate: validation finished in 7m 57s (peak RSS 5.2 GiB)
```

(That run's RSS climbed 0.5 → 2.2 GiB while the peak reached 4.3: the gap is the
PMID set reallocating as it doubles, not a second copy of anything.)

(Progress is measured in bytes of shard consumed, not records: the record count
is what that pass is computing. So the percentage tracks the compressed size on
disk, and it works for a single-shard export as well as sixteen.)

Notes on running it under Slurm specifically:

- **The online checks need outbound HTTPS to `eutils.ncbi.nlm.nih.gov`.** If the
  compute node has no egress, the coverage/field/deletion checks fail rather than
  quietly skipping. Run `--offline` on the node (structure + DB checks only, and
  a truthful `skipped_checks` list), then re-run online where there is egress.
- **Set `NCBI_EMAIL`, and `NCBI_API_KEY` if you have one.** Requests are
  self-throttled to 3/s without a key, 10/s with one; the sample is small
  (`--sample-size` is **per shard**, so a 16-shard export at the default samples
  240 records) so this is minutes, not hours, but a shared cluster
  IP is exactly the case NCBI blocks for anonymous hammering.
- **Exit status is the gate**: `0` pass, `1` errors, `2` for warnings under
  `--fail-on-warn`. A batch script with `set -e` therefore stops on a bad export
  instead of publishing it.
- **Keep the manifest between runs, and date-stamp it outside the export
  directory.** `--manifest` writes a sorted gzipped PMID list; passing it to the
  next run as `--previous-manifest` (along with `--previous-report`) is what
  catches an export that has the same record count but silently lost records.
  Write it to `data/manifests/pmids-<date>.txt.gz`, **not** into `data/json/`,
  for two reasons. One name for every run means the flags collide — the obvious
  next invocation passes the same path as both `--previous-manifest` and
  `--manifest`, so the run overwrites the very file it just diffed against, and
  you can never compare run N against run N+2. And a manifest inside the export
  directory describes data that gets republished under it: the next `export`
  rewrites the shards in place, leaving a manifest that still looks current but
  now describes the previous corpus. (It does *survive* — the export's stale
  sweep only globs `pubmed_metadata_*.ndjson*` — which is the trap, not the
  reassurance.) `validate` creates the parent directory itself, so the path
  needs no setup.

## DuckDB tuning: `--threads`, `--memory-limit`, `--temp-dir` and `--checkpoint-threshold`

All four are **group-level** options, so they go before the subcommand, and all
four also read an environment variable — usually the easier form in a batch
script:

```bash
# No PUBMED2DB_THREADS here on purpose: DuckDB already takes the pool size from
# --cpus-per-task, so exporting SLURM_CPUS_PER_TASK by hand sets it to what it
# would have been anyway. See below.
export PUBMED2DB_DUCKDB_MEMORY_LIMIT="$EXPORT_MEMORY_LIMIT"   # see slurm/config.sh
export PUBMED2DB_DUCKDB_TEMP_DIR=/local/scratch/duckdb_tmp

# Equivalently, explicit flags (note: before the subcommand):
uv run pubmed2db --memory-limit "$EXPORT_MEMORY_LIMIT" \
  --temp-dir /local/scratch/duckdb_tmp export ...
```

The sbatch scripts already do this — `EXPORT_MEMORY_LIMIT`, `LOAD_MEMORY_LIMIT`,
`LOAD_CHECKPOINT_THRESHOLD` and `DUCKDB_TEMP_DIR` in `slurm/config.sh` are
where to change it. The forms above are for running a step by hand.

**`--checkpoint-threshold`** is the WAL size at which a COMMIT also
checkpoints. DuckDB's default is 16 MiB, which every PubMed file exceeds, so
the serial loader checkpointed on every file's COMMIT. Measured locally with
`scripts/benchmark_load.py --synthetic 400` while the database grew to 26 GB,
`4GB` took DuckDB's per-file cost from ~0.9 s to ~0.3 s (insert 0.43 → 0.23 s,
commit 0.39 → 0.06 s), which is why `04-load.sbatch` passes
`LOAD_CHECKPOINT_THRESHOLD=4GB`. The price is a WAL that can reach that size
before it is folded into the database file, replayed on the next open after a
crash. Only the load sets it; the export writes nothing.

**DuckDB reads your allocation, not the node.** Both of its sized defaults come
from the Slurm cgroup, measured on duckdb 1.5.4 and 1.5.5: `threads` from the CPU quota
(2 under `--cpus-per-task=2`, on a node whose `os.cpu_count()` is 64) and
`memory_limit` from the memory quota (~76% of `--mem`). Neither flag below is
rescuing DuckDB from a node-sized default — that was this repo's belief twice
over, and both halves of it were wrong (#36, #38).

**`--threads`** caps DuckDB's thread pool, and on Slurm you almost never need
it: the pool is already `--cpus-per-task`. Note DuckDB is reading the cgroup's
CPU quota, not a CPU affinity mask — affinity in the measured run was the full
64. Reach for `--threads` to run *below* your allocation (leaving a busy node
headroom), not to stop an oversubscription that does not happen.

**`--memory-limit`** caps the buffer pool. Left alone DuckDB takes ~76% of
`--mem`, which is the right shape but leaves only the remaining quarter for
lxml, the parsed records and the Arrow batch — all of which count against the
same `--mem`. Set it a comfortable margin below the allocation to widen that
headroom; `LOAD_MEMORY_LIMIT` and `EXPORT_MEMORY_LIMIT` in `slurm/config.sh`
carry the current values, both measured on full runs (see "Running `load`: how
much memory?" and "Running `export`"). Setting it *too* low is not free
either — DuckDB will spill to `--temp-dir` instead of caching, which shows up as
a collapsed s/file rate.

**`--temp-dir`** is where DuckDB spills when a query exceeds its memory budget.
The loader inserts file-by-file so it should never need to, but the `export`
queries above are exactly the case that can. Point it at fast local scratch
rather than the (probably networked) database directory. (Babel exposes the same
knob as `BABEL_DUCKDB_TEMP_DIR`.)

## Performance note

The load used to take ~20 min/file because rows were inserted one at a time via
`executemany` (~2.5k rows/s). They are now batched into Arrow tables and inserted
columnar (~200k+ rows/s), a ~25–90× speedup on the insert step. To re-measure on
any file:

```bash
uv run python scripts/benchmark_load.py data/pubmed/baseline/pubmed26nNNNN.xml.gz
```
