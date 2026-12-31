"""
Headless Blender CAD/Mesh -> GLB Importer & Studio Cycles Preview Renderer.

Usage (CAD import):
    blender --background --python assets/generators/cad_and_render.py -- \
        import --input /path/to/part.stl --output assets/models/part.glb

Usage (Cycles/EEVEE preview render):
    blender --background --python assets/generators/cad_and_render.py -- \
        render --input assets/models/mill_stand_4hi.glb --output previews/mill_stand.png
"""

import argparse
import math
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402
from common import export_glb, make_pbr_material, reset_scene  # noqa: E402


def normalize_imported_meshes():
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        return
    min_v = Vector((1e9, 1e9, 1e9))
    max_v = Vector((-1e9, -1e9, -1e9))
    for obj in meshes:
        for corner in obj.bound_box:
            wc = obj.matrix_world @ Vector(corner)
            min_v.x = min(min_v.x, wc.x)
            min_v.y = min(min_v.y, wc.y)
            min_v.z = min(min_v.z, wc.z)
            max_v.x = max(max_v.x, wc.x)
            max_v.y = max(max_v.y, wc.y)
            max_v.z = max(max_v.z, wc.z)

    cx = (min_v.x + max_v.x) / 2.0
    cy = (min_v.y + max_v.y) / 2.0
    cz = min_v.z
    default_mat = make_pbr_material("ImportedMetal", (0.58, 0.64, 0.72), 0.75, 0.38)
    for obj in meshes:
        obj.location.x -= cx
        obj.location.y -= cy
        obj.location.z -= cz
        if not obj.data.materials:
            obj.data.materials.append(default_mat)


def cmd_import(input_path, output_path):
    reset_scene()
    ext = os.path.splitext(input_path)[1].lower()
    if ext == ".stl":
        bpy.ops.wm.stl_import(filepath=input_path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=input_path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=input_path)
    elif ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=input_path)
    else:
        raise ValueError(f"Unsupported CAD/mesh extension: {ext}")

    normalize_imported_meshes()
    export_glb(output_path)


def cmd_render(input_glb, output_png, samples=32, res_x=1024, res_y=768):
    reset_scene()
    bpy.ops.import_scene.gltf(filepath=os.path.abspath(input_glb))
    _setup_studio_lighting_and_cycles(samples=samples, res_x=res_x, res_y=res_y)
    _render_from_angle((7.5, -7.5, 5.2), (0, 0, 1.8), output_png)


def _setup_studio_lighting_and_cycles(samples=32, res_x=1024, res_y=768):
    # Subtle dark industrial cyclorama world
    world = bpy.data.worlds.new("ForgeStudioWorld")
    bpy.context.scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = (0.04, 0.06, 0.10, 1.0)
        bg.inputs["Strength"].default_value = 0.8

    # Ground catch plane
    bpy.ops.mesh.primitive_plane_add(size=40, location=(0, 0, 0))
    ground = bpy.context.active_object
    ground.data.materials.append(make_pbr_material("StudioFloor", (0.06, 0.08, 0.12), 0.15, 0.78))

    # 3-point studio lighting
    for name, loc, energy, size in [
        ("KeyLight", (8, -8, 10), 1600, 5.5),
        ("FillLight", (-8, 6, 6), 550, 4.5),
        ("RimLight", (0, 10, 7), 700, 4.0),
    ]:
        bpy.ops.object.light_add(type="AREA", location=loc)
        light = bpy.context.active_object
        light.name = name
        light.data.energy = energy
        light.data.size = size
        direction = Vector((0, 0, 1.8)) - light.location
        light.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.use_denoising = False
    scene.cycles.samples = samples
    scene.render.resolution_x = res_x
    scene.render.resolution_y = res_y


def _render_from_angle(cam_loc, target_loc, output_png):
    cam_obj = bpy.data.objects.get("ForgeStudioCam")
    if cam_obj is None:
        bpy.ops.object.camera_add(location=cam_loc)
        cam_obj = bpy.context.active_object
        cam_obj.name = "ForgeStudioCam"
        bpy.context.scene.camera = cam_obj
    cam_obj.location = Vector(cam_loc)
    direction = Vector(target_loc) - cam_obj.location
    cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    os.makedirs(os.path.dirname(os.path.abspath(output_png)), exist_ok=True)
    bpy.context.scene.render.filepath = os.path.abspath(output_png)
    bpy.ops.render.render(write_still=True)
    print(f"[ForgeWorld bpy] Rendered -> {output_png}")


def cmd_render_multi(input_glb, output_dir, prefix="asset", samples=24, res_x=960, res_y=640):
    reset_scene()
    bpy.ops.import_scene.gltf(filepath=os.path.abspath(input_glb))

    # Compute bounding sphere to frame any equipment size automatically
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    min_v = Vector((1e9, 1e9, 1e9))
    max_v = Vector((-1e9, -1e9, -1e9))
    for obj in meshes:
        for corner in obj.bound_box:
            wc = obj.matrix_world @ Vector(corner)
            for axis in range(3):
                min_v[axis] = min(min_v[axis], wc[axis])
                max_v[axis] = max(max_v[axis], wc[axis])
    center = (min_v + max_v) * 0.5 if meshes else Vector((0, 0, 1.5))
    radius = max(2.2, (max_v - min_v).length * 0.55) if meshes else 4.0

    _setup_studio_lighting_and_cycles(samples=samples, res_x=res_x, res_y=res_y)
    views = {
        "iso_hero": (center.x + radius * 1.45, center.y - radius * 1.45, center.z + radius * 0.95),
        "front": (center.x, center.y - radius * 2.1, center.z + radius * 0.25),
        "side": (center.x + radius * 2.1, center.y, center.z + radius * 0.25),
        "top": (center.x + 0.05, center.y - 0.05, center.z + radius * 2.3),
    }
    outputs = {}
    for view_name, loc in views.items():
        out_png = os.path.join(output_dir, f"{prefix}_{view_name}.png")
        _render_from_angle(loc, tuple(center), out_png)
        outputs[view_name] = os.path.abspath(out_png)
    print(f"[ForgeWorld bpy] Multi-angle complete: {outputs}")


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_imp = sub.add_parser("import")
    p_imp.add_argument("--input", required=True)
    p_imp.add_argument("--output", required=True)

    p_ren = sub.add_parser("render")
    p_ren.add_argument("--input", required=True)
    p_ren.add_argument("--output", required=True)
    p_ren.add_argument("--samples", type=int, default=32)

    p_multi = sub.add_parser("render_multi")
    p_multi.add_argument("--input", required=True)
    p_multi.add_argument("--output-dir", required=True)
    p_multi.add_argument("--prefix", default="asset")
    p_multi.add_argument("--samples", type=int, default=20)

    args = parser.parse_args(argv)
    if args.cmd == "import":
        cmd_import(args.input, args.output)
    elif args.cmd == "render":
        cmd_render(args.input, args.output, samples=args.samples)
    elif args.cmd == "render_multi":
        cmd_render_multi(args.input, args.output_dir, prefix=args.prefix, samples=args.samples)
