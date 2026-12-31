---
name: update-hmi
description: Replace the hot strip mill HMI in services/hsm-twin/hmi with a newer version and keep the 3D twin working. Use when the user provides a new HMI or simulation HTML file.
---

# Update the HMI version

The user's original file stays as it is. Work only on the copy in `services/hsm-twin/hmi`.

1. **See what this project changed.** `git log -p --reverse -- services/hsm-twin/hmi/hot_strip_mill_sim_v3_MVP11.html`, without its first commit, which added the file. The README section "Hot Strip Mill Digital Twin" explains why: roll force alarm limits, cooling and coiling while F7 is still rolling, coiling temperature along the whole strip, and thickness from roll gap, roll eccentricity, tension, force and stiffness, with the loopers (`FM_GaugeModel`).
2. **Compare the versions.** Diff the original (that file in its first commit) with the new file to see what the user changed. If both sides changed the same function, show the user and ask which behaviour they want.
3. **Copy the new file in.** Keeping the current file name is simplest. A new name also needs changing in `services/hsm-twin/background.mjs`, `services/sim-bridge/twin.py` and the README.
4. **Carry over each project change** that the new version lacks, and nothing else.
5. **Check the names.** `services/hsm-twin/publisher.js` reads the HMI's modules by name (`LineSim`, `FinishingMill`, `ROT`, `Coiler`, `FMControl`, ...). Update it where fields were renamed.
6. **Test.** Run `npm test --workspace=@forgeworld/hsm-twin` and `npm run test:sim`. If a snapshot's fields really changed, run the HMI tests once with `UPDATE_SAMPLE=1`, which rewrites the `.sample.json` files that the simulation tests read, and check their diff. Never loosen a test just to make it pass.
7. **Try it.** Restarting the simulation starts the process from the beginning, so ask first. Then open `http://127.0.0.1:4200/hmi`, roll one slab at a higher speed, and use the `check-3d-view` skill.
8. **Report** what is new in this version, which changes were carried over, and any that no longer apply.
