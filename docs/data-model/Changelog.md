# pubmed2db data model changelog

What changed in each version of the [pubmed2db data model](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/README.md),
newest first. Each entry says, per output, what a consumer has to do. A fix
that changes values but not how to read them does not change the version, so
it is not here: the code's
[release notes](https://github.com/TranslatorSRI/pubmed2db/releases) list it,
and say whether an existing database needs a reload. The version scheme, and
how to tell whether a build carries a fix, are in
[Versioning and stability](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/README.md#versioning-and-stability).

## 1.1.0

Adds `schema.json` beside the NDJSON export, `source_file.n_unrecognized` and
`n_references`, the reference list each article cites (`article_reference`),
and three NDJSON fields: `authors`, `reference_ids` and `reference_citations`.
Not yet in a release.

| Output | What a consumer must do |
| --- | --- |
| NDJSON | Accept three new fields at the end of every record, or ignore them: `authors` (`[{"name", "kind", "orcid"}]`), `reference_ids` (one CURIE per cited work PubMed gives an ID for) and `reference_citations` (the text of the cited works it gives none for). Every other field is unchanged. A record's references are those of the files loaded since its database gained `article_reference`: a build from a database upgraded in place has `[]` for records not reloaded since, and `metadata.json`'s `corpus` block counts the files loaded before then in `files_without_references`: read a `[]` as "cites nothing" only when that is 0. `authors` leaves out names PubMed marks as erroneous (`ValidYN="N"`). Each export now holds `schema.json`, a JSON Schema (draft 2020-12) for one record, with every field's type and description, which a consumer can validate records against. `metadata.json` gives its SHA-256 under a new `schema` key. `files` and `SHA256SUMS` still list only the shards, so `sha256sum -c SHA256SUMS` passes without downloading it. `metadata.json`'s `corpus` block also gains `unrecognized_elements_skipped`, and `files_without_unrecognized_count` beside it: the loaded files that were never counted, because a database loaded them before 1.1. Read a 0 as "none found" only when both are 0. |
| DuckDB | Nothing. `source_file.n_unrecognized` counts unknown elements the parser skipped directly under `PubmedArticleSet`, in a file it otherwise read; anything but 0 means PubMed changed its file format. A 1.0 database gains the column, and is stamped 1.1.0, when 1.1 code first writes to it (`status`, `stage` and `validate` open it read-only and leave it as it is); the column is NULL for the files already loaded. `article_reference` (and `latest_article_reference`) holds each article version's `ReferenceList`: the cited work's PMID, PMCID and DOI where PubMed gives them, and the citation text. A 1.0 database gains the table empty; it fills only for files loaded after that, so a database with references for every record needs `load --force` or a fresh build. `source_file.n_references` counts each file's references, and is NULL for a file loaded before the table existed. |

## 1.0.0

The first versioned data model, first built after `2026sep26`.

| Output | What a consumer must do |
| --- | --- |
| NDJSON | Match PMC IDs in `identifiers` as `PMC:PMC…`, the prefix Babel uses, where earlier builds used `PMCID:`. Every other field is unchanged. `metadata.json` is new beside the shards, and worth checking downloads against. |
| Parquet | Not an output of 1.0. Earlier code could write one (`export --format parquet`), though no data build did; it was removed before 1.0.0 was released in `v1.2.0`, and `2026nov08` has none. Read the same tables from the database, or write them out with DuckDB's `COPY … TO 'article.parquet' (FORMAT PARQUET)`, under the names below. |
| DuckDB | Rebuild: pubmed2db refuses a pre-1.0 database. Update queries as below. |

| Pre-1.0 | 1.0 |
| --- | --- |
| no version anywhere | `pubmed2db_metadata`, `metadata.json`, and `data_model_version` in the validation report |
| `grant_` | `article_grant` |
| `abstract_text.seq` | `abstract_text.position` |
| `author.position` 1-based | 0-based, still with gaps |
| `author_affiliation.position` (the author's) | `author_position`, plus the affiliation's own `position` |
| `mesh_heading` unordered; qualifiers join on `descriptor_ui` | `mesh_heading.position`, `mesh_qualifier.heading_position` |
| `publication_type (…, type_ui, type_name, position)` | `position` moved next to `source_file` |
| `journal.abbreviation_iso` | dropped (equal to `abbreviation_medline` for every journal) |
| `author_affiliation.ror` | dropped (always NULL) |
| naive `TIMESTAMP`s in the loading machine's local time | `TIMESTAMPTZ` |
| — | `source_file.published_at`, and the `latest_<table>` views |

## Pre-1.0

The `2026jun30`, `2026aug5`, `2026aug21` and `2026sep26` builds predate the
data model; the
[README](https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/README.md#what-pubmed2db-produces)
lists the NDJSON fields each lacks. They carry no
version: no `pubmed2db_metadata` table and no `metadata.json`. Current
pubmed2db refuses their databases, and their tables differ from 1.0 in the ways
[listed under 1.0.0](#100). Unlike later builds, they are named for the day
their export finished rather than for their cutoff.
