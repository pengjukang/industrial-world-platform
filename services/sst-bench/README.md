# SST test bench

`engine/` is an unchanged copy of the 35 kV dashboard's engine from the PINN_SST_ISOP_improved project, commit `f2dd5cc`:
`scripts/dashboard_engine.py`, `scripts/dashboard_cases.py` and `src/pinn_sst`. Do not edit it here. To update it, copy the
same files from a newer commit, write that commit in `worker.py` (`ENGINE`), and run `npm run test:sim`.

`worker.py` runs one of the dashboard's 42 test cases on the averaged plant model (a 50 Hz, 9.3 MW transformer) and prints
one JSON line per recorded moment. The simulation starts it (`services/sim-bridge/sst_tests.py`).

The engine uses PyTorch only to create two neural networks, so the worker runs without it. One network is never asked. The
other is a small trained correction in the battery converter (`src/pinn_sst/models/dab_pinn.py`);
`battery_converter_weights.npz` holds its weights, from `outputs/dab_3level_pinn_weights.pt` of the same commit.

`converter_cases.py` adds six cases for the battery's DC/DC converter. `cases.json` (`worker.py --list`) holds both lists.

## Frequency sweep

`sweep.py` adds small voltages at 90 frequencies (2 Hz to 5 kHz) at the 35 kV connection, or a current at the 800 V bus, and
records voltages and currents; `services/sim-bridge/stability.py` runs it four times and works out the stability margins.

## Fault detector

`detector/` holds the neural network that names faults in the test cases. `net.py` runs it with NumPy only. To train it again
(needs PyTorch; `make_data.py` needs the packages of `services/sim-bridge` and takes hours on a few processor cores):

```bash
python detector/make_data.py <folder> --plants 110                  # follows the load
python detector/make_data.py <folder> --first 1000 --plants 90      # grid power on request, also export
python detector/make_data.py <folder> --first 2000 --plants 60      # settled for 0.5 s, mostly high load
python detector/train.py <folder> 60                                # writes weights.npz and report.json
python detector/make_data.py <new folder> --first 3000 --plants 20
python detector/train.py --fresh <new folder>                       # the score that counts; change nothing after it
```

Use new plant numbers for the last step each time: plants whose score has guided a decision are no test any more.
