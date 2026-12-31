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
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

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
    try:
        proc = subprocess.run(
            cmd,
            # stdin carries the MCP protocol, so Blender must not read it.
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(REPO_ROOT),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Stopped after {timeout} s without finishing."}
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout[-1500:],
        "stderr": proc.stderr[-1500:],
    }


def _file_name(name: str, suffix: str = "") -> str:
    """A plain file name with the suffix. Refuses anything that could leave its folder."""
    if not re.fullmatch(r"\w[\w.-]*", name):
        raise ValueError(
            f"{name!r} is not a plain file name. Use letters, digits, '.', '_' and '-', without folders."
        )
    return name if name.endswith(suffix) else name + suffix


def _glb_problem(path: Path) -> str | None:
    """Why this file is not a usable model, or None when it is one."""
    if not path.is_file():
        return "No model file was written."
    data = path.read_bytes()
    try:
        magic, _version, _length, json_length, _type = struct.unpack_from("<4sIIII", data)
        if magic != b"glTF":
            return "The result is not a .glb file."
        if not json.loads(data[20 : 20 + json_length]).get("meshes"):
            return "The result contains no shapes. Check that the source file has a mesh."
    except (struct.error, ValueError):
        return "The result is a damaged .glb file."
    return None


def _write_glb(out_path: Path, make: Callable[[Path], dict[str, Any]]) -> dict[str, Any]:
    """Let `make` write a new model, and replace out_path only when the model is good."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".new-", dir=out_path.parent) as folder:
        new_path = Path(folder) / out_path.name
        res = make(new_path)
        if not res["ok"]:
            return res
        problem = _glb_problem(new_path)
        if problem:
            return {**res, "ok": False, "error": problem}
        new_path.replace(out_path)
    return res


def _failed(error: object) -> str:
    return json.dumps({"ok": False, "error": str(error)})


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

    try:
        filename = _file_name(output_filename or archetype, ".glb")
    except ValueError as exc:
        return _failed(exc)
    out_path = MODELS_DIR / filename
    optimized = False

    def make(new_path: Path) -> dict[str, Any]:
        nonlocal optimized
        result = _run_cmd([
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
            str(new_path),
            "--params",
            params_json,
        ])
        gltf_t = _resolve_bin("gltf-transform") if optimize and result["ok"] else None
        if gltf_t:
            smaller = new_path.with_suffix(".opt.glb")
            done = _run_cmd([gltf_t, "optimize", str(new_path), str(smaller), "--compress", "false"])
            if done["ok"] and not _glb_problem(smaller):
                smaller.replace(new_path)
                optimized = True
        return result

    result = _write_glb(out_path, make)
    if not result["ok"]:
        return json.dumps(result, indent=2)
    return json.dumps(
        {
            "ok": True,
            "archetype": archetype,
            "glbPath": str(out_path),
            "studioUrl": f"/models/{filename}",
            "sizeBytes": out_path.stat().st_size,
            "optimized": optimized,
        },
        indent=2,
    )


@mcp.tool()
def optimize_glb(input_glb: str, output_glb: str = "", compress: str = "false") -> str:
    """Optimize a .glb file with gltf-transform (dedup, prune, optional meshopt/draco compression).

    The result is saved in assets/models: under output_glb, a plain file name, or as <input>.opt.glb.
    """
    gltf_t = _resolve_bin("gltf-transform")
    if not gltf_t:
        return json.dumps({"ok": False, "error": "gltf-transform CLI not found."})

    in_path = Path(input_glb)
    if not in_path.is_absolute():
        in_path = REPO_ROOT / in_path
    try:
        filename = _file_name(output_glb or f"{in_path.stem}.opt", ".glb")
    except ValueError as exc:
        return _failed(exc)
    out_path = MODELS_DIR / filename

    res = _write_glb(
        out_path,
        lambda new_path: _run_cmd(
            [gltf_t, "optimize", str(in_path), str(new_path), "--compress", compress]
        ),
    )
    if res["ok"]:
        res.update(outputGlb=str(out_path), sizeBytes=out_path.stat().st_size)
    return json.dumps(res, indent=2)


@mcp.tool()
def import_cad_to_glb(input_file: str, output_filename: str, overwrite: bool = False) -> str:
    """Convert an .stl, .obj, or .fbx mesh file into a floor-normalized PBR .glb using headless Blender.

    Refuses to replace a model that is already in assets/models, unless overwrite is true.
    """
    blender = _resolve_bin("blender")
    if not blender:
        return json.dumps({"ok": False, "error": "Blender binary not found."})

    try:
        filename = _file_name(output_filename, ".glb")
    except ValueError as exc:
        return _failed(exc)
    in_path = Path(input_file).resolve()
    if not in_path.is_file():
        return _failed(f"File not found: {in_path}")
    out_path = MODELS_DIR / filename
    if out_path.exists() and not overwrite:
        return _failed(f"{filename} already exists. Use another name, or set overwrite to true to replace it.")

    res = _write_glb(
        out_path,
        lambda new_path: _run_cmd([
            blender,
            "--background",
            "--python-exit-code",
            "1",
            "--python",
            str(GENERATORS_DIR / "cad_and_render.py"),
            "--",
            "import",
            "--input",
            str(in_path),
            "--output",
            str(new_path),
        ]),
    )
    if res["ok"]:
        res.update(glbPath=str(out_path), studioUrl=f"/models/{filename}")
    return json.dumps(res, indent=2)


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
    try:
        out_path = PREVIEWS_DIR / _file_name(output_filename, ".png")
    except ValueError as exc:
        return _failed(exc)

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

    try:
        prefix = _file_name(prefix)
    except ValueError as exc:
        return _failed(exc)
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

    try:
        world_path = REPO_ROOT / "worlds" / _file_name(world_id, ".world.json")
        fname = _file_name(output_filename or f"{world_id}_{camera_id}_cycles", ".png")
    except ValueError as exc:
        return _failed(exc)
    if not world_path.exists():
        return json.dumps({"ok": False, "error": f"World file not found: {world_path}"})

    PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)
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
