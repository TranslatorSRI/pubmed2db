# What PubMed carries that pubmed2db does not store

PubMed's XML has more in it than pubmed2db reads. The data model's README lists
the elements left out
([What is not in the data](data-model/README.md#what-is-not-in-the-data)); this
page records how common each one is, because whether to store one is a question
about the corpus and the first answers were guesses. The citation graph was
described for months by one article's "~444 references", which turned out to be
twelve times the average.

Measured on 2026-12-01 with
[`scripts/measure_elements.py`](../scripts/measure_elements.py), over 720,000
records: 24 files spaced evenly through the 2026 baseline's 1,334. Every
baseline file but the last holds 30,000 records, in PMID order, so the pooled
figures estimate the corpus. Row estimates scale them to the baseline's 40.0M
records.

## How common each element is

| Element | Records carrying it | Rows, estimated | Stored? |
| --- | --- | --- | --- |
| `MeshHeadingList` | 82.0% | 348M headings | yes: `mesh_heading`, `mesh_qualifier` |
| `Abstract` | 73.2% | | yes: `abstract_text` |
| `ChemicalList` | 45.6% | 69M | no ([#97](https://github.com/TranslatorSRI/pubmed2db/issues/97)) |
| `KeywordList` | 32.3% | 72M | no ([#97](https://github.com/TranslatorSRI/pubmed2db/issues/97)) |
| `ReferenceList` | 30.3% | 444M | yes, since data model 1.1: `article_reference` ([#111](https://github.com/TranslatorSRI/pubmed2db/issues/111)) |
| `CommentsCorrectionsList` | 5.8% | 2.9M | no ([#99](https://github.com/TranslatorSRI/pubmed2db/issues/99)) |
| `DataBankList` | 1.2% | 4.0M accessions | no ([#20](https://github.com/TranslatorSRI/pubmed2db/issues/20)) |
| `SupplMeshList` | 0.6% | 0.2M | no ([#97](https://github.com/TranslatorSRI/pubmed2db/issues/97)) |

The database keeps every version of a record, so a per-version table holds more
rows than these. The 348M headings estimated here are 379M rows in the
2026-09-25 database, which also held that year's update files.

## Records a MeSH lookup cannot find

18.0% of records have no MeSH headings: 14.9% of all records have an abstract
and no headings, and 10.7% have keywords and no headings. `MedlineCitation`'s
attributes say why, and pubmed2db reads neither
([#98](https://github.com/TranslatorSRI/pubmed2db/issues/98)):

| `@Status` | Records | | `@IndexingMethod` | Records |
| --- | --- | --- | --- | --- |
| `MEDLINE` | 82.0% | | `Manual` | 63.3% |
| `PubMed-not-MEDLINE` | 15.7% | | `Automated` | 21.4% |
| `Publisher` | 1.9% | | absent | 11.4% |
| `In-Process` | 0.5% | | `Curated` | 3.9% |

An eight-file run also met `AutomatedAutomated` (2 records) and `"Automated"`
with the quotation marks inside the value (1), so neither attribute is a clean
enumeration.

## References

- Records with a `ReferenceList` average 36.6 references; the largest had 2,695.
  Over all records that is 11.1 each.
- 88.3% of references carry a PMID, which is about 390M PMID-to-PMID edges.
  1.7% have a DOI and no PMID, and 10.0% only the citation text.
- Every `ReferenceList` sat under `PubmedData`, none under `MedlineCitation`:
  218,092 of 218,092. That is the placement upstream's parser gets wrong
  ([FUTURE.md](../FUTURE.md), "TODO: investigate the two reference bugs").
  It holds for the 2026 baseline; earlier years' files were not read.

## Keywords, supplementary concepts and comment links

- **Keywords:** 82.3% are the authors' (`KeywordList/@Owner="NOTNLM"`), 16.6%
  NLM's, and the rest come from older indexing vocabularies (PIP 0.9%, KIE
  0.2%, NASA). The owner matters: in `pubmed26n0464` 99.0% of records carry a
  `KeywordList`, against under 1% in the files either side of it.
- **Supplementary concepts** (`SupplMeshName/@Type`): Disease 56.4%, Organism
  27.8%, Protocol 11.7%, Population 4.2%. They are the only place PubMed records
  a topic finer than a descriptor. Alzheimer Disease (D000544) has no
  descriptors below it in MeSH 2026, and its subtypes are supplementary
  concepts.
- **Comment and correction links** (`CommentsCorrections/@RefType`): 95.3% name
  the other record by PMID. `CommentOn` and `CommentIn` are 77.5% of links,
  `ErratumIn` and `ErratumFor` 17.5%, `UpdateOf` and `UpdateIn` 2.3%, and
  `RetractionIn` and `RetractionOf` 2.0%.

## How it changes through the baseline

Baseline files run oldest to newest, and almost everything here depends on the
record's age. A measurement from the newest files alone, which is what
`download --limit N` leaves on disk, finds keywords two to three times as often
as the corpus has them and MeSH headings a quarter as often. The last column is references per record,
over all the file's records.

| File | MeSH | Abstract, no MeSH | Keywords | Chemicals | Comment links | References | Refs/record |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `pubmed26n0001` | 100.0% | 0.0% | 0.3% | 82.6% | 0.1% | 10.5% | 2.0 |
| `pubmed26n0059` | 100.0% | 0.0% | 0.9% | 51.0% | 4.6% | 9.3% | 1.7 |
| `pubmed26n0117` | 100.0% | 0.0% | 0.4% | 57.6% | 0.6% | 9.3% | 2.3 |
| `pubmed26n0175` | 98.2% | 0.0% | 0.0% | 29.1% | 0.0% | 3.5% | 0.4 |
| `pubmed26n0233` | 100.0% | 0.0% | 0.5% | 62.7% | 0.1% | 11.4% | 2.5 |
| `pubmed26n0291` | 100.0% | 0.0% | 0.9% | 61.0% | 5.6% | 13.6% | 3.6 |
| `pubmed26n0348` | 97.3% | 1.5% | 0.8% | 58.4% | 9.0% | 9.2% | 2.8 |
| `pubmed26n0406` | 96.6% | 2.8% | 1.1% | 57.6% | 8.2% | 8.0% | 2.6 |
| `pubmed26n0464` | 100.0% | 0.0% | 99.0% | 49.4% | 0.0% | 4.3% | 0.4 |
| `pubmed26n0522` | 84.1% | 6.1% | 1.1% | 48.6% | 7.9% | 11.9% | 3.6 |
| `pubmed26n0580` | 94.1% | 4.8% | 0.1% | 53.7% | 9.1% | 16.5% | 5.5 |
| `pubmed26n0638` | 87.1% | 10.7% | 2.0% | 49.1% | 7.3% | 24.9% | 9.0 |
| `pubmed26n0696` | 79.4% | 15.8% | 3.0% | 46.5% | 7.4% | 27.5% | 10.1 |
| `pubmed26n0754` | 87.9% | 10.5% | 17.8% | 49.2% | 9.7% | 35.8% | 12.9 |
| `pubmed26n0812` | 81.4% | 16.6% | 35.0% | 44.5% | 7.8% | 44.1% | 15.9 |
| `pubmed26n0870` | 75.8% | 19.1% | 54.6% | 41.2% | 8.0% | 39.4% | 13.5 |
| `pubmed26n0928` | 74.3% | 21.8% | 60.5% | 39.3% | 9.1% | 45.0% | 16.2 |
| `pubmed26n0986` | 67.8% | 27.8% | 64.6% | 36.7% | 8.8% | 51.6% | 18.0 |
| `pubmed26n1043` | 74.3% | 22.3% | 65.0% | 36.4% | 9.5% | 56.7% | 22.3 |
| `pubmed26n1101` | 68.2% | 28.0% | 69.1% | 33.5% | 7.9% | 63.2% | 25.5 |
| `pubmed26n1159` | 55.2% | 42.6% | 77.9% | 31.1% | 5.1% | 74.6% | 31.1 |
| `pubmed26n1217` | 66.1% | 29.1% | 68.8% | 34.3% | 6.3% | 61.9% | 25.0 |
| `pubmed26n1275` | 59.0% | 29.4% | 71.7% | 30.6% | 5.3% | 61.1% | 25.2 |
| `pubmed26n1333` | 20.3% | 67.6% | 80.7% | 10.6% | 1.9% | 33.4% | 14.3 |

In the four newest of these files, about the newest sixth of PMIDs, half the
records have MeSH headings (50.1%), 42.2% have an abstract and no headings, and
74.8% have keywords. `pubmed26n1333` holds the newest records, most of them
not yet indexed.

## What a sample from efetch got wrong

The first attempt drew 1,000 random PMIDs and read them from Entrez `efetch`,
the method AGENTS.md recommends for questions about the corpus. On 956 records
it put references at 14.7 per record, a third above the 11.1 measured here: a
quantity that runs from 0 to 2,695 per record does not settle in a thousand
draws. Its shares of records carrying each element were within a few points.
Use the sample for "how common is this shape?" and the files for "how many
rows?".

## Measuring again

```bash
uv run python scripts/measure_elements.py --fetch 24 --per-file
```

It downloads the files it lacks into `data/measure/` (about 1 GB for 24,
outside the directories `load` reads) and takes about five minutes to read
them. A new baseline year is a reason to run it again: NLM revises old
records when it cuts one.
