# Run checklist

What to do before and after a pipeline run on the cluster, in order. Each item
links to the section that explains it, so the reasons are kept in one place.

**Leave the boxes here blank, and copy both lists into the pull request that
records the run:** the release PR for a release build, or, for a
[build between releases](./Releases.md#data-builds-between-releases), the PR
that adds the run to `slurm/README.md`'s tables. A run started on one computer
can then be finished from another. A release has more steps than these;
[Releases.md](./Releases.md#steps) has the rest.

## Before the run

- [ ] **The previous build is archived and published**, its database included if that is to be published: the next `download` and `load` change it ([README](../README.md#before-a-new-run-on-the-same-database)).
- [ ] **NCBI has not posted a new baseline year.** If [its listing](https://ftp.ncbi.nlm.nih.gov/pubmed/baseline/) has one, start from a [fresh database](../README.md#before-a-new-run-on-a-fresh-database) instead.
- [ ] **The checkout is the code you mean to run, with nothing uncommitted:** the latest version tag of the line the database is on for a build between releases, the release branch for a release. `git describe --always --dirty --match 'v*'` must not end in `-dirty`.
- [ ] **The database is on the data model this code writes**, or this run is meant to upgrade it, which is one-way ([how to read its version](./Releases.md#patch-releases)).
- [ ] **No other job is using the database** (`squeue -u "$USER"`).
- [ ] **`./slurm/submit.sh --dry-run all` prints the six jobs.** It stops if `NCBI_EMAIL` is unset or the last export is still in `data/json`. Then run `./slurm/submit.sh all`.

## After the run

- [ ] **All six steps finished, and `validate` ends with `0 error(s)`.** These warnings are expected:
  - `month-format`, on about [0.5% of records](../slurm/README.md#running-validate);
  - `deleted-gone`, when PubMed has not caught up with a deletion in the newest file. Look the PMID up again some hours later (the report has it under `checks.deletions.still_live`). In the 2026dec16 run PubMed still served 43136847 two hours after the file deleting it was posted, and had dropped it by that evening;
  - `drops_retired_upstream`, on the first run after a [fresh database](../README.md#before-a-new-run-on-a-fresh-database).
- [ ] **The `journals` log does not say `serial catalog unavailable`.**
- [ ] **Archive the build, from `main`:** `git switch main && git pull`, then `uv run python scripts/archive_build.py` ([why from `main`](./Releases.md#data-builds-between-releases)).
- [ ] **Copy the build to stars** with the `rsync` line the script prints, and run `sha256sum -c SHA256SUMS` in the copy.
- [ ] **Copy the database too, if the last published copy is about a month old**, with the script's second `rsync` line. Then update [which builds have one](./data-model/README.md#what-pubmed2db-produces).
- [ ] **Cut and copy the public build**, without abstracts: `uv run python scripts/public_build.py data/builds/<build>`, then the `rsync` line it prints. Babel reads this copy.
- [ ] **Tag the build only if the script says to** ([Releases.md](./Releases.md#data-builds-between-releases)).
- [ ] **Add the run's timings and peaks** to the run tables in [`slurm/README.md`](../slurm/README.md).
- [ ] **Say where the build came from:** in the release PR, or, for a build between releases, in the GitHub release notes of the version it ran from.
- [ ] **Put the cluster's checkout back on the code the next run uses.** A `download` or `load` from a `main` with a newer data model would upgrade the database.
