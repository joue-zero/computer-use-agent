from __future__ import annotations

import time
from dataclasses import dataclass

import docker
import docker.errors

from orchestrator.config import get_settings


@dataclass(frozen=True)
class SpawnResult:
    container_id: str
    api_host_port: int
    novnc_host_port: int
    vnc_host_port: int


class DockerSessionSpawner:
    """Manages per-session Docker containers for isolated VM environments."""

    _POLL_ATTEMPTS = 20
    _POLL_INTERVAL = 0.25

    def __init__(self) -> None:
        self._settings = get_settings()
        self._client = docker.DockerClient(base_url=self._settings.docker_base_url)

    # ------------------------------------------------------------------
    # Spawn
    # ------------------------------------------------------------------

    def spawn(
        self,
        *,
        session_id: str,
        database_url: str,
        anthropic_api_key: str,
    ) -> SpawnResult:
        """
        Start a new session-runtime container and return its allocated host ports.
        Docker assigns random available ports (port = None) to avoid conflicts
        when running many sessions concurrently.
        """
        s = self._settings

        env: dict[str, str] = {
            "SESSION_ID": session_id,
            "DATABASE_URL": database_url,
        }
        if anthropic_api_key:
            env["ANTHROPIC_API_KEY"] = anthropic_api_key

        # Port map: container port → None lets Docker pick a free host port.
        ports = {
            f"{s.runtime_api_port}/tcp": None,
            f"{s.runtime_novnc_port}/tcp": None,
            f"{s.runtime_vnc_port}/tcp": None,
        }

        kwargs: dict = {
            "image": s.session_runtime_image,
            "detach": True,
            "environment": env,
            "ports": ports,
            "labels": {"computeruse.session_id": session_id},
            # Resource limits: prevent a single session from starving the host.
            "nano_cpus": int(s.container_cpu_limit * 1_000_000_000),
            "mem_limit": s.container_memory_limit,
        }
        if s.docker_network:
            kwargs["network"] = s.docker_network

        container = self._client.containers.run(**kwargs)

        # Wait for Docker to assign host ports (published ports appear after a tick).
        for _ in range(self._POLL_ATTEMPTS):
            container.reload()

            if container.status in ("exited", "dead"):
                logs = self._container_logs(container)
                raise RuntimeError(
                    f"Session container exited immediately.\n"
                    f"container_id={container.id}\nlogs:\n{logs}"
                )

            port_map = container.attrs.get("NetworkSettings", {}).get("Ports", {})
            if all(
                port_map.get(f"{p}/tcp")
                for p in (s.runtime_api_port, s.runtime_novnc_port, s.runtime_vnc_port)
            ):
                break

            time.sleep(self._POLL_INTERVAL)
        else:
            # Loop exhausted without a break — ports never appeared.
            raise RuntimeError(
                f"Timed out waiting for container ports after "
                f"{self._POLL_ATTEMPTS * self._POLL_INTERVAL:.1f}s. "
                f"container_id={container.id}"
            )

        return SpawnResult(
            container_id=container.id,
            api_host_port=self._host_port(container, s.runtime_api_port),
            novnc_host_port=self._host_port(container, s.runtime_novnc_port),
            vnc_host_port=self._host_port(container, s.runtime_vnc_port),
        )

    # ------------------------------------------------------------------
    # Stop / remove
    # ------------------------------------------------------------------

    def stop_and_remove(self, container_id: str) -> None:
        """Gracefully stop then remove a session container. Ignores missing containers."""
        try:
            container = self._client.containers.get(container_id)
            container.stop(timeout=10)
            container.remove(force=True)
        except docker.errors.NotFound:
            pass

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _host_port(container, container_port: int) -> int:
        mapping = (
            container.attrs["NetworkSettings"]["Ports"]
            .get(f"{container_port}/tcp") or []
        )
        if not mapping:
            raise RuntimeError(
                f"No host port mapping found for container port {container_port}/tcp"
            )
        return int(mapping[0]["HostPort"])

    @staticmethod
    def _container_logs(container) -> str:
        try:
            return container.logs(tail=200).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            return "(could not retrieve logs)"
