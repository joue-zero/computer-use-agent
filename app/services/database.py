from __future__ import annotations

from datetime import UTC, datetime
from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, create_engine, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from app.core.config import get_settings
from app.schemas.session import (
    MessageResponse,
    SessionEvent,
    SessionResponse,
    SessionStatus,
)


class _Base(DeclarativeBase):
    pass


class _SessionRow(_Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    model: Mapped[str] = mapped_column(String, nullable=False)
    provider: Mapped[str] = mapped_column(String, nullable=False)
    system_prompt_suffix: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class _MessageRow(_Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class _EventRow(_Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Database:
    def __init__(self, database_url: str | None = None) -> None:
        settings = get_settings()
        self._database_url = database_url or settings.database_url

        self._engine = create_engine(self._database_url, pool_pre_ping=True)
        self._SessionLocal = sessionmaker(bind=self._engine, expire_on_commit=False)

        _Base.metadata.create_all(self._engine)

    def _to_session_response(self, row: _SessionRow) -> SessionResponse:
        return SessionResponse(
            id=row.id,
            status=SessionStatus(row.status),
            model=row.model,
            provider=row.provider,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    def insert_session(self, session: SessionResponse, system_prompt_suffix: str) -> None:
        now = datetime.now(UTC)
        with self._SessionLocal() as db:
            db.add(
                _SessionRow(
                    id=session.id,
                    status=session.status.value,
                    model=session.model,
                    provider=session.provider,
                    system_prompt_suffix=system_prompt_suffix,
                    created_at=session.created_at or now,
                    updated_at=session.updated_at or now,
                )
            )
            db.commit()

    def get_session(self, session_id: str) -> SessionResponse | None:
        with self._SessionLocal() as db:
            row = db.get(_SessionRow, session_id)
            if row is None:
                return None
            return self._to_session_response(row)

    def get_system_prompt_suffix(self, session_id: str) -> str:
        with self._SessionLocal() as db:
            row = db.get(_SessionRow, session_id)
            return row.system_prompt_suffix if row else ""

    def update_session_status(self, session_id: str, status: SessionStatus) -> None:
        now = datetime.now(UTC)
        with self._SessionLocal() as db:
            stmt = (
                update(_SessionRow)
                .where(_SessionRow.id == session_id)
                .values(status=status.value, updated_at=now)
            )
            db.execute(stmt)
            db.commit()

    def insert_message(self, session_id: str, role: str, content: str) -> MessageResponse:
        now = datetime.now(UTC)
        with self._SessionLocal() as db:
            row = _MessageRow(
                session_id=session_id,
                role=role,
                content=content,
                created_at=now,
            )
            db.add(row)
            db.commit()
            db.refresh(row)
            return MessageResponse(
                id=row.id,
                session_id=session_id,
                role=role,
                content=content,
                created_at=row.created_at,
            )

    def list_messages(self, session_id: str) -> list[MessageResponse]:
        with self._SessionLocal() as db:
            stmt = (
                select(_MessageRow)
                .where(_MessageRow.session_id == session_id)
                .order_by(_MessageRow.id.asc())
            )
            rows = db.execute(stmt).scalars().all()
            return [
                MessageResponse(
                    id=row.id,
                    session_id=row.session_id,
                    role=row.role,
                    content=row.content,
                    created_at=row.created_at,
                )
                for row in rows
            ]

    def list_events(self, session_id: str) -> list[SessionEvent]:
        with self._SessionLocal() as db:
            stmt = (
                select(_EventRow)
                .where(_EventRow.session_id == session_id)
                .order_by(_EventRow.id.asc())
            )
            rows = db.execute(stmt).scalars().all()
            return [
                SessionEvent(
                    id=row.id,
                    session_id=row.session_id,
                    event_type=row.event_type,
                    payload=row.payload,
                    created_at=row.created_at,
                )
                for row in rows
            ]

    def insert_event(self, session_id: str, event_type: str, payload: str) -> SessionEvent:
        now = datetime.now(UTC)
        with self._SessionLocal() as db:
            row = _EventRow(
                session_id=session_id,
                event_type=event_type,
                payload=payload,
                created_at=now,
            )
            db.add(row)
            db.commit()
            db.refresh(row)
            return SessionEvent(
                id=row.id,
                session_id=row.session_id,
                event_type=row.event_type,
                payload=row.payload,
                created_at=row.created_at,
            )
