"""One-Command Cross-Platform Launcher for Kaya Vendor Pre-Qualification Specialist.

Usage:
    python run.py                   # Start FastMCP HTTP (:8000) + Web UI (:5000)
    python run.py --local           # Start both in Air-Gapped Local mode
    python run.py --mcp-stdio       # Exec server.py in stdio mode (Amber / Claude Desktop)
    python run.py --host 127.0.0.1 --ui-port 5000 --mcp-port 8000
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass


def _ensure_seeded_databases(local_mode: bool) -> str:
    """Auto-seed registries.db and workspace.db cleanly before launching servers."""
    from core.local_runtime import load_runtime_config, save_runtime_config
    from core.registry.mock import seed_mock_db
    from core.workspace_store import WorkspaceStore

    seed_mock_db()
    WorkspaceStore()

    cfg = load_runtime_config()
    if local_mode and cfg.mode != "local":
        cfg.mode = "local"
        save_runtime_config(cfg)
    return "LOCAL" if (local_mode or cfg.mode == "local") else "CLOUD"


def _terminate_process(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=3)
        except Exception:
            pass
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Kaya Vendor Pre-Qualification Specialist — One-Command Launcher"
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Start in Air-Gapped Local mode (Ollama / LM Studio; Web Research locked OFF).",
    )
    parser.add_argument(
        "--mcp-stdio",
        action="store_true",
        help="Run FastMCP server.py directly in stdio mode for MCP clients.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--ui-port", type=int, default=5000, help="Web UI port (default: 5000)")
    parser.add_argument("--mcp-port", type=int, default=8000, help="FastMCP HTTP port (default: 8000)")
    args = parser.parse_args(argv)

    mode_label = _ensure_seeded_databases(local_mode=args.local)

    env = os.environ.copy()
    env["HOST"] = args.host
    env["PORT"] = str(args.ui_port)
    env["MCP_HOST"] = args.host
    env["MCP_PORT"] = str(args.mcp_port)
    if args.local:
        env["KAYA_LOCAL_MODE"] = "1"

    if args.mcp_stdio:
        cmd = [sys.executable, str(ROOT / "server.py")]
        if args.local:
            cmd.append("--local")
        return subprocess.call(cmd, cwd=str(ROOT), env=env)

    mcp_cmd = [sys.executable, str(ROOT / "server.py"), "--http"]
    if args.local:
        mcp_cmd.append("--local")
    ui_cmd = [sys.executable, str(ROOT / "webui.py")]

    popen_kwargs: dict = {"cwd": str(ROOT), "env": env}
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

    print(
        f"\n"
        f"============================================================\n"
        f"  KAYA // VENDOR PRE-QUALIFICATION SPECIALIST\n"
        f"  Runtime Mode : {mode_label}\n"
        f"  Web UI       : http://{args.host}:{args.ui_port}\n"
        f"  FastMCP HTTP : http://{args.host}:{args.mcp_port}/mcp\n"
        f"  Press Ctrl+C to stop both servers.\n"
        f"============================================================\n",
        flush=True,
    )

    mcp_proc: subprocess.Popen | None = None
    ui_proc: subprocess.Popen | None = None
    stopping = False

    def _handle_signal(_signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    try:
        mcp_proc = subprocess.Popen(mcp_cmd, **popen_kwargs)
        ui_proc = subprocess.Popen(ui_cmd, **popen_kwargs)

        while not stopping:
            if mcp_proc.poll() is not None:
                print(f"[run.py] FastMCP server exited with code {mcp_proc.returncode}. Stopping Web UI...", flush=True)
                return mcp_proc.returncode or 1
            if ui_proc.poll() is not None:
                print(f"[run.py] Web UI exited with code {ui_proc.returncode}. Stopping FastMCP...", flush=True)
                return ui_proc.returncode or 1
            time.sleep(0.4)
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        _terminate_process(ui_proc)
        _terminate_process(mcp_proc)


if __name__ == "__main__":
    raise SystemExit(main())
