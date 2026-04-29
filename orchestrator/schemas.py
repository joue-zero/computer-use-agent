from datetime import datetime

from pydantic import BaseModel


class OrchestratorSessionCreateResponse(BaseModel):
    session_id: str
    api_base_url: str
    vnc_web_url: str
    vnc_raw_url: str


class OrchestratorSessionInfo(BaseModel):
    """Session record enriched with computed connection URLs."""

    session_id: str
    container_id: str
    api_host_port: int
    novnc_host_port: int
    vnc_host_port: int
    api_base_url: str
    vnc_web_url: str
    vnc_raw_url: str
    created_at: datetime
