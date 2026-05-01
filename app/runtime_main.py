"""
FastAPI application that runs inside each per-session Docker container.

One container = one session. The SESSION_ID env var is set by the orchestrator
when the container is spawned. All API calls therefore act on that single session.
"""

import asyncio
import json
import os
from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from app.core.config import get_settings
from app.schemas.session import (
    MessageCreateRequest,
    MessageResponse,
    SessionEvent,
    SessionResponse,
    SessionStatus,
)
from app.services.database import Database
from app.services.event_bus import EventBus
from app.services.runner import SessionRunner
from app.services.session_manager import SessionManager

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------

settings = get_settings()
app = FastAPI(title="Computer Use Session Runtime", docs_url=None, redoc_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

database = Database()
event_bus = EventBus()
session_manager = SessionManager(database=database)
session_runner = SessionRunner(
    session_manager=session_manager,
    database=database,
    event_bus=event_bus,
)

# Set by the orchestrator when spawning the container.
SESSION_ID: str = os.getenv("SESSION_ID", "").strip()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ensure_session() -> str:
    """Return SESSION_ID, lazily creating the DB row on first call."""
    if not SESSION_ID:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SESSION_ID environment variable is not set",
        )
    if session_manager.get(SESSION_ID) is None:
        now = datetime.now(UTC)
        database.insert_session(
            SessionResponse(
                id=SESSION_ID,
                status=SessionStatus.CREATED,
                model=settings.agent_model,
                provider="anthropic",
                created_at=now,
                updated_at=now,
            ),
            system_prompt_suffix="",
        )
    return SESSION_ID


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/healthz", tags=["system"])
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/session", response_model=SessionResponse, tags=["session"])
def get_session() -> SessionResponse:
    sid = _ensure_session()
    return session_manager.get(sid)  # type: ignore[return-value]


@app.post(
    "/run",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["session"],
)
def run_task(payload: MessageCreateRequest) -> MessageResponse:
    """Submit a new task. Returns 409 if the agent is already busy."""
    sid = _ensure_session()

    if not session_manager.try_acquire(sid):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Session is currently processing a task — wait for it to finish",
        )

    message = database.insert_message(sid, "user", payload.content)
    session_runner.run_message(session_id=sid, user_message=payload.content)
    return message


@app.get("/history", response_model=list[MessageResponse], tags=["session"])
def history() -> list[MessageResponse]:
    """Return all persisted user + assistant messages in order."""
    sid = _ensure_session()
    return database.list_messages(sid)


@app.get("/events", response_model=list[SessionEvent], tags=["session"])
def events() -> list[SessionEvent]:
    """Return all stored events in order — used to reconstruct the full
    step-by-step view (tool calls, screenshots, reasoning) after a page reload."""
    sid = _ensure_session()
    return database.list_events(sid)


@app.get("/events/stream", tags=["session"])
async def stream_events() -> StreamingResponse:
    """SSE stream of real-time agent execution events."""
    _ensure_session()
    queue = await event_bus.subscribe(SESSION_ID)

    async def generate():
        try:
            while True:
                try:
                    event: SessionEvent = await asyncio.wait_for(
                        queue.get(), timeout=20
                    )
                    data = json.dumps(
                        {
                            "id": event.id,
                            "session_id": event.session_id,
                            "event_type": event.event_type,
                            "payload": event.payload,
                            "created_at": event.created_at.isoformat(),
                        }
                    )
                    yield f"event: {event.event_type}\ndata: {data}\n\n"
                except asyncio.TimeoutError:
                    yield f"event: heartbeat\ndata: {datetime.now(UTC).isoformat()}\n\n"
        finally:
            await event_bus.unsubscribe(SESSION_ID, queue)

    return StreamingResponse(generate(), media_type="text/event-stream")

