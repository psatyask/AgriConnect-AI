import enum
import uuid
from datetime import datetime, timezone

from decimal import Decimal

from datetime import date

from sqlalchemy import JSON, Boolean, Date, DateTime, Enum, Float, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Role(str, enum.Enum):
    farmer = "farmer"
    buyer = "buyer"
    admin = "admin"  # never self-assignable; granted only directly in the database


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    name: Mapped[str] = mapped_column(String(200), default="")
    picture: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(300), nullable=True)
    role: Mapped[Role] = mapped_column(Enum(Role, name="role"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    sessions: Mapped[list["AuthSession"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class AuthSession(Base):
    """Server-side session. Only a SHA-256 hash of the cookie token is stored."""

    __tablename__ = "auth_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(back_populates="sessions")


class ListingStatus(str, enum.Enum):
    active = "active"
    sold = "sold"
    closed = "closed"


class Listing(Base):
    """A farmer's produce offer. `commodity` is the canonical id used by the country packs (e.g. tomato, corn)."""

    __tablename__ = "listings"
    __table_args__ = (Index("ix_listings_region_status_created", "region_code", "status", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    farmer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    region_code: Mapped[str] = mapped_column(String(2))
    commodity: Mapped[str] = mapped_column(String(40), index=True)
    variety: Mapped[str] = mapped_column(String(100), default="")
    grade: Mapped[str] = mapped_column(String(40), default="")
    place: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    unit: Mapped[str] = mapped_column(String(20))
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[ListingStatus] = mapped_column(Enum(ListingStatus, name="listing_status"), default=ListingStatus.active)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    farmer: Mapped[User] = relationship()
    inquiries: Mapped[list["Inquiry"]] = relationship(back_populates="listing", cascade="all, delete-orphan")


class Inquiry(Base):
    """A buyer's message about a listing. The buyer's email/phone is NOT shared with the farmer."""

    __tablename__ = "inquiries"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    listing_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("listings.id", ondelete="CASCADE"), index=True)
    buyer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    listing: Mapped[Listing] = relationship(back_populates="inquiries")
    buyer: Mapped[User] = relationship()


class PriceObservation(Base):
    """A wholesale price reported by an official source for one market, crop and day."""

    __tablename__ = "price_observations"
    __table_args__ = (
        UniqueConstraint("source", "state", "district", "market", "commodity_raw", "variety", "grade", "obs_date", "unit", name="uq_price_observation"),
        Index("ix_price_lookup", "country", "commodity", "state", "district", "market", "obs_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    country: Mapped[str] = mapped_column(String(2))
    source: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(100))
    district: Mapped[str] = mapped_column(String(100), default="")
    market: Mapped[str] = mapped_column(String(200))
    commodity_raw: Mapped[str] = mapped_column(String(100))
    commodity: Mapped[str | None] = mapped_column(String(40), nullable=True)
    variety: Mapped[str] = mapped_column(String(200), default="")
    grade: Mapped[str] = mapped_column(String(200), default="")
    obs_date: Mapped[date] = mapped_column(Date)
    min_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    max_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    modal_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    unit: Mapped[str] = mapped_column(String(100))
    currency: Mapped[str] = mapped_column(String(3))
    period: Mapped[str] = mapped_column(String(10), default="daily", server_default="daily")
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PriceSignal(Base):
    """Latest model read for one price line: the chance it goes UP if it moves 2%+ in the next 7 days.

    Written by the offline job (python -m ml.predict) only for products whose held-out evidence passed; the web app just reads it.
    """

    __tablename__ = "price_signals"
    __table_args__ = (UniqueConstraint("source", "market", "commodity", "variety", "grade", "unit", name="uq_price_signal"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    country: Mapped[str] = mapped_column(String(2))
    source: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(100), default="")
    market: Mapped[str] = mapped_column(String(200))
    commodity: Mapped[str] = mapped_column(String(40))
    variety: Mapped[str] = mapped_column(String(200), default="")
    grade: Mapped[str] = mapped_column(String(200), default="")
    unit: Mapped[str] = mapped_column(String(100))
    as_of: Mapped[date] = mapped_column(Date)                      # date of the newest report the read is based on
    p_up: Mapped[float] = mapped_column(Float)
    other_markets_change: Mapped[float | None] = mapped_column(Float, nullable=True)  # what the product did elsewhere over 7 days (log change)
    trained_through: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SignalEvidence(Base):
    """How well the direction model did on dates it never saw, per product. A signal is shown only when `passes` is true."""

    __tablename__ = "signal_evidence"

    commodity: Mapped[str] = mapped_column(String(40), primary_key=True)
    country: Mapped[str] = mapped_column(String(2), default="US")
    auc: Mapped[float] = mapped_column(Float)
    auc_low: Mapped[float] = mapped_column(Float)
    auc_high: Mapped[float] = mapped_column(Float)
    min_window_auc: Mapped[float] = mapped_column(Float)
    tests: Mapped[int] = mapped_column(Integer)                    # price moves scored
    passes: Mapped[bool] = mapped_column(Boolean)
    evaluated_through: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AssistantSession(Base):
    """One chat. Owned by one user; other users get a 404."""

    __tablename__ = "assistant_sessions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    country: Mapped[str] = mapped_column(String(2))
    title: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AssistantMessage(Base):
    __tablename__ = "assistant_messages"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("assistant_sessions.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(10))            # user | assistant
    content: Mapped[str] = mapped_column(Text)
    tools: Mapped[list | None] = mapped_column(JSON, nullable=True)       # which tools ran (name + arguments), for transparency
    sources: Mapped[list | None] = mapped_column(JSON, nullable=True)     # what the numbers came from (label + report date)
    unverified: Mapped[list | None] = mapped_column(JSON, nullable=True)  # figures the grounding check could not match to data
    tokens_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_out: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KnowledgeDoc(Base):
    """A PDF in the library (organic farming guides, extension factsheets). Ingested once, identified by its content hash."""

    __tablename__ = "knowledge_docs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200))
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    pages: Mapped[int] = mapped_column(Integer)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KnowledgeChunk(Base):
    """A passage of one page. Searched by keywords (Postgres full text) and by meaning (embedding)."""

    __tablename__ = "knowledge_chunks"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("knowledge_docs.id", ondelete="CASCADE"), index=True)
    page: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list | None] = mapped_column(JSON, nullable=True)  # filled when an embedding key is available


class KnowledgeCard(Base):
    """A short, human-reviewed answer taken from one passage. Served before the passage search (cheaper and steadier).
    Only status "approved" cards are ever shown to the assistant; "draft" cards wait for review."""

    __tablename__ = "knowledge_cards"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    chunk_id: Mapped[int | None] = mapped_column(ForeignKey("knowledge_chunks.id", ondelete="SET NULL"), nullable=True, index=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("knowledge_docs.id", ondelete="CASCADE"), index=True)
    page: Mapped[int] = mapped_column(Integer)
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="draft", index=True)  # draft | approved | rejected
    embedding: Mapped[list | None] = mapped_column(JSON, nullable=True)  # of the question; filled on approval when a key exists
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AssistantAction(Base):
    """Something the assistant prepared that changes data (a draft listing). Nothing is written until the user approves it.
    The status moves pending -> approved or rejected (or expired if the server forgot the paused run), and only once."""

    __tablename__ = "assistant_actions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)  # also the id of the paused graph run
    session_id: Mapped[int] = mapped_column(ForeignKey("assistant_sessions.id", ondelete="CASCADE"), index=True)
    message_id: Mapped[int | None] = mapped_column(ForeignKey("assistant_messages.id", ondelete="SET NULL"), nullable=True, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(30))                 # create_listing
    draft: Mapped[dict] = mapped_column(JSON)                     # exactly what will be written if approved
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)  # pending | approved | rejected | expired
    result_id: Mapped[str | None] = mapped_column(String(40), nullable=True)        # the listing id once created
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
