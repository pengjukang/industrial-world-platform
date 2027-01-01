# SST test bench

`engine/` is an unchanged copy of the 35 kV dashboard's engine from the PINN_SST_ISOP_improved project, commit `8755d76`:
`scripts/dashboard_engine.py`, `scripts/dashboard_cases.py` and `src/pinn_sst`. Do not edit it here. To update it, copy the
same files from a newer commit, write that commit in `worker.py` (`ENGINE`), and run `npm run test:sim`.

`worker.py` runs one of the dashboard's 42 test cases on the averaged plant model (a 50 Hz, 9.3 MW transformer) and prints
one JSON line per recorded moment. The simulation starts it (`services/sim-bridge/sst_tests.py`).

The engine uses PyTorch only to create two neural networks, so the worker runs without it. One network is never asked. The
other is a small trained correction in the battery converter (`src/pinn_sst/models/dab_pinn.py`);
`battery_converter_weights.npz` holds its weights, from `outputs/dab_3level_pinn_weights.pt` of the same commit.
