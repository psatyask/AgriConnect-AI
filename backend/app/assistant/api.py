import json
import logging
import queue
import threading
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth import current_user
from ..config import settings
from ..db import SessionLocal, get_db
from ..models import AssistantMessage as M, AssistantSession as S, User, utcnow
import agents_backend as agents  # lives next to app.py in the repository root
from agents_backend import Models, get_models

log = logging.getLogger("assistant")
router = APIRouter(prefix="/api/assistant")
Db = Annotated[Session, Depends(get_db)]
Me = Annotated[User, Depends(current_user)]
HISTORY_TURNS = 8  # earlier messages sent back to the model; older ones are dropped to keep cost flat


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    country: str = Field(pattern=r"^[A-Z]{2}$")
    language: str = Field(default="en", pattern=r"^(en|hi|te|es)$")
    session_id: int | None = None


@router.get("/status")
def status(user: Me) -> dict:
    return {"configured": settings.assistant_configured, "daily_limit": settings.assistant_daily_limit}


@router.get("/sessions")
def sessions(db: Db, user: Me) -> list[dict]:
    rows = db.scalars(select(S).where(S.user_id == user.id).order_by(S.updated_at.desc()).limit(30))
    return [{"id": s.id, "title": s.title, "country": s.country, "updated_at": s.updated_at.isoformat()} for s in rows]


def _own(db: Session, user: User, sid: int) -> S:
    s = db.get(S, sid)
    if s is None or s.user_id != user.id:
        raise HTTPException(404, "Chat not found")
    return s


@router.get("/sessions/{sid}")
def one_session(sid: int, db: Db, user: Me) -> dict:
    s = _own(db, user, sid)
    msgs = db.scalars(select(M).where(M.session_id == s.id).order_by(M.id))
    return {"id": s.id, "title": s.title, "country": s.country, "messages": [
        {"role": m.role, "content": m.content, "tools": m.tools, "sources": m.sources, "unverified": m.unverified} for m in msgs]}


@router.delete("/sessions/{sid}", status_code=204)
def delete_session(sid: int, db: Db, user: Me) -> None:
    db.delete(_own(db, user, sid))
    db.commit()


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.post("/chat")
def chat(body: ChatIn, db: Db, user: Me, models: Annotated[Models | None, Depends(get_models)]):
    if models is None:
        raise HTTPException(503, "The assistant is not configured on this server (no model key).")
    since = utcnow() - timedelta(days=1)
    used = db.scalar(select(func.count()).select_from(M).join(S, M.session_id == S.id)
                     .where(S.user_id == user.id, M.role == "user", M.created_at >= since)) or 0
    if used >= settings.assistant_daily_limit:
        raise HTTPException(429, "Daily message limit reached. Try again tomorrow.")
    if body.session_id:
        session = _own(db, user, body.session_id)
    else:
        session = S(user_id=user.id, country=body.country, title=body.message[:60])
        db.add(session)
        db.flush()
    sid, uid = session.id, user.id
    prior = db.scalars(select(M).where(M.session_id == sid).order_by(M.id.desc()).limit(HISTORY_TURNS * 2)).all()[::-1]
    history = [{"role": m.role, "content": m.content} for m in prior]
    db.add(M(session_id=sid, role="user", content=body.message))
    db.commit()

    def stream():
        q: queue.Queue = queue.Queue()
        yield _sse("session", {"id": sid})

        def work_thread():
            # A fresh DB session: the request-scoped one may be closed by the time a streamed body runs.
            with SessionLocal() as work:
                try:
                    turn = agents.run_turn(work, models, body.country, body.language, history, body.message, lambda e, d: q.put((e, d)))
                    work.add(M(session_id=sid, role="assistant", content=turn.answer, tools=turn.tools_used, sources=turn.sources,
                               unverified=turn.unverified, tokens_in=turn.tokens_in, tokens_out=turn.tokens_out))
                    work.get(S, sid).updated_at = utcnow()
                    work.commit()
                    q.put(("answer", {"text": turn.answer, "sources": turn.sources, "unverified": turn.unverified}))
                except Exception:  # model/network failure: tell the user, keep the server healthy
                    log.exception("assistant turn failed")  # the real cause goes to the server log, never to the browser
                    q.put(("error", {"message": "The assistant could not answer right now. Please try again."}))
            q.put(("done", {}))

        threading.Thread(target=work_thread, daemon=True).start()
        while True:
            e, d = q.get()
            yield _sse(e, d)
            if e == "done":
                return

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
