"""MCP server exposing one tool to the orchestrator (Kaya's "Amber").

    python mcp_server.py                 # stdio transport

Set PREQUAL_ALLOWED_ROOT to the folder that holds vendor packets. The tool refuses
anything outside it (default: ./data/vendors).
"""
import os
from pathlib import Path

try:  # standalone FastMCP package
    from fastmcp import FastMCP as Server
except ImportError:
    try:  # official SDK 2.x
        from mcp.server.mcpserver import MCPServer as Server
    except ImportError:  # official SDK 1.x
        from mcp.server.fastmcp import FastMCP as Server

from prequal.engine import evaluate
from prequal.models import ProjectRequirements, VendorScorecard

ROOT = Path(__file__).resolve().parent
mcp = Server("Vendor-Prequal-Agent")


def allowed_root() -> Path:
    return Path(os.environ.get("PREQUAL_ALLOWED_ROOT", ROOT / "data" / "vendors")).resolve()


@mcp.tool()
def evaluate_vendor_prequal(vendor_folder_path: str, project_requirements_json: str) -> VendorScorecard:
    """Evaluates a vendor's licensing, safety, financial, and legal documents into an evidence-backed scorecard.

    Args:
        vendor_folder_path: Folder of the vendor's PDF/CSV documents. Relative paths resolve inside the vendor root.
        project_requirements_json: Project threshold config as a JSON string (see data/project_requirements.json).
    """
    root = allowed_root()
    folder = Path(vendor_folder_path)
    folder = (folder if folder.is_absolute() else root / folder).resolve()
    if folder != root and root not in folder.parents:
        raise ValueError(f"vendor_folder_path must be inside {root}")
    requirements = ProjectRequirements.model_validate_json(project_requirements_json)
    return evaluate(folder, requirements, os.environ.get("PREQUAL_MODE", "auto"))


if __name__ == "__main__":
    mcp.run()
