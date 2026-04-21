"""
config.py — Validated configuration for DevOps MCP Hub.
"""

import os
from pathlib import Path
from typing import Optional

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

# ─────────────────────────────────────────────
#  Manual .env loader
# ─────────────────────────────────────────────

def _load_env_file():
    """Try multiple strategies to find and load the .env file."""
    candidates = [
        Path(__file__).resolve().parent / ".env",
        Path(os.getcwd()) / ".env",
        Path(".env"),
    ]
    for env_path in candidates:
        try:
            if env_path.exists():
                # Using utf-8-sig to handle Windows BOM characters
                with open(str(env_path), encoding="utf-8-sig") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#") and "=" in line:
                            key, val = line.split("=", 1)
                            key = key.strip()
                            val = val.strip()
                            if key and val:
                                os.environ.setdefault(key, val)
                return 
        except Exception:
            continue

_load_env_file()

# ─────────────────────────────────────────────
#  Sub-models
# ─────────────────────────────────────────────

class GitHubConfig(BaseModel):
    token: Optional[str] = Field(default=None)
    max_retries: int = Field(default=3, ge=1, le=10)
    retry_base_delay: float = Field(default=1.0)
    retry_max_delay: float = Field(default=60.0)

class GroqConfig(BaseModel):
    api_key: Optional[str] = Field(default=None)
    model: str = Field(default="llama3-8b-8192")
    max_tokens: int = Field(default=1024)
    temperature: float = Field(default=0.2)
    max_retries: int = Field(default=3)
    retry_base_delay: float = Field(default=2.0)

class DatabaseConfig(BaseModel):
    path: str = Field(default="devops_mcp_hub.db")
    enabled: bool = Field(default=True)

class ServerConfig(BaseModel):
    transport: str = Field(default="stdio")
    host: str = Field(default="127.0.0.1")
    port: int = Field(default=8000)
    log_level: str = Field(default="INFO")

    @field_validator("transport")
    @classmethod
    def valid_transport(cls, v: str) -> str:
        allowed = {"stdio", "streamable-http"}
        if v not in allowed:
            raise ValueError(f"transport must be one of {allowed}")
        return v

# ─────────────────────────────────────────────
#  Root config with cross-field environment loading
# ─────────────────────────────────────────────

class AppConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    github: GitHubConfig = Field(default_factory=GitHubConfig)
    groq: GroqConfig = Field(default_factory=GroqConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)

    @model_validator(mode="after")
    def load_environment_fallbacks(self) -> "AppConfig":
        """
        Final check: if tokens aren't in YAML, pull them from the loaded environment.
        This replaces the need for 'validate_default'.
        """
        if not self.github.token:
            self.github.token = os.environ.get("GITHUB_TOKEN")
        
        if not self.groq.api_key:
            self.groq.api_key = os.environ.get("GROQ_API_KEY")
            
        return self

# ─────────────────────────────────────────────
#  Loader
# ─────────────────────────────────────────────

def load_config(config_path: str = "config.yaml") -> AppConfig:
    raw: dict = {}
    path = Path(__file__).resolve().parent / config_path
    if not path.exists():
        path = Path(config_path)

    if path.exists():
        with path.open(encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}

    # Environment variable overrides for server settings
    if os.environ.get("MCP_TRANSPORT"):
        raw.setdefault("server", {})["transport"] = os.environ["MCP_TRANSPORT"]
    if os.environ.get("MCP_HOST"):
        raw.setdefault("server", {})["host"] = os.environ["MCP_HOST"]
    if os.environ.get("MCP_PORT"):
        raw.setdefault("server", {})["port"] = int(os.environ["MCP_PORT"])

    return AppConfig(**raw)