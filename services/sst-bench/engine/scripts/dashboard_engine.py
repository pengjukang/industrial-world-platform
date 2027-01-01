#!/usr/bin/env python3
"""
35 kV / 9.3 MW model behind the dashboard: test cases, disturbances and the recorded series.

One or two plants run in lockstep, each with its own controller: averaged (AVG), averaged with dead time (PINN, the name
used in the plant code) or switched (SW). None uses a neural network. Plant and controller hold separate parameters, so
a case can age the plant without telling the controller.

    python scripts/dashboard_engine.py [--jobs 12] [--pair]    record all cases into outputs/dashboard_runs.json.gz and
                                                               check them; --pair adds the switched plant to runs of up to 1 s
    python scripts/dashboard_engine.py --check                 check the cases only
"""
import argparse
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from multiprocessing import get_context
from pathlib import Path

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "1")
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
from dashboard_cases import CASES, HARM, Result, branch_short, bus_charge, dc_short, island, step_check, weak_check  # noqa: E402
from pinn_sst.controllers.sst_ctrl import MODE_M1_GFL, MODE_M6_GFM, MODE_NAMES, MODE_OFF, SSTControllerSystem  # noqa: E402
from pinn_sst.plant.sst_plant import SSTPlantModel, ScenarioInput  # noqa: E402
from pinn_sst.sst_params import sst_build_params  # noqa: E402

DT = 1e-5
WARM_LOSS = (1420.0, 1640.0, 1640.0)     # mean losses per module at rated load: grid bridge, two DC-DC stages (W)
SAMPLE = 50                     # one record every 0.5 ms
KEEP = 6000                     # records kept in live mode (3 s)
MODE_TEXT = {"M1_GFL": "Grid connected", "M2_RT": "Ride-through", "M3_DCisland": "DC island", "M6_GFM": "Grid forming",
             "M5_Resync": "Resynchronising", "Off": "Off", "Precharge": "Precharge", "Boost": "Boost", "Blocked": "Blocked",
             "RampDown": "Ramping down", "ControlledShutdown": "Shutting down", "M4_SelfStart": "Self start",
             "M7_BlackStart": "Black start"}


def between(t, a, b):
    return a <= t < b


MODELS = {"AVG": "Averaged", "PINN": "Averaged with dead time", "SW": "Switched"}
# Choices on the page. The first four are those of the original dashboard, which called the second plant "PINN"
MODEL_SETS = ["PINN+SW", "PINN+AVG", "PINN", "SW", "AVG+SW", "AVG"]


def bus_holds(lo, hi, served=None):
    def check(r):
        r.span("vbus", lo, hi, "bus")
        if served:
            r.end("served", *served, "load served", "%", 0)
    return check


def dispatch_check(r):
    r.span("P", 0.52 * 9.315, 0.68 * 9.315, "grid power", "MW", a=0.3, b=0.4, d=2)
    r.end("P", -0.18 * 9.315, -0.02 * 9.315, "grid power", "MW")


def overload_check(r):
    r.add(r.c["ovl"].max() > 99, f"overload time used {r.c['ovl'].max():.0f} %")
    r.span("vbus", 640, 900, "bus")


def drift_check(r):
    r.add(r.c["al_r"][-1] == 1 and r.c["al_f"][-1] == 1, f"alarms: {int(r.c['al_r'][-1])} resistance, {int(r.c['al_f'][-1])} resonance (1 each expected)")
    r.end("C", 0.72, 0.88, "estimated link capacitance", "x rated")
    r.end("L", 0.72, 0.98, "estimated reactor", "x rated")


def module_check(r):
    r.add(r.c["act"][-1] == 71, f"{int(r.c['act'][-1])} of 72 modules in service")
    r.span("vbus", 700, 900, "bus")


def earth_check(r):
    r.flag("al_iso", "insulation alarm", 0.1, 0.3)
    r.span("vbus", 760, 820, "bus")


G35 = "Added for the 35 kV model"
SCENARIOS = {
    **CASES,
    "SAG_DEEP": ("Sag to 20 %", "Grid voltage falls to 0.2 pu for 150 ms at 95 % load. The bus stays below 680 V for more than 10 ms, so the load supplies switch off for about 0.2 s.",
                 lambda t: {"load": 0.95, "V_pos_seq_pu": 0.2 if between(t, 0.12, 0.27) else 1.0},
                 {"g": G35, "t": 0.75, "v": ["grid_vi", "dc_bus", "power", "served"], "check": bus_holds(640, 930)}),
    "SAG_60": ("Sag to 60 %", "Grid voltage falls to 0.6 pu for 150 ms at 95 % load.",
               lambda t: {"load": 0.95, "V_pos_seq_pu": 0.6 if between(t, 0.12, 0.27) else 1.0},
               {"g": G35, "t": 0.6, "v": ["grid_vi", "dc_bus", "power", "served"], "check": bus_holds(640, 930, (95, 100))}),
    "BREAKER_OPEN": ("Grid breaker opens", "The breaker opens at 95 % load. Battery and load shedding hold the bus.",
                     lambda t: {"load": 0.95, "breaker_open_ext": t >= 0.12},
                     {"g": G35, "t": 0.35, "v": ["power", "dc_bus", "served", "bess_power"], "check": bus_holds(700, 900)}),
    "GRID_SCR3": ("Measuring a weak grid", "Short-circuit ratio 3. Until the first accepted probe the controller uses the "
                  "declared value, 5.", lambda t: {"load": 0.8, "SCR_step_pu": 10.0 / 3.0 - 1.0},
                  {"g": G35, "t": 0.85, "v": ["scr_tracking", "z_est_impedance", "z_est_probe", "dc_bus"], "check": weak_check([(0.85, 3.0)])}),
    "PLANT_DRIFT": ("Aged plant", "Reactor and link capacitance 20 % low, transformer 6 resonates 4 % low, transformer 30 has "
                    "1.5 times the winding resistance. The controller is told none of this.",
                    lambda t: {"load": 0.3 if t < 0.2 else 0.75 if t < 0.35 else 0.45 if t < 0.5 else 0.9},
                    {"g": G35, "t": 0.85, "k_l": 0.8, "k_c": 0.8, "f_res": (5, 0.96), "r": (29, 1.5),
                     "v": ["params", "gains", "power", "dc_bus"], "check": drift_check}),
    "DISPATCH": ("Grid power on request", "Grid power is set to 60 % and later to 10 % export; the battery makes the difference.",
                 lambda t: {"load": 0.7 if t < 0.4 else 0.15, "P_ref_pu": 0.6 if t < 0.4 else -0.1},
                 {"g": G35, "t": 1.0, "v": ["power", "bess_power", "bess_dab", "dc_bus"], "check": dispatch_check}),
    "OVERLOAD": ("Overload without battery", "108 % load, battery off. The time allowance is shortened from 60 s to 0.2 s.",
                 lambda t: {"load": 1.08, "bess_offline": True},
                 {"g": G35, "t": 0.7, "t_overload": 0.2, "v": ["served", "dc_bus", "no_bess_aprc", "grid_vi"], "check": overload_check}),
    "MODULE_FAULT": ("Module gate-drive fault", "Gate driver of module 3 trips at 0.1 s and the module is bypassed.",
                     lambda t: {"load": 0.6, "fi_pebb_id": 3, "fi_pebb_type": 4 if t >= 0.1 else 0},
                     {"g": G35, "t": 0.35, "v": ["prot_pebb", "link_phase", "dc_bus", "grid_vi"], "check": module_check}),
    "EARTH_FAULT": ("Earth fault, 100 ohm", "100 ohm from the positive pole to earth at 0.1 s.",
                    lambda t: {"load": 0.6, "gnd_fault_pole": int(t >= 0.1), "R_fault_gnd": 100.0},
                    {"g": G35, "t": 0.35, "v": ["prot_dc", "dc_bus", "dc_current", "power"], "check": earth_check}),
    "DC_SHORT_FULL": ("DC short circuit at full load", "1 mΩ from 0.1 to 0.15 s, full load. The battery cannot carry the load for the 2 ms it takes to shed it: "
                      "the bus collapses, the load switches off, the battery recharges the bus and the converter reconnects.",
                      lambda t: {"load": 1.0, "dc_fault_active": 0.1 <= t < 0.15, "R_fault_dc": 1e-3},
                      {"g": G35, "t": 0.6, "v": ["prot_ssdc", "dc_bus", "power", "served"], "check": dc_short(True)}),
    "DC_SHORT_STAYS": ("DC short circuit that stays", "1 mΩ from 0.1 s on, half load. Three closing attempts, then the converter leaves the grid and the battery keeps part of the load.",
                       lambda t: {"load": 0.5, "dc_fault_active": t >= 0.1, "R_fault_dc": 1e-3},
                       {"g": G35, "t": 0.9, "v": ["prot_ssdc", "dc_bus", "power", "served"], "check": dc_short(False, True)}),
    "DC_SHORT_NO_BATTERY": ("DC short circuit without battery", "1 mΩ from 0.1 to 0.15 s, half load, battery off. The bus is empty after the fault; the DC-DC stages "
                            "charge it with controlled current, then the load returns.",
                            lambda t: {"load": 0.5, "bess_offline": True, "dc_fault_active": 0.1 <= t < 0.15, "R_fault_dc": 1e-3},
                            {"g": G35, "t": 0.6, "v": ["prot_ssdc", "bus_charge", "power", "served"], "check": bus_charge}),
    "FEEDER_SHORT": ("Short circuit on a load feeder", "1 mΩ on feeder 1 from 0.1 to 0.12 s, full load. Its own breaker opens, the other three feeders run on. "
                     "Reset at 0.2 s; its load returns 0.1 s later.",
                     lambda t: {"load": 1.0, "dc_feeder_fault": int(0.1 <= t < 0.12), "R_fault_dc": 1e-3, "op_reset": 0.2 <= t < 0.201},
                     {"g": G35, "t": 0.55, "v": ["prot_branch", "dc_bus", "power", "link_phase"], "check": branch_short()}),
    "BATTERY_SHORT": ("Short circuit at the battery", "1 mΩ between the battery converter and its breaker from 0.1 to 0.12 s, 75 % load. The battery is delivering 2.4 MW at that moment, so the bus dips; the load runs on. Reset at 0.2 s.",
                      lambda t: {"load": 0.75, "bess_fault": 0.1 <= t < 0.12, "R_fault_dc": 1e-3, "op_reset": 0.2 <= t < 0.201},
                      {"g": G35, "t": 0.45, "v": ["prot_branch", "dc_bus", "bess_power", "power"], "check": branch_short(True)}),
    "START_EMPTY_BUS": ("Start with an empty bus", "The converter connects to an empty 800 V bus, battery off. Load from 0.15 s.",
                        lambda t: {"load": 0.5 if t >= 0.15 else 0.0, "bess_offline": True},
                        {"g": G35, "t": 0.5, "start": "empty", "v": ["bus_charge", "dc_bus", "power", "link_phase"], "check": bus_charge}),
}
DISTURBANCES = {
    "sag": "Sag to 55 %, unbalanced", "breaker": "Open grid breaker", "resync": "Reconnect to grid", "load": "+11 % load",
    "module": "Bypass module 1", "harmonics": "Grid harmonics", "dcshort": "Short circuit at converter output",
    "busshort": "Short circuit on 800 V bus", "feeder": "Short circuit on feeder 1", "batshort": "Short circuit at battery",
    "brkreset": "Reset DC breakers", "earth": "Earth fault",
    "rocof": "Frequency ramp", "weak": "Weak grid (SCR 1.5)", "battery": "Battery off", "noprobe": "Stop grid probes",
}
_LIB = {"path": None, "tried": False}


def fast_switched(plant):
    """Use the C copy of the switched inner loop when gcc is available; it is 11 times faster."""
    import check_switched_plant as c
    if not _LIB["tried"]:
        _LIB["tried"] = True
        if shutil.which("gcc"):
            path = os.path.join(tempfile.mkdtemp(prefix="sst_dash_"), "inner.so")
            subprocess.run(["gcc", "-O3", "-march=native", "-ffp-contract=off", "-shared", "-fPIC", "-o", path,
                            str(ROOT / "scripts" / "sw_inner_loop.c"), "-lm"], check=True)
            c.load(path)
            _LIB["path"] = path
    if _LIB["path"]:
        c.attach(plant)
    else:
        c.watch(plant)


class LiveEngine:
    def __init__(self, scenario="NORMAL_RATED", models="AVG"):
        self.lock = threading.RLock()
        self.running = True
        self.scenario, self.model_set = scenario, models
        self.reset()

    # ---- set-up
    def _pair(self, variant, opt):
        ctl_p, plant_p = sst_build_params("cfg_35kV"), sst_build_params("cfg_35kV")
        plant_p.grid.L_s *= opt.get("k_l", 1.0)
        plant_p.hw.pebb.C_half *= opt.get("k_c", 1.0)
        ctl_p.sys.t_overload = opt.get("t_overload", ctl_p.sys.t_overload)
        ctl_p.ctl.prot.t_Vneg_trip = opt.get("t47", ctl_p.ctl.prot.t_Vneg_trip)
        ctl_p.ctl.ctl27.est_period = opt.get("probe_every", ctl_p.ctl.ctl27.est_period)
        if "island_mw" in opt:              # resonant test load of this power, quality factor 1
            k = 1e6 * opt["island_mw"] * plant_p.island.R_island / plant_p.grid.V_ac_nom ** 2
            plant_p.island.R_island /= k
            plant_p.island.L_island /= k
            plant_p.island.C_island *= k
        isl, start = opt.get("island", 0), opt.get("start")
        plant = SSTPlantModel(P=plant_p, variant=variant, sensor_mode="REAL", fiber_mode="REAL", island_mode=isl)
        for key, name in (("f_res", "f_r_scale"), ("r", "r_scale")):
            if key in opt:
                getattr(plant.phase.pebbs.dcx_avg, name)[opt[key][0]] = opt[key][1]
        if variant == "SW":
            plant.phase.pebbs.cllc_sw.set_condition(plant.phase.pebbs.dcx_avg.r_scale, plant.phase.pebbs.dcx_avg.f_r_scale)
            fast_switched(plant)
        if start or isl:
            v_half, v_pole = {"cold": (0.0, 0.0), "plateau": (550.0, 400.0), "empty": (745.0, 0.0)}.get(start, (745.0, 400.0))
            plant.reset(V_half_0=v_half, V_pole_0=v_pole, brk_closed_0=start not in ("cold", "plateau", "gfm"))
        if opt.get("warm"):         # as after minutes at rated load: a start from cold hides overheating in a short run
            th, pb = plant.phase.pebbs.thermal, plant_p.hw.pebb
            loss = np.array(WARM_LOSS)
            th.T_p[:] = plant_p.sys.T_cool_in_nom + loss * pb.R_th_pa
            th.T_c[:] = th.T_p + 0.6 * loss * pb.R_th_ch
            th.T_j[:] = th.T_c + 0.6 * loss * pb.R_th_jc
        if start == "uneven":
            for k, dv in ((0, 60.0), (1, -60.0)):
                plant.phase.pebbs.half_link.V_PO[k] += dv
                plant.phase.pebbs.half_link.V_ON[k] += dv
        if opt.get("contact_stuck"):
            plant._breaker_contact = lambda: True
        mode = {"cold": MODE_OFF, "plateau": MODE_OFF, "gfm": MODE_M6_GFM}.get(start, MODE_M1_GFL)
        cmd = None
        if start == "empty":        # DC-DC stages off until the first command; without one the plant takes them as running
            z, off = np.zeros(plant.Np), np.zeros(plant.Np, dtype=bool)
            cmd = {"m_a": z, "m_b": z, "v_z": z, "dm_damp": z, "f_s_rel": z + 1.0, "afe_gate_en": off, "llc_gate_en": off,
                   "llc_reverse": off, "contactor_bypass": off}
        return [plant, SSTControllerSystem(P=ctl_p, init_mode=mode, enable_sfs=opt.get("sfs", False)), cmd, None]

    def reset(self):
        with self.lock:
            opt = SCENARIOS[self.scenario][3]
            self.variants = self.model_set.split("+")
            self.models = [self._pair(v, opt) for v in self.variants]
            self.wall = [0.0] * len(self.models)
            self.P = self.models[0][1].P
            self.n, self.base, self.rows, self.modules = 0, 0, [], {}
            self.dist = {k: False for k in DISTURBANCES}
            self.release, self.spare, self.pulse = set(), 0, 0
            self.kwh = self.ah = self.df = 0.0
            self.i_peak, self.flt_peak = [0.0] * len(self.models), 0.0
            self.check, self.touched = None, False      # result of the case, unless buttons changed it
            self.run_id = getattr(self, "run_id", 0) + 1

    # ---- run
    def inputs(self, t):
        x = dict(SCENARIOS[self.scenario][2](t))
        load, d = x.pop("load"), self.dist
        if d["load"]:
            load += 0.1
        if d["sag"]:
            x.update(V_pos_seq_pu=0.55, V_neg_seq_pu=0.12)
        if d["weak"]:
            x["SCR_step_pu"] = 10.0 / 1.5 - 1.0
        if d["harmonics"]:
            x["V_harm_pu"] = HARM
        if d["battery"]:
            x["bess_offline"] = True
        if d["module"]:
            x.update(fi_pebb_id=1, fi_pebb_type=1)
            self.spare = 200                # a spare is fitted when the button is released; 2 ms outlast the link delay
        elif self.spare:
            x["maint_reset"] = True
            self.spare -= 1
        if d["earth"]:
            x.update(gnd_fault_pole=1, R_fault_gnd=100.0)
        if d["dcshort"]:
            x.update(dc_fault_active=True, R_fault_dc=1e-3)
        elif self.models[0][1].dc_restart.state == 3 and "dcshort" in self.release:
            x["op_reset"] = True            # lockout after three attempts; reconnecting to the grid is a separate button
        if d["busshort"]:
            x.update(dc_bus_fault=True, R_fault_dc=1e-3)
        elif self.models[0][1].dc_restart.state == 3 and "busshort" in self.release:
            x["op_reset"] = True
        if d["feeder"]:
            x.update(dc_feeder_fault=1, R_fault_dc=1e-3)
        if d["batshort"]:
            x.update(bess_fault=True, R_fault_dc=1e-3)
        if d["brkreset"]:                   # a push button: 1 ms, then released
            x["op_reset"] = True
            self.pulse += 1
            if self.pulse >= 100:
                d["brkreset"], self.pulse = False, 0
        if d["rocof"]:                      # 10 Hz/s up to 0.6 Hz above nominal
            self.df = min(0.6, self.df + 10.0 * DT)
        else:
            self.df = max(0.0, self.df - 10.0 * DT)
        if d["breaker"]:
            x["breaker_open_ext"] = True
        elif d["resync"]:
            x.update(permit_close=True, breaker_open_ext=False, serve_mv_island=False)
        elif "breaker" in self.release:     # stays open until "Reconnect" is pressed
            x["breaker_open_ext"] = True
        f = x.pop("f_grid_Hz", self.P.grid.f_nom) + self.df
        return ScenarioInput(P_load_W=load * self.P.sys.P_rated * min(1.0, t / 0.05), f_grid_Hz=f, **x)

    def disturb(self, name, state):
        with self.lock:
            if self.dist[name] and not state:
                self.release.add(name)
            self.dist[name] = bool(state)
            self.touched = True
            if name == "breaker" and state:
                self.dist["resync"] = False
            if name == "resync" and state:
                self.dist["breaker"] = False
            for m in self.models:
                m[1].scr_block.probe_enable = not self.dist["noprobe"]

    def advance(self, steps):
        """Run a number of 10 us steps, holding the lock for one record at a time."""
        for _ in range(max(1, steps // SAMPLE)):
            with self.lock:
                # The switched DC-DC stages deliver pulses at 20 kHz: record means over the sample, not one instant
                self.i_bus, self.p_dc = [0.0] * len(self.models), 0.0
                for _ in range(SAMPLE):
                    s = self.inputs(self.n * DT)
                    last = []
                    for j, m in enumerate(self.models):
                        w = time.perf_counter()
                        o = m[0].step(s, m[2], m[3])
                        m[2], m[3], diag = m[1].step(o["GridMeas"], o["BusMeas"], o["PebbPlantOut"], s)
                        self.wall[j] += time.perf_counter() - w
                        last.append((o, diag))
                        if not o["BusMeas"]["dc_breaker_open"]:
                            self.i_bus[j] += float(m[0].I_pole1.sum()) / SAMPLE
                        self.i_peak[j] = max(self.i_peak[j], float(np.abs(m[0].i_s).max()))
                    a = self.models[0][0]
                    self.p_dc += float(a.V_pos * a.I_pole1.sum() + a.V_neg * a.I_pole2.sum()) / SAMPLE
                    self.flt_peak = max(self.flt_peak, a.bus.dc_breaker.i_fault_dc, a.bus.bess_breaker.i, *(b.i for b in a.bus.feeders))
                    self.n += 1
                self.rows.append(self.record(last, s))
                if self.dist["resync"] and self.models[0][1].mode == MODE_M1_GFL and self.models[0][0].brk_closed:
                    self.dist["resync"] = False
                    self.release.discard("breaker")
                self.i_peak, self.flt_peak = [0.0] * len(self.models), 0.0
                case = SCENARIOS[self.scenario][3]
                if self.check is None and not self.touched and self.n * DT >= case["t"] - 1e-9 and self.base == 0:
                    self.check = judge(self.scenario, self.columns())
                if len(self.rows) > KEEP:
                    cut = len(self.rows) - KEEP
                    del self.rows[:cut]
                    self.base += cut

    def record(self, last, s):
        P, (plant, ctrl, _, act) = self.P, self.models[0]
        o, d = last[0]
        gm, bm, pm, tr = o["GridMeas"], o["BusMeas"], o["PebbPlantOut"], o["PlantTruth"]
        link = plant.V_PO + plant.V_ON
        bridge = np.asarray(pm["bypass_state"]) == 0
        strings = [float(q[b].mean()) if b.any() else 0.0 for q, b in zip(link.reshape(3, -1), bridge.reshape(3, -1))]
        v, i = gm["v_pcc"] / (P.grid.V_ac_nom * np.sqrt(2.0 / 3.0)), gm["i_ac"]
        r = {"t": self.n * DT, "va": v[0], "vb": v[1], "vc": v[2], "ipk": self.i_peak[0] / P.sys.I_rated_pk}
        r.update({k: i[j] / P.sys.I_rated_pk for j, k in enumerate(("ia", "ib", "ic"))})
        # The controller counts absorbed vars as positive; the page shows supplied vars
        r.update(
            mode=int(d["mode"]), f=d["f_pll"], P=d["P_pcc_W"] / 1e6, Q=-d["Q_pcc_var"] / 1e6, vbus=plant.V_pos + plant.V_neg,
            vpos=plant.V_pos, vneg=plant.V_neg, Pload=bm["P_load_W"] / 1e6, Pbat=bm["V_bus"] * bm["I_bess"] / 1e6,
            Pdc=self.p_dc / 1e6, soc=100.0 * bm["SoC"],
            served=100.0 * d["load_shed_k"], disp=d["bess_dispatch_W"] / 1e6, brk=int(bool(gm["breaker_closed"])), lcut=int(bm["load_cut_out"]), dcr=int(d["dc_restart"]), dcr_n=int(d["dc_restart_tries"]),
            i_soft=d["dc_soft_I_ref"] / 1e3, f_sw=d["dc_soft_f_rel"], width=100.0 * d["dc_soft_duty"], charging=int(d["dc_restart"] == 4),
            la=strings[0], lb=strings[1], lc=strings[2], loss=tr["P_loss_total"] / 1e3,
            scr=d["scr_est"], scr_true=P.grid.SCR_design / (1.0 + s.SCR_step_pu), probes=int(d["doublet_count"]),
            L=d["L_s_est_mH"] / (P.grid.L_s * 1e3), C=d["C_eq_est_mF"] / (P.hw.pebb.C_half * 1e3), k_l=d["k_l_used"], k_c=d["k_c_used"],
            k_pll=d["k_bw_pll"], ilim=d["i_limit_pu"], ovl=100.0 * d["overload_used"],
            tj=float(np.max(pm["T_j"])), tcap=float(np.max(pm["T_cap"])), tmft=float(np.max(pm["T_mft"])),
            act=int(bridge.sum()), riso=bm["R_iso_Ohm"] / 1e3,
            al_bus=int(d["bus_ov_block"]) + 2 * int(d["bus_ov_trip"]), al_iso=int(d["iso_alarm"]),
            al_r=int(np.sum(d["mft_alarm_r"])), al_f=int(np.sum(d["mft_alarm_f"])), al_scr=int(d["scr_alarm"]),
        )
        for j, b in enumerate(plant.bus.feeders, 1):
            r.update({f"cf{j}": int(not b.open), f"kf{j}": 100.0 * b.k, f"mf{j}": b.E_mov_J / 1e3})
        r.update(cb=int(not plant.bus.bess_breaker.open), mb=plant.bus.bess_breaker.E_mov_J / 1e3,
                 kfeed=100.0 * float(np.mean([b.k for b in plant.bus.feeders])))
        a = self.compared(0, last[0])
        r.update(a, soc=100.0 * bm["SoC"])
        prot, dt = ctrl.prot_out, SAMPLE * DT / 3600.0
        self.kwh += bm["V_bus"] * bm["I_bess"] / 1e3 * dt
        self.ah += bm["I_bess"] * dt
        s_va = np.hypot(r["P"], r["Q"])
        r.update(
            pf=abs(r["P"]) / s_va if s_va > 0.01 * P.sys.P_rated / 1e6 else 1.0, kwh=self.kwh, ah=self.ah,
            th=np.degrees(d["theta_pll"]) % 360.0, thg=np.degrees(d["theta_grid"]) % 360.0, dth=d["dtheta_deg"], vqp=d["pll_vq_p"],
            pll_ok=int(d["pll_lock"]), dth_sync=np.degrees(prot["dtheta_sync_rad"]), sync_ok=int(prot["sync_25_ok"]),
            vp=d["Vp_pu"], vn=d["Vn_pu"], vuf=min(d["pll_vuf_pct"], 200.0),
            rocof=prot["rocof_hz_s"], t81r=int(prot["trip_81r"]), t47=int(prot["trip_47"]), sfs=int(prot["sfs_island_detected"]),
            island=int(prot["island_detected"]), von1=plant.V_ON[0], vdc1=plant.V_PO[0] + plant.V_ON[0], dnp1=plant.V_PO[0] - plant.V_ON[0],
            lmax=float(link[bridge].max()) if bridge.any() else 0.0, lmin=float(link[bridge].min()) if bridge.any() else 0.0,
            spread=float(np.ptp(link[:P.grid.N_inst][bridge[:P.grid.N_inst]])) if bridge[:P.grid.N_inst].any() else 0.0,
            dnpmax=float(np.abs((plant.V_PO - plant.V_ON)[bridge]).max()) if bridge.any() else 0.0,
            t_ov=int(getattr(ctrl, "prt01_tripped", False)), t_np=int(getattr(ctrl, "prt02_tripped", False)), dpole=plant.V_pos - plant.V_neg,
            tank1=float(np.abs(pm["i_LLC1"]).max()), tank2=float(np.abs(pm["i_LLC2"]).max()),
            ilp=bm["I_load_pos"] / 1e3, iln=bm["I_load_neg"] / 1e3, vme=tr["v_mid_earth"], i_flt=self.flt_peak / 1e3,
            mov=tr["E_mov_J"] / 1e3, dcbrk=int(not bm["dc_breaker_open"]),
            vbat=bm["V_bat_p"], d1=bm["dab_D1"], d2=bm["dab_D2"], irms=bm["dab_I_Lsigma_rms"], eta=bm["dab_eta_pct"],
            zt=d["Zg_real"], ze=d["Zg_est"], xt=d["Xg_real"], xe=d["Xg_est"], rt=d["Rg_real"], re=d["Rg_est"],
            lgt=d["Lg_real_mH"], lge=d["Lg_est_mH"], zerr=d["z_err_pct"], xrt=d["xr_real"], xre=d["xr_est"],
            iqp=d["probe_iq_A"], diq=d["diq_meas_A"], dvp=d["dvpcc_probe_V"], didmax=d["di_d_max"], gfm_rec=int(d["gfm_rec"]),
            dv_ref=float(s.dV_sec_V) or ctrl.ctl07_dV_sec, icomp=d["i_comp_amp"], idamp=d["i_damp_d"], nobess=int(d["no_bess_mode"]),
        )
        if len(self.models) > 1:
            q = self.compared(1, last[1])
            r.update({k + "2": v for k, v in q.items()})
            r.update({"e_" + k: a[k] - q[k] for k in ("vbus", "ia", "vpo1", "ibat")})
        self.modules = {
            "link": [round(float(q), 1) for q in link], "bypass": [int(not q) for q in bridge],
            "r": [round(float(q), 2) for q in np.mean(d["R_dcx_mOhm"], axis=1)],
            "f": [round(float(q), 3) for q in np.mean(d["f_res_kHz"], axis=1)],
            "t": [round(float(q), 2) for q in np.asarray(pm["T_mft"])],
            "al_r": [int(q) for q in d["mft_alarm_r"]], "al_f": [int(q) for q in d["mft_alarm_f"]],
            "r_valid": int(np.all(d["R_dcx_valid"])),
        }
        return {k: (q if isinstance(q, int) else float(f"{float(q):.5g}")) for k, q in r.items()} | {"t": round(self.n * DT, 5)}

    def compared(self, j, last):
        """Values recorded for both plants when two run side by side."""
        plant, (o, d), P = self.models[j][0], last, self.P
        bm = o["BusMeas"]
        return {
            "vbus": plant.V_pos + plant.V_neg, "ia": o["GridMeas"]["i_ac"][0] / P.sys.I_rated_pk, "P": d["P_pcc_W"] / 1e6,
            "vpo1": plant.V_PO[0], "ibat": bm["I_bess"] / 1e3, "ibus": self.i_bus[j] / 1e3,
            "f": d["f_pll"], "soc": 100.0 * bm["SoC"], "phi": bm["dab_phi_deg"],
        }

    # ---- output
    def waves(self):
        """The last 0.4 ms of module 1 at 0.1 us, if one of the plants is switched. t1: simulated time at the end (s)."""
        with self.lock:
            kept = next((list(m[0].wave) for m in self.models if getattr(m[0], "wave", None)), None)
        if not kept:
            return None
        q = np.concatenate([w for _, w in kept], axis=1)
        names = {"sw_vab": 1, "sw_vtr": 1, "sw_ip": 1, "sw_is": 1}
        return {"t1": round(kept[-1][0] + DT, 5), "h": 1e6 * DT / kept[0][1].shape[1],
                **{k: [round(float(x), d) for x in row] for (k, d), row in zip(names.items(), q)}}

    def columns(self, since=0, every=1):
        with self.lock:
            rows = self.rows[max(0, since - self.base):][::every]
            return {k: [r[k] for r in rows] for k in rows[0]} if rows else {}

    def info(self):
        with self.lock:
            c = SCENARIOS[self.scenario]
            return {"scenario": self.scenario, "title": c[0], "note": c[1], "models": self.variants, "model_set": self.model_set,
                    "views": c[3]["v"], "t_case": c[3]["t"], "check": self.check, "touched": self.touched, "wall": [1e6 * w / max(self.n, 1) for w in self.wall], "running": self.running,
                    "run_id": self.run_id, "end": self.base + len(self.rows), "dist": dict(self.dist), "modules": self.modules}


def meta():
    """Fixed values the page needs for labels and limit lines."""
    P = sst_build_params("cfg_35kV")
    return {
        "kv": P.grid.V_ac_nom / 1e3, "mw": P.sys.P_rated / 1e6, "f": P.grid.f_nom, "i_a": P.sys.I_rated_pk,
        "modules": P.grid.N_inst * 3, "bus_block": P.bus.V_bus_ov_block, "bus_trip": P.bus.V_bus_ov_trip,
        "est_min": P.ctl.est.k_l_min, "est_max": P.ctl.est.k_l_max, "f_nom_khz": P.hw.pebb.f_r / 1e3,
        "modes": {int(k): MODE_TEXT.get(v, str(v)) for k, v in MODE_NAMES.items()},
        "scenarios": {k: [v[0], v[3]["g"]] for k, v in SCENARIOS.items()}, "disturbances": DISTURBANCES, "models": MODELS,
        "model_sets": MODEL_SETS, "i_a_rms": P.sys.I_rated_pk / 2 ** 0.5, "scr_declared": P.grid.SCR_declared,
    }


def judge(name, cols):
    """Measured results against the case's expectations."""
    r = Result(cols, MODE_NAMES)
    SCENARIOS[name][3]["check"](r)
    return r.lines


def record_run(job):
    name, models = job
    opt = SCENARIOS[name][3]
    e = LiveEngine(name, "AVG" if "+" in models and opt["t"] > 1.0 else models)
    e.advance(int(round(opt["t"] / DT)))
    cols = e.columns()
    every = 1 if opt["t"] <= 0.45 or "SAG" in name else 2
    return name, {"info": e.info(), "check": e.check, "cols": {k: v[::every] for k, v in cols.items()}, "waves": e.waves()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=min(12, max(1, (os.cpu_count() or 2) // 2)))
    ap.add_argument("--out", default=str(ROOT / "outputs" / "dashboard_runs.json.gz"))
    ap.add_argument("--pair", action="store_true", help="run the switched plant beside the averaged one")
    ap.add_argument("--models", default="AVG", choices=MODEL_SETS, help="with --check: the plant model to judge")
    ap.add_argument("--check", action="store_true", help="check only, write nothing")
    ap.add_argument("--only", nargs="*", default=list(SCENARIOS), choices=list(SCENARIOS), metavar="CASE", help="with --check")
    ap.add_argument("--dump", help="with --check: write the runs to this file")
    a = ap.parse_args()
    order = sorted(a.only if a.check else SCENARIOS, key=lambda k: -SCENARIOS[k][3]["t"])
    got = {}
    with get_context("spawn").Pool(a.jobs) as pool:
        for k, r in pool.imap_unordered(record_run, [(k, "AVG+SW" if a.pair else a.models) for k in order]):
            got[k] = r
            ok = all(line[0] for line in r["check"])
            print(f"[{'PASS' if ok else 'FAIL'}] {k:24s} " + "; ".join(("" if q else "FAILED: ") + text for q, text in r["check"]), flush=True)
    if a.dump:
        Path(a.dump).write_bytes(gzip.compress(json.dumps({"runs": got}).encode(), 1))
    if not a.check:
        data = json.dumps({"meta": meta(), "runs": {k: got[k] for k in SCENARIOS}}, separators=(",", ":"))
        Path(a.out).write_bytes(gzip.compress(data.encode(), 9, mtime=0))
    bad = sum(not all(line[0] for line in r["check"]) for r in got.values())
    print(f"{len(got) - bad}/{len(got)} passed")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main())
