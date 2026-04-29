from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, Integer, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from orchestrator.config import get_settings


class _Base(DeclarativeBase):
    pass


class _SessionRuntimeRow(_Base):
    __tablename__ = "session_runtimes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    container_id: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    api_host_port: Mapped[int] = mapped_column(Integer, nullable=False)
    novnc_host_port: Mapped[int] = mapped_column(Integer, nullable=False)
    vnc_host_port: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OrchestratorDB:
    def __init__(self, database_url: str | None = None) -> None:
        settings = get_settings()
        url = database_url or settings.database_url
        self._engine = create_engine(url, pool_pre_ping=True)
        self._SessionLocal = sessionmaker(bind=self._engine, expire_on_commit=False)
        _Base.metadata.create_all(self._engine)

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def create_runtime(
        self,
        *,
        session_id: str,
        container_id: str,
        api_host_port: int,
        novnc_host_port: int,
        vnc_host_port: int,
    ) -> None:
        with self._SessionLocal() as db:
            db.add(
                _SessionRuntimeRow(
                    session_id=session_id,
                    container_id=container_id,
                    api_host_port=api_host_port,
                    novnc_host_port=novnc_host_port,
                    vnc_host_port=vnc_host_port,
                    created_at=datetime.now(UTC),
                )
            )
            db.commit()

    def delete_runtime(self, session_id: str) -> None:
        with self._SessionLocal() as db:
            row = db.execute(
                select(_SessionRuntimeRow).where(
                    _SessionRuntimeRow.session_id == session_id
                )
            ).scalars().first()
            if row is not None:
                db.delete(row)
                db.commit()

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def get_runtime(self, session_id: str) -> _SessionRuntimeRow | None:
        with self._SessionLocal() as db:
            return db.execute(
                select(_SessionRuntimeRow).where(
                    _SessionRuntimeRow.session_id == session_id
                )
            ).scalars().first()

    def list_runtimes(self) -> list[_SessionRuntimeRow]:
        with self._SessionLocal() as db:
            return list(
                db.execute(
                    select(_SessionRuntimeRow).order_by(_SessionRuntimeRow.created_at.desc())
                ).scalars().all()
            )
