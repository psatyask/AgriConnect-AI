"""Fact cards: only approved cards are served, they win over passage search, and bad drafts are dropped."""
import pytest

from app.assistant import cards, knowledge
from app.assistant.tools import run
from app.db import SessionLocal
from app.models import KnowledgeCard, KnowledgeChunk, KnowledgeDoc

PASSAGE = "Prohibited substances cannot be applied for 36 months before harvest of an organic crop."


@pytest.fixture
def lib():
    with SessionLocal() as db:
        d = KnowledgeDoc(name="Transition Guide", sha256="y" * 64, pages=9)
        db.add(d)
        db.flush()
        c = KnowledgeChunk(doc_id=d.id, page=26, text=PASSAGE)
        db.add(c)
        db.commit()
        return d.id, c.id


def add_card(doc_id, chunk_id, status="approved", q="How many months must land be free of prohibited substances before harvest?", a="36 months."):
    with SessionLocal() as db:
        db.add(KnowledgeCard(doc_id=doc_id, chunk_id=chunk_id, page=26, question=q, answer=a, status=status))
        db.commit()


def test_approved_card_is_found_with_its_source(lib):
    add_card(*lib)
    with SessionLocal() as db:
        card = cards.find(db, "how many months free of prohibited substances before harvest")
        assert card["answer"] == "36 months." and card["source"] == "Transition Guide, p. 26"


@pytest.mark.parametrize("status", ["draft", "rejected"])
def test_unreviewed_cards_are_never_served(lib, status):
    add_card(*lib, status=status)
    with SessionLocal() as db:
        assert cards.find(db, "how many months free of prohibited substances before harvest") is None


def test_a_loosely_related_question_does_not_match_a_card(lib):
    add_card(*lib)
    with SessionLocal() as db:
        assert cards.find(db, "prohibited substances") is None          # 2 words, but covers too little of the card
        assert cards.find(db, "what is the best tomato variety") is None


def test_tool_returns_the_card_instead_of_passages(lib):
    add_card(*lib)
    with SessionLocal() as db:
        out = run(db, "US", "search_knowledge", {"query": "how many months free of prohibited substances before harvest"})
        assert out["reviewed_answer"]["answer"] == "36 months." and "passages" not in out and out["sources"] == ["Transition Guide, p. 26"]
        out = run(db, "US", "search_knowledge", {"query": "36 months harvest organic crop"})   # no card matches: normal search
        assert out["passages"][0]["source"] == "Transition Guide, p. 26"


def test_meaning_match_when_embeddings_exist(lib, monkeypatch):
    add_card(*lib)
    with SessionLocal() as db:
        card = db.query(KnowledgeCard).one()
        monkeypatch.setattr(knowledge, "embed", lambda t: [[1.0, 0.0]] * len(t))
        cards.approve(db, card)                                         # approval stores the question's embedding
        assert card.embedding == [1.0, 0.0]
        assert cards.find(db, "totally different words")["answer"] == "36 months."
        monkeypatch.setattr(knowledge, "embed", lambda t: [[0.0, 1.0]] * len(t))
        assert cards.find(db, "totally different words") is None


class FakeModel:
    def __init__(self, reply): self.reply = reply
    def invoke(self, _prompt):
        return type("R", (), {"content": self.reply})()


def test_draft_saves_grounded_cards_only(lib):
    with SessionLocal() as db:
        good = FakeModel('{"question": "How long before harvest?", "answer": "36 months."}')
        assert cards.draft(db, good, 5) == 1
        assert db.query(KnowledgeCard).one().status == "draft"
        assert cards.draft(db, good, 5) == 0                            # the passage already has a card


@pytest.mark.parametrize("reply", ['{"question": "q", "answer": "It is 18 months."}',     # number not in the passage
                                   '{"skip": true}', "not json at all"])
def test_draft_drops_ungrounded_skipped_or_unreadable(lib, reply):
    with SessionLocal() as db:
        assert cards.draft(db, FakeModel(reply), 5) == 0 and db.query(KnowledgeCard).count() == 0
