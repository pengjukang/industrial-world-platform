---
name: check-3d-view
description: Check that the 3D factory looks right and follows the live process, with screenshots. Use after changing a world, the Studio, a 3D model or the HMI, or when the user says something looks wrong.
---

# Check the 3D view

1. **Check that it is running.** `curl -s http://127.0.0.1:4100/api/world` (hub), `curl -s http://127.0.0.1:4200/api/state` (simulation) and a Studio page on port 5174 must respond. Start only what is missing, and remember which ones you started.
2. **Prefer your own Studio tab.** The `forgeworld-viewer` tools act on every open Studio, so they also move the camera of a user who is watching. With a browser tool, open `http://127.0.0.1:5174` in your own tab, use its camera buttons and take screenshots there. Opening another world switches it for everyone, so ask first.
3. **Without a browser tool,** tell the user their view will move, then use `viewer_set_camera` and `viewer_capture_screenshot`. A camera id must be one of the world's `cameras`; an unknown one reports ok but does nothing. Screenshots are saved in `assets/previews`, which is in git: remove yours afterwards.
4. **Look at each picture.** For the mill, use the cameras `reheat_shear`, `finishing_f1_f7`, `rot_coilers` and `campus`. Look for:
   - machines missing, floating, overlapping or shown as plain boxes
   - strip that does not pass through the rolls, or has gaps between machines
   - labels covering each other, or a camera blocked by a wall
5. **Compare with the process.** Get `get_sim_state` close to the screenshot: the slab, strip, water and coil should be where the state says. Take a second screenshot a few seconds later to see that they move.
6. **Check the browser console** for errors, and the validation card for new warnings.
7. **Report** what you checked and saw, with the screenshots. Stop only what you started.
