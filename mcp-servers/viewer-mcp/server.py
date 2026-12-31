"""
ForgeWorld Viewer MCP Server (Closed-Loop Visual QA).

Commands the live Three.js Studio via the ForgeWorld Hub (http://127.0.0.1:4100)
to switch cameras, toggle overlays/GLBs, select equipment, and capture PNG
screenshots of the 3D viewport for agent visual inspection.

Run with:
    uv --directory mcp-servers/viewer-mcp run server.py
"""

from __future__ import annotations

import json
import os
import httpx

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    from mcp.server.fastmcp import FastMCP

HUB_URL = os.environ.get("FORGEWORLD_HUB_URL", "http://127.0.0.1:4100")
mcp = FastMCP("forgeworld-viewer-mcp")


def _send_cmd(payload: dict) -> str:
    try:
        with httpx.Client(timeout=10.0) as client:
            r = client.post(f"{HUB_URL}/api/viewer/command", json=payload)
            return json.dumps(r.json(), indent=2)
    except Exception as exc:
        return json.dumps(
            {
                "ok": False,
                "error": str(exc),
                "hint": f"Ensure ForgeWorld Hub is running at {HUB_URL}",
            },
            indent=2,
        )


@mcp.tool()
def viewer_set_camera(
    bookmark_id: str = "",
    position: list[float] | None = None,
    target: list[float] | None = None,
) -> str:
    """Move the live 3D Studio camera to a bookmark (get_world_summary lists their ids) or a
    custom [x,y,z] position & target."""
    return _send_cmd(
        {
            "action": "set_camera",
            "bookmarkId": bookmark_id or None,
            "position": position,
            "target": target,
        }
    )


@mcp.tool()
def viewer_set_overlays(
    show_labels: bool | None = None,
    show_bounds: bool | None = None,
    use_blender_glbs: bool | None = None,
    selected_id: str | None = None,
    view_mode: str | None = None,
) -> str:
    """Toggle 3D Studio overlays (labels, collision bounds, Blender GLB mode), select an equipment
    node (empty selected_id clears it), or set view_mode to metallic, thermal or tension."""
    return _send_cmd(
        {
            "action": "set_overlays",
            "showLabels": show_labels,
            "showBounds": show_bounds,
            "useBlenderGlbs": use_blender_glbs,
            "selectedId": selected_id,
            "viewMode": view_mode,
        }
    )


@mcp.tool()
def viewer_capture_screenshot(filename: str = "viewport_qa.png") -> str:
    """Capture a PNG screenshot of the live Three.js Studio viewport into assets/previews/ for visual verification."""
    if not filename.endswith(".png"):
        filename += ".png"
    return _send_cmd({"action": "capture_screenshot", "filename": filename})


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
