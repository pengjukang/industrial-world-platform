"""
Unified Parametric Industrial Asset Generator for Blender (bpy).

Usage:
    blender --background --python assets/generators/generate_asset.py -- \
        --archetype mill_stand_4hi \
        --output assets/models/mill_stand_4hi.glb \
        --params '{"rollDiameter": 0.44}'
"""

import argparse
import json
import math
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import bpy  # noqa: E402
from common import add_box, add_cylinder, export_glb, make_pbr_material, reset_scene  # noqa: E402


def build_mill_stand_4hi(params):
    work_r = float(params.get("rollDiameter", 0.44)) / 2.0
    backup_r = float(params.get("backupDiameter", 0.88)) / 2.0

    mat_base = make_pbr_material("BasePlate", (0.07, 0.09, 0.13), 0.72, 0.55)
    mat_housing = make_pbr_material("HousingSteel", (0.14, 0.21, 0.30), 0.78, 0.40)
    mat_work = make_pbr_material("WorkRollChrome", (0.86, 0.89, 0.94), 0.97, 0.14)
    mat_backup = make_pbr_material("BackupRoll", (0.50, 0.55, 0.62), 0.90, 0.26)
    mat_hyd = make_pbr_material("HydraulicAmber", (0.84, 0.54, 0.08), 0.45, 0.34)

    add_box("Bedplate", (1.75, 3.35, 0.36), (0, 0, 0.18), mat_base, bevel_width=0.02)
    for side, y in [("OpSide", -1.22), ("DriveSide", 1.22)]:
        add_box(f"PostEntry_{side}", (0.42, 0.46, 3.55), (-0.42, y, 2.02), mat_housing, 0.02)
        add_box(f"PostExit_{side}", (0.42, 0.46, 3.55), (0.42, y, 2.02), mat_housing, 0.02)
        add_box(f"Crown_{side}", (1.38, 0.52, 0.52), (0, y, 3.92), mat_housing, 0.02)
        add_cylinder(f"AGC_{side}", 0.21, 0.72, (0, y, 4.52), (0, 0, 0), mat_hyd, 24)

    add_box("TopTieBeam", (0.72, 2.6, 0.30), (0, 0, 4.02), mat_housing)
    rot_y = (math.pi / 2.0, 0.0, 0.0)
    add_cylinder("BackupRoll_Lower", backup_r, 2.25, (0, 0, 0.94), rot_y, mat_backup, 36)
    add_cylinder("WorkRoll_Lower", work_r, 2.48, (0, 0, 1.59), rot_y, mat_work, 32)
    add_cylinder("WorkRoll_Upper", work_r, 2.48, (0, 0, 2.05), rot_y, mat_work, 32)
    add_cylinder("BackupRoll_Upper", backup_r, 2.25, (0, 0, 2.70), rot_y, mat_backup, 36)


def build_coiler(params):
    coil_r = float(params.get("coilRadius", 0.92))
    mat_base = make_pbr_material("CoilerBase", (0.08, 0.11, 0.16), 0.70, 0.55)
    mat_frame = make_pbr_material("GearboxSteel", (0.16, 0.23, 0.31), 0.72, 0.44)
    mat_coil = make_pbr_material("SteelCoil", (0.78, 0.82, 0.87), 0.94, 0.20)
    mat_mandrel = make_pbr_material("Mandrel", (0.28, 0.32, 0.38), 0.85, 0.32)

    add_box("Base", (2.1, 3.0, 0.36), (0, 0, 0.18), mat_base)
    add_box("Gearbox", (1.55, 0.85, 1.85), (0, 1.2, 1.25), mat_frame, 0.02)
    rot_y = (math.pi / 2.0, 0.0, 0.0)
    add_cylinder("Mandrel", 0.30, 2.35, (0, -0.05, 1.52), rot_y, mat_mandrel, 28)
    add_cylinder("SteelCoil", coil_r, 1.62, (0, -0.05, 1.52), rot_y, mat_coil, 48)


def build_furnace(params):
    stacks = int(params.get("stacks", 2))
    mat_shell = make_pbr_material("FurnaceShell", (0.20, 0.24, 0.30), 0.65, 0.52)
    mat_glow = make_pbr_material("ThermalGlow", (0.98, 0.45, 0.12), 0.1, 0.2, (1.0, 0.38, 0.05), 3.0)
    mat_stack = make_pbr_material("ExhaustStack", (0.32, 0.37, 0.44), 0.80, 0.40)

    add_box("FurnaceChamber", (7.4, 3.7, 3.5), (0, 0, 1.85), mat_shell, 0.04)
    add_box("ThermalViewport", (5.2, 0.08, 0.42), (0, -1.88, 1.75), mat_glow)
    for i in range(stacks):
        x = -1.8 + (3.6 * i / max(1, stacks - 1)) if stacks > 1 else 0.0
        add_cylinder(f"Stack_{i+1}", 0.38, 1.6, (x, 0, 4.3), (0, 0, 0), mat_stack, 24)


def build_conveyor(params):
    rollers = int(params.get("rollerCount", 12))
    mat_frame = make_pbr_material("ConveyorFrame", (0.16, 0.21, 0.28), 0.72, 0.46)
    mat_roller = make_pbr_material("RollerSteel", (0.72, 0.76, 0.82), 0.92, 0.22)

    for y in (-0.92, 0.92):
        add_box(f"SideRail_{y}", (6.0, 0.12, 0.26), (0, y, 1.15), mat_frame)
    for x in (-2.6, 0.0, 2.6):
        add_box(f"Leg_{x}", (0.22, 1.75, 1.05), (x, 0, 0.525), mat_frame)
    rot_y = (math.pi / 2.0, 0.0, 0.0)
    for i in range(rollers):
        x = -2.75 + (5.5 * i / max(1, rollers - 1))
        add_cylinder(f"Roller_{i+1}", 0.11, 1.72, (x, 0, 1.24), rot_y, mat_roller, 20)


def build_tank(params):
    mat_steel = make_pbr_material("TankStainless", (0.52, 0.58, 0.66), 0.88, 0.28)
    mat_base = make_pbr_material("TankSkirt", (0.18, 0.22, 0.28), 0.75, 0.50)

    add_cylinder("TankSkirt", 1.38, 0.45, (0, 0, 0.225), (0, 0, 0), mat_base, 32)
    add_cylinder("TankBody", 1.32, 3.85, (0, 0, 2.35), (0, 0, 0), mat_steel, 36)
    if params.get("domedTop", True):
        bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=16, radius=1.32, location=(0, 0, 4.25))
        dome = bpy.context.active_object
        dome.name = "TankDome"
        dome.scale = (1.0, 1.0, 0.45)
        bpy.ops.object.transform_apply(scale=True)
        dome.data.materials.append(mat_steel)


def build_cabinet(params):
    mat_cab = make_pbr_material("CabinetBlue", (0.12, 0.23, 0.38), 0.65, 0.40)
    mat_hmi = make_pbr_material("HMIScreen", (0.15, 0.72, 0.96), 0.1, 0.15, (0.05, 0.55, 0.85), 2.0)

    add_box("CabinetBody", (1.75, 1.15, 2.45), (0, 0, 1.225), mat_cab, 0.02)
    add_box("HMIPanel", (0.95, 0.04, 0.38), (0, -0.59, 1.75), mat_hmi)


def build_robot_cell(params):
    mat_pad = make_pbr_material("CellBase", (0.12, 0.16, 0.22), 0.65, 0.55)
    mat_arm = make_pbr_material("RobotYellow", (0.92, 0.62, 0.06), 0.45, 0.32)
    mat_joint = make_pbr_material("JointDark", (0.16, 0.18, 0.22), 0.82, 0.35)

    add_box("CellPad", (2.9, 2.9, 0.26), (0, 0, 0.13), mat_pad)
    add_cylinder("Pedestal", 0.44, 0.85, (0, 0, 0.68), (0, 0, 0), mat_joint, 24)
    add_box("LowerArm", (0.34, 0.34, 1.15), (0.12, 0, 1.55), mat_arm, 0.02)
    add_box("ForeArm", (1.05, 0.26, 0.26), (0.62, 0, 2.15), mat_arm, 0.02)


def build_mill_stand_6hi(params):
    work_r = float(params.get("workDiameter", 0.40)) / 2.0
    inter_r = float(params.get("interDiameter", 0.56)) / 2.0
    backup_r = float(params.get("backupDiameter", 0.94)) / 2.0

    mat_base = make_pbr_material("BasePlate6Hi", (0.07, 0.09, 0.13), 0.75, 0.52)
    mat_housing = make_pbr_material("Housing6Hi", (0.13, 0.20, 0.31), 0.80, 0.38)
    mat_chock = make_pbr_material("RollChock", (0.24, 0.30, 0.38), 0.82, 0.35)
    mat_work = make_pbr_material("WorkRollChrome", (0.88, 0.91, 0.96), 0.98, 0.12)
    mat_inter = make_pbr_material("InterRollAlloy", (0.70, 0.75, 0.82), 0.94, 0.20)
    mat_backup = make_pbr_material("BackupRoll", (0.48, 0.53, 0.60), 0.90, 0.28)
    mat_hyd = make_pbr_material("HydraulicAmber", (0.86, 0.56, 0.08), 0.45, 0.32)
    mat_coolant = make_pbr_material("CoolantManifold", (0.14, 0.65, 0.92), 0.70, 0.30)

    # Heavy bedplate
    add_box("Bedplate", (2.05, 3.55, 0.38), (0, 0, 0.19), mat_base, bevel_width=0.02)

    # Twin 6-Hi cast steel housings
    for side, y in [("OpSide", -1.32), ("DriveSide", 1.32)]:
        add_box(f"PostEntry_{side}", (0.48, 0.50, 4.25), (-0.48, y, 2.38), mat_housing, 0.025)
        add_box(f"PostExit_{side}", (0.48, 0.50, 4.25), (0.48, y, 2.38), mat_housing, 0.025)
        add_box(f"Crown_{side}", (1.58, 0.56, 0.58), (0, y, 4.65), mat_housing, 0.025)
        # Roll chocks & bending blocks
        add_box(f"ChockBlock_{side}", (0.64, 0.42, 1.55), (0, y, 2.25), mat_chock, 0.015)
        # Dual hydraulic AGC cylinders
        add_cylinder(f"AGC_{side}", 0.24, 0.80, (0, y, 5.28), (0, 0, 0), mat_hyd, 28)

    add_box("TopTieBeam", (0.82, 2.75, 0.34), (0, 0, 4.72), mat_housing, 0.02)
    add_box("DrivePinionBox", (1.25, 1.25, 1.85), (0, 2.25, 1.55), mat_chock, 0.02)

    # 6-Hi Roll Stack: Backup -> Intermediate (with axial shift) -> Work -> Strip -> Work -> Intermediate -> Backup
    rot_y = (math.pi / 2.0, 0.0, 0.0)
    add_cylinder("BackupRoll_Lower", backup_r, 2.32, (0, 0, 0.86), rot_y, mat_backup, 40)
    add_cylinder("InterRoll_Lower", inter_r, 2.48, (0, -0.06, 1.61), rot_y, mat_inter, 36)
    add_cylinder("WorkRoll_Lower", work_r, 2.62, (0, 0, 2.09), rot_y, mat_work, 32)
    add_cylinder("WorkRoll_Upper", work_r, 2.62, (0, 0, 2.51), rot_y, mat_work, 32)
    add_cylinder("InterRoll_Upper", inter_r, 2.48, (0, 0.06, 2.99), rot_y, mat_inter, 36)
    add_cylinder("BackupRoll_Upper", backup_r, 2.32, (0, 0, 3.74), rot_y, mat_backup, 40)

    # Entry & exit spray headers
    add_cylinder("SprayHeader_Entry", 0.07, 2.25, (-0.95, 0, 2.48), rot_y, mat_coolant, 16)
    add_cylinder("SprayHeader_Exit", 0.07, 2.25, (0.95, 0, 2.48), rot_y, mat_coolant, 16)


def build_laminar_cooling(params):
    headers = int(params.get("headerCount", 8))
    mat_frame = make_pbr_material("GantrySteel", (0.16, 0.22, 0.30), 0.76, 0.44)
    mat_pipe = make_pbr_material("WaterHeaderBlue", (0.10, 0.52, 0.85), 0.65, 0.32)
    mat_water = make_pbr_material("LaminarCurtain", (0.28, 0.80, 0.98), 0.10, 0.12, (0.12, 0.65, 0.95), 1.4)
    mat_roller = make_pbr_material("TableRoller", (0.72, 0.76, 0.82), 0.92, 0.22)

    # Runout table rails & rollers
    for y in (-1.05, 1.05):
        add_box(f"TableRail_{y}", (7.9, 0.16, 0.32), (0, y, 1.15), mat_frame)
    rot_y = (math.pi / 2.0, 0.0, 0.0)
    for i in range(14):
        x = -3.6 + (7.2 * i / 13.0)
        add_cylinder(f"RunoutRoller_{i+1}", 0.11, 1.95, (x, 0, 1.28), rot_y, mat_roller, 18)

    # Overhead gantry columns & supply main
    for x in (-3.6, 0.0, 3.6):
        for y in (-1.42, 1.42):
            add_box(f"GantryPost_{x}_{y}", (0.24, 0.24, 3.85), (x, y, 1.925), mat_frame)
        add_box(f"GantryBeam_{x}", (0.24, 3.08, 0.26), (x, 0, 3.82), mat_frame)

    add_cylinder("MainWaterManifold", 0.22, 7.6, (0, 1.18, 3.45), (0, math.pi / 2.0, 0), mat_pipe, 24)
    for i in range(headers):
        x = -3.1 + (6.2 * i / max(1, headers - 1))
        add_cylinder(f"Header_{i+1}", 0.09, 2.15, (x, 0, 3.25), rot_y, mat_pipe, 16)
        add_box(f"WaterCurtain_{i+1}", (0.04, 1.65, 1.65), (x, 0, 2.35), mat_water)


def build_pipe_rack(params):
    length = float(params.get("length", 10.0))
    mat_steel = make_pbr_material("RackSteel", (0.22, 0.27, 0.34), 0.78, 0.45)
    mat_water = make_pbr_material("PipeWater", (0.12, 0.56, 0.88), 0.65, 0.30)
    mat_hyd = make_pbr_material("PipeHydraulic", (0.86, 0.58, 0.10), 0.65, 0.32)
    mat_air = make_pbr_material("PipeAir", (0.16, 0.78, 0.65), 0.65, 0.30)
    mat_tray = make_pbr_material("CableTray", (0.55, 0.58, 0.62), 0.85, 0.38)

    # Portal trestles
    for x in (-length * 0.44, 0.0, length * 0.44):
        for y in (-0.82, 0.82):
            add_box(f"TrestleCol_{x}_{y}", (0.18, 0.18, 5.1), (x, y, 2.55), mat_steel)
        add_box(f"TrestleBeamLow_{x}", (0.18, 1.82, 0.18), (x, 0, 3.85), mat_steel)
        add_box(f"TrestleBeamTop_{x}", (0.18, 1.82, 0.18), (x, 0, 4.95), mat_steel)

    rot_x = (0.0, math.pi / 2.0, 0.0)
    add_cylinder("Pipe_CoolingWater", 0.15, length, (0, -0.45, 4.12), rot_x, mat_water, 20)
    add_cylinder("Pipe_Hydraulic", 0.11, length, (0, 0.05, 4.08), rot_x, mat_hyd, 20)
    add_cylinder("Pipe_CompressedAir", 0.09, length, (0, 0.45, 4.06), rot_x, mat_air, 18)
    # Upper cable tray
    add_box("CableTrayDeck", (length, 1.35, 0.10), (0, 0, 5.08), mat_tray)


def build_agv(params):
    mat_body = make_pbr_material("AGVYellow", (0.92, 0.66, 0.06), 0.42, 0.34)
    mat_chassis = make_pbr_material("AGVChassis", (0.12, 0.15, 0.20), 0.78, 0.48)
    mat_lidar = make_pbr_material("LidarBeacon", (0.10, 0.85, 0.98), 0.2, 0.15, (0.08, 0.80, 0.98), 2.5)
    mat_coil = make_pbr_material("AGVCoil", (0.76, 0.80, 0.86), 0.94, 0.20)

    add_box("AGVChassis", (2.65, 1.68, 0.38), (0, 0, 0.32), mat_chassis, 0.03)
    add_box("AGVDeck", (2.72, 1.72, 0.20), (0, 0, 0.58), mat_body, 0.02)
    # 4 heavy polyurethane wheels
    rot_y = (math.pi / 2.0, 0.0, 0.0)
    for x in (-0.95, 0.95):
        for y in (-0.82, 0.82):
            add_cylinder(f"Wheel_{x}_{y}", 0.22, 0.18, (x, y, 0.22), rot_y, mat_chassis, 20)
    # Front/rear safety Lidar domes
    for x in (-1.32, 1.32):
        add_cylinder(f"Lidar_{x}", 0.10, 0.14, (x, 0, 0.74), (0, 0, 0), mat_lidar, 16)
    # V-Saddle + Steel Coil payload
    add_box("VSaddle_L", (1.45, 0.22, 0.35), (0, -0.45, 0.84), mat_chassis)
    add_box("VSaddle_R", (1.45, 0.22, 0.35), (0, 0.45, 0.84), mat_chassis)
    if params.get("carryingCoil", True):
        add_cylinder("PayloadCoil", 0.58, 1.25, (0, 0, 1.28), (0, math.pi / 2.0, 0), mat_coil, 36)


def build_control_pulpit(params):
    mat_steel = make_pbr_material("PulpitStructure", (0.15, 0.20, 0.28), 0.75, 0.45)
    mat_cabin = make_pbr_material("CabinPanel", (0.24, 0.30, 0.38), 0.60, 0.42)
    mat_glass = make_pbr_material("PulpitGlass", (0.18, 0.42, 0.58), 0.15, 0.08, (0.06, 0.25, 0.40), 0.6)
    mat_screen = make_pbr_material("SCADAScreen", (0.12, 0.78, 0.98), 0.1, 0.12, (0.08, 0.70, 0.95), 2.8)

    # Elevated structural legs & platform deck
    for x in (-2.4, 2.4):
        for y in (-1.4, 1.4):
            add_box(f"SupportCol_{x}_{y}", (0.24, 0.24, 2.55), (x, y, 1.275), mat_steel)
    add_box("PlatformDeck", (5.3, 3.3, 0.24), (0, 0, 2.62), mat_steel, 0.02)

    # Cabin lower walls + roof + panoramic glass band
    add_box("CabinLower", (4.9, 2.9, 0.95), (0, 0, 3.22), mat_cabin, 0.02)
    add_box("CabinGlass", (4.82, 2.82, 1.15), (0, 0, 4.24), mat_glass)
    add_box("CabinRoof", (5.2, 3.2, 0.26), (0, 0, 4.92), mat_steel, 0.02)
    # Roof HVAC unit
    add_box("RoofHVAC", (1.35, 1.1, 0.48), (1.35, 0.2, 5.26), mat_cabin)
    # Glowing interior SCADA operator consoles
    for x in (-1.2, 0.0, 1.2):
        add_box(f"SCADADesk_{x}", (0.95, 0.55, 0.28), (x, -0.72, 3.85), mat_screen)


def build_crop_shear(params):
    mat_frame = make_pbr_material("ShearFrame", (0.18, 0.22, 0.28), 0.78, 0.42)
    mat_drum = make_pbr_material("ShearDrum", (0.72, 0.76, 0.82), 0.94, 0.20)
    mat_blade = make_pbr_material("ShearBladeAmber", (0.90, 0.48, 0.08), 0.65, 0.28)
    mat_motor = make_pbr_material("ShearDrive", (0.14, 0.28, 0.44), 0.70, 0.44)

    add_box("ShearBase", (2.3, 2.9, 0.34), (0, 0, 0.17), mat_frame, 0.02)
    for y in (-1.08, 1.08):
        add_box(f"ShearSide_{y}", (1.55, 0.38, 2.65), (0, y, 1.65), mat_frame, 0.02)
    add_box("ShearTopBridge", (1.45, 2.45, 0.34), (0, 0, 3.02), mat_frame, 0.02)
    # Rotary upper & lower shear drums
    rot_y = (math.pi / 2.0, 0.0, 0.0)
    add_cylinder("ShearDrum_Lower", 0.34, 2.15, (0, 0, 1.42), rot_y, mat_drum, 28)
    add_cylinder("ShearDrum_Upper", 0.34, 2.15, (0, 0, 2.22), rot_y, mat_drum, 28)
    add_box("ShearKnife_Upper", (0.10, 1.95, 0.14), (0.30, 0, 1.96), mat_blade)
    add_box("ShearKnife_Lower", (0.10, 1.95, 0.14), (0.30, 0, 1.68), mat_blade)
    add_box("ShearGearbox", (1.1, 0.95, 1.35), (0, 1.72, 1.35), mat_motor, 0.02)


BUILDERS = {
    "mill_stand_4hi": build_mill_stand_4hi,
    "mill_stand_6hi": build_mill_stand_6hi,
    "coiler": build_coiler,
    "furnace": build_furnace,
    "crop_shear": build_crop_shear,
    "laminar_cooling": build_laminar_cooling,
    "conveyor": build_conveyor,
    "tank": build_tank,
    "cabinet": build_cabinet,
    "robot_cell": build_robot_cell,
    "pipe_rack": build_pipe_rack,
    "agv": build_agv,
    "control_pulpit": build_control_pulpit,
}


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--archetype", required=True, choices=list(BUILDERS.keys()))
    parser.add_argument("--output", required=True)
    parser.add_argument("--params", default="{}")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    reset_scene()
    BUILDERS[args.archetype](json.loads(args.params))
    export_glb(args.output)
