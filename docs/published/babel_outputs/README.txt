pubmed2db full builds
=====================

SOME ABSTRACTS IN THESE FILES MAY BE PROTECTED BY COPYRIGHT. The records
here and the databases include PubMed's abstracts, whose copyright may
belong to the journal, publisher or authors. Nothing here grants any
right to them, and the per-article copyright statements PubMed carries
are not included: look the article up in PubMed for those. Before
redistributing abstracts, decide whether you may. NLM advises consulting
legal counsel:
  https://www.nlm.nih.gov/databases/download.html

These builds are for the NCATS Biomedical Data Translator's own use.
Everyone else, and anyone who does not need the abstracts, should use
the public builds instead. They hold the same records without them:
  https://stars.renci.org/var/babel/pubmed2db/

Source: National Library of Medicine (NLM).

THESE FILES DO NOT REFLECT THE MOST CURRENT DATA AVAILABLE FROM NLM.
Each build is a snapshot and is not updated. NLM adds, revises and
deletes records daily; for current data, use PubMed or the files below.

How a build is made
-------------------
pubmed2db downloads NLM's annual baseline and every daily update file
posted since, loads them into a database, and exports the latest version
of each record, leaving out records NLM has deleted:
- Baseline:     https://ftp.ncbi.nlm.nih.gov/pubmed/baseline/
- Update files: https://ftp.ncbi.nlm.nih.gov/pubmed/updatefiles/
- By FTP:       ftp://ftp.ncbi.nlm.nih.gov/pubmed/
- NLM's README and terms:
                https://ftp.ncbi.nlm.nih.gov/pubmed/README.txt
Journal names come from
https://ftp.ncbi.nlm.nih.gov/pubmed/J_Entrez.txt
and journals' publication years, in the databases only, from
https://ftp.nlm.nih.gov/projects/serfilelease/

What is here
------------
Each directory is one build, named for the UTC date NLM posted the last
update file in it (2026dec16). It holds:
- pubmed_metadata_*.ndjson.gz  one JSON record per PMID, with its title,
                               journal, dates, publication types, DOI,
                               PMC ID and abstract
- metadata.json                record count, source files, code version
- SHA256SUMS                   check with: sha256sum -c SHA256SUMS
- schema.json                  each field's type and meaning (builds from
                               data model 1.1 on)
- source_file.csv              every NLM file loaded, with NLM's MD5
- manifests/                   the validation report and a list of PMIDs
- pubmed.duckdb                with some builds only: a DuckDB database
                               of every version of every record, with
                               authors, MeSH headings and grants

Builds before 2026nov08 hold less, and are named for the day their
export finished. The first link below lists what each one lacks.

Fields: https://github.com/TranslatorSRI/pubmed2db/blob/main/docs/data-model/README.md
Code:   https://github.com/TranslatorSRI/pubmed2db
Issues: https://github.com/TranslatorSRI/pubmed2db/issues

Terms
-----
NLM's terms apply to this data: see its README, above. If you
redistribute it, they ask you to credit NLM, and either keep it current
or say clearly that it is not. NLM makes no warranty about the data.
pubmed2db is not affiliated with or endorsed by NLM, NIH or HHS.
PubMed is a registered trademark of HHS.
