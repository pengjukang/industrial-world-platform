"""
Full-Plant Photorealistic Blender Cycles Renderer for ForgeWorld (`world.json`).

Assembles an entire ForgeWorld industrial world (campus ground, steel building
bays, overhead bridge cranes, all Blender PBR .glb equipment nodes, glowing
hot/cold strip flows, and high-bay industrial lighting) headlessly in Blender
and renders Cycles hero stills from any camera bookmark.

Usage:
    blender --background --python assets/generators/render_world.py -- \
        --world worlds/hsm_hot_strip_mill.world.json \
        --output assets/previews/hsm_cycles_hero.png \
        --camera finishing_train \
        --samples 28 --res-x 1280 --res-y 720
"""

import argparse
import json
import math
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402
from common import add_box, make_pbr_material, reset_scene  # noqa: E402


def hex_to_rgb(hex_color, fallback=(0.5, 0.5, 0.5)):
    if not isinstance(hex_color, str) or not hex_color.startswith("#"):
        return fallback
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return fallback
    return tuple(int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))


def three_to_blender_pos(vec3):
    """Convert Three.js Y-up [x, y, z] -> Blender Z-up (x, -z, y)."""
    return (float(vec3[0]), -float(vec3[2]), float(vec3[1]))


def get_port_three_pos(node, port_id):
    for p in node.get("ports", []):
        if p.get("id") == port_id:
            # Scale before rotating, as three.js does.
            sc = node.get("scale") or [1, 1, 1]
            lx, ly, lz = (o * k for o, k in zip(p["localOffset"], sc))
            rot_y = (node.get("rotation") or [0, 0, 0])[1]
            c, s = math.cos(rot_y), math.sin(rot_y)
            rx = lx * c + lz * s
            rz = -lx * s + lz * c
            pos = node["position"]
            return [pos[0] + rx, pos[1] + ly, pos[2] + rz]
    return None


def build_campus_and_lighting(world):
    # Industrial twilight sky environment
    bworld = bpy.data.worlds.new("ForgePlantWorld")
    bpy.context.scene.world = bworld
    bworld.use_nodes = True
    bg = bworld.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = (0.025, 0.04, 0.07, 1.0)
        bg.inputs["Strength"].default_value = 0.65

    size_x, size_z = (world.get("campus") or {}).get("size", [120, 80])
    mat_ground = make_pbr_material("CampusAsphalt", (0.04, 0.06, 0.09), 0.15, 0.72)
    bpy.ops.mesh.primitive_plane_add(size=1.0, location=(0, 0, -0.03))
    ground = bpy.context.active_object
    ground.name = "CampusGround"
    ground.scale = (size_x * 1.4, size_z * 1.4, 1.0)
    bpy.ops.object.transform_apply(scale=True)
    ground.data.materials.append(mat_ground)

    # Subtle directional moon/rim sun for architectural depth
    bpy.ops.object.light_add(type="SUN", location=(30, -30, 45))
    sun = bpy.context.active_object
    sun.name = "CampusRimSun"
    sun.data.energy = 1.6
    sun.data.color = (0.86, 0.92, 1.0)
    direction = Vector((0, 0, 0)) - sun.location
    sun.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def build_buildings(world):
    for bay in world.get("buildings", []):
        bx, by, bz = three_to_blender_pos(bay["position"])
        len_x, height_y, width_z = bay["dimensions"]
        style = bay.get("style") or {}

        mat_floor = make_pbr_material(
            f"Floor_{bay['id']}", hex_to_rgb(style.get("floorColor", "#111827")), 0.18, 0.58
        )
        mat_struct = make_pbr_material(
            f"Struct_{bay['id']}", hex_to_rgb(style.get("structureColor", "#1e293b")), 0.75, 0.45
        )
        mat_accent = make_pbr_material(
            f"Accent_{bay['id']}", hex_to_rgb(style.get("accentColor", "#eab308")), 0.25, 0.42
        )
        mat_crane = make_pbr_material(f"Crane_{bay['id']}", (0.82, 0.56, 0.06), 0.48, 0.36)

        # Bay concrete slab
        add_box(f"Slab_{bay['id']}", (len_x, width_z, 0.05), (bx, by, bz + 0.025), mat_floor)

        # Safety walkway stripes
        half_z = width_z / 2.0
        for dy in (-half_z + 1.2, half_z - 1.2):
            add_box(
                f"Stripe_{bay['id']}_{dy:.1f}",
                (len_x - 1.2, 0.18, 0.015),
                (bx, by + dy, bz + 0.058),
                mat_accent,
            )

        # Structural steel columns & roof trusses
        col_count = max(3, round(len_x / 8.0) + 1)
        for i in range(col_count):
            cx = bx - len_x / 2.0 + (i / (col_count - 1)) * len_x
            for dy in (-half_z + 0.35, half_z - 0.35):
                add_box(
                    f"Col_{bay['id']}_{i}_{dy:.1f}",
                    (0.42, 0.42, height_y),
                    (cx, by + dy, bz + height_y / 2.0),
                    mat_struct,
                )
            add_box(
                f"Truss_{bay['id']}_{i}",
                (0.28, width_z - 0.5, 0.36),
                (cx, by, bz + height_y - 0.25),
                mat_struct,
            )

        # Overhead high-bay industrial LED area lights along the bay ceiling
        light_count = max(3, round(len_x / 14.0))
        for i in range(light_count):
            lx = bx - len_x * 0.38 + (i / max(1, light_count - 1)) * (len_x * 0.76)
            bpy.ops.object.light_add(type="AREA", location=(lx, by, bz + height_y - 0.9))
            lt = bpy.context.active_object
            lt.name = f"HighBayLED_{bay['id']}_{i}"
            lt.data.shape = "RECTANGLE"
            lt.data.size = 6.5
            lt.data.size_y = 2.2
            lt.data.energy = 2600
            lt.data.color = (0.90, 0.95, 1.0)

        # Overhead bridge crane
        crane = bay.get("crane")
        if crane and crane.get("enabled", True):
            rail_z = bz + float(crane.get("railHeight", height_y - 2.2))
            for dy in (-half_z + 0.65, half_z - 0.65):
                add_box(f"Rail_{bay['id']}_{dy:.1f}", (len_x - 0.4, 0.28, 0.32), (bx, by + dy, rail_z), mat_struct)
            for dx in (-0.52, 0.52):
                add_box(
                    f"CraneGirder_{bay['id']}_{dx:.1f}",
                    (0.36, width_z - 1.1, 0.68),
                    (bx + len_x * 0.12 + dx, by, rail_z + 0.38),
                    mat_crane,
                )


def resolve_glb_path(node):
    asset = node.get("asset") or {}
    glb_url = asset.get("glbUrl")
    if glb_url:
        name = os.path.basename(glb_url)
        candidate = os.path.join(REPO_ROOT, "assets", "models", name)
        if os.path.exists(candidate):
            return candidate
    arch = node.get("archetype", "generic_machine")
    fallback = os.path.join(REPO_ROOT, "assets", "models", f"{arch}.glb")
    return fallback if os.path.exists(fallback) else None


def place_equipment(world):
    fallback_mat = make_pbr_material("FallbackSteel", (0.20, 0.26, 0.34), 0.72, 0.42)
    for node in world.get("equipment", []):
        bx, by, bz = three_to_blender_pos(node["position"])
        rot = node.get("rotation") or [0, 0, 0]
        sc = node.get("scale") or [1, 1, 1]
        glb_path = resolve_glb_path(node)

        if glb_path:
            before = set(bpy.context.scene.objects)
            bpy.ops.import_scene.gltf(filepath=glb_path)
            imported = [o for o in bpy.context.scene.objects if o not in before]
            roots = [o for o in imported if o.parent is None]
            empty = bpy.data.objects.new(f"Eq_{node['id']}", None)
            bpy.context.collection.objects.link(empty)
            empty.location = (bx, by, bz)
            empty.rotation_euler = (float(rot[0]), -float(rot[2]), float(rot[1]))
            empty.scale = (float(sc[0]), float(sc[2]), float(sc[1]))
            for r in roots:
                r.parent = empty
        else:
            w, h, d = node.get("dimensions", [2.2, 2.8, 2.2])
            obj = add_box(f"Eq_{node['id']}", (w, d, h), (bx, by, bz + h / 2.0), fallback_mat)
            obj.rotation_euler = (0.0, 0.0, float(rot[1]))


def build_flows(world):
    equip_by_id = {e["id"]: e for e in world.get("equipment", [])}
    for idx, flow in enumerate(world.get("flows", [])):
        from_eq = equip_by_id.get(flow["from"]["equipmentId"])
        to_eq = equip_by_id.get(flow["to"]["equipmentId"])
        if not from_eq or not to_eq:
            continue
        p0_t = get_port_three_pos(from_eq, flow["from"]["portId"])
        p1_t = get_port_three_pos(to_eq, flow["to"]["portId"])
        if not p0_t or not p1_t:
            continue

        v0 = Vector(three_to_blender_pos(p0_t))
        v1 = Vector(three_to_blender_pos(p1_t))
        diff = v1 - v0
        length = diff.length
        if length < 0.05:
            continue
        mid = (v0 + v1) * 0.5
        yaw = math.atan2(diff.y, diff.x)
        rgb = hex_to_rgb(flow.get("color", "#dce6f2"))
        is_hot = rgb[0] > 0.80 and rgb[2] < 0.55

        mat = make_pbr_material(
            f"FlowMat_{idx}",
            rgb,
            metallic=0.25 if is_hot else 0.94,
            roughness=0.28 if is_hot else 0.16,
            emission=rgb if is_hot else None,
            emission_strength=4.2 if is_hot else 0.0,
        )
        thickness = 0.055 if flow.get("kind") == "strip" else 0.10
        obj = add_box(
            f"Flow_{flow['id']}",
            (length, float(flow.get("width", 1.5)), thickness),
            tuple(mid),
            mat,
        )
        obj.rotation_euler = (0.0, 0.0, yaw)


def render_world(world_path, output_path, camera_id="campus", samples=28, res_x=1280, res_y=720):
    with open(world_path, "r", encoding="utf-8") as f:
        world = json.load(f)

    reset_scene()
    build_campus_and_lighting(world)
    build_buildings(world)
    place_equipment(world)
    build_flows(world)

    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.use_denoising = False
    scene.cycles.samples = samples
    scene.render.resolution_x = res_x
    scene.render.resolution_y = res_y

    cameras = world.get("cameras") or [
        {"id": "campus", "position": [32, 24, 34], "target": [0, 2, 0]}
    ]
    selected = next((c for c in cameras if c["id"] == camera_id), cameras[0])
    cam_loc = Vector(three_to_blender_pos(selected["position"]))
    target_loc = Vector(three_to_blender_pos(selected["target"]))

    bpy.ops.object.camera_add(location=tuple(cam_loc))
    cam = bpy.context.active_object
    cam.name = "ForgeWorldHeroCam"
    cam.data.lens = 32.0
    cam.data.clip_end = 400.0
    direction = target_loc - cam_loc
    cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    scene.camera = cam

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    scene.render.filepath = os.path.abspath(output_path)
    bpy.ops.render.render(write_still=True)
    print(f"[ForgeWorld Cycles] Rendered full plant ({selected['id']}) -> {output_path}")


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--world", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--camera", default="campus")
    parser.add_argument("--samples", type=int, default=28)
    parser.add_argument("--res-x", type=int, default=1280)
    parser.add_argument("--res-y", type=int, default=720)
    args = parser.parse_args(argv)
    render_world(args.world, args.output, args.camera, args.samples, args.res_x, args.res_y)
