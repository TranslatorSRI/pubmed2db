"""scripts/measure_elements.py: counting the PubMed elements nothing stores.

Its numbers decide whether a table is worth adding (#71 waited on one), so the
counting rules that are easy to get wrong are pinned here on a file small
enough to count by eye.
"""

from __future__ import annotations

import gzip
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "measure_elements.py"

_FILE = """<?xml version="1.0" encoding="utf-8"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation Status="MEDLINE" IndexingMethod="Automated" Owner="NLM">
      <PMID Version="1">1</PMID>
      <Article>
        <Abstract><AbstractText>Text.</AbstractText></Abstract>
      </Article>
      <ChemicalList>
        <Chemical><RegistryNumber>0</RegistryNumber>
          <NameOfSubstance UI="D000001">A</NameOfSubstance></Chemical>
      </ChemicalList>
      <SupplMeshList>
        <SupplMeshName Type="Disease" UI="C536594">Alzheimer disease type 2</SupplMeshName>
      </SupplMeshList>
      <CommentsCorrectionsList>
        <CommentsCorrections RefType="ErratumIn">
          <RefSource>J Ex. 2020;1:1</RefSource><PMID Version="1">9</PMID>
        </CommentsCorrections>
        <CommentsCorrections RefType="CommentIn">
          <RefSource>J Ex. 2020;1:2</RefSource>
        </CommentsCorrections>
      </CommentsCorrectionsList>
      <MeshHeadingList>
        <MeshHeading><DescriptorName UI="D000544">Alzheimer Disease</DescriptorName></MeshHeading>
      </MeshHeadingList>
    </MedlineCitation>
    <PubmedData>
      <ReferenceList>
        <Reference><Citation>One.</Citation>
          <ArticleIdList><ArticleId IdType="pubmed">7</ArticleId>
            <ArticleId IdType="doi">10.1/a</ArticleId></ArticleIdList></Reference>
        <ReferenceList>
          <Title>Further reading</Title>
          <Reference><Citation>Two.</Citation>
            <ArticleIdList><ArticleId IdType="doi">10.1/b</ArticleId></ArticleIdList></Reference>
          <Reference><Citation>Three, a book.</Citation></Reference>
        </ReferenceList>
      </ReferenceList>
    </PubmedData>
  </PubmedArticle>
  <PubmedArticle>
    <MedlineCitation Status="PubMed-not-MEDLINE" Owner="NLM">
      <PMID Version="1">2</PMID>
      <Article>
        <Abstract><AbstractText>Text.</AbstractText></Abstract>
      </Article>
      <KeywordList Owner="NOTNLM">
        <Keyword MajorTopicYN="N">software</Keyword>
        <Keyword MajorTopicYN="N">phylogenetics</Keyword>
      </KeywordList>
    </MedlineCitation>
  </PubmedArticle>
  <DeleteCitation><PMID Version="1">3</PMID></DeleteCitation>
</PubmedArticleSet>
"""


@pytest.fixture(scope="module")
def measure():
    spec = importlib.util.spec_from_file_location("measure_elements", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tally(measure, tmp_path):
    path = tmp_path / "pubmed26n0001.xml.gz"
    with gzip.open(path, "wb") as out:
        out.write(_FILE.encode())
    return measure.measure_file(path)


def test_counts_records_carrying_each_element(tally):
    """A share is of PubmedArticle records; a DeleteCitation is not one."""
    assert tally["records"] == 2
    assert tally["has:MeshHeadingList"] == 1
    assert tally["has:KeywordList"] == 1
    assert tally["has:SupplMeshList"] == 1
    assert tally["rows:Keyword"] == 2
    assert tally["keyword-owner:NOTNLM"] == 2
    assert tally["suppl:Disease"] == 1
    assert tally["status:PubMed-not-MEDLINE"] == 1
    assert tally["indexing:Automated"] == 1
    assert tally["indexing:(none given)"] == 1


def test_counts_what_a_mesh_lookup_would_miss(tally):
    """The second record has an abstract and keywords, and no MeSH headings."""
    assert tally["has:Abstract, no MeshHeadingList"] == 1
    assert tally["has:KeywordList, no MeshHeadingList"] == 1


def test_references_in_a_nested_list_are_counted_once(tally):
    """A ReferenceList may hold another; its references belong to one record."""
    assert tally["has:ReferenceList"] == 1
    assert tally["rows:Reference"] == 3
    assert tally["max:Reference"] == 3
    assert tally["reflist-under:PubmedData"] == 1


def test_a_reference_is_classed_by_its_best_identifier(tally):
    """One with a PMID and a DOI counts as having a PMID, the join a graph needs."""
    assert tally["ref:with a PMID"] == 1
    assert tally["ref:DOI but no PMID"] == 1
    assert tally["ref:citation text only"] == 1


def test_comment_links_are_split_by_whether_they_name_a_pmid(tally):
    assert tally["link:ErratumIn"] == 1
    assert tally["link:CommentIn"] == 1
    assert tally["linked-by:PMID"] == 1
    assert tally["linked-by:text"] == 1


def test_pooling_sums_counts_and_keeps_the_largest_maximum(measure, tally):
    other = measure.Counter({"records": 5, "max:Reference": 9, "rows:Reference": 9})
    total = measure.pool([tally, other])
    assert total["records"] == 7
    assert total["rows:Reference"] == 12
    assert total["max:Reference"] == 9


def test_rendering_names_every_breakdown(measure, tally):
    text = measure.render(tally, title="one file")
    assert "one file: 2 records" in text
    assert " 50.0%  KeywordList" in text
    assert "references per record that has any: mean 3.0, max 3" in text
    assert "PubMed-not-MEDLINE" in text


def test_evenly_spaced_leaves_out_the_short_last_file(measure):
    """The last baseline file is the only one not full, so pooling skips it."""
    names = [f"pubmed26n{i:04d}.xml.gz" for i in range(1, 13)]
    chosen = measure.evenly_spaced(names, 3)
    assert chosen == ["pubmed26n0001.xml.gz", "pubmed26n0006.xml.gz", "pubmed26n0011.xml.gz"]
    assert measure.evenly_spaced(names, 1) == ["pubmed26n0006.xml.gz"]
    assert len(measure.evenly_spaced(names, 50)) == 11
