# The pubmed2db data model, version 1.1

pubmed2db turns PubMed's XML distribution into a local copy of PubMed that can be
queried and redistributed:

- a DuckDB database that keeps every version of every record;
- an NDJSON export with one flat record per current article.

This document is the contract for both: what each table and field means,
where it comes from in PubMed's XML, what was left out and why, and how the
design was decided.

It is written to be read without the repository, and so are its two
companions, each linked by absolute URL like everything else outside this file:

- the [changelog](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/Changelog.md), what each version changed and what
  consumers must do about it;
- the [column reference](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/Reference.md), every table, column and view,
  generated from the comments shipped inside the database. A copy of
  `pubmed.duckdb` documents itself the same way:

```sql
SELECT table_name, column_name, comment FROM duckdb_columns() WHERE schema_name = 'main';
```

**Version.** This is data model **1.1.0**, which adds `schema.json` beside
the NDJSON export, and one column, `source_file.n_unrecognized`, to 1.0.0
(first produced by the data build after `2026sep26`). Earlier builds
(`2026jun30` to `2026sep26`) predate the data model: current code refuses
their databases, and their tables differ in the ways
[listed in the changelog](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/Changelog.md).

## Contents

- [What pubmed2db produces](#what-pubmed2db-produces)
- [Versioning and stability](#versioning-and-stability)
- [How article versions work](#how-article-versions-work)
- [The tables](#the-tables)
- [The NDJSON record](#the-ndjson-record)
- [What is not in the data](#what-is-not-in-the-data)
- [How the design was decided](#how-the-design-was-decided)
- [Recipes](#recipes)
- [Known limitations](#known-limitations)
- [Changelog](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/Changelog.md) (its own file)
- [Column reference](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/Reference.md) (its own file)

## What pubmed2db produces

| Output | What it holds | Use it when |
| --- | --- | --- |
| `pubmed.duckdb` | Every table, with **every version** of every article, plus `latest_*` views of the current versions. Published with only some builds (see below) | You want history, joins across everything, or to run pubmed2db's own steps |
| NDJSON export (`pubmed_metadata_*.ndjson.gz`) | One JSON object per current PMID, with the [DocumentMetadataAPI](https://github.com/NCATSTranslator/DocumentMetadataAPI) field names | You need citation metadata, identifiers and abstracts, and nothing else (Babel, Node Annotator) |

Every export directory also holds `metadata.json`. It records:

- the data model version and the export format;
- the record count (`records`: current articles);
- the code and database it came from;
- the corpus cutoff;
- a SHA-256 for every shard, repeated in `SHA256SUMS` for `sha256sum -c`.

From data model 1.1, it also holds `schema.json`, a
[JSON Schema](https://json-schema.org/draft/2020-12) for one record: each
field's type and what it means, the same text as the
[field table](#the-ndjson-record) below, as of the code that wrote the build.
`metadata.json` gives its SHA-256 under `schema`, apart from the shards', so
`SHA256SUMS` lists only the shards.

`pubmed2db validate` checks the directory against `metadata.json` and writes
`validation_report.json`, which repeats the data model version.

Builds made by the Translator team are published in two places:

| Builds | For | Where | What they hold |
| --- | --- | --- | --- |
| Full | Translator | `https://stars.renci.org/var/babel_outputs/pubmed2db/<build>/` | Everything below: every NDJSON field, and some databases |
| Public | Anyone | `https://stars.renci.org/var/babel/pubmed2db/<build>/` | The NDJSON [without abstracts](#the-public-builds), and never a database. List the directory to see which builds have one |

Outside Translator, use the public builds: some PubMed abstracts may be
protected by copyright, so the full ones are meant for Translator's own use. The rest of this section describes the
full builds, up to [the public builds](#the-public-builds).

A build is named for its cutoff: the UTC date NCBI posted the last file it loaded
(`metadata.json`'s `corpus.build_name`). Every build from data model 1.0 on
(`2026nov08` and later) holds the NDJSON shards with their `metadata.json`
and `SHA256SUMS` (and `schema.json` from 1.1), and a `manifests/` directory
with the validation report and a sorted list of the build's PMIDs. It
normally also holds a CSV of its `source_file` table: the PubMed files it
loaded, with the MD5 NCBI published for each. A build can be archived without
it, so check before relying on it.

Four earlier builds predate the data model. They were named for the day
their export finished, hold less, and their records lack some of the fields
[below](#the-ndjson-record). As listed on 2026-11-29:

| Build | Its directory holds | Its records lack |
| --- | --- | --- |
| `2026jun30` | 16 shards (`pubmed_metadata_00000`–`00015`), nothing else | `identifiers`, `pub_date`, `publication_types` |
| `2026aug5` | 16 shards, named the same way, and `validation_report.json.gz` | `pub_date`, `publication_types` |
| `2026aug21` | 8 shards (`pubmed_metadata_0`–`7`); its validation report and PMID list are in the top-level `manifests/`, dated `20260821` | `publication_types` |
| `2026sep26` | 8 shards, `manifests/` and `pubmed.duckdb` | nothing |

Where they have `identifiers`, they write PMC IDs as `PMCID:…`, not
`PMC:PMC…` (changelog, 1.0.0).

**The database is published with only some builds.** At 76–83 GB,
`pubmed.duckdb` is not copied to every build's directory: about one build a
month gets it. As of 2026-12-16, three builds have one:

- `2026nov25` and `2026dec07` hold data model 1.0.0 databases, each loaded
  up to its build's cutoff and no further (their `pubmed2db_metadata` table's
  `last_loaded_at` matches the `database` block of their `metadata.json`).
  Open them read-only: a writing pubmed2db command from a newer data model
  upgrades the file, after which 1.0.0 code refuses it.
- `2026sep26` predates the data model: current pubmed2db refuses to open it,
  and its tables differ from the ones described here in the ways
  [listed in the changelog](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/Changelog.md).
  DuckDB itself still opens it.

List a build's directory before planning on its
database. For a build without one, the NDJSON is all there is; a database of
your own, built with pubmed2db from PubMed's files, holds whatever PubMed has
published by the day you build it, not that build's cutoff.

### The public builds

A public build holds the same records as the full build of the same name, with
every field the same except `abstract`, which is left out of the record rather
than emptied. NLM says that
[some abstracts may be protected by copyright](https://ftp.ncbi.nlm.nih.gov/pubmed/README.txt).

- `metadata.json` lists what is missing under `omitted_fields`. Its
  `data_model_version` still says how to read every field that is there.
  `derived_from` gives the SHA-256 of the full build's `metadata.json`, and
  `files` and `SHA256SUMS` describe the public shards.
- `schema.json`, from data model 1.1 on, leaves the omitted fields out too.
- `manifests/` holds the validation report under the full build's name for it,
  cut down to its status and record counts. Validation ran on the full build.
  There is no PMID list.

Fields added to the full builds later are left out of the public ones if they
too may be protected; `omitted_fields` always says which.

### The size of a build

The 2026sep26 build, measured from its published database on 2026-10-19. It
loaded the 2026 baseline (`pubmed26n0001`–`pubmed26n1334`) and 302
updatefiles (`pubmed26n1335`–`pubmed26n1636`). Its tables are named as before
1.0, but they hold the same rows.

| What | Count |
| --- | --- |
| `pubmed.duckdb` | 76,216,283,136 bytes (71 GiB) |
| NDJSON shards (8, gzipped) | 16.9 GB |
| Current articles (`latest_article`, one NDJSON record each) | 41,153,516 |
| Article versions (`article`): 39,994,988 from the baseline, 5,840,554 from updates | 45,835,542 |
| Distinct PMIDs ever loaded | 41,160,893 |
| Deletions (`deleted_pmid`) | 11,872 |
| `mesh_heading` / `mesh_qualifier` | 378,757,395 / 206,230,780 |
| `author` (474,928 of them collective) / `author_affiliation` | 227,185,451 / 175,345,534 |
| `history` | 181,957,651 |
| `publication_type` | 75,706,563 |
| `article_id` | 73,864,609 |
| `abstract_text` | 63,700,472 |
| `article_grant` | 20,638,054 |
| `journal` / `journal_issn` | 42,097 / 51,772 |

The per-version tables count every version, not just the current ones.
`article_id.id_type` held `doi` (36,875,372), `pii` (21,841,008), `pmc`
(13,787,614), `mid` (1,360,187), and a few hundred `pmcid`, `medline` and
`pmpid`.

### Getting a build, and checking it

**Download a database, don't query it in place.** DuckDB can `ATTACH` a
database over HTTPS read-only, but against this server even listing the
tables of the 76 GB `2026sep26` database had not finished after five minutes
(tried 2026-10-19).
Download the files first.

**Use HTTP/1.1, and resume.** The same day, an HTTP/2 transfer of that database
dropped after 6 MB with `HTTP/2 stream 1 was not closed cleanly: INTERNAL_ERROR`.
HTTP/1.1 with resume was reliable. This only works for a build that publishes
its database (above); for any other `<build>`, the server answers 404:

```bash
BUILD=https://stars.renci.org/var/babel_outputs/pubmed2db/<build>
curl --http1.1 --retry 5 -C - -O "$BUILD/pubmed.duckdb"
```

**Check the shards against the build's own list.** A consumer that takes only
the NDJSON, as Babel does, should download `metadata.json` and `SHA256SUMS`
with the shards, then:

1. Check `metadata.json`'s `data_model_version` against the major version the
   consumer was written for.
2. Run `sha256sum -c SHA256SUMS` (`shasum -a 256 -c` on macOS) in the download
   directory. This fails for a shard that is missing, or that is intact but
   comes from another build, such as one left over from the previous download.
3. Optionally, compare the records read against `metadata.json`'s `records`.
4. Optionally, download `schema.json` too, and check records against it with
   any JSON Schema validator. Check the file itself against `metadata.json`'s
   `schema.sha256`; `SHA256SUMS` leaves it out, so step 2 passes without it.

A truncated or corrupted shard needs none of this. DuckDB writes each shard as
one gzip stream, so damage fails decompression, either as a premature end of
stream or as a CRC error. Checksums cover the export's files only, not
`pubmed.duckdb`.

## Versioning and stability

The data model has its own version, `MAJOR.MINOR.PATCH` in the standard
[semantic versioning](https://semver.org/) sense. It describes the contract,
not the contents: what the tables, columns and fields are, and how to read
their values. It changes only when you would have to read something
differently. The contents change with every build, as PubMed and MeSH publish
new records, revise old ones and rename descriptors, and none of that moves the
version. pubmed2db's code version (`v1.2`, …) is separate and says how the
code itself changed, so many code releases can share one data model.

- **Minor** (1.0 → 1.1) only *adds*: a table, a column (appended, never
  inserted), a view, an NDJSON field, or a guarantee. A guarantee is a change
  of meaning that leaves every reading of the old description correct: an
  ordering left unspecified becoming PubMed's own, say, or a column documented
  as sometimes NULL becoming never NULL. Code written against 1.0 keeps working
  against 1.1. A guarantee, like an added column, reaches rows already in a
  database only when they are reloaded, and the changelog entry says so.
- **Major** (1 → 2) renames, removes, retypes or changes the meaning of
  something in a way that makes some reading of the old description wrong.
  Changing an ordering column's base, or what NULL means in a column, counts
  even though no column changed: if NULL in a column came to mean "withheld"
  as well as "absent", code reading it as absent would be wrong. That holds
  wherever the change comes from: pubmed2db writing the column differently, or
  PubMed starting to use a field in a way its description here no longer
  covers. It also holds however small the change looks. How much a misreading
  matters depends on what each consumer does with the field, which pubmed2db
  cannot know, and a minor bump is one a consumer may take without reading
  anything. How serious and how urgent the change is goes in its
  [changelog](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/Changelog.md) entry, which says,
  **output by output**, what a consumer must do. A major bump often leaves one
  output untouched while breaking another. Pin the major version, and read that
  entry before moving to the next one.
- **Patch** is not used, and stays 0. It is kept so the version stays
  standard semver.
- **No bump** is needed for:
  - what PubMed or MeSH publish within the meanings described here: new rows,
    revised records, renamed descriptors;
  - new values in a column documented as an open vocabulary, such as `article_id.id_type`;
  - a fix in pubmed2db that changes values but not how to read them, such as a
    parsing bug that left a field blank. The code's
    [release notes](https://github.com/TranslatorSRI/pubmed2db/releases) say
    so, and whether an existing database needs a reload to pick it up;
  - reworded comments;
  - anything in the *internal* tier.

**Whether a build carries a value fix** is therefore not in the version. Each
pubmed2db release lists its fixes in its
[release notes](https://github.com/TranslatorSRI/pubmed2db/releases), and a
build's `metadata.json` names the code behind it: `generated_by` exported it,
and `database.created_by` created its database (both as `git describe` gives
them, such as `v1.2.0` or `v1.2.0-3-gabc1234`). A fix to the export reaches
every build exported by code that has it. A fix to how files are parsed
reaches only the files loaded by code that has it, which is what "needs a
reload" means: a build carries it if its database was created by that release
or a later one, or if the release notes for the build say it reloaded the
files.
`database.last_loaded_by` does not tell you: it names whichever code loaded
the most recent file, and says nothing about the rows loaded before.

**Check the major version before reading anything else.** Each output gives it:

| Output | Where the version is |
| --- | --- |
| DuckDB | `SELECT value FROM pubmed2db_metadata WHERE key = 'data_model_version'` |
| NDJSON | `metadata.json`'s `data_model_version`, also in `validation_report.json` |

Each table and view belongs to one of three **stability tiers**. A table's
comment starts with its tier.

| Tier | What | Promise |
| --- | --- | --- |
| **Stable** | `article` and its per-version child tables, `journal`, `journal_issn`, every `latest_*` view, every NDJSON field | Changes only with the version, as above |
| **Provenance** | `source_file`, `deleted_pmid`, `pubmed2db_metadata` | Columns are versioned like stable ones; their values describe how this copy was built (timestamps, counts), so expect them to differ between two builds of the same data |
| **Internal** | `pipeline_run` | Bookkeeping for pubmed2db itself; may change in any release |

pubmed2db's own code enforces the rules on the database it writes:

- It refuses to open a database from another major version, or from a newer
  minor version, and leaves that database untouched.
- It upgrades an older minor version in place, since that only adds columns.
- It ignores the patch level, which is unused.
- It refuses every database built before 1.0.

The repository's tests pin
[each version's exact shape](https://github.com/TranslatorSRI/pubmed2db/tree/main/tests/data_model),
and check that a minor version only ever adds to the one before it. Those files
are machine-readable, one per `MAJOR.MINOR`: every table and view with its
tier and its columns' names and types, and the NDJSON field names. What each
one means is in the
[column reference](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/Reference.md).

## How article versions work

PubMed distributes its corpus as an annual **baseline**, a complete re-issue,
followed by daily **updatefiles**. An updatefile carries every record that
changed, in full, plus a `<DeleteCitation>` list of PMIDs that were removed.
pubmed2db loads every file it is given and keeps all of it:

- **A version** is one PMID as it appeared in one file. `article` has one row per
  version, and `(pmid, source_file)` identifies it. Every per-version child
  table (`author`, `mesh_heading`, …) carries the same pair, and that pair is
  the join key, never `pmid` alone. The pair is unique because of how the loader
  works, not because of a constraint: a PMID repeated within one file is stored
  once, as its last occurrence.
- **Order** comes from the file, not from a date in the record.
  `file_order_key = year_yy * 1000000 + file_number` gives
  `pubmed26n0001` < `pubmed26n1334` (the last baseline file) < `pubmed26n1335`
  (the first update) < `pubmed27n0001`. A higher key supersedes a lower one.
- **The current version** of a PMID is its row with the highest
  `file_order_key`, unless a `DeleteCitation` in that same file or a later one
  removed it. `latest_article` computes exactly this, and `latest_<table>`
  gives each child table's rows for those versions. Three consequences:
  - **Deletion in the same file.** A PMID that a file both carries and deletes
    is deleted.
  - **Re-adding.** A PMID re-added by a file after the one that deleted it is
    current again.
  - **Stale deletions.** A deletion older than the PMID's newest version has no
    effect.
- **A new baseline year is a second full copy.** Loading `pubmed27n*` on top of
  a 2026 database stores every PMID again. It stays correct, since the 2027
  rows outrank the 2026 ones, but it is additive: a PMID dropped from the new
  baseline *without* a `DeleteCitation` keeps its 2026 row as its current
  version. pubmed2db's operating notes prescribe a fresh database each
  baseline year. A database built that way holds that year's baseline and its
  updates, not all of PubMed's history; `source_file` says which files any
  given database holds.

The **cutoff** of a build is the last file it loaded. The next file in the
sequence belongs to the next build. `source_file.published_at` records when NCBI
posted each file, and `metadata.json`'s `corpus` block reports the cutoff file
and that time, so a consumer can tell exactly which daily update a build stops
at.

## The tables

The [column reference](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/Reference.md) lists every column. This section covers
what a column list can't: the grain of each table, how the tables join, and
the traps.

```text
                          ┌──────────────┐
  journal ─< journal_issn │ source_file  │──< deleted_pmid
     │                    └──────┬───────┘
     │ nlm_catalog_id            │ file_name = source_file
     └──────────────<  article (pmid, source_file)  >──── latest_article (view)
                          │
     (pmid, source_file)  ├──< abstract_text        position
                          ├──< author               position ─< author_affiliation (author_position, position)
                          ├──< mesh_heading         position ─< mesh_qualifier (heading_position)
                          ├──< publication_type     position
                          ├──< article_grant
                          ├──< article_id
                          └──< history
```

**Field values are verbatim.** Text is stored as PubMed wrote it:

- not trimmed, and not case-folded;
- inline markup such as `<i>` flattened to its text;
- NULL where the element is absent.

The NDJSON export is where values get normalized.

### Articles

- **`article`**: one row per version, holding the citation: title, journal ID,
  volume, issue, and the publication date in its raw parts.
  - `pub_year`, `pub_month` and `pub_day` are `PubDate`'s `<Year>`,
    `<Month>`/`<Season>` and `<Day>`.
  - `medline_date` is the free-text `<MedlineDate>` PubMed uses instead for
    ranges and seasons, such as `1998 Dec-1999 Jan`.
  - A record has either the parts or `medline_date`, never both.
- **`abstract_text`**: one row per abstract section, in order. To get the whole
  abstract, concatenate `text` ordered by `position`; the NDJSON export does
  that, joining with a space and dropping the labels.
- **`author`** and **`author_affiliation`**:
  - `author.position` is the 0-based index of the `<Author>` element. Authors
    the parser cannot name are dropped, so the positions can have **gaps**. A
    position always identifies the same XML element, which matters because
    `author_affiliation.author_position` joins on it.
  - Collective (group) authors have `kind = 'collective'` and no ORCID, validity
    or affiliations.
- **`mesh_heading`** and **`mesh_qualifier`**:
  - A qualifier joins its heading on `heading_position`, **not** on
    `descriptor_ui`. The DTD lets a descriptor repeat within one record with
    different qualifiers, and a join on the UI would then attach each qualifier
    to every copy. That case does not occur today: not one article version
    in the whole 2026sep26 build repeats a descriptor, across 378,757,395
    headings. But a join on position is right whether or not it happens, and
    it stays right if PubMed starts to.
  - `mesh_heading.major_topic` is the descriptor's own flag. PubMed's "major
    topic" star can also come from a qualifier.
- **`publication_type`**: in PubMed's order. That order is not alphabetical, and
  it is the order NCBI's `esummary` serves as `pubtype`.
- **`article_id`**: the article's *own* identifiers (DOI, PMC ID, PII, …) from
  `PubmedData/ArticleIdList`.
  - It never includes the identifiers of references the article cites. A
    careless XPath picks those up, and one record would have gained 426 foreign
    DOIs.
  - `id_type` is an open vocabulary.
  - Match DOIs case-insensitively. PubMed is not consistent about their case.
- **`article_grant`** and **`history`**: unordered. `history` holds the record's
  dated events: `received`, `accepted`, `pubmed` (entered PubMed), `medline`,
  `retracted` and others.

### Journals

**`journal`** and **`journal_issn`** are a dimension, not versioned: `pubmed2db
journals` replaces them wholesale from NLM's current files. Join on
`nlm_catalog_id`.

They come from two NLM sources, deliberately:

- **`J_Entrez.txt`** supplies `title` and `abbreviation_medline`. Its title is
  byte-for-byte what NCBI's own services call `fulljournalname`.
- **The serial catalog** supplies `start_year`, `end_year` and `active`. About
  1% of journals, mostly proceedings volumes, are not in it and keep NULL years.

The [journal catalog note](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/JournalCatalog.md)
has the measurements behind that split.

### Provenance

- **`source_file`** is the registry of every file this database knows about:
  - which files were loaded (`processed_at` is not NULL);
  - what each contributed (`n_articles`, `n_deletions`);
  - what was skipped (`n_failed`, `n_book_records`, `n_unrecognized`);
  - when NCBI published it (`published_at`).

  The skip counts are the only trace of records that never became rows (see
  [What is not in the data](#what-is-not-in-the-data)).
- **`deleted_pmid`** lists every PMID a `DeleteCitation` named, whether or not
  that PMID was ever loaded.
- **`pubmed2db_metadata`** holds the data model version and which pubmed2db
  commit created and last loaded the database.

## The NDJSON record

One JSON object per line, one line per row of `latest_article`. Every field is
present on every record. Absent values are `""` or `[]`, never `null`. Records
are not in PMID order.

<!-- BEGIN GENERATED NDJSON FIELDS: python -m pubmed2db.datamodel --docs docs/data-model/README.md -->

| Field | From | Notes |
| --- | --- | --- |
| `id` | `article.pmid` | The article's PMID as a CURIE, `PMID:<pmid>`. One record per PMID. |
| `identifiers` | `article_id` (`doi`, `pmc`) | `PMID:` first, then the DOI and PMC ID as CURIEs (`doi:10…`, `PMC:PMC…`), sorted. Values verbatim; match case-insensitively. `PMC:` follows Babel until Translator settles the prefix ([Known limitations](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/README.md#known-limitations)). |
| `journal_name` | `journal.title` | The journal's full title, as NCBI `esummary`'s `fulljournalname`. `""` when the journal dimension has no row. |
| `journal_abbrev` | `journal.abbreviation_medline` | The journal's MEDLINE title abbreviation. `""` when the journal dimension has no row. |
| `article_title` | `article.article_title` | The article's title, verbatim. |
| `volume` | `article.volume` | The journal volume, verbatim: not always a number (`3 Suppl`). |
| `issue` | `article.issue` | The journal issue, verbatim: not always a number (`Suppl`). |
| `pub_year` | `article.pub_year`, else the leading year of `article.medline_date` | The year of publication. The *leading* year of a cross-year range, as NCBI's `sortpubdate` does. |
| `pub_month` | `article.pub_month`, else the text after `article.medline_date`'s year | Month names fold to `Jan`…`Dec` (`03`, `March`, `Sept` → `Mar`, `Sep`). Seasons and ranges pass through (`Spring`, `Sep-Dec`). A cross-year range gives `Dec-1999 Jan`. |
| `pub_day` | `article.pub_day` | Verbatim (`05` stays `05`). |
| `pub_date` | `article.medline_date`, else year + normalized month + day | PubMed's own date string, the same as `esummary`'s `pubdate`. Render citations from this; sort on `pub_year`. |
| `publication_types` | `publication_type` | `[{"id": "MESH:D016454", "name": "Review"}, …]` in PubMed's order. |
| `abstract` | `abstract_text` | Sections joined with a space, labels dropped. |

<!-- END GENERATED NDJSON FIELDS -->

The field list, the SQL that computes each field and the notes above live in
one place in the code (`export._JSON_FIELDS`); the data model's tests pin the
list. Every export from 1.1 on writes the same notes, with each field's JSON
type, into its `schema.json`, so a build describes itself in the words of the
code that wrote it.

## What is not in the data

Every omission below is deliberate or measured. None of it is silent:
whole-record skips are counted in `source_file`.

**Records PubMed's bulk files never contain.** About 37,000 PubMed records,
the NCBI Bookshelf chapters (StatPearls and other books), are in no build. On
2026-10-19 live PubMed had 40,108 records matching `pubmed books[filter]`.
2,694 of them reach a build as ordinary `PubmedArticle` records (monograph
series such as IARC's, catalogued with a journal ID). The other 37,414,
about 0.09% of PubMed, never appear in the baseline or updatefiles, which held
no `<PubmedBookArticle>` across all 1,636 files of the 2026sep26 build. E-utilities
`efetch` does serve them, as `<PubmedBookArticle>`. Whether a build should
fetch them that way is [#27](https://github.com/TranslatorSRI/pubmed2db/issues/27).

**Whole records that are not stored:**

| What | Why | Where it shows |
| --- | --- | --- |
| `<PubmedBookArticle>`, if a file ever carries one | Only journal citations are parsed; none occurred in the 2026 files (above) | `source_file.n_book_records` |
| Records the parser rejects: no `ArticleTitle`, no `MedlineJournalInfo`/`NlmUniqueID`, a `<Grant>` without `Agency` or `Country`, a non-numeric date, an unexpected `Y`/`N` flag | The upstream parser requires these | `source_file.n_failed` |
| An unknown element directly under `PubmedArticleSet`, beside records the parser reads | It would mean PubMed has changed its file format, which the parser cannot guess at; none has occurred | `source_file.n_unrecognized` (from 1.1) |
| A whole file the parser cannot read: records inside another element, or nothing but unknown elements | Loading it would record it as empty, and it would never be retried; none has occurred | Not loaded: `load` fails naming it, and it stays pending |
| An earlier copy of a PMID repeated within one file | The last copy wins | — |

**Parts of records that are not stored:**

- Authors the parser cannot name: no last name, or no fore name or initials,
  and no ORCID. They leave gaps in `author.position`. That was 159 of 318,366
  authors (0.05%) in the two files measured below.
- Empty abstract sections and empty affiliations.
- `history` entries whose `PubStatus` is outside the ten listed for
  `history.pub_status`, and the hour and minute of every entry.
- The `pubmed` entry of `ArticleIdList`, which repeats the PMID.
- Affiliations of collective authors.

**PubMed elements never read.** Nothing stores:

- `ReferenceList`: the citation graph. One article carries ~444 references, so
  it would be the largest table by far, and no consumer has asked for it
  ([#71](https://github.com/TranslatorSRI/pubmed2db/issues/71)).
- `KeywordList`, `ChemicalList`, `SupplMeshList`, `CommentsCorrectionsList`
  (errata and retraction notices), `DataBankList`
  ([#20](https://github.com/TranslatorSRI/pubmed2db/issues/20)), `GeneSymbolList`,
  `InvestigatorList`, `PersonalNameSubjectList`, `OtherID` and `OtherAbstract`.
- `Language`, `VernacularTitle`, `Pagination`, `ELocationID`
  ([#35](https://github.com/TranslatorSRI/pubmed2db/issues/35)), `ArticleDate`,
  `CoiStatement`, and `PublicationStatus`.
- `MedlineCitation`'s `@Status`, `@Owner` and `@IndexingMethod`,
  `CitationSubset` and `NumberOfReferences`.
- `Journal/Title`, `ISOAbbreviation` and the article's own `Journal/ISSN`. The
  journal dimension supplies the journal instead.
- Author `Suffix`, `Role`, `@EqualContrib`, non-ORCID `Identifier`s, and
  affiliation identifiers such as ROR.
- MeSH `DescriptorName/@Type`.

Each would be a new table or column, which is a minor version bump.

**How often the parser drops something.** Whole-record skips are counted in
`source_file`, so the corpus figure comes from the 2026sep26 build: across all
1,636 files (45,835,542 article versions), `n_failed` and `n_book_records`
are both **0**. Nothing was rejected, and the 2026 files carry no Bookshelf
records. The same build has at least 76,451 gaps in `author.position`, from
authors dropped as unnameable: 0.03% of 227,185,451 authors. That is a lower
bound, since a dropped *last* author leaves no gap. The parts of records that
`source_file` doesn't count were measured on 2026-10-19, by parsing two real
files with pubmed2db's parser and counting the raw elements beside it:

| File | Records | Rejected (`n_failed`) | Book records | Unnamed authors dropped | History entries dropped | Records with a repeated descriptor |
| --- | --- | --- | --- | --- | --- | --- |
| `pubmed26n1200` (baseline) | 30,000 | 0 | 0 | 113 of 196,432 | 0 | 0 |
| `pubmed26n1636` (update) | 16,414 | 0 | 0 | 46 of 121,934 | 0 | 0 |

Every `<Grant>` in both files had the `Agency` and `Country` the parser
requires. Every `PubStatus` was one of the ten stored. The DTD also allows other
statuses (`epublish`, `ppublish`, `pmc`, `pmcr`, `pubmedr`, `premedline`,
`medliner`); none occurred.

## How the design was decided

Most choices above were settled by measurement, not by reading the DTD. The
methods are reusable.

- **The archival XML is the ground truth, not Entrez.** NCBI's `efetch` serves a
  *re-serialization* of a record, not the file it was loaded from. It serves
  PMID 152567 as `<Year>1978</Year><Season>Jul-Aug</Season>`, where the baseline
  holds `<MedlineDate>1978 Jul-Aug</MedlineDate>`. It can even serve values the
  archive never had: an issue number, a whole abstract, a DOI. So before
  concluding anything about parsing, download the baseline file holding the PMID
  and read the raw element. `validate` compares against `efetch` and folds those
  renderings before it counts a mismatch.
- **`esummary` shows NCBI's own normalization decisions.** It settled two
  things:
  - `pub_date` copies `esummary`'s `pubdate`, including its unpadded day. NCBI
    renders `<Day>01</Day>` as `1`.
  - `pub_year` takes a range's leading year, as `esummary`'s `sortpubdate` does
    (`"1998 Dec-1999 Jan"` → `1998/01/01`).

  The DocumentMetadataAPI spec contradicts itself on approximate months. Its
  prose asks for three-letter abbreviations, while its worked example emits
  `"pub_month": "Sep-Dec"`. The export follows the example.
- **Measure the corpus by sampling PMIDs.** Draw random integers below the
  highest PMID, send them to `esummary` 300 at a time (PMIDs that don't exist
  simply drop out), and tally. About 6,000 records take under a minute, and
  showed:
  - cross-year date ranges are ~0.07% of PubMed, so a verbatim `pub_date` beat
    a special case;
  - single-year ranges are ~7%, so passing them through mattered.

  A sample of 3,600 random PMIDs showed that about half carry two or more
  publication types, and 89% carry Journal Article.
- **Journals need two sources.** `J_Entrez.txt`'s title is NCBI's
  `fulljournalname` byte for byte, while the serial catalog's title differs for
  20% of journals; but only the catalog has publication years. `J_Entrez.txt`'s
  ISO abbreviation equalled its MEDLINE abbreviation in 42,056 of 42,056
  journals when first measured, and in all 42,097 of the 2026sep26 build,
  which is why 1.0 stores one. The measurements and the recipe to
  repeat them are in the
  [journal catalog note](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/JournalCatalog.md).
- **Check every XPath's scope.** pubmed2db reuses
  [`pubmed-downloader`](https://github.com/cthoyt/pubmed-downloader)'s parser,
  whose descendant (`.//`) searches reach into `<ReferenceList>`. That is how
  one record gained 426 cited DOIs as its own. `article_id` uses an exact path
  for that reason. Reporting it upstream is
  [#34](https://github.com/TranslatorSRI/pubmed2db/issues/34).
- **Times are instants.** Every timestamp is `TIMESTAMPTZ`. The pre-1.0 naive
  timestamps held the loading machine's local time, so they could not be read
  without knowing that machine's zone.

## Recipes

Open a build read-only so nothing tries to write to it:

```sql
ATTACH 'pubmed.duckdb' AS pubmed (READ_ONLY);
USE pubmed;
SELECT key, value FROM pubmed2db_metadata;
```

The current version of one article, with its abstract and identifiers:

```sql
SELECT la.pmid, la.article_title, j.title AS journal,
       (SELECT string_agg(text, ' ' ORDER BY position) FROM latest_abstract_text t
        WHERE t.pmid = la.pmid) AS abstract,
       (SELECT list(id_type || ':' || id_value) FROM latest_article_id i
        WHERE i.pmid = la.pmid) AS ids
FROM latest_article la LEFT JOIN journal j USING (nlm_catalog_id)
WHERE la.pmid = 30690000;
```

The authors of an article, with each one's affiliations:

```sql
SELECT a.position, a.name, a.orcid, list(af.affiliation ORDER BY af.position) AS affiliations
FROM latest_author a
LEFT JOIN latest_author_affiliation af
  ON af.pmid = a.pmid AND af.source_file = a.source_file AND af.author_position = a.position
WHERE a.pmid = 30690000
GROUP BY ALL ORDER BY a.position;
```

MeSH headings with their qualifiers, joined by position:

```sql
SELECT h.descriptor_name, h.major_topic, list(q.qualifier_name) FILTER (q.qualifier_name IS NOT NULL)
FROM latest_mesh_heading h
LEFT JOIN latest_mesh_qualifier q
  ON q.pmid = h.pmid AND q.source_file = h.source_file AND q.heading_position = h.position
WHERE h.pmid = 30690000
GROUP BY ALL ORDER BY any_value(h.position);
```

What a Babel-style compendium needs, which is every current PMID with its title
and its DOI and PMC ID:

```sql
SELECT la.pmid, la.article_title,
       list(i.id_value) FILTER (i.id_type = 'doi') AS dois,
       list(i.id_value) FILTER (i.id_type = 'pmc') AS pmcids
FROM latest_article la
LEFT JOIN article_id i USING (pmid, source_file)
GROUP BY ALL;
```

Every PMID deleted since an earlier build, given that build's cutoff file:

```sql
SELECT DISTINCT d.pmid
FROM deleted_pmid d JOIN source_file s ON s.file_name = d.source_file
WHERE s.file_order_key > (SELECT file_order_key FROM source_file
                          WHERE file_name = 'pubmed26n1636.xml.gz')
  AND d.pmid NOT IN (SELECT pmid FROM latest_article);
```

How an article changed across versions:

```sql
SELECT a.source_file, s.published_at, a.article_title, a.date_revised
FROM article a JOIN source_file s ON s.file_name = a.source_file
WHERE a.pmid = 30690000 ORDER BY a.file_order_key;
```

`latest_article` is recomputed on every read: it runs a window over every
version. For many queries against a large database, materialize it once:

```sql
CREATE TEMP TABLE current AS SELECT * FROM latest_article;
```

Then join the plain tables to it: their `(pmid, source_file)` key keeps only
the current versions' rows, without re-running the window as joining a second
`latest_*` view would. Reviews by publication year:

```sql
SELECT a.pub_year, count(*)
FROM current a
JOIN publication_type pt USING (pmid, source_file)
WHERE pt.type_name = 'Review'
GROUP BY ALL ORDER BY 1;
```

## Known limitations

- **NCBI Bookshelf chapters are absent**: about 37,000 PMIDs, which PubMed's
  bulk files don't contain
  ([#27](https://github.com/TranslatorSRI/pubmed2db/issues/27); see
  [What is not in the data](#what-is-not-in-the-data)).
- **Grounding is off.** Affiliations and author names are not linked to ROR or
  ORCID beyond the ORCIDs PubMed itself supplies, and those checksums are not
  validated.
- **No indexes or keys** on the per-version tables. The uniqueness of
  `(pmid, source_file)` comes from how the loader works, which keeps bulk loads
  fast. A point lookup relies on DuckDB's per-block min/max statistics rather
  than an index.
- **No sortable date.** There is nothing like NCBI's `sortpubdate`. Sort on
  `pub_year`, or parse `pub_date`.
- **`pub_month` can carry a year** for a cross-year range (`Dec-1999 Jan`),
  because that is what PubMed wrote. Whether consumers accept it is
  [#43](https://github.com/TranslatorSRI/pubmed2db/issues/43).
- **The PMC ID prefix in `identifiers` is interim.** `PMC:` follows Babel
  until Translator picks between it and `PMCID:`, in
  [biolink-model#1366](https://github.com/biolink/biolink-model/issues/1366) and
  [Babel#1044](https://github.com/NCATSTranslator/Babel/issues/1044). This
  export follows that decision
  ([#33](https://github.com/TranslatorSRI/pubmed2db/issues/33)), as a major
  version. It affects only the NDJSON; the database stores PubMed's value.
