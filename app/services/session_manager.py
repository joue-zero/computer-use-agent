import threading
from datetime import UTC, datetime

from app.schemas.session import SessionResponse, SessionStatus
from app.services.database import Database


class SessionManager:
    """
    Manages the session lifecycle inside a single runtime container.

    Each container serves exactly one session, so cross-process locking
    (Redis) is not needed. An in-memory threading.Lock prevents a second
    HTTP request from starting a new agent run while one is already active.
    """

    def __init__(self, database: Database) -> None:
        self._db = database
        self._locks: dict[str, threading.Lock] = {}
        self._meta = threading.Lock()

    # ------------------------------------------------------------------
    # Session CRUD
    # ------------------------------------------------------------------

    def get(self, session_id: str) -> SessionResponse | None:
        return self._db.get_session(session_id)

    def set_status(self, session_id: str, status: SessionStatus) -> None:
        self._db.update_session_status(session_id, status)

    # ------------------------------------------------------------------
    # Per-session lock (prevents overlapping agent runs)
    # ------------------------------------------------------------------

    def _lock_for(self, session_id: str) -> threading.Lock:
        with self._meta:
            if session_id not in self._locks:
                self._locks[session_id] = threading.Lock()
            return self._locks[session_id]

    def try_acquire(self, session_id: str) -> bool:
        """Non-blocking acquire. Returns True if the lock was taken."""
        return self._lock_for(session_id).acquire(blocking=False)

    def release(self, session_id: str) -> None:
        lock = self._lock_for(session_id)
        try:
            lock.release()
        except RuntimeError:
            pass
