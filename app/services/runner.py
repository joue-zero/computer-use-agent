import asyncio
import json
from threading import Thread

from app.core.config import get_settings
from app.schemas.session import SessionStatus
from app.services.anthropic_adapter import load_sampling_loop
from app.services.database import Database
from app.services.event_bus import EventBus
from app.services.session_manager import SessionManager


class SessionRunner:
    """
    Executes the Anthropic computer-use sampling loop in a background thread
    and publishes structured events back to SSE subscribers.
    """

    def __init__(
        self,
        session_manager: SessionManager,
        database: Database,
        event_bus: EventBus,
    ) -> None:
        self._sm = session_manager
        self._db = database
        self._bus = event_bus

    def run_message(self, session_id: str, user_message: str) -> None:
        """Fire-and-forget: the caller must have already acquired the session lock."""
        Thread(
            target=self._run_sync,
            args=(session_id, user_message),
            daemon=True,
        ).start()

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _run_sync(self, session_id: str, user_message: str) -> None:
        settings = get_settings()

        try:
            self._sm.set_status(session_id, SessionStatus.RUNNING)
            self._bus.publish_threadsafe(
                self._db.insert_event(session_id, "session_started", "processing")
            )

            messages = self._build_history(session_id)
            sampling_loop, APIProvider = load_sampling_loop()
            assistant_chunks: list[str] = []

            def _get(block: object, key: str, default: object = None) -> object:
                """Uniform attribute/key access for both SDK typed objects and dicts."""
                if isinstance(block, dict):
                    return block.get(key, default)
                return getattr(block, key, default)

            def on_output(block: object) -> None:
                block_type = _get(block, "type")
                if block_type == "text":
                    text = _get(block, "text", "") or ""
                    if text:
                        assistant_chunks.append(text)
                        self._bus.publish_threadsafe(
                            self._db.insert_event(session_id, "assistant_chunk", text)
                        )
                elif block_type == "tool_use":
                    payload = json.dumps(
                        {"name": _get(block, "name"), "input": _get(block, "input", {})}
                    )
                    self._bus.publish_threadsafe(
                        self._db.insert_event(session_id, "tool_use", payload)
                    )

            def on_tool_result(result: object, tool_use_id: str) -> None:
                # Store base64 image in the DB so page-reload history can
                # reconstruct the full screenshot timeline.
                self._bus.publish_threadsafe(
                    self._db.insert_event(
                        session_id,
                        "tool_result",
                        json.dumps({
                            "tool_use_id": tool_use_id,
                            "output": getattr(result, "output", None),
                            "base64_image": getattr(result, "base64_image", None),
                            "error": getattr(result, "error", None),
                        }),
                    )
                )

            def on_api_response(_req: object, _res: object, error: object) -> None:
                if error is not None:
                    self._bus.publish_threadsafe(
                        self._db.insert_event(session_id, "api_error", str(error))
                    )

            asyncio.run(
                sampling_loop(
                    model=settings.agent_model,
                    provider=APIProvider.ANTHROPIC,
                    system_prompt_suffix=self._db.get_system_prompt_suffix(session_id),
                    messages=messages,
                    output_callback=on_output,
                    tool_output_callback=on_tool_result,
                    api_response_callback=on_api_response,
                    api_key=settings.anthropic_api_key,
                    max_tokens=settings.max_tokens,
                    tool_version=settings.agent_tool_version,
                )
            )

            # Persist the final assembled assistant turn.
            assistant_text = "\n".join(c for c in assistant_chunks if c).strip()
            self._db.insert_message(
                session_id,
                "assistant",
                assistant_text or "(agent completed without text response)",
            )
            self._sm.set_status(session_id, SessionStatus.WAITING_INPUT)
            self._bus.publish_threadsafe(
                self._db.insert_event(session_id, "completed", "waiting next input")
            )

        except Exception as exc:  # noqa: BLE001
            self._sm.set_status(session_id, SessionStatus.FAILED)
            self._bus.publish_threadsafe(
                self._db.insert_event(session_id, "error", str(exc))
            )
        finally:
            self._sm.release(session_id)

    def _build_history(self, session_id: str) -> list[dict]:
        """
        Reconstruct the full conversation in Anthropic message format.
        The current user message is already persisted before this is called,
        so the history naturally includes it as the final entry.
        """
        messages = []
        for msg in self._db.list_messages(session_id):
            if msg.role in ("user", "assistant"):
                messages.append(
                    {
                        "role": msg.role,
                        "content": [{"type": "text", "text": msg.content}],
                    }
                )
        return messages
