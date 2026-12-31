"""
ForgeWorld Asset Pipeline MCP Server.

Exposes Blender headless `bpy` generators, CAD-to-GLB conversion,
gltf-transform optimization, and Cycles preview rendering over MCP (stdio).

Run with:
    uv --directory mcp-servers/asset-pipeline-mcp run server.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    from mcp.server.fastmcp import FastMCP

REPO_ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = REPO_ROOT / "assets" / "catalog.json"
GENERATORS_DIR = REPO_ROOT / "assets" / "generators"
MODELS_DIR = REPO_ROOT / "assets" / "models"
PREVIEWS_DIR = REPO_ROOT / "assets" / "previews"

EXTRA_BIN_PATHS = [
    "/home/pj/.hermes/node/bin",
    "/home/pj/.local/bin",
    "/usr/local/bin",
    "/usr/bin",
]


def _resolve_bin(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for folder in EXTRA_BIN_PATHS:
        candidate = Path(folder) / name
        if candidate.exists() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _run_cmd(cmd: list[str], timeout: int = 180) -> dict[str, Any]:
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(REPO_ROOT),
    )
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout[-1500:],
        "stderr": proc.stderr[-1500:],
    }


mcp = FastMCP("forgeworld-asset-pipeline-mcp")


@mcp.tool()
def check_pipeline_tools() -> str:
    """Check installed Blender, gltf-transform, and generated GLB model status."""
    blender = _resolve_bin("blender")
    gltf_t = _resolve_bin("gltf-transform")
    existing_glbs = sorted(p.name for p in MODELS_DIR.glob("*.glb")) if MODELS_DIR.exists() else []
    return json.dumps(
        {
            "repoRoot": str(REPO_ROOT),
            "blender": blender,
            "gltfTransform": gltf_t,
            "modelsDir": str(MODELS_DIR),
            "generatedGlbs": existing_glbs,
        },
        indent=2,
    )


@mcp.tool()
def list_asset_catalog() -> str:
    """List all parametric industrial equipment assets in assets/catalog.json and whether their .glb exists."""
    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    for entry in data.get("assets", []):
        glb_file = REPO_ROOT / entry["glbPath"]
        entry["glbExists"] = glb_file.exists()
        entry["glbSizeBytes"] = glb_file.stat().st_size if glb_file.exists() else 0
    return json.dumps(data, indent=2)


@mcp.tool()
def generate_parametric_asset(
    archetype: str,
    output_filename: str = "",
    params_json: str = "{}",
    optimize: bool = True,
) -> str:
    """Generate a PBR .glb industrial asset headlessly in Blender from assets/generators/generate_asset.py."""
    blender = _resolve_bin("blender")
    if not blender:
        return json.dumps({"ok": False, "error": "Blender binary not found on PATH."})

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    filename = output_filename or f"{archetype}.glb"
    if not filename.endswith(".glb"):
        filename += ".glb"
    out_path = MODELS_DIR / filename

    cmd = [
        blender,
        "--background",
        "--python-exit-code",
        "1",
        "--python",
        str(GENERATORS_DIR / "generate_asset.py"),
        "--",
        "--archetype",
        archetype,
        "--output",
        str(out_path),
        "--params",
        params_json,
    ]
    result = _run_cmd(cmd)
    if not result["ok"]:
        return json.dumps(result, indent=2)

    opt_result = None
    if optimize:
        gltf_t = _resolve_bin("gltf-transform")
        if gltf_t:
            tmp_opt = out_path.with_suffix(".opt.glb")
            opt_result = _run_cmd([gltf_t, "optimize", str(out_path), str(tmp_opt), "--compress", "false"])
            if opt_result["ok"] and tmp_opt.exists():
                tmp_opt.replace(out_path)

    return json.dumps(
        {
            "ok": True,
            "archetype": archetype,
            "glbPath": str(out_path),
            "studioUrl": f"/models/{filename}",
            "sizeBytes": out_path.stat().st_size if out_path.exists() else 0,
            "optimized": bool(opt_result and opt_result["ok"]),
        },
        indent=2,
    )


@mcp.tool()
def optimize_glb(input_glb: str, output_glb: str = "", compress: str = "false") -> str:
    """Optimize a .glb file with gltf-transform (dedup, prune, optional meshopt/draco compression)."""
    gltf_t = _resolve_bin("gltf-transform")
    if not gltf_t:
        return json.dumps({"ok": False, "error": "gltf-transform CLI not found."})

    in_path = Path(input_glb)
    if not in_path.is_absolute():
        in_path = REPO_ROOT / in_path
    out_path = Path(output_glb) if output_glb else in_path.with_suffix(".opt.glb")
    if not out_path.is_absolute():
        out_path = REPO_ROOT / out_path

    res = _run_cmd([gltf_t, "optimize", str(in_path), str(out_path), "--compress", compress])
    return json.dumps(
        {
            **res,
            "outputGlb": str(out_path),
            "sizeBytes": out_path.stat().st_size if out_path.exists() else 0,
        },
        indent=2,
    )


@mcp.tool()
def import_cad_to_glb(input_file: str, output_filename: str) -> str:
    """Convert an .stl, .obj, or .fbx mesh file into a floor-normalized PBR .glb using headless Blender."""
    blender = _resolve_bin("blender")
    if not blender:
        return json.dumps({"ok": False, "error": "Blender binary not found."})

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    if not output_filename.endswith(".glb"):
        output_filename += ".glb"
    out_path = MODELS_DIR / output_filename

    cmd = [
        blender,
        "--background",
        "--python-exit-code",
        "1",
        "--python",
        str(GENERATORS_DIR / "cad_and_render.py"),
        "--",
        "import",
        "--input",
        str(Path(input_file).resolve()),
        "--output",
        str(out_path),
    ]
    res = _run_cmd(cmd)
    return json.dumps(
        {
            **res,
            "glbPath": str(out_path),
            "studioUrl": f"/models/{output_filename}",
        },
        indent=2,
    )


@mcp.tool()
def render_cycles_preview(input_glb: str, output_filename: str = "preview.png", samples: int = 24) -> str:
    """Render a studio-lit Cycles PNG preview of any .glb asset using headless Blender."""
    blender = _resolve_bin("blender")
    if not blender:
        return json.dumps({"ok": False, "error": "Blender binary not found."})

    PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    in_path = Path(input_glb)
    if not in_path.is_absolute():
        in_path = REPO_ROOT / in_path
    out_path = PREVIEWS_DIR / output_filename

    cmd = [
        blender,
        "--background",
        "--python-exit-code",
        "1",
        "--python",
        str(GENERATORS_DIR / "cad_and_render.py"),
        "--",
        "render",
        "--input",
        str(in_path),
        "--output",
        str(out_path),
        "--samples",
        str(samples),
    ]
    res = _run_cmd(cmd, timeout=240)
    return json.dumps({**res, "previewPath": str(out_path)}, indent=2)


@mcp.tool()
def render_multi_angle_cycles(
    input_glb: str,
    prefix: str = "asset",
    samples: int = 20,
) -> str:
    """Render a 4-angle studio Cycles turntable set (iso_hero, front, side, top) of any .glb into assets/previews/."""
    blender = _resolve_bin("blender")
    if not blender:
        return json.dumps({"ok": False, "error": "Blender binary not found."})

    PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    in_path = Path(input_glb)
    if not in_path.is_absolute():
        in_path = REPO_ROOT / in_path

    cmd = [
        blender,
        "--background",
        "--python-exit-code",
        "1",
        "--python",
        str(GENERATORS_DIR / "cad_and_render.py"),
        "--",
        "render_multi",
        "--input",
        str(in_path),
        "--output-dir",
        str(PREVIEWS_DIR),
        "--prefix",
        prefix,
        "--samples",
        str(samples),
    ]
    res = _run_cmd(cmd, timeout=360)
    views = {
        v: str(PREVIEWS_DIR / f"{prefix}_{v}.png")
        for v in ("iso_hero", "front", "side", "top")
    }
    return json.dumps({**res, "views": views}, indent=2)


@mcp.tool()
def render_world_cycles(
    world_id: str = "hsm_hot_strip_mill",
    camera_id: str = "finishing_train",
    output_filename: str = "",
    samples: int = 28,
    res_x: int = 1280,
    res_y: int = 720,
) -> str:
    """Assemble an entire ForgeWorld world.json (bays, cranes, .glb equipment, glowing hot strip, lighting) in headless Blender Cycles and render a presentation-grade hero PNG."""
    blender = _resolve_bin("blender")
    if not blender:
        return json.dumps({"ok": False, "error": "Blender binary not found."})

    world_path = REPO_ROOT / "worlds" / f"{world_id}.world.json"
    if not world_path.exists():
        return json.dumps({"ok": False, "error": f"World file not found: {world_path}"})

    PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    fname = output_filename or f"{world_id}_{camera_id}_cycles.png"
    if not fname.endswith(".png"):
        fname += ".png"
    out_path = PREVIEWS_DIR / fname

    cmd = [
        blender,
        "--background",
        "--python-exit-code",
        "1",
        "--python",
        str(GENERATORS_DIR / "render_world.py"),
        "--",
        "--world",
        str(world_path),
        "--output",
        str(out_path),
        "--camera",
        camera_id,
        "--samples",
        str(samples),
        "--res-x",
        str(res_x),
        "--res-y",
        str(res_y),
    ]
    res = _run_cmd(cmd, timeout=360)
    return json.dumps(
        {
            **res,
            "worldId": world_id,
            "cameraId": camera_id,
            "renderPath": str(out_path),
        },
        indent=2,
    )


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
