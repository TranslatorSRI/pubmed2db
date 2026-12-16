# Future work & known limitations

Tracked follow-ups for pubmed2db. This is the initial implementation; the items
below are deliberately deferred.

When an item here gets its own issue, link the issue number in the entry (`(#30)`).
When that issue closes, **delete the entry** — the issue is the record from then
on, and a copy left here rots into a contradiction of the code.

## Integrations / goals

- **A Parquet export, if someone needs one.** `export --format parquet` wrote
  one Parquet file per table, current versions by default or the whole history
  with `--all`, with `metadata.json` beside it. It shipped in `v1.0` and
  `v1.1.0`, but no data build ran it (each ran `--format json`), it had no
  consumers and had never been run at corpus scale, so it was removed in
  `v1.2.0` (#81). To bring it back, revert #81's two commits: the code and
  tests (e5a9a32, the newest hit of `git log -S export_parquet -- src`), then
  the docs (2db5199, the commit after it). Then:
  - restoring an output is a **minor** data model bump, with a changelog entry
    and a golden file (AGENTS.md);
  - give its snapshot the same DuckDB settings as the JSON export's before
    running it on the cluster, whose exports were refused allocations without them
    (#42);
  - measure it at corpus scale before relying on it. #29 asked for that
    measurement and was closed with the removal; it is background, not this
    entry's issue, so its closing is no reason to delete the entry.
  Until then, DuckDB writes any table out directly:
  `COPY latest_article TO 'article.parquet' (FORMAT PARQUET)` against the
  database.
- **Replace Babel's PubMed downloader.** Wire this tool into
  `NCATSTranslator/Babel` `src/createcompendia/publications.py` so Babel reuses
  these downloads/exports instead of its own wget+TSV pipeline. Sharing the
  download cache works via `PYSTOW_HOME`.
- **Confirm the Node Annotator JSON contract — and do it before the next
  production export.** We emit sharded NDJSON, one document per line keyed
  `PMID:<id>` with the DocumentMetadataAPI fields. Verify this matches what Node
  Annotator's ElasticSearch ingest expects (id field, shard sizing, gzip).
  **Two things changed under the ingest's feet** and neither can be checked from
  this repo, because the consumer lives outside it:
  - **Shards are gzipped by default now.** `data/json/pubmed_metadata_*.ndjson`
    becomes `*.ndjson.gz`. `validate` handles both (`find_shards` matches either
    extension), which is the *only* consumer this repo can speak for. If the
    ingest globs `*.ndjson` or does not decompress, it reads **nothing** — an
    empty ingest, not an error, which is the worst shape for a failure to take.
    `--no-gzip` restores the old artifact if the answer is no.
  - **`pub_month` can carry a year** ([#43](https://github.com/TranslatorSRI/pubmed2db/issues/43)).
    A cross-year `MedlineDate` exports `"pub_month": "Dec-1999 Jan"`
    (PMID:10188493, ~1 in 5,773 records), verbatim as PubMed wrote it. The
    verbatim `pub_date` field (#17) gives consumers a clean string to render
    from, but does not by itself answer whether the odd `pub_month` is
    acceptable alongside it. Answering "blank it instead" is a one-line gate in
    the export — and one that has to be made *before* a whole-corpus run.
  - **Shard names lost their zero padding.** `pubmed_metadata_00000.ndjson`
    became `pubmed_metadata_0.ndjson.gz`: DuckDB's `PER_THREAD_OUTPUT` names
    files from `FILENAME_PATTERN '{i}'`, which emits a bare index. Anything
    globbing `pubmed_metadata_*` is unaffected; anything matching the padded
    form, or relying on the files sorting lexically past nine, is not.

## Validation (`validate`)

- **Richer deletion status** (#30). Deletion confirmation currently treats
  "efetch returns nothing" as deleted. Entrez `esummary` distinguishes deleted
  vs. merged/moved records; use it to label merges explicitly rather than
  surfacing them as "still live → review manually".
- **Semantic field tolerance** (#31). Journal name/abbrev come from the journal
  dimension (`J_Entrez.txt`), not the article XML, so they are compared as *soft*
  (warning-only) fields; revisit if a stricter journal cross-check is wanted.
  Worth knowing before that revisit: `journal.title` is `J_Entrez.txt`'s
  `JournalTitle`, which is byte-identical to what `esummary` and `efetch` serve
  (see [`docs/JournalCatalog.md`](./docs/JournalCatalog.md)), so the two sides
  agree far more often than "different source" suggests — which makes a hard
  check more viable than the current wording implies.

## Upstream dependency (`cthoyt/pubmed-downloader`)

The dependency is pinned `<0.2` because we call private APIs (`_extract_article`,
`_ensure_urls`); re-test before raising the ceiling.

- **`cites_pubmed_ids` never matches, but we no longer care.** `_extract_article`
  searches `medline_citation.findall(".//ReferenceList/Reference")`, but PubMed
  nests `<ReferenceList>` under `<PubmedData>`, so `Article.cites_pubmed_ids` is
  **always empty** on real data. We dropped the citation graph rather than fix it
  (see below), so this affects nothing we store — but it is still a real upstream
  bug, and `parse._cited_pmids` plus `test_cited_pmids_is_parked_but_works` keep a
  working counter-example for whenever it gets reported.
- **Revert `parse._article_ids`** once upstream stops over-collecting. It gathers
  `pubmed_data.findall(".//ArticleIdList/ArticleId")`, and that `.//` descends into
  `<ReferenceList>`, so every *cited* reference's DOI/PMID is attributed to the
  citing article — silently wrong rows in `article_id`, proportional to reference
  count. We use the direct `PubmedData/ArticleIdList/ArticleId` path (and drop the
  redundant `pubmed` self-ID). `test_article_ids_exclude_reference_ids` pins it.
- **The citation graph is not stored — decided, not deferred** (#71).
  `reference_citation` was removed on size: measured since, it would be about
  440M rows, more than any table in the database (`docs/UnstoredElements.md`,
  "References"). Citation analysis joins an external graph by PMID instead (#102).
  `parse._cited_pmids` is parked (uncalled) with re-enabling instructions in its
  docstring, and `test_no_reference_citation_table` keeps it from creeping back.

### TODO: investigate the two reference bugs before reporting them upstream (#34)

Nothing has been filed against `cthoyt/pubmed-downloader` for either, and nothing
should be until the open items below are answered. (The journal-model fix is the
exception: filed and merged as <https://github.com/cthoyt/pubmed-downloader/pull/16>.
Its maintainer will not consider a pull request or issue whose text or code is
AI-generated, so whatever we report must be written by hand.)

Real-data evidence gathered on the `add-doi-and-pmcids` branch, which found the
`article_id` bug independently:

- [x] **`article_id` contamination is real and large.** PMID:41136637 alone
  contributed 426 cited references' DOIs alongside its own.
- [x] **`reference_citation` really is always empty.** 0 rows from 14,201 real
  articles whose records carry hundreds of references between them — so the
  failure is total, not a partial-match edge case.

Still open:

- [ ] **Confirm `<ReferenceList>` placement across release years.** The 14,201-article
  sample shows the current layout puts it under `<PubmedData>`; verify it was never
  under `<MedlineCitation>` in older baselines. If both placements occur
  historically, upstream's selector isn't simply wrong and the report changes shape.
  In the 2026 baseline all 218,092 lists in 24 files spread across it sit under
  `<PubmedData>` (`docs/UnstoredElements.md`, "References"), so every era of
  record is covered as PubMed serves it now; earlier years' files are still unread.
- [ ] **Audit upstream's other `.//` selectors for the same over-reach.** Partly
  done — auditing found `cites_pubmed_ids` as the second instance. Still unchecked:
  `pubmed_data.findall(".//History/PubMedPubDate")` (looks safe only because
  `<Reference>` has no `<History>` — confirm), and the abstract/MeSH/author
  selectors. There may be one report to file, not two.
- [ ] **Check which versions are affected.** We tested 0.0.14 and 0.1.0; both have the
  two `.//` selectors. Establish the
  range before claiming one in a report.
- [ ] **Validate `_article_ids` against real data**, not just the fixture: records
  carrying unusual `ArticleId` types, and any whitespace or empty values it would
  silently drop. (`_cited_pmids` needs this only if the citation graph is ever
  revived.)
- [ ] **Then decide: report upstream, or keep the workaround local.** Only after
  the above. Also worth deciding at that point whether our other additions (raw
  `PubDate` components, `DeleteCitation` handling) are worth contributing.

## Scale & performance (full PubMed is ~38M articles, ~1500+ files)

- **Loader throughput — done (serial).** `load.load_parsed` inserts each
  file's rows columnar via Arrow `INSERT ... SELECT` (~200k rows/s) instead of
  row-by-row `executemany` (~2.5k rows/s), cutting per-file load from ~20 min to
  ~5–6 s against a small database. At corpus scale it was 30 s/file on an empty
  database rising to ~65 s/file by the end of the baseline — 21h 29m for 1,636
  files on 2026-09-25. That growth is *not* DuckDB's: measured locally against
  a database grown to 26 GB, the delete, insert and commit together stay under
  a second per file (`slurm/README.md` → "Running `load`: how long"), and the
  per-file `DELETE` the issue suspected is pruned by zone maps. The cluster's
  per-phase figures, now on every `loaded` line, are the next measurement.
- **Loader parallelism — done (#68, v1.3).** `pubmed2db stage --workers N`
  parses files in a process pool into per-file Parquet shards (typed from the
  schema, with a manifest), and `load` inserts them 50 files per transaction
  from `read_parquet`; `03-stage.sbatch` and `04-load.sbatch` are the two
  steps. Streaming the XML (#25) came first, since each worker's footprint
  multiplies. Overlapping parse with insert (#26) is moot: the parse no longer
  runs in the inserting process. Still to measure on the cluster: the staged
  load's wall time and peak RSS, `preserve_insertion_order = false` for the
  bulk insert (it trades per-file row contiguity, which is what keeps the
  `DELETE` cheap, for a fully parallel insert), and the group size.
- **`latest_article` view** runs a window over the entire `article` table on every
  read. At full scale, consider an index on `article(pmid, file_order_key)` or
  materializing the latest set into a table before export.
- **No indexes** are created on the big per-version tables yet (kept lean for bulk
  load). Add them if interactive querying of the DB becomes a use case.

## Data fidelity

- **`MedlineDate` ranges — `pub_year` and `pub_month` done, `pub_day` blank by
  design.** Records whose `PubDate` is a season or a range carry no `<Year>`;
  PubMed puts the whole thing in `<MedlineDate>` ("1998 Spring", "1978 Jul-Aug",
  "1998 Dec-1999 Jan"). The export recovers the leading 4-digit year via
  `export._year_from_medline_date`, which a full-corpus `validate` run showed was
  the single largest source of export/Entrez disagreement (18 of 20 sampled
  mismatches). Confirmed against the archival XML rather than inferred:
  `pubmed26n0005.xml.gz` holds PMID 152567 as
  `<MedlineDate>1978 Jul-Aug</MedlineDate>` with no `<Year>` element, and **3,625
  of that file's 30,000 records (12%)** are the same shape — 127 distinct date
  strings, every one of which yields a year, none disagreeing with any other
  4-digit run in the string. `pub_month` now takes the rest of that string
  verbatim (issue #14, `export._month_from_medline_date`), since the spec's own
  PMID:8000234 example expects `"Sep-Dec"`. `pub_day` stays empty — a range has
  no single day, and the spec example leaves it blank too.
  **Measured, and the answer is "rare but real".** `<Season>` *does* appear in
  the archival XML, so reading it is load-bearing rather than insurance:
  `pubmed26n1334.xml.gz` (a 2026 baseline file) carries 6 `<Season>` elements
  against 41 `<MedlineDate>` and 4,989 `<PubDate>`, and `pubmed26n1595.xml.gz`
  (an update) carries 1 against 232 and 18,079. Every one observed was the
  `<Year>` + `<Season>` pairing (`Winter`, `Fall`) rather than a range, which is
  the shape `export.pub_date` converges with the `<MedlineDate>` form. Roughly
  0.1% of records in the baseline sampled and 0.006% in the update — small
  enough that a corpus-wide figure is still worth taking from the first full
  load, large enough that dropping the `<Season>` branch would silently blank
  the month on thousands of records.
- **No `sortpubdate` equivalent.** NCBI `esummary` ships *two* date
  representations: `pubdate`, the verbatim string (which we now mirror as
  `pub_date`), and `sortpubdate`, a normalized `YYYY/MM/DD` sort key. We took only
  the first, because nothing downstream range-filters yet — the ElasticSearch
  ingest indexes `pub_year`. Add the second if a consumer ever needs ordering or
  a date range, rather than making them parse `pub_year` + `pub_month`; note
  NCBI's own answer for an unparseable range is to fall back to January of the
  leading year (`"1998 Dec-1999 Jan"` → `1998/01/01`), i.e. it drops precision
  rather than guessing.
- **The PMCID CURIE prefix is interim** ([#33](https://github.com/TranslatorSRI/pubmed2db/issues/33)).
  We emit `PMC:PMC1234567`, following Babel: `src/prefixes.py` says `PMC`, and
  Babel's published compendia use `PMC:` throughout. Translator has not decided.
  Biolink registers `PMC` on `biolink:Publication` and `PMCID` on
  `biolink:JournalArticle`
  ([biolink-model#1366](https://github.com/biolink/biolink-model/issues/1366)),
  Babel's own choice is open in
  [Babel#1044](https://github.com/NCATSTranslator/Babel/issues/1044), and neither
  the Core Components specification
  ([CCWG#15](https://github.com/NCATSTranslator/Core-Components-Working-Group/issues/15))
  nor the DocumentMetadataAPI README carries a PMC example. The production
  endpoint resolves PMCIDs under neither form. When they rule, the change is
  one value in `export.ID_PREFIXES` plus a re-export, since `identifiers` is
  derived at export and never stored. `test_docs_spell_pmc_ids_with_the_exported_prefix`
  then lists every doc example left to update. After data model 1.0, that is a
  major bump affecting only the NDJSON.
- **`ELocationID` DOIs are not read** (#35). The exported `identifiers` come from
  `PubmedData/ArticleIdList` only — the same place Babel reads, and the
  authoritative one. A DOI can also appear as
  `Article/ELocationID[@EIdType="doi"]`, normally as a duplicate; parse it as a
  fallback if records ever turn up with the latter but not the former.
- **Grounding is off.** We call `pubmed_downloader`'s parser with every grounder
  `None` (no MeSH/ROR/ORCID lookups). Data model 1.0 dropped the always-NULL
  `author_affiliation.ror` column rather than ship it empty, so grounding would
  return as new columns (a minor version bump). The library's `[process]` extra
  (pyobo/orcid-downloader) could enable it if needed — at significant
  dependency and runtime cost. Note that PubMed's own
  `AffiliationInfo/Identifier` (ROR, GRID, ISNI) is not read either; that needs
  no grounding at all.

## Misc

- **MD5 verification — done.** `download --verify` now hashes only files that are
  new or whose published checksum moved, so re-syncing an unchanged baseline costs
  no local I/O and verification can stay on by default. It no longer detects
  corruption that appears *after* a successful download; if that ever matters, add
  an explicit `--reverify` sweep rather than re-hashing on every run.
- **DeleteCitation re-add edge case** is handled (delete then later re-add) by the
  `latest_article` view comparing max delete order vs the latest article order, but
  is only covered by synthetic fixtures — worth confirming against real data if it
  ever occurs.
