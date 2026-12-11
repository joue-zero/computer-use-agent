<div align="center">

# Computer Use Agent: session backend

**A FastAPI backend that runs Anthropic's computer-use agent in one isolated Docker desktop per session, with live progress over SSE and chat history in Postgres.**

![Python](https://img.shields.io/badge/python-3.11%2B-3776ab?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-orchestrator%20%2B%20runtime-009688?logo=fastapi&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-one%20container%20per%20session-2496ed?logo=docker&logoColor=white)
![Postgres](https://img.shields.io/badge/PostgreSQL-16-4169e1?logo=postgresql&logoColor=white)
![Streaming](https://img.shields.io/badge/streaming-SSE-orange)

</div>

This project replaces the Streamlit interface of Anthropic's
[computer-use-demo](https://github.com/anthropics/anthropic-quickstarts/tree/main/computer-use-demo)
with a REST API and a small static web UI. The agent loop and the tools (screenshot, mouse and
keyboard through `xdotool`, bash, file editor) are Anthropic's code, copied into
`computer-use-demo/`. Everything around them is new: session lifecycle, one container per
session, event streaming, persistence and the browser UI with an embedded noVNC view.

The task behind it asked for concurrent sessions that never queue behind each other, so each
session gets its own container and its own virtual display, spawned on demand with no fixed
limit in the code.

## Architecture

![Architecture and request flow](docs/diagrams/architecture.svg)

Two FastAPI apps are involved:

- **Orchestrator** (`orchestrator/`, port 7000). Creates, lists and deletes sessions. It starts a
  container per session through the Docker SDK, records which host ports Docker assigned, and
  runs a background loop that removes sessions older than a maximum age. It also serves the UI.
- **Session runtime** (`app/`, port 8000 inside each container). Accepts a task, runs the
  computer-use sampling loop in a background thread, stores every event in Postgres and pushes
  it to SSE subscribers. One container serves exactly one session (`SESSION_ID`).

After `POST /sessions`, the browser talks to the session container directly on its published
port, for both the API and the noVNC view. The orchestrator is not in the path of agent traffic.

## What it demonstrates

| Area | What the code does |
|---|---|
| Concurrency without queuing | Each `POST /sessions` starts a new container with its own Xvfb display. Sessions share nothing except the database. |
| Dynamic workers | Containers are created per request through the Docker SDK. Host ports are assigned by Docker (`None` port mapping), so there is no port table to run out of. |
| Race protection inside a session | A non-blocking `threading.Lock` per session. A second `POST /run` while the agent is busy gets `409`. |
| Real-time streaming | `GET /events/stream` is an SSE endpoint fed by an in-process, thread-safe event bus, with a 20 second heartbeat. |
| Persistence | Sessions, user and assistant messages, and every event (including base64 screenshots) are stored with SQLAlchemy in Postgres. `GET /events` rebuilds the full step view after a page reload. |
| Resource and lifecycle control | CPU and memory limits per container, and automatic removal of expired sessions (`SESSION_MAX_AGE_HOURS`, checked every `CLEANUP_INTERVAL_SECONDS`). |
| Reuse of an existing agent stack | `app/services/anthropic_adapter.py` imports `sampling_loop` from the vendored `computer_use_demo` package. `Dockerfile.session` copies only `loop.py`, the tools and the desktop startup scripts, and leaves out the Streamlit app. |
| Multi-turn context | On every `/run`, the message list is rebuilt from the database and sent to the model. |

## API

### Orchestrator, `http://localhost:7000`

| Method | Path | Result |
|---|---|---|
| `GET` | `/` | The web UI |
| `GET` | `/healthz` | `{"status": "ok"}` |
| `POST` | `/sessions` | `201`. Starts a container and returns `session_id`, `api_base_url`, `vnc_web_url`, `vnc_raw_url` |
| `GET` | `/sessions` | List of sessions, newest first, with container id, ports and `created_at` |
| `GET` | `/sessions/{session_id}` | One session, or `404` |
| `DELETE` | `/sessions/{session_id}` | `204`. Stops and removes the container, or `404` |

FastAPI's generated docs for the orchestrator are available at `/docs`.

### Session runtime, at the `api_base_url` returned above

| Method | Path | Result |
|---|---|---|
| `GET` | `/healthz` | `{"status": "ok"}` |
| `GET` | `/session` | Session record: `id`, `status` (`created`, `running`, `waiting_input`, `failed`), `model`, `provider`, timestamps |
| `POST` | `/run` | Body `{"content": "<task>"}` (non-empty). `202` with the stored user message, or `409` if the agent is busy |
| `GET` | `/history` | User and assistant messages in order |
| `GET` | `/events` | All stored events in order |
| `GET` | `/events/stream` | Server-Sent Events |

SSE event names: `session_started`, `assistant_chunk`, `tool_use`, `tool_result`, `completed`,
`error`, `api_error` and `heartbeat`. Each data line is JSON with `id`, `session_id`,
`event_type`, `payload` (a string, JSON-encoded for `tool_use` and `tool_result`) and
`created_at`. Heartbeats are sent as a bare ISO timestamp.

Example:

```bash
curl -s -X POST http://localhost:7000/sessions
# take api_base_url from the response, then:
curl -s -X POST "$API/run" -H "Content-Type: application/json" \
     -d '{"content": "Search the weather in Dubai"}'
curl -N "$API/events/stream"
```

## Run it

Requirements: Docker with Compose, and an Anthropic API key.

```bash
cp .env.example .env          # set ANTHROPIC_API_KEY
docker compose -p computeruse build session-runtime
docker compose -p computeruse up -d
```

Open <http://localhost:7000>, create a session, and send a task. Open it in two tabs to run two
sessions side by side.

Notes:

- `session-runtime` is a build target only. The orchestrator starts its containers on demand.
- `docker-compose.yml` sets `DOCKER_NETWORK=computeruse_default`. Docker Compose names the
  network after the project, so keep `-p computeruse`, or change that value to match your
  project name.
- The orchestrator talks to Docker through the mounted `/var/run/docker.sock`.
- The first image build is slow: it compiles Python 3.11 with pyenv and installs a desktop.

## Configuration

Set these in `.env` or the compose environment. Values are not listed here.

| Name | Used by | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | orchestrator, passed to each session container | API access for the agent. Required. |
| `DATABASE_URL` | orchestrator, passed to each session container | Postgres connection URL |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | compose | Postgres container credentials and database name |
| `DOCKER_BASE_URL` | orchestrator | Docker daemon endpoint (compose sets the unix socket) |
| `SESSION_RUNTIME_IMAGE` | orchestrator | Image started for each session |
| `DOCKER_NETWORK` | orchestrator | Network the session containers join |
| `CONTAINER_CPU_LIMIT`, `CONTAINER_MEMORY_LIMIT` | orchestrator | Per-container resource caps |
| `SESSION_MAX_AGE_HOURS`, `CLEANUP_INTERVAL_SECONDS` | orchestrator | Expiry policy and how often it runs |
| `AGENT_MODEL` | session runtime | Claude model used by the loop |
| `AGENT_TOOL_VERSION` | session runtime | Computer-use tool group, for example `computer_use_20250124` |
| `MAX_TOKENS` | session runtime | Max tokens per model call |
| `SESSION_ID` | session runtime | Set by the orchestrator per container. Do not set it yourself. |

## Repository layout

```
orchestrator/            session CRUD, Docker spawner, cleanup loop, static UI
app/                     session runtime: API, runner thread, event bus, database
computer-use-demo/       copy of Anthropic's quickstart (agent loop, tools, desktop scripts)
Dockerfile.orchestrator  slim Python image for the orchestrator
Dockerfile.session       Ubuntu 22.04 desktop + agent runtime
session_entrypoint.sh    starts the desktop and noVNC, then uvicorn
docker-compose.yml       orchestrator, Postgres, and the session image build target
docs/diagrams/           architecture diagram (SVG and PNG)
```

## Limitations

- **No authentication.** Neither API has any auth, the runtime API allows all CORS origins, and
  each session container publishes its API, VNC and noVNC ports on the host. Run it locally or
  behind something that restricts access.
- **Powerful by design.** The agent has a bash tool inside the container, and the container user
  has passwordless `sudo`. The orchestrator holds the Docker socket. Do not expose this to
  untrusted users.
- **Model context is text only.** The history sent to the model contains user messages and the
  concatenated assistant text. Tool calls and screenshots from earlier turns are stored as
  events and shown in the UI, but are not sent back to the model.
- **Deleting a session removes the container only.** Its rows in `sessions`, `messages` and
  `events` stay in Postgres, and no endpoint reads them once the container is gone.
- **Slow subscribers lose events.** Each SSE queue holds 100 events and drops the oldest when
  full. `GET /events` has the complete log.
- **Anthropic provider only.** The runner hard-codes the Anthropic API, although the vendored
  loop also supports Bedrock and Vertex.
- **Unused upstream files.** `computer-use-demo/` still contains the Streamlit app and its tests,
  which the Docker image does not use. There are no automated tests for `app/` or `orchestrator/`.
- **Unbounded session count.** Nothing in the code caps the number of containers. The practical
  limit is the host's CPU and memory.

## Credits

The agent loop, tools and desktop image scripts come from Anthropic's
[anthropic-quickstarts](https://github.com/anthropics/anthropic-quickstarts) repository and keep
their original license (`computer-use-demo/LICENSE`). Computer use is a beta feature, so read the
safety notes in `computer-use-demo/README.md` before running it against anything that matters.
