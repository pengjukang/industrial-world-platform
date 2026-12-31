---
name: change-mill-layout
description: Safely add, move, connect or remove machines in a ForgeWorld world. Use for any change to the mill's layout, or to fix a COLLISION or PASSLINE_MISMATCH warning.
---

# Change the mill layout

Use the `forgeworld-world` tools. If they are missing, say so and ask the user to approve the servers in `.mcp.json`; do not edit the open world's file instead.

1. **Look.** Call `get_world_summary` with the world's id (normally `es_hsm_v31`), then `validate_world`. Note the existing errors and warnings and the exact position, including y, of every machine you will touch. `git status worlds` shows whether the user has uncommitted edits; keep them.
2. **Check the ids.** The twin finds machines by id, listed in `LAYOUTS` and the functions below it in `services/sim-bridge/twin.py`. Before removing one of those, tell the user which live data will disappear and ask.
3. **Change one machine at a time.**
   - `add_equipment` needs a new id. To move an existing machine, use `move_equipment`, which keeps its other settings.
   - `move_equipment` keeps the height and rotation when they are left out.
   - `remove_equipment` also removes the flows connected to it. Reconnect the neighbours with `connect_flow`.
   - Strip passes at 1.82 m. Machines on the line stand at z = -12, and both ends of a flow should be at the same height.
   - `import_floorplan_json` with `overwrite` replaces a whole world. Never set it unless the user asked to replace that world.
4. **Check.** Every edit returns the validation result. Fix each error or warning that was not there in step 1.
5. **Look at it** with the `check-3d-view` skill.
6. **Report** what moved from where to where. To undo, make the reverse edit; `git restore` would also discard the user's own uncommitted edits.
