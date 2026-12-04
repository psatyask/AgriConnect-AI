"""The document library: PDFs are split into page passages, stored, and searched two ways at once.

  keywords  BM25 word matching (finds exact terms like "36 months", "PAMS")
  meaning   embeddings + cosine similarity (finds "how do I keep weeds down" when the text says "smother weeds")

The two ranked lists are merged with reciprocal rank fusion. Without an OpenAI key only the keyword search runs.
Passages always carry the document name and page, so every answer can cite where it came from.
"""
import hashlib
import logging
import re
from pathlib import Path

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import KnowledgeChunk, KnowledgeDoc

log = logging.getLogger("assistant")
CHUNK_CHARS = 900        # target passage size
MIN_CHARS = 60           # pages with less text than this (covers, blanks) are skipped
EMBED_MODEL = "text-embedding-3-small"
MIN_SIMILARITY = 0.30    # below this cosine similarity a passage is not about the question (starting value; tune with the evals)
STOP = set("the a an and or of to in on for with is are was were be do does did how what which who when where why can i my me it its this that from by at as about before after if not no".split())


# ---------------------------------------------------------------- embeddings (the only network call here)
def embed(texts: list[str]) -> list[list[float]] | None:
    """Embed texts with OpenAI. Returns None when there is no key, so callers fall back to keyword search."""
    if not settings.assistant_configured or not texts:
        return None
    from langchain_openai import OpenAIEmbeddings
    return OpenAIEmbeddings(model=EMBED_MODEL, api_key=settings.openai_api_key.strip()).embed_documents(texts)


# ---------------------------------------------------------------- reading and chunking
def pretty_name(path: Path) -> str:
    """Organic_Practices_Factsheet.pdf -> Organic Practices Factsheet"""
    return re.sub(r"\s+", " ", re.sub(r"[_-]+", " ", re.sub(r"^[0-9a-f]{8}-", "", path.stem))).strip()


def chunk_page(page_text: str) -> list[str]:
    """Split one page into passages of about CHUNK_CHARS, on paragraph or sentence edges. Never crosses pages (exact citations)."""
    t = re.sub(r"-\n(?=[a-z])", "", page_text)            # re-join words hyphenated across lines
    t = re.sub(r"(?<!\n)\n(?!\n)", " ", t)                # single line breaks inside a paragraph become spaces
    t = re.sub(r"[ \t]+", " ", t).strip()
    if len(t) < MIN_CHARS:
        return []
    pieces = [p.strip() for p in re.split(r"\n\s*\n|(?<=[.!?])\s+(?=[A-Z])", t) if p.strip()]
    chunks, cur = [], ""
    for p in pieces:
        if cur and len(cur) + len(p) > CHUNK_CHARS:
            chunks.append(cur)
            cur = ""
        cur = f"{cur} {p}".strip()
    if cur:
        chunks.append(cur)
    return chunks


def read_pdf(path: Path) -> list[tuple[int, str]]:
    """(page number, text) for every page that has text."""
    from pypdf import PdfReader
    return [(n, page.extract_text() or "") for n, page in enumerate(PdfReader(str(path)).pages, 1)]


# ---------------------------------------------------------------- ingest
def ingest_pdf(db: Session, path: Path) -> str:
    """Add one PDF to the library. Safe to run again: a file already ingested (same content) is skipped."""
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    if db.scalar(select(KnowledgeDoc.id).where(KnowledgeDoc.sha256 == sha)):
        return f"skipped (already ingested): {path.name}"
    pages = read_pdf(path)
    doc = KnowledgeDoc(name=pretty_name(path), sha256=sha, pages=len(pages))
    db.add(doc)
    db.flush()
    n = 0
    for page_no, page_text in pages:
        for c in chunk_page(page_text):
            db.add(KnowledgeChunk(doc_id=doc.id, page=page_no, text=c))
            n += 1
    db.commit()
    return f"ingested {path.name}: {len(pages)} pages, {n} passages"


def embed_missing(db: Session, batch: int = 96) -> int:
    """Give every passage that has no embedding one. Returns how many were filled (0 if there is no key)."""
    done = 0
    while True:
        rows = db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.embedding.is_(None)).limit(batch)).all()
        if not rows:
            return done
        vectors = embed([r.text for r in rows])
        if vectors is None:
            return done
        for r, v in zip(rows, vectors):
            r.embedding = v
        db.commit()
        done += len(rows)


# ---------------------------------------------------------------- search
def _tokens(s: str) -> list[str]:
    """Lowercase words and numbers; plural -s dropped so "months" matches "month". Common words are ignored."""
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in STOP]


_bm25_cache: dict = {}


def _bm25_index(db: Session) -> dict:
    """Keyword index over every passage, rebuilt only when passages are added. Rare words weigh more than common ones."""
    rows = db.execute(select(KnowledgeChunk.id, KnowledgeChunk.text).order_by(KnowledgeChunk.id)).all()
    key = (len(rows), rows[-1][0] if rows else 0)
    if _bm25_cache.get("key") != key:
        docs = [(cid, _tokens(t)) for cid, t in rows]
        df: dict[str, int] = {}
        for _, toks in docs:
            for w in set(toks):
                df[w] = df.get(w, 0) + 1
        _bm25_cache.update(key=key, docs=docs, df=df, avg=sum(len(t) for _, t in docs) / max(len(docs), 1))
    return _bm25_cache


def _keyword_ranking(db: Session, query: str, limit: int = 20) -> list[int]:
    """Passage ids best matching the query words (BM25: word rarity x how often it appears, length-adjusted)."""
    ix = _bm25_index(db)
    q = set(_tokens(query))
    if not q:
        return []
    n, k1, b = len(ix["docs"]), 1.5, 0.75
    scored = []
    for cid, toks in ix["docs"]:
        score, matched = 0.0, 0
        for w in q:
            f = toks.count(w)
            if f:
                matched += 1
                idf = np.log(1 + (n - ix["df"][w] + 0.5) / (ix["df"][w] + 0.5))
                score += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * len(toks) / ix["avg"]))
        if matched >= min(2, len(q)):  # one shared word ("farming") is not an answer; at least two query words must match
            scored.append((score, cid))
    return [cid for _, cid in sorted(scored, reverse=True)[:limit]]


def search(db: Session, query: str, k: int = 5) -> list[dict]:
    """Best passages for a question: keyword and meaning rankings merged. Each hit: text, doc, page."""
    ranked: dict[int, float] = {}
    for rank, cid in enumerate(_keyword_ranking(db, query)):
        ranked[cid] = ranked.get(cid, 0) + 1 / (60 + rank)                  # reciprocal rank fusion

    vec = embed([query])
    if vec:
        have = db.execute(select(KnowledgeChunk.id, KnowledgeChunk.embedding).where(KnowledgeChunk.embedding.is_not(None))).all()
        if have:
            ids = [i for i, _ in have]
            m = np.array([e for _, e in have], dtype=np.float32)
            q = np.array(vec[0], dtype=np.float32)
            sims = (m @ q) / (np.linalg.norm(m, axis=1) * np.linalg.norm(q) + 1e-9)
            for rank, idx in enumerate(i for i in np.argsort(-sims)[:20] if sims[i] >= MIN_SIMILARITY):
                ranked[ids[idx]] = ranked.get(ids[idx], 0) + 1 / (60 + rank)

    top = sorted(ranked, key=ranked.get, reverse=True)[:k]
    by_id = {c.id: c for c in db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.id.in_(top)))} if top else {}
    names = {d.id: d.name for d in db.scalars(select(KnowledgeDoc))}
    return [{"text": by_id[i].text, "doc": names[by_id[i].doc_id], "page": by_id[i].page} for i in top if i in by_id]
