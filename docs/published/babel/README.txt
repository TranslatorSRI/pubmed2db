pubmed2db public builds
=======================

Citation metadata for every article in PubMed's bulk files, as gzipped
NDJSON: one JSON record per PMID, with its title, journal, dates,
publication types, DOI and PMC ID. ABSTRACTS ARE NOT INCLUDED.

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

The abstracts are then removed. No other field is changed.

What is here
------------
Each directory is one build, named for the UTC date NLM posted the last
update file in it (2026dec16). It holds:
- pubmed_metadata_*.ndjson.gz  the records
- metadata.json                record count, source files, code version
- SHA256SUMS                   check with: sha256sum -c SHA256SUMS
- schema.json                  each field's type and meaning (builds from
                               data model 1.1 on)
- source_file.csv              every NLM file loaded, with NLM's MD5
- manifests/                   summary of the build's validation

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
