import json
import logging
import queue
import threading
import uuid
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..auth import current_user
from ..config import settings
from ..db import SessionLocal, get_db
from ..models import AssistantAction as A, AssistantMessage as M, AssistantSession as S, User, utcnow
import agents_backend as agents  # lives next to app.py in the repository root
from agents_backend import Models, get_models

log = logging.getLogger("assistant")
router = APIRouter(prefix="/api/assistant")
Db = Annotated[Session, Depends(get_db)]
Me = Annotated[User, Depends(current_user)]
HISTORY_TURNS = 8  # earlier messages sent back to the model; older ones are dropped to keep cost flat


PENDING_TEXT = "I drafted this listing. Nothing is saved until you approve it."


class DecideIn(BaseModel):
    approved: bool


def _action_out(a: A) -> dict:
    return {"id": str(a.id), "kind": a.kind, "status": a.status, "draft": a.draft,
            "listing_id": a.result_id if a.kind == "create_listing" else None, "inquiry_id": a.result_id if a.kind == "send_inquiry" else None}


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
    actions = {a.message_id: a for a in db.scalars(select(A).where(A.session_id == s.id))}
    return {"id": s.id, "title": s.title, "country": s.country, "messages": [
        {"role": m.role, "content": m.content, "tools": m.tools, "sources": m.sources, "unverified": m.unverified,
         "action": _action_out(actions[m.id]) if m.id in actions else None} for m in msgs]}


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
    sid, uid, role = session.id, user.id, getattr(user.role, "value", str(user.role))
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
                    action_id = uuid.uuid4()  # doubles as the paused run's thread id
                    turn = agents.run_turn(work, models, body.country, body.language, history, body.message, lambda e, d: q.put((e, d)),
                                           user_id=str(uid), user_role=role, thread_id=action_id.hex)
                    msg = M(session_id=sid, role="assistant", content=turn.answer or PENDING_TEXT, tools=turn.tools_used, sources=turn.sources,
                            unverified=turn.unverified, tokens_in=turn.tokens_in, tokens_out=turn.tokens_out)
                    work.add(msg)
                    work.flush()
                    action = None
                    if turn.pending:   # the run is paused: remember the draft; nothing is written until the user decides
                        row = A(id=action_id, session_id=sid, message_id=msg.id, user_id=uid, kind=turn.pending["kind"], draft=turn.pending["draft"])
                        work.add(row)
                        action = {"id": str(action_id), "kind": row.kind, "status": "pending", "draft": row.draft, "listing_id": None}
                    work.get(S, sid).updated_at = utcnow()
                    work.commit()
                    q.put(("answer", {"text": msg.content, "sources": turn.sources, "unverified": turn.unverified, "action": action}))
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


@router.post("/actions/{action_id}/decide")
def decide(action_id: uuid.UUID, body: DecideIn, db: Db, user: Me, models: Annotated[Models | None, Depends(get_models)]) -> dict:
    """Approve or reject a draft. Only the owner, only once. The write itself happens inside the resumed run."""
    a = db.get(A, action_id)
    if a is None or a.user_id != user.id:
        raise HTTPException(404, "Draft not found")   # 404 for someone else's draft, like chats
    if models is None:
        raise HTTPException(503, "The assistant is not configured on this server (no model key).")
    if a.status != "pending":
        raise HTTPException(409, "This draft was already decided.")
    thread = action_id.hex
    if not agents.is_paused(thread):                  # the server restarted since the draft was made: nothing to resume, nothing is written
        a.status, a.decided_at = "expired", utcnow()
        db.commit()
        raise HTTPException(410, "This draft expired. Ask the assistant again.")
    # Claim it first, in one statement, so a double click cannot write twice.
    claimed = db.execute(update(A).where(A.id == action_id, A.status == "pending")
                         .values(status="approved" if body.approved else "rejected", decided_at=utcnow())).rowcount
    db.commit()
    if not claimed:
        raise HTTPException(409, "This draft was already decided.")
    try:
        turn, outcome = agents.resume_turn(db, models, thread, body.approved)
    except Exception:
        log.exception("resuming a paused run failed")
        raise HTTPException(500, "Something went wrong finishing this. Check your listings before trying again.")  # status stays decided: never a second write
    db.refresh(a)
    a.result_id = outcome.get("listing_id") or outcome.get("inquiry_id")
    db.add(M(session_id=a.session_id, role="assistant", content=turn.answer, tools=turn.tools_used, sources=turn.sources,
             unverified=turn.unverified, tokens_in=turn.tokens_in, tokens_out=turn.tokens_out))
    db.commit()
    return {"status": a.status, "listing_id": a.result_id if a.kind == "create_listing" else None, "inquiry_id": a.result_id if a.kind == "send_inquiry" else None, "answer": turn.answer, "sources": turn.sources, "unverified": turn.unverified}
