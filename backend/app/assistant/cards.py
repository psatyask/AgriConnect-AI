"""Fact cards (OKF): short answers a person has checked, served before the PDF search.

Why: a card is ~40 tokens, a page passage is ~250, and a card cannot drift because someone read it and said yes.
How cards are made (nothing reaches the assistant until you approve it):

    cd backend
    python -m app.assistant.cards draft --limit 20   # the small model writes Q/A drafts from passages that hold facts
    python -m app.assistant.cards review             # you see passage + draft: y approve, n reject, e edit, q quit
    python -m app.assistant.cards list               # what is approved
    python -m app.assistant.cards remove 3 4 8       # take approved cards out of service by id

A draft is dropped automatically if its answer holds a number that is not in the passage.
"""
import argparse
import json
import logging
import re
import sys
from pathlib import Path

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import SessionLocal
from ..models import KnowledgeCard, KnowledgeChunk, KnowledgeDoc
from . import knowledge
from .grounding import numbers_in

log = logging.getLogger("assistant")
MIN_SIMILARITY = 0.55   # shortlist floor: a card this close (cosine) is only a CANDIDATE; the small model then decides (see judge)
MIN_QUERY_COVER = 0.6   # without embeddings: share of the asked words found in the card question...
MIN_CARD_COVER = 0.5    # ...and share of the card question's words found in the asked words

DRAFT_PROMPT = """You turn one passage from a farming guide into ONE fact card, or skip it.
A card is a question a farmer might ask and a short answer (max 2 sentences) using ONLY the passage. Keep numbers exactly as written.
The question must make sense on its own, with no one having seen the passage: never write "the passage", "the text", "the guide", "the figure",
"mentioned" or "according to". Name the subject in full (say "raw manure", not "it").
Skip (reply {{"skip": true}}) if the passage has no concrete fact, rule, number or definition, or is a table of contents, a list of figures or a caption.
Reply with JSON only: {{"question": "...", "answer": "..."}}

Passage:
{passage}"""


JUDGE_PROMPT = """Question A (from a farmer): {question}

Question B (a reviewed card): {cq}
Answer on the card: {ca}

Would the card's answer fully answer Question A? Say yes only if A and B ask for the same fact: same subject, same rule or figure, same scope.
Say no if the card covers a related but different fact (another period, rule, number or case), only one example or detail of what A asks in general, or only part of A.
Reply with one word: yes or no."""


def judge(question: str, card: KnowledgeCard) -> bool:
    """Small-model check that a shortlisted card really answers the question. Any doubt or failure means no (passage search takes over)."""
    from langchain_openai import ChatOpenAI
    from ..config import settings
    try:
        model = ChatOpenAI(model=settings.assistant_fast_model, api_key=settings.openai_api_key.strip(), timeout=20, max_retries=1)
        reply = model.invoke(JUDGE_PROMPT.format(question=question, cq=card.question, ca=card.answer)).content
        return str(reply).strip().lower().startswith("yes")
    except Exception:
        return False


def find(db: Session, query: str) -> dict | None:
    """The approved card that answers this question, or None. Meaning match when embeddings exist, else word overlap."""
    cards = db.scalars(select(KnowledgeCard).where(KnowledgeCard.status == "approved")).all()
    if not cards:
        return None
    best, best_score = None, 0.0
    qvec = knowledge.embed([query]) if any(c.embedding for c in cards) else None
    q = set(knowledge._tokens(query))
    shortlist = []
    for c in cards:
        if qvec and c.embedding:
            a, b = np.array(qvec[0]), np.array(c.embedding)
            score = float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))
            if score >= MIN_SIMILARITY:
                shortlist.append((score, c))
            continue
        else:
            ct = set(knowledge._tokens(c.question))
            hit = len(q & ct)
            score = hit / max(len(q), 1)
            ok = bool(q) and hit >= 2 and hit / len(q) >= MIN_QUERY_COVER and hit / len(ct) >= MIN_CARD_COVER
        if ok and score > best_score:
            best, best_score = c, score
    for score, c in sorted(shortlist, key=lambda x: -x[0])[:2]:   # the two closest by meaning; the first one the model accepts wins
        ok = judge(query, c)
        log.info("card judge: %.2f %r -> %s", score, c.question[:70], "yes" if ok else "no")
        if ok:
            best = c
            break
    if not best:
        return None
    doc = db.get(KnowledgeDoc, best.doc_id)
    return {"question": best.question, "answer": best.answer, "source": f"{doc.name}, p. {best.page}"}


# ---------------------------------------------------------------- making cards
VAGUE = re.compile(r"\b(passage|the text|the guide|figure \d|mentioned|according to|this section|the document)\b", re.I)


def _spread(db: Session) -> list[KnowledgeChunk]:
    """Passages from every document in turn (doc A, doc B, doc C, doc A ...), so drafts cover the whole library, not just the first PDF."""
    by_doc: dict[int, list[KnowledgeChunk]] = {}
    for ch in db.scalars(select(KnowledgeChunk).order_by(KnowledgeChunk.id)):
        by_doc.setdefault(ch.doc_id, []).append(ch)
    lists = list(by_doc.values())
    return [lst[i] for i in range(max(map(len, lists), default=0)) for lst in lists if i < len(lst)]


def draft(db: Session, model, limit: int) -> int:
    """Ask the small model for card drafts from passages that contain figures. Returns how many drafts were saved."""
    done = {r for (r,) in db.execute(select(KnowledgeCard.chunk_id).where(KnowledgeCard.chunk_id.is_not(None)))}
    saved = 0
    for ch in _spread(db):
        if saved >= limit:
            break
        if ch.id in done or not re.search(r"\d", ch.text):   # facts with numbers are the ones worth a reviewed card
            continue
        try:
            out = json.loads(re.search(r"\{.*\}", model.invoke(DRAFT_PROMPT.format(passage=ch.text)).content, re.S).group(0))
        except Exception:
            continue
        q, a = str(out.get("question", "")).strip(), str(out.get("answer", "")).strip()
        if out.get("skip") or not q or not a or len(a) > 400 or VAGUE.search(q):   # a question that only makes sense next to the passage is useless
            continue
        if not set(numbers_in(a)) <= set(numbers_in(ch.text)):    # a number the passage does not contain: drop the draft
            continue
        db.add(KnowledgeCard(chunk_id=ch.id, doc_id=ch.doc_id, page=ch.page, question=q, answer=a, status="draft"))
        db.commit()
        saved += 1
    return saved


def approve(db: Session, card: KnowledgeCard) -> None:
    card.status = "approved"
    vec = knowledge.embed([card.question])
    card.embedding = vec[0] if vec else None
    db.commit()


def review(db: Session) -> None:
    for card in db.scalars(select(KnowledgeCard).where(KnowledgeCard.status == "draft").order_by(KnowledgeCard.id)).all():
        chunk, doc = db.get(KnowledgeChunk, card.chunk_id), db.get(KnowledgeDoc, card.doc_id)
        print(f"\n--- {doc.name}, p. {card.page}\nPASSAGE: {chunk.text if chunk else '(removed)'}\n\nQ: {card.question}\nA: {card.answer}")
        while True:
            k = input("[y] approve  [n] reject  [e] edit  [q] quit > ").strip().lower()
            if k == "e":
                card.question = input("question: ").strip() or card.question
                card.answer = input("answer: ").strip() or card.answer
                continue
            break
        if k == "q":
            return
        if k == "y":
            approve(db, card)
        elif k == "n":
            card.status = "rejected"
            db.commit()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["draft", "review", "list", "remove"])
    ap.add_argument("ids", nargs="*", type=int, help="card ids to take out of service (remove)")
    ap.add_argument("--limit", type=int, default=20)
    args = ap.parse_args()
    with SessionLocal() as db:
        if args.action == "draft":
            sys.path.append(str(Path(__file__).resolve().parents[3]))  # repo root, where agents_backend.py lives
            from agents_backend import get_models
            models = get_models()
            if not models:
                raise SystemExit("OPENAI_API_KEY is not set.")
            print(f"saved {draft(db, models.fast, args.limit)} drafts; now run: python -m app.assistant.cards review")
        elif args.action == "review":
            review(db)
        elif args.action == "remove":
            for card in db.scalars(select(KnowledgeCard).where(KnowledgeCard.id.in_(args.ids))):
                card.status = "rejected"
            db.commit()
            print(f"removed {args.ids}")
        else:
            for c in db.scalars(select(KnowledgeCard).where(KnowledgeCard.status == "approved")):
                print(f"[{c.id}] {c.question}\n     {c.answer}")


if __name__ == "__main__":
    main()
