# Releasing pubmed2db

Every release pairs a **code version** (`v1.1.0`) with the **data build** it
produced (`2026sep26`). Feature PRs merge into `main` as each is reviewed, so
`main` collects what the next release will carry. The release branch is cut
from `main` and is where the code and the build meet: the cluster runs from it,
the bugs that run turns up are fixed in PRs against it, and both the data-build
tag and the version tag are cut from it. The release PR then merges it into
`main`.

## Names

| Thing | Form | Example |
| --- | --- | --- |
| Milestone | `pubmed2db v<version>`, due on the planned build date | "pubmed2db v1.1" |
| Release branch | `pubmed2db-v<version>`; for a patch release, re-created from that line's latest version tag ([Patch releases](#patch-releases)) | `pubmed2db-v1.1` |
| Release PR | `pubmed2db v<version>`, against `main`; `pubmed2db v<version>: <what it changes>` once the release branch carries changes of its own ([step 3](#3-build-on-the-cluster-from-the-release-branch)) | "pubmed2db v1.1"; "pubmed2db v1.2: hold freed memory so the export finishes on the cluster, and log what explains a refused allocation" |
| Data-build tag | the UTC date NCBI posted the last file the build loaded, its cutoff ([step 4](#4-archive-publish-and-tag-the-data-build)); unknown until the download, so write `2026sepNN` in anything drafted before the run. Not made for a build run from a version tag ([Data builds between releases](#data-builds-between-releases)) | `2026sep24` |
| Version tag and GitHub release | `v<version>.<patch>` / "pubmed2db v<version>.<patch>" | `v1.1.0` |

**Two version numbers, for two audiences.** The code version says how the *code* changed; the data model version says how *consumers* are affected. They move independently: a big code release can leave the data model alone, and a one-line fix can bump it.

**Code versions** (`vX.Y.Z`, the release tags). Tags always carry all three components (`v1.1.0`, not `v1.1`), the same form as `pyproject.toml`'s `version`, while the milestone, release branch and release PR name only the first two. `v1.0` predates this and keeps its name.

- **X** for a rewrite: a new language, framework or code organization.
- **Y** for a release with substantial changes or improvements. This is the usual release, one per milestone (`v1.1.0`, `v1.2.0`).
- **Z** for smaller improvements and fixes (`v1.1.1`), cut as [Patch releases](#patch-releases) describes. A Z release can still change output values, since a value fix never moves the data model version; its release notes say which values change and whether an existing database needs a reload, the same as a Y release's.

**The data model version** (`datamodel.DATA_MODEL_VERSION`, currently 1.1.0) is what consumers pin. It is standard semantic versioning, defined in [`docs/data-model/README.md`](./data-model/README.md#versioning-and-stability):

- **minor:** only additions, including a guarantee that leaves every old reading correct;
- **major:** anything renamed, removed, or changed in meaning so that an old reading is now wrong, however mildly;
- **patch:** not used. The version describes how to read the outputs, not what they contain, so a fix that changes values without changing how to read them is a code change, listed in the release notes with whether a database needs a reload.

A version's contract is settled when the release that first ships it is tagged. Before that it can still change without a bump, but only where no data build already tagged under it is affected: 1.0.0 lost the Parquet export before `v1.2.0` because `2026nov08`, the only 1.0.0 build tagged by then, had written no Parquet. Once the release is tagged, every change goes through the rules above.

A major bump is often breaking for one output and harmless for another (1.0.0 renamed and reshaped the database's tables, while the NDJSON changed only its PMC prefix). So rather than a separate level for "breaks some consumers", every bump gets an entry in [the data model changelog](./data-model/Changelog.md) saying, output by output, what a consumer must do. A test fails until the entry exists. A release that changes the data model says so in its release PR and GitHub release notes, and links that entry.

## Steps

### 1. Plan

- Open a milestone named for the version, with the planned build date as its due date. It is named for the version, not the date, so a build that slips does not leave it misnamed; the data-build tag records the actual date.
- Put the build's issues and PRs on it. An item the run only has to *observe*, such as a measurement read from its logs, goes on the next milestone, with a line in the release PR's post-run checklist to record what the run showed.
- Decide whether the release changes the data model, and at which level. `tests/test_data_model.py` fails on any shape change that was not bumped, but only a person can spot a change of meaning, so ask of every merged PR: does a consumer need to read anything differently? If code reading it the old way is now wrong, the bump is major; if the old reading still holds and the PR only promises more, it is minor. A PR that only changes values (a parsing fix, an upstream library that parses differently) does not bump the version; list it in the release notes, with whether it needs a reload.
- Merge each feature PR into `main` once it is reviewed, with a merge commit (see [below](#why-merge-commits-not-squash)). Nothing waits for the run: the run's job is to catch what the merged features got wrong, and the release branch is where those fixes go ([step 3](#3-build-on-the-cluster-from-the-release-branch)).
- A feature PR may be stacked on another; each is reviewed on its own, and they merge in stack order. The repository deletes a merged branch, and GitHub then retargets the next PR onto `main`, but it does not re-read that PR's closing keywords. After each retarget, check `gh pr view <N> --json closingIssuesReferences`, and if an issue is missing, edit the description. Saving it unchanged is not enough: in the v1.1 cycle, #58's `Closes #11. Closes #37.` stayed unlinked through its retarget and through an unchanged re-save, and linked as soon as one of its sentences changed.

### 2. Cut the release branch

- Branch from `main` once the milestone's feature PRs have merged. One still in review when the build has to start moves to the next milestone rather than holding the release.
- Set `version` in `pyproject.toml` to the release's version (`1.2.0` for v1.2) and run `uv lock`. It is the only place the code version is written: `pubmed2db --version`, and a database built outside a git checkout, read it from there.
- Open the release PR on the milestone, against `main`. Its diff starts as the version bump alone and grows with whatever the run makes the release branch add.
- Its description lists the PRs merged into `main` since the last version tag, which is what the release carries, anything the build needs that a routine run does not (a reload, new outbound hosts, new settings), and a checklist to clear before the run.
- Every item on that checklist is required. Something worth doing only if convenient goes on the next release's checklist instead: v1.1's one "optionally" item, the DuckDB cgroup probe, was the one skipped.

### 3. Build on the cluster from the release branch

Run it as [`slurm/README.md`](../slurm/README.md) describes, with [`docs/RunChecklist.md`](./RunChecklist.md) copied into the release PR.

- Copy this build's lines from `data/logs/submit.log` into the release PR: `submit.sh` appends the command and commit behind every job it submits. The step logs carry the rest: each opens with the commit, the allocation and every setting it ran with, overrides included, and each command then logs DuckDB's effective limits ([`slurm/README.md`](../slurm/README.md#monitoring-memory-and-runtime)). The v1.1 build's logs had none of this, so its limits had to be confirmed from memory.

Fix what the run turns up:

- Put the fixes in a PR against the release branch (#58 for v1.1), so they are reviewed and described like any other change, and merge it into the release branch. A fix committed straight to the release branch instead, as v1.2's memory work was, has no title of its own in the generated release notes ([step 6](#6-tag-the-version-on-the-release-branch-and-publish-it)), so the release PR's title must say what it does.
- The features are already on `main` by now, so a bug in one is fixed the same way, in a PR against the release branch rather than a follow-up to the feature's PR. The fix reaches `main` when the release PR merges.
- GitHub links a closing keyword only while the PR's base is the default branch, so one in a PR against the release branch does nothing. An issue the run answers gets `Closes #N` in the **release** PR, which is against `main`.
- Leave `main` out of the release branch while the build runs: a feature that merges after the cut belongs to the next release, and the build should be of the code that was cut.
- Merge rather than rebase: the commit the cluster ran has to stay reachable.

### 4. Archive, publish and tag the data build

Once `validate` has passed, move the export out of `data/json` as a build directory, copy it (and the database, if it is published) to stars, and tag the exact commit the cluster ran, recording that commit in the release PR:

```bash
uv run python scripts/archive_build.py                # data/json -> data/builds/2026sep24/, prints the rsync lines and the tag line
git tag -a 2026sep24 <sha> -m "pubmed2db used to create 2026sep24"
git push origin 2026sep24
```

A build run from a version tag that already exists gets no tag of its own; [Data builds between releases](#data-builds-between-releases) says why and where it is recorded instead.

The database is published about once a month, not with every build. A recent copy is enough to recover from: loading the update files posted since brings it up to date. If this build's is published, update the data model README's paragraph on which builds have one (["What pubmed2db produces"](data-model/README.md#what-pubmed2db-produces)), which names them and the date it was last true.

Then cut the copy without abstracts, which is the one Babel reads and anyone may be pointed to, and copy it to its own directory on stars. It keeps one CPU per shard busy for about a minute (one 2026dec16 shard, 5.3M records, took 53 s on a laptop on 2026-12-28) and needs little memory, so run it on a compute node rather than a login node:

```bash
uv run python scripts/public_build.py data/builds/2026sep24   # -> data/public/2026sep24/, prints the rsync line
```

It works on a build of any release from data model 1.0 on, so run it from `main` like `archive_build.py` ([Data builds between releases](#data-builds-between-releases)). The `README.txt` at the top of each directory on stars is kept in this repository: `public_build.py` puts [`docs/published/babel/README.txt`](published/babel/README.txt) beside the public builds, so the same `rsync` updates it. [`docs/published/babel_outputs/README.txt`](published/babel_outputs/README.txt) is for the full builds; copy it by hand when it changes.

`archive_build.py` prints the build name; it is `corpus.build_name` in the build's `metadata.json`. The README's ["Between runs"](../README.md#between-runs-what-to-keep-archive-and-delete) says what else the next run needs.

The name is the build's **cutoff**: the UTC date NCBI posted the last file the build loaded. Every update file before it is in the build and every one after belongs to the next, so the name says what the build contains. `status` prints the same name, and `metadata.json` carries the file and the exact time (`corpus.cutoff_file`, `corpus.cutoff_published_at`).

The builds before data model 1.0 were named for the day their export finished (`2026aug21`, `2026sep26`), which depended on how long the run took: `2026sep26`'s cutoff was `pubmed26n1636`, posted on 2026-09-24. Those tags keep their names.

Once the tag exists, a bare `git describe` names the *build*, not the version: `2026sep26` on the tagged commit, `2026sep26-7-gaa2b666` seven commits later. Before it exists, it names the nearest version tag instead (`v1.0-26-gfca8601`), which reads like a version and is not one. Ask for the one you mean:

```bash
git describe --match 'v*'    # the code version:  v1.0-26-gfca8601
git describe --match '20*'   # the data build:    2026sep26
```

### 5. Wrap up the release PR

- Bring its description up to date: what shipped, what was deferred, and how the run went.
- Record the run's measurements in the repo, not only in the description: `slurm/README.md`'s run tables take the timings and peaks, and each issue the run answered gets its numbers in a comment. The description links to them. It is read at review and at changelog time and never again, so it cannot be the only copy.
- Merge it with a merge commit.

### 6. Tag the version on the release branch and publish it

Tag the release PR's last commit, the head of the release branch, by its id: the branch is deleted when the PR merges, and the PR keeps the id:

```bash
git fetch origin
git tag -s v1.1.0 "$(gh pr view 55 --json headRefOid -q .headRefOid)" -m "pubmed2db v1.1.0"
git push origin v1.1.0
gh release create v1.1.0 --title "pubmed2db v1.1.0" --generate-notes --notes-start-tag v1.0
```

Tag the release branch, not the release PR's merge commit on `main`. Features keep merging into `main` while the build runs and stay out of the release branch ([step 3](#3-build-on-the-cluster-from-the-release-branch)), so the merge commit holds them too. A tag there would name code the build never ran, possibly at a data model version its data build does not have; it would list those features in the generated notes; and it would hand them to any patch branch re-created from the tag ([Patch releases](#patch-releases)), which could then upgrade the production database. The release branch's head is the code that was cut, the fixes the run needed and the records of the run ([step 5](#5-wrap-up-the-release-pr)). The merge still brings the tag into `main`'s history: a plain `git describe --match 'v*'` on `main` finds it through the merge's second parent, though `--first-parent` does not. `v1.3.0` and earlier sit on `main`'s merge commit, as the flow they were built under had it.

Check that no code changed after the data build: `git diff --stat 2026sep24 v1.1.0 -- src slurm uv.lock` should print nothing. If it lists anything, the release carries code its data build did not run; say so above the generated list, naming the PRs.

`--generate-notes` lists the merged PRs by title, which is why PR titles are written as changelog lines. Check the list before publishing: it should name the feature PRs merged before the cut, the fix PRs merged into the release branch and the release PR, and nothing merged into `main` after the cut. Remove what does not belong and add what is missing.

Value fixes are not in the data model changelog, so these notes are the only place consumers find them ([`docs/data-model/README.md`](./data-model/README.md#versioning-and-stability) sends them here). Above the generated list, name every PR that changes output values, say for each whether an existing database needs a reload, and say whether this release's data build has it: a build on a fresh database does, one that continued an older database does only if it reloaded the files.

### 7. Close the milestone

Move anything still open on it to the next version's milestone or to one of the undated ones ("Needed soon", "Needed later", "Not urgent"). Never rename a milestone to reuse it for the next version: its closed items are the record of what that version shipped.

## Patch releases

A patch release (`v1.3.1`) fixes the release a database is already on. When `main` holds nothing since the last version tag that the fix should not ship with, it is an ordinary release with a Z version, following the steps above. Because feature PRs merge as they are reviewed, `main` usually does hold more, and the patch is cut from the last release instead.

**Which release a patch belongs to is set by the database, not by `main`.** A minor version of the data model adds columns, and the first command of newer code to open a database adds them and stamps it, after which older code refuses that database ([README, "`load --force` or a fresh database?"](../README.md#load---force-or-a-fresh-database)). So:

- While `main` is on a newer data model than the production database, a fix ships from the release the database is on. Running `main`'s code against that database would upgrade it ahead of the release meant to do so.
- Once a release's build has opened the database, there is no going back: a fix is a patch of that release, or, while its build is still running, a fix PR against its release branch ([step 3](#3-build-on-the-cluster-from-the-release-branch)).

Read the database's version with `pubmed2db status`, which opens an existing database read-only and names both versions when they differ:

```text
Data model: 1.0.0; this pubmed2db writes 1.1.0, so its first writing command upgrades the database, and older releases then refuse it
```

**Any other pubmed2db command of a newer data model upgrades the database it opens**, except `stage` and `validate`, which open it read-only too. `status` from before #95 opened it read-write and upgraded it too: on 2026-11-29, `status` from 1.1.0 code stamped a 1.0.0 database 1.1.0. With a checkout that old, read the version with DuckDB alone, which leaves the file byte for byte as it was:

```bash
uv run python -c "import duckdb; print(duckdb.connect('data/pubmed.duckdb', read_only=True).execute(\"SELECT value FROM pubmed2db_metadata WHERE key = 'data_model_version'\").fetchone()[0])"
```

Neither can open a database that a `load`, `update` or other writing command holds: an error saying `Could not set lock on file` means one is running, so wait for it to finish. Without `status`, compare the version with `DATA_MODEL_VERSION` in `src/pubmed2db/datamodel.py` on `main`.

**A patch never changes the data model.** A bump on an older line would give its version a second meaning beside the one `main` is already building. A fix that needs one waits for the next minor release.

**Copy the production database before a minor release's build** if a patch of the previous line might still be needed: once the build has opened it, the copy is the only database that line's code can open.

To cut `v1.3.1` while `main` is ahead:

- Open a milestone `pubmed2db v1.3.1` and put the fixes' issues on it.
- Re-create the release branch `pubmed2db-v1.3` from the line's latest version tag (`git switch -c pubmed2db-v1.3 v1.3.0`); it was deleted when its release PR merged. Set `version` to `1.3.1` and run `uv lock`.
- Make each fix a PR against that branch, reviewed and merged like a feature PR. A bug that `main` shares is fixed here once, and reaches `main` when the branch merges back, below.
- Build from the branch and archive and tag the data build ([step 3](#3-build-on-the-cluster-from-the-release-branch), [step 4](#4-archive-publish-and-tag-the-data-build)). Run `archive_build.py` from `main`, not from the branch, for the reason [Data builds between releases](#data-builds-between-releases) gives: a branch re-created from `v1.3.0` has that version's copy.
- Tag `v1.3.1` on the branch's head, as [step 6](#6-tag-the-version-on-the-release-branch-and-publish-it) tags a release, not on `main`, which holds the next release's code. Publish the GitHub release from that tag, with notes from `v1.3.0`, and check that the generated list names the fix PRs, since they merged into a branch other than the default.
- Merge the branch back into `main` with a PR, "pubmed2db v1.3.1", and a merge commit. That carries the fixes forward, puts `v1.3.1` in `main`'s history for a plain `git describe`, and is where any conflict with `main`'s newer code is resolved. It is also where `Closes #N` goes, because the fix PRs' base was not the default branch. If `pyproject.toml`'s `version` conflicts, keep `main`'s.
- Close the milestone.

## Data builds between releases

A data build does not need a release. To bring the corpus up to date with NCBI's latest update files, run the pipeline from the latest version tag of the line the production database is on (`git switch --detach v1.3.0`), not from `main`, for the reason [Patch releases](#patch-releases) gives: `main` may be on a newer data model, and its first writing command would upgrade the database ahead of the release meant to do so. `2026dec07` was built this way, from `v1.3.0`.

Archive it and copy it to stars as [step 4](#4-archive-publish-and-tag-the-data-build) does, but run `archive_build.py` from `main`: once `validate` has passed, `git switch main` and `git pull` first. The copy in `v1.3.0` and earlier makes none of the checks below and archives a `-dirty` build without a word. Unlike a pipeline command, the script is safe to run from `main`: it opens the database read-only, so it cannot upgrade it.

Whether it needs a data-build tag depends on `generated_by` in its `metadata.json`, which is `git describe --always --dirty --match 'v*'` of the checkout that ran the export (`datamodel.code_version`). `archive_build.py` reads it and ends by saying which of these applies:

- **Exactly a version tag** (`v1.3.0`): the export ran from a clean checkout of the commit that tag names. Make no data-build tag. It would be a second name for the same commit, and the version tag already keeps that commit reachable, while `metadata.json` records it with the build itself, wherever the build is copied.
- **A version tag with a `-N-g<sha>` suffix**: the build ran from a commit after a tag. Tag it as [step 4](#4-archive-publish-and-tag-the-data-build) does, since an abbreviated hash in a file is no guarantee that the commit stays reachable.
- **Ending in `-dirty`**: the checkout had uncommitted changes, so no commit describes the code that ran. Don't tag or publish it; export again from a clean checkout. `archive_build.py` refuses it unless given `--allow-dirty`.

`generated_by` covers only the export. If `database.last_loaded_by` in the same file ends in `-dirty`, uncommitted code loaded the newest rows, and exporting again does not change them: reload from a clean checkout ([README, "`load --force` or a fresh database?"](../README.md#load---force-or-a-fresh-database)) before publishing. `archive_build.py` says so but still archives the build, since a reload can take a day. It names only the last load, so a clean value does not vouch for the loads before it.

Record the run's figures in a PR of its own, with [`docs/RunChecklist.md`](./RunChecklist.md) copied into its description. With no release PR to say where the build came from, add the build to the GitHub release notes of the version it was built from, beside the build that release shipped with: its stars link, `generated_by` and the commit, the cutoff file and date, the record count, and what database it continued. `slurm/README.md`'s run tables take its timings and peaks, as for any run.

One consequence: `git tag -l '20*'` no longer lists every build. The GitHub release notes, read together, are the full list, and the stars directory is the full list of published builds.

## Why merge commits, not squash

Squashing replaces a branch's commits with a new one on `main`. That breaks two things this process relies on:

- **Stacked PRs.** A PR stacked on a squashed branch shows its parent's commits again, and has to be rebased before it can merge. That includes a feature stacked on another and a fix PR against the release branch.
- **Tags.** The data-build tag points at the commit the cluster actually ran, and the version tag at the release branch's head. A squash leaves those commits off `main`'s history, and `git describe` and the release's changelog comparison lose track of it.

Merge commits keep every commit that was built, tagged or reviewed on `main`.
