"""Configuration loader for Gemini Enterprise M2M Agent samples."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


def _load_repo_dotenv() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    env_path = repo_root / ".env"
    if env_path.exists():
        load_dotenv(env_path)


@dataclass(frozen=True)
class SampleConfig:
    project_id: str
    project_number: str
    location: str
    engine_id: str
    adk_agent_id: str = ""
    workflow_agent_id: str = ""
    direct_sa_email: str = ""
    wif_pool_id: str = ""
    wif_provider_id: str = ""
    wif_subject: str = ""
    wif_department: str = ""
    wif_sa_email: str = ""
    license_config_id: str = ""

    @property
    def api_host(self) -> str:
        if self.location == "global":
            return "discoveryengine.googleapis.com"
        return f"{self.location}-discoveryengine.googleapis.com"

    def assistant_path(self) -> str:
        return (
            f"projects/{self.project_id}/locations/{self.location}"
            f"/collections/default_collection/engines/{self.engine_id}"
            "/assistants/default_assistant"
        )

    def agent_path(self, agent_id: str) -> str:
        return f"{self.assistant_path()}/agents/{agent_id}"


def load_config(require_engine: bool = True) -> SampleConfig:
    """Loads settings from .env / environment variables and validates core fields."""
    _load_repo_dotenv()

    project_id = os.getenv("PROJECT_ID", "").strip()
    project_number = os.getenv("PROJECT_NUMBER", "").strip()
    location = os.getenv("LOCATION", "global").strip() or "global"
    engine_id = os.getenv("ENGINE_ID", "").strip()

    license_config_id = os.getenv("LICENSE_CONFIG_ID", "").strip()
    if license_config_id == "your-license-config-id":
        license_config_id = ""

    missing = []
    if not project_id or project_id == "your-gcp-project-id":
        missing.append("PROJECT_ID")
    if not project_number or project_number == "123456789012":
        missing.append("PROJECT_NUMBER")
    if require_engine and (not engine_id or engine_id == "your-ge-app-engine-id"):
        missing.append("ENGINE_ID")

    if missing:
        raise ValueError(
            f"Missing required configuration in .env or environment: {', '.join(missing)}"
        )

    return SampleConfig(
        project_id=project_id,
        project_number=project_number,
        location=location,
        engine_id=engine_id,
        adk_agent_id=os.getenv("ADK_AGENT_ID", "").strip(),
        workflow_agent_id=os.getenv("WORKFLOW_AGENT_ID", "").strip(),
        direct_sa_email=os.getenv("DIRECT_SA_EMAIL", "").strip(),
        wif_pool_id=os.getenv("WIF_POOL_ID", "").strip(),
        wif_provider_id=os.getenv("WIF_PROVIDER_ID", "").strip(),
        wif_subject=os.getenv("WIF_SUBJECT", "").strip(),
        wif_department=os.getenv("WIF_DEPARTMENT", "").strip(),
        wif_sa_email=os.getenv("WIF_SA_EMAIL", "").strip(),
        license_config_id=license_config_id,
    )
