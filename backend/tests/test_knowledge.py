"""The document library: chunking, ingest, keyword + meaning search. PDFs are replaced by page text so no files are needed."""
from pathlib import Path

import pytest

from app.assistant import knowledge
from app.db import SessionLocal
from app.models import KnowledgeChunk, KnowledgeDoc

PAGES = [
    (1, "Organic producers must not apply prohibited substances to land for 36 months before the harvest of an organic crop. "
        "This three year period is called the transition."),
    (2, "Cover crops protect the soil from erosion. Rye and clover smother weeds and add organic matter to the field."),
    (3, "Compost is made from manure and straw. The ideal carbon to nitrogen ratio for microbes is 24:1."),
]


@pytest.fixture
def library(tmp_path, monkeypatch):
    """Ingest a fake PDF (page text injected) and return the file path."""
    monkeypatch.setattr(knowledge, "read_pdf", lambda path: PAGES)
    f = tmp_path / "Organic_Guide-2020.pdf"
    f.write_bytes(b"fake pdf bytes")
    with SessionLocal() as db:
        knowledge.ingest_pdf(db, f)
    return f


def test_chunking_keeps_pages_whole_and_rejoins_hyphenated_words():
    long_page = " ".join(f"Sentence number {i} about cover crops and soil health in organic fields." for i in range(60))
    chunks = knowledge.chunk_page(long_page)
    assert len(chunks) > 1 and all(len(c) <= knowledge.CHUNK_CHARS + 200 for c in chunks)
    assert knowledge.chunk_page("short") == []                                  # covers and blank pages are skipped
    assert "transition" in knowledge.chunk_page("The tran-\nsition period is three years long and costs a lot of money to farmers.")[0]


def test_ingest_names_the_document_and_skips_a_file_already_loaded(library):
    with SessionLocal() as db:
        doc = db.query(KnowledgeDoc).one()
        assert doc.name == "Organic Guide 2020" and doc.pages == 3
        assert db.query(KnowledgeChunk).count() == 3
        assert knowledge.ingest_pdf(db, library).startswith("skipped")           # same content: no duplicates
        assert db.query(KnowledgeChunk).count() == 3


def test_keyword_search_finds_the_exact_passage_with_document_and_page(library):
    with SessionLocal() as db:
        hit = knowledge.search(db, "How many months before harvest can prohibited substances not be used?")[0]
        assert hit["page"] == 1 and hit["doc"] == "Organic Guide 2020" and "36 months" in hit["text"]
        assert knowledge.search(db, "ideal carbon to nitrogen ratio")[0]["page"] == 3


def test_a_question_the_library_does_not_cover_returns_nothing(library):
    with SessionLocal() as db:
        assert knowledge.search(db, "quantum blockchain farming") == []          # one shared word is not enough
        assert knowledge.search(db, "") == []


def test_meaning_search_finds_a_passage_that_shares_no_words(library, monkeypatch):
    """Embeddings: "keeping weeds down" has no word in common with page 2, but its vector is close."""
    vectors = {"Cover crops": [1.0, 0.0], "Organic producers": [0.0, 1.0], "Compost": [0.0, 0.9]}

    def fake_embed(texts):
        return [next((v for k, v in vectors.items() if t.startswith(k)), [1.0, 0.05] if "weeds down" in t else [0.0, 0.0]) for t in texts]

    monkeypatch.setattr(knowledge, "embed", fake_embed)
    with SessionLocal() as db:
        assert knowledge.embed_missing(db) == 3
        assert knowledge.search(db, "keeping weeds down")[0]["page"] == 2
        monkeypatch.setattr(knowledge, "embed", lambda t: [[0.0, 0.0]] * len(t))   # similarity 0 to everything: below the floor
        assert knowledge.search(db, "zzz qqq") == []


def test_embed_missing_does_nothing_without_a_key(library, monkeypatch):
    monkeypatch.setattr(knowledge, "embed", lambda t: None)
    with SessionLocal() as db:
        assert knowledge.embed_missing(db) == 0
        assert db.query(KnowledgeChunk).filter(KnowledgeChunk.embedding.is_not(None)).count() == 0


def test_pretty_name_drops_upload_prefixes():
    assert knowledge.pretty_name(Path("88984c02-Organic_Practices_Factsheet.pdf")) == "Organic Practices Factsheet"
