"""Local air-gapped runtime connection manager & config persistence (core/local_runtime.py)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from schemas import LocalConnectionStatus, RuntimeConfig

_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RUNTIME_CONFIG_PATH = _ROOT / "data" / "runtime_config.json"


class LocalModelNotConnectedError(RuntimeError):
    """Raised when mode=='local' and no local LLM server/model is reachable."""

    def __init__(self, status: LocalConnectionStatus) -> None:
        self.status_obj = status
        self.payload = {
            "error": status.status,
            "message": status.message,
            "base_url": status.base_url,
        }
        super().__init__(status.message)


def load_runtime_config(path: Path | None = None) -> RuntimeConfig:
    target = path or DEFAULT_RUNTIME_CONFIG_PATH
    env_cloud = os.environ.get("PREQUAL_MODEL", "gemini-3.1-flash-lite").strip() or "gemini-3.1-flash-lite"
    env_local_url = os.environ.get("LOCAL_LLM_BASE_URL", "http://localhost:11434/v1").strip()
    env_local_model = os.environ.get("LOCAL_MODEL_NAME", "").strip() or None

    if target.is_file():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            cfg = RuntimeConfig.model_validate(data)
            if not cfg.cloud_model:
                cfg.cloud_model = env_cloud
            return cfg
        except Exception:
            pass
    return RuntimeConfig(
        mode="cloud",
        cloud_model=env_cloud,
        local_base_url=env_local_url,
        local_model=env_local_model,
    )


def save_runtime_config(cfg: RuntimeConfig, path: Path | None = None) -> RuntimeConfig:
    target = path or DEFAULT_RUNTIME_CONFIG_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")
    return cfg


def _http_get_json(url: str, timeout: float = 0.5) -> dict | None:
    # Avoid Windows IPv6 ::1 2-second stall on localhost when nothing is listening
    fast_url = url.replace("://localhost:", "://127.0.0.1:")
    req = urllib.request.Request(fast_url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_local_connection(
    base_url: str = "http://localhost:11434/v1",
    selected_model: str | None = None,
) -> LocalConnectionStatus:
    """Probe an OpenAI-compatible local endpoint (<base_url>/models) with a fast 0.5s timeout.

    If port is 11434 and /v1/models fails, falls back to Ollama native /api/tags.
    """
    clean_url = (base_url or "http://localhost:11434/v1").rstrip("/")
    parsed = urllib.parse.urlparse(clean_url)
    models: list[str] = []
    reachable = False

    # 1. Try OpenAI-compatible GET <base_url>/models
    try:
        data = _http_get_json(f"{clean_url}/models", timeout=0.5)
        reachable = True
        if isinstance(data, dict):
            for item in data.get("data", []):
                mid = item.get("id") or item.get("name")
                if mid:
                    models.append(str(mid))
    except Exception:
        reachable = False

    # 2. Fallback to Ollama native /api/tags when port is 11434
    if not reachable and parsed.port == 11434:
        origin = f"{parsed.scheme}://{parsed.netloc}"
        try:
            data = _http_get_json(f"{origin}/api/tags", timeout=0.5)
            reachable = True
            if isinstance(data, dict):
                for item in data.get("models", []):
                    mname = item.get("name") or item.get("model")
                    if mname:
                        models.append(str(mname))
        except Exception:
            reachable = False

    if not reachable:
        return LocalConnectionStatus(
            connected=False,
            status="NO_LOCAL_MODEL_CONNECTED",
            base_url=clean_url,
            available_models=[],
            selected_model=None,
            message=(
                "No local model connected. Start Ollama (localhost:11434) or LM Studio "
                "(localhost:1234) to run in Air-Gapped Local mode."
            ),
        )

    if not models:
        return LocalConnectionStatus(
            connected=False,
            status="NO_MODELS_LOADED",
            base_url=clean_url,
            available_models=[],
            selected_model=None,
            message="Local runtime is online, but no models are loaded. Pull or load a model first.",
        )

    chosen = selected_model if selected_model in models else models[0]
    return LocalConnectionStatus(
        connected=True,
        status="CONNECTED",
        base_url=clean_url,
        available_models=models,
        selected_model=chosen,
        message=f"Connected to local runtime ({chosen}).",
    )
