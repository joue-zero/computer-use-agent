"""
Orchestrator service: the single entry point clients talk to.

Responsibilities:
- Accept session creation requests and dynamically spawn an isolated
  Docker container (with its own Xvfb + VNC + agent runtime) per session.
- Track container metadata (host ports) in Postgres.
- Serve the frontend UI.
- Proxy session listing, detail, and deletion to the Docker daemon.
- Run a background task that enforces the session max-age termination policy.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from orchestrator.config import get_settings
from orchestrator.db import OrchestratorDB
from orchestrator.docker_manager import DockerSessionSpawner
from orchestrator.schemas import OrchestratorSessionCreateResponse, OrchestratorSessionInfo

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Termination policy — background cleanup
# ---------------------------------------------------------------------------


async def _cleanup_expired_sessions() -> None:
    """Stop and remove containers that have exceeded the max session age."""
    settings = get_settings()
    cutoff = datetime.now(UTC) - timedelta(hours=settings.session_max_age_hours)
    expired = [r for r in db.list_runtimes() if r.created_at < cutoff]

    if not expired:
        return

    log.info("Termination policy: removing %d expired session(s)", len(expired))
    for row in expired:
        try:
            spawner.stop_and_remove(row.container_id)
            db.delete_runtime(row.session_id)
            log.info("Removed expired session %s (age > %dh)", row.session_id, settings.session_max_age_hours)
        except Exception as exc:  # noqa: BLE001
            log.warning("Failed to remove session %s: %s", row.session_id, exc)


async def _cleanup_loop() -> None:
    settings = get_settings()
    while True:
        await asyncio.sleep(settings.cleanup_interval_seconds)
        try:
            await _cleanup_expired_sessions()
        except Exception as exc:  # noqa: BLE001
            log.warning("Cleanup loop error: %s", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Initialise DB and Docker client here (not at module load) so connections
    # only open after Docker's healthcheck confirms Postgres is ready.
    global db, spawner
    db = OrchestratorDB()
    log.info("Database connection established")
    spawner = DockerSessionSpawner()
    log.info("Docker client initialised (base_url=%s)", get_settings().docker_base_url)

    task = asyncio.create_task(_cleanup_loop())
    log.info(
        "Session cleanup task started (max age=%.3fh, interval=%ds)",
        get_settings().session_max_age_hours,
        get_settings().cleanup_interval_seconds,
    )
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


# ---------------------------------------------------------------------------
# App bootstrap
# ---------------------------------------------------------------------------

settings = get_settings()
app = FastAPI(title="Computer Use Orchestrator", lifespan=lifespan)

# Both assigned in lifespan before any request is served.
db: OrchestratorDB
spawner: DockerSessionSpawner

_static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")


# ---------------------------------------------------------------------------
# System
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
def root() -> FileResponse:
    return FileResponse(str(_static_dir / "index.html"))


@app.get("/healthz", tags=["system"])
def healthz() -> dict[str, str]:
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


@app.post(
    "/sessions",
    response_model=OrchestratorSessionCreateResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["sessions"],
    summary="Create a new session and spin up its dedicated VM container",
)
def create_session(request: Request) -> OrchestratorSessionCreateResponse:
    session_id = str(uuid4())

    try:
        result = spawner.spawn(
            session_id=session_id,
            database_url=settings.database_url,
            anthropic_api_key=settings.anthropic_api_key,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
        ) from exc

    db.create_runtime(
        session_id=session_id,
        container_id=result.container_id,
        api_host_port=result.api_host_port,
        novnc_host_port=result.novnc_host_port,
        vnc_host_port=result.vnc_host_port,
    )

    host = _client_host(request)
    scheme = request.url.scheme
    return OrchestratorSessionCreateResponse(
        session_id=session_id,
        api_base_url=f"{scheme}://{host}:{result.api_host_port}",
        vnc_web_url=f"{scheme}://{host}:{result.novnc_host_port}/vnc.html",
        vnc_raw_url=f"vnc://{host}:{result.vnc_host_port}",
    )


@app.get(
    "/sessions",
    response_model=list[OrchestratorSessionInfo],
    tags=["sessions"],
    summary="List all active sessions",
)
def list_sessions(request: Request) -> list[OrchestratorSessionInfo]:
    host = _client_host(request)
    scheme = request.url.scheme
    return [_to_info(r, host, scheme) for r in db.list_runtimes()]


@app.get(
    "/sessions/{session_id}",
    response_model=OrchestratorSessionInfo,
    tags=["sessions"],
    summary="Get a single session by ID",
)
def get_session(session_id: str, request: Request) -> OrchestratorSessionInfo:
    row = db.get_runtime(session_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Session not found"
        )
    host = _client_host(request)
    scheme = request.url.scheme
    return _to_info(row, host, scheme)


@app.delete(
    "/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["sessions"],
    summary="Stop and remove a session's container",
)
def delete_session(session_id: str) -> None:
    row = db.get_runtime(session_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Session not found"
        )
    spawner.stop_and_remove(row.container_id)
    db.delete_runtime(session_id)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _client_host(request: Request) -> str:
    host = request.headers.get("host", "localhost").split(":")[0]
    # Docker Desktop on Windows publishes ports on 127.0.0.1 (IPv4), but browsers
    # sometimes resolve "localhost" to IPv6 ::1, causing ERR_EMPTY_RESPONSE.
    return "127.0.0.1" if host == "localhost" else host


def _to_info(row, host: str, scheme: str) -> OrchestratorSessionInfo:
    return OrchestratorSessionInfo(
        session_id=row.session_id,
        container_id=row.container_id,
        api_host_port=row.api_host_port,
        novnc_host_port=row.novnc_host_port,
        vnc_host_port=row.vnc_host_port,
        api_base_url=f"{scheme}://{host}:{row.api_host_port}",
        vnc_web_url=f"{scheme}://{host}:{row.novnc_host_port}/vnc.html",
        vnc_raw_url=f"vnc://{host}:{row.vnc_host_port}",
        created_at=row.created_at,
    )
