#!/usr/bin/env python3
"""
Test cases of the 35 kV dashboard: what is disturbed and when, the views shown first, and what has to be true afterwards.

The first 27 are the cases of the original 13.8 kV dashboard on the 35 kV model. Loads are the same share of rated power;
times are longer, because its 25 to 40 ms cycles were over before the estimators, synchro-check and trip timers could act.
Its scripted bus voltage steps in PRT-01 and pole unbalance in PRT-02, which did not come from the fault, are left out.
"""
import numpy as np


def on(t, a, b):
    return a <= t < b


HARM = np.array([0.0, 0.05, 0.03, 0.015, 0.01])     # 3rd, 5th, 7th, 11th, 13th
M1, M2, M3, M5, M6, PRE, BOOST, DOWN, OFF = "M1_GFL", "M2_RT", "M3_DCisland", "M5_Resync", "M6_GFM", "Precharge", "Boost", "RampDown", "Off"


class Result:
    """Recorded columns of one run. Each test adds a line with the measured value."""

    def __init__(self, cols, mode_names):
        self.c = {k: np.asarray(v) for k, v in cols.items()}
        self.t, self.names, self.lines = self.c["t"], mode_names, []

    def get(self, key, a=0.0, b=1e9):
        return self.c[key][(self.t >= a) & (self.t <= b)]

    def add(self, ok, text):
        self.lines.append([bool(ok), text])

    def span(self, key, lo, hi, what, unit="V", a=0.06, b=1e9, d=0):
        x = self.get(key, a, b)
        self.add(lo <= x.min() and x.max() <= hi, f"{what} {x.min():.{d}f} to {x.max():.{d}f} {unit} (allowed {lo:.4g} to {hi:.4g})")

    def end(self, key, lo, hi, what, unit="", d=2, win=0.03):
        x = float(self.get(key, self.t[-1] - win).mean())
        self.add(lo <= x <= hi, f"{what} {x:.{d}f} {unit}".rstrip() + f" at the end (allowed {lo:.4g} to {hi:.4g})")

    def modes(self, *want, last=None):
        seen = [self.names[int(m)] for m in self.c["mode"]]
        order = [m for i, m in enumerate(seen) if i == 0 or m != seen[i - 1]]
        it = iter(order)
        ok = all(any(m == w for m in it) for w in want) and (last is None or order[-1] == last)
        self.add(ok, "modes: " + " > ".join(order))

    def flag(self, key, what, a, b, before=None):
        """Raised between a and b, and not before `before`."""
        first = self.t[np.flatnonzero(self.c[key])]
        t0 = float(first[0]) if len(first) else None
        self.add(t0 is not None and a <= t0 <= b, f"{what} " + ("never raised" if t0 is None else f"raised at {t0:.4f} s") + f" (allowed {a:g} to {b:g} s)")


def steady(load):
    def check(r):
        r.span("vbus", 770, 820, "bus")
        r.end("Pload", 0.97 * load * 9.315, 1.03 * load * 9.315, "load", "MW")
        r.add(r.get("pll_ok", 0.06).all(), "PLL locked")
        r.span("served", 100, 100, "load served", "%")
        r.span("tj", 0, 140, "hottest junction", "°C")
    return check


def step_check(r):
    r.span("vbus", 700, 900, "bus")
    r.span("served", 100, 100, "load served", "%")


def weak_check(targets):
    def check(r):
        r.add(r.get("pll_ok", 0.06).all(), "PLL locked")
        r.span("vbus", 640, 900, "bus")
        for t_end, scr in targets:
            x = float(r.get("scr", t_end - 0.02, t_end).mean())
            r.add(abs(x / scr - 1.0) < 0.15, f"estimated strength {x:.2f} at {t_end:g} s, simulated {scr:.2f} (15 % allowed)")
    return check


def h01(r):
    r.add(r.c["vdc1"][0] < 100, f"links start at {r.c['vdc1'][0]:.0f} V")
    r.modes(PRE, BOOST, M1, last=M1)
    r.end("vdc1", 1400, 1600, "module 1 link", "V", 0)
    r.end("vbus", 770, 820, "bus", "V", 0)


def h02(r):
    r.span("vbus", 700, 900, "bus")
    d = r.get("vbus", 0.33, 0.35).mean() - r.get("vbus", 0.13, 0.15).mean()
    r.add(d > 10, f"bus rises {d:.0f} V with the 35 V trim and more load")


def h03(r):
    r.add(r.get("pll_ok", 0.06).all(), "PLL locked")
    r.span("vbus", 770, 820, "bus")


def h04(r):
    r.span("vbus", 760, 840, "bus")
    r.end("dv_ref", 19, 21, "voltage added to the droop line", "V", 1)
    d = r.get("vbus", 0.35, 0.4).mean() - r.get("vbus", 0.1, 0.15).mean()
    r.add(d > 2, f"bus {d:.0f} V higher than with the automatic restoration of {r.get('dv_ref', 0.1, 0.149).mean():.0f} V")


def h05(r):
    r.add(r.get("vuf", 0.1).max() > 5, f"voltage unbalance up to {r.get('vuf', 0.1).max():.0f} %")
    r.span("vbus", 760, 820, "bus")


def h06(r):
    a, b = r.c["spread"][0], r.get("spread", r.t[-1] - 0.02).max()
    r.add(a > 80 and b < 20, f"spread of links in phase A {a:.0f} V at the start, {b:.0f} V at the end (20 allowed)")
    r.span("vbus", 770, 820, "bus")


def h07(r):
    r.modes(PRE, BOOST, M1, DOWN)
    r.span("vbus", 700, 900, "bus while running", a=0.36, b=0.7)


def h08(r):
    r.modes(M1, M2, M1, last=M1)
    r.span("vbus", 640, 930, "bus")
    r.end("vbus", 760, 830, "bus", "V", 0)


def island(a, b, key="island"):
    def check(r):
        r.flag(key, "island", a, b)
        r.modes(M1, M3, last=M3)
        r.span("vbus", 640, 900, "bus")
    return check


def h10(r):
    r.modes(M6, M5, M1, last=M1)
    i = np.flatnonzero(np.diff(r.c["brk"]) > 0)
    r.add(len(i) == 1 and abs(r.c["dth_sync"][i[0]]) < 10, "breaker closes " + (f"at {r.t[i[0] + 1]:.3f} s, {abs(r.c['dth_sync'][i[0]]):.1f}° apart (10° allowed)" if len(i) else "never"))
    r.span("vbus", 640, 930, "bus")


def bypassed(flag=None, back=False):
    def check(r):
        r.add(r.c["act"].min() == 71, f"{72 - r.c['act'].min()} module bypassed")
        if flag:
            r.flag(flag, "trip", 0.1, 0.105)
        if back:
            r.add(r.c["act"][-1] == 72, f"{r.c['act'][-1]} of 72 in service after the replacement")
        r.span("vbus", 700, 900, "bus")
    return check


def ground(r):
    r.flag("al_iso", "insulation alarm", 0.1, 0.3)
    r.add(r.c["riso"][-1] < 100, f"measured {r.c['riso'][-1]:.2f} kΩ to earth")
    r.span("vbus", 760, 820, "bus")


def rocof(r):
    r.flag("t81r", "81R", 0.1, 0.35)
    r.add(r.c["mode"][-1] == 1, "stays connected: 81R only signals in this configuration")
    r.span("vbus", 760, 820, "bus")


def negseq(r):
    r.flag("t47", "47", 0.24, 0.36)
    r.modes(M1, M3, last=M3)
    r.span("vbus", 640, 900, "bus")


def dc_short(collapse, stays=False):
    def check(r):
        r.add(r.c["i_flt"].max() > 1, f"fault current up to {r.c['i_flt'].max():.1f} kA")
        r.add(r.get("dcbrk", 0.1005, 0.1495).max() == 0, "DC breaker open within 0.5 ms and until the fault is gone")
        lo, hi = r.get("vbus", 0.1).min(), r.get("vbus", 0.1).max()
        r.add(hi < 880, f"bus {lo:.0f} to {hi:.0f} V (below 880: no block, no trip)")
        cut = bool(r.c["lcut"].any())
        r.add(cut == collapse, "load supplies " + ("switched off and came back" if cut else "stayed on"))
        if stays:
            r.add(r.c["dcr_n"].max() == 3 and r.c["dcr"][-1] == 3, f"{r.c['dcr_n'].max()} closing attempts, then locked out")
            r.modes(M1, "M3_DCisland", last="M3_DCisland")
            r.end("Pload", 1.9, 2.4, "load kept by the battery", "MW")
        else:
            r.modes(M1, last=M1)
            r.add(r.c["dcbrk"][-1] == 1 and r.c["dcr_n"].max() == 1, "closed again at the first attempt")
            r.end("served", 100, 100, "load allowed", "%", 0)
            r.end("vbus", 780, 820, "bus", "V", 0)
    return check


def branch_short(battery=False):
    """Short circuit behind the breaker of load feeder 1 or of the battery: only that breaker may open."""
    def check(r):
        own, others = ("cb", ("cf1", "cf2", "cf3", "cf4")) if battery else ("cf1", ("cf2", "cf3", "cf4", "cb"))
        r.add(r.c["i_flt"].max() > 1, f"fault current up to {r.c['i_flt'].max():.1f} kA")
        r.add(r.get(own, 0.101, 0.199).max() == 0, "own breaker opens within 1 ms and stays open until the reset")
        r.add(min(r.c[k].min() for k in others) == 1 and r.c["dcbrk"].min() == 1, "no other DC breaker opens")
        lo, hi = r.get("vbus", 0.1).min(), r.get("vbus", 0.1).max()
        least = 690 if battery else 740         # losing a discharging battery dips the bus; the load supplies cut out at 680 V
        r.add(lo > least and hi < 880, f"bus {lo:.0f} to {hi:.0f} V (allowed {least} to 880)")
        r.add(not r.c["lcut"].any() and r.c["served"].min() > 99.9, "the load is not cut off or shed" if battery else "the other feeders are not interrupted")
        r.add(r.c[own][-1] == 1 and r.c["kfeed"][-1] == 100, "closed by the reset, everything back in service")
        r.modes(M1, last=M1)
    return check


def bus_charge(r):
    """An empty bus is charged by the DC-DC stages, without a battery."""
    on = r.c["dcr"] == 4
    r.add(r.c["vbus"].min() < 100, f"bus was empty: {r.c['vbus'].min():.0f} V")
    ms = 1e3 * float(np.median(np.diff(r.c["t"]))) * int(on.sum())
    r.add(2 < ms < 30, f"charged with controlled current in {ms:.0f} ms")
    r.add(on.any() and r.c["ibus"][on].max() < 5.0, f"at most {r.c['ibus'][on].max() if on.any() else 0:.1f} kA into the bus meanwhile (rated 11.6)")
    r.add(r.c["vbus"].max() < 880, f"bus up to {r.c['vbus'].max():.0f} V (below 880: no block, no trip)")
    r.modes(M1, last=M1)
    r.end("served", 100, 100, "load allowed", "%", 0)
    r.end("vbus", 780, 850, "bus", "V", 0)


# key: (title, what happens, inputs over time, options). Inputs: load in pu and ScenarioInput fields.
CASES = {
    "NORMAL_RATED": ("Rated load, 9.3 MW", "Steady running at 100 %, heatsinks already at their final temperature.", lambda t: {"load": 1.0},
                     {"g": "Normal operation", "t": 1.4, "warm": True, "v": ["grid_vi", "grid_pq", "dc_bus", "pebb_link"], "check": steady(1.0)}),
    "NORMAL_HALF": ("Half load, 4.7 MW", "Steady running at 50 %.", lambda t: {"load": 0.5},
                    {"g": "Normal operation", "t": 0.3, "v": ["grid_vi", "grid_pq", "dc_bus", "pebb_link"], "check": steady(0.5)}),
    "NORMAL_LIGHT": ("Light load, 1.9 MW", "Steady running at 20 %.", lambda t: {"load": 0.2},
                     {"g": "Normal operation", "t": 0.3, "v": ["grid_vi", "grid_pq", "dc_bus", "pebb_link"], "check": steady(0.2)}),
    "LOAD_STEP": ("Load cycling", "Load steps through 27, 100, 50 and 69 %, 0.1 s each.",
                  lambda t: {"load": (0.274, 1.0, 0.5, 0.686)[int(t / 0.1) % 4]},
                  {"g": "Load changes", "t": 0.5, "v": ["dc_loads", "dc_bus", "grid_pq", "bess_power"], "check": step_check}),
    "LOAD_STEP_18": ("Load step up, 50 to 100 %", "Load steps up at 0.15 s.", lambda t: {"load": 0.5 if t < 0.15 else 1.0},
                     {"g": "Load changes", "t": 0.35, "v": ["dc_loads", "dc_bus", "grid_pq", "bess_power"], "check": step_check}),
    "LOAD_STEP_DOWN": ("Load step down, 100 to 27 %", "Load steps down at 0.15 s.", lambda t: {"load": 1.0 if t < 0.15 else 0.274},
                       {"g": "Load changes", "t": 0.35, "v": ["dc_loads", "dc_bus", "grid_pq", "bess_power"], "check": step_check}),
    "H01_PRECHARGE": ("H01: Cold precharge", "Links and bus start at 0 V. Precharge through resistors, then boost, then normal running.",
                      lambda t: {"load": 0.0}, {"g": "System tests", "t": 0.6, "start": "cold", "v": ["pebb_link", "dc_bus", "grid_vi", "bess_power"], "check": h01}),
    "H02_ENERGY_STEP": ("H02: Energy step and voltage trim", "Bus reference +35 V and load 50 to 69 % between 0.15 and 0.35 s.",
                        lambda t: {"load": 0.686 if on(t, 0.15, 0.35) else 0.5, "dV_sec_V": 35.0 if on(t, 0.15, 0.35) else 0.0},
                        {"g": "System tests", "t": 0.5, "v": ["pebb_link", "dc_bus", "grid_pq", "dc_current"], "check": h02}),
    "H03_CURRENT_HARMONICS": ("H03: Grid harmonics", "5 % fifth, 3 % seventh, 1.5 % eleventh and 1 % thirteenth harmonic voltage.",
                              lambda t: {"load": 0.5, "V_harm_pu": HARM}, {"g": "System tests", "t": 0.3, "v": ["grid_vi", "pll_angle", "pll_freq", "dc_bus"], "check": h03}),
    "H04_DC_DROOP": ("H04: Droop and voltage restoration", "69 % load. From 0.15 s a fixed 20 V is added to the droop line in place of the automatic restoration.",
                     lambda t: {"load": 0.686, "dV_sec_V": 20.0 if t >= 0.15 else 0.0}, {"g": "System tests", "t": 0.4, "v": ["dc_bus", "dc_current", "bess_power", "dc_loads"], "check": h04}),
    "H05_INTER_PHASE_BAL": ("H05: Unequal phases and poles", "Grid at 0.92 pu positive and 0.15 pu negative sequence, DC poles loaded 25 % unequally.",
                            lambda t: {"load": 0.5, "dP_pole_unbal": 0.25, "V_pos_seq_pu": 0.92, "V_neg_seq_pu": 0.15},
                            {"g": "System tests", "t": 0.35, "v": ["pll_seq", "link_phase", "dc_bus", "grid_vi"], "check": h05}),
    "H06_INTRA_PHASE_BAL": ("H06: Balancing links in one phase", "Modules 1 and 2 start 120 V above and below the others.",
                            lambda t: {"load": 0.5}, {"g": "System tests", "t": 0.35, "start": "uneven", "v": ["link_spread", "pebb_link", "pebb_np", "dc_bus"], "check": h06}),
    "H07_STARTUP_SHUTDOWN": ("H07: Start-up and shutdown", "Start with half-links at 550 V, 50 % load from 0.35 s, stop command at 0.7 s.",
                             lambda t: {"load": 0.5 if t > 0.35 else 0.0, "stop_cmd": t > 0.7},
                             {"g": "System tests", "t": 0.9, "start": "plateau", "v": ["pebb_link", "dc_bus", "grid_pq", "bess_power"], "check": h07}),
    "H08_LVRT_HVRT": ("H08: Unbalanced sag, ride-through", "Grid falls to 0.55 pu with 0.12 pu negative sequence for 50 ms.",
                      lambda t: {"load": 0.5, "V_pos_seq_pu": 0.55 if on(t, 0.12, 0.17) else 1.0, "V_neg_seq_pu": 0.12 if on(t, 0.12, 0.17) else 0.0},
                      {"g": "System tests", "t": 0.4, "v": ["grid_vi", "pll_seq", "dc_bus", "bess_power"], "check": h08}),
    "H09_ISLANDING_RLC": ("H09: Islanding with a resonant load", "The breaker opens at 0.12 s and leaves the converter on a tuned RLC load.",
                          lambda t: {"load": 0.41, "breaker_open_ext": t >= 0.12},
                          {"g": "System tests", "t": 0.35, "island": 1, "sfs": True, "v": ["prot_grid", "grid_vi", "dc_bus", "bess_power"], "check": island(0.12, 0.145)}),
    "H10_GFM_VSM": ("H10: Grid-forming, then reconnection", "Feeds an island of 1.1 MW with a generator beside it; DC load 10 %, because the battery gives 2.5 MW at most. It synchronises and closes the breaker from 0.1 s on.",
                    lambda t: {"load": 0.1, "breaker_open_ext": t < 0.1, "serve_mv_island": t < 0.1, "permit_close": t >= 0.1},
                    {"g": "System tests", "t": 1.0, "island": 3, "start": "gfm", "v": ["grid_vi", "sync", "grid_pq", "dc_bus"], "check": h10}),
    "H11_HOT_SWAP_BYPASS": ("H11: Module bypass", "Module 1 fails at 0.1 s and is bypassed; the other 71 carry on.",
                            lambda t: {"load": 0.686, "fi_pebb_id": 1, "fi_pebb_type": int(t >= 0.1)},
                            {"g": "System tests", "t": 0.3, "v": ["prot_pebb", "link_phase", "dc_bus", "grid_vi"], "check": bypassed()}),
    "H12_HRG_GROUND_FAULT": ("H12: Earth fault, high-resistance earthing", "10 Ω from the positive pole to earth at 0.1 s.",
                             lambda t: {"load": 0.5, "gnd_fault_pole": int(t >= 0.1), "R_fault_gnd": 10.0},
                             {"g": "System tests", "t": 0.3, "v": ["prot_dc", "dc_bus", "dc_current", "grid_pq"], "check": ground}),
    "WEAK_GRID_SCR": ("Weak grid: short-circuit ratio 5 to 1.5", "Grid strength falls at 0.95 s, below the 2.0 meant for grid-following control: slow swings are expected. Measured every 0.05 s instead of 10 s.",
                      lambda t: {"load": 0.5, "SCR_step_pu": 10.0 / (5.0 if t < 0.95 else 1.5) - 1.0},
                      {"g": "Grid strength", "t": 2.25, "probe_every": 0.05, "v": ["scr_tracking", "z_est_impedance", "pll_angle", "dc_bus"], "check": weak_check([(0.95, 5.0), (2.25, 1.5)])}),
    "Z_EST_DOUBLET": ("Grid impedance measurement", "Short-circuit ratio 5, 2.5 from 0.85 s, 2.0 (the lowest specified) from 1.65 s, measured with current probes every 0.05 s instead of 10 s.",
                      lambda t: {"load": 0.5, "SCR_step_pu": 10.0 / (5.0 if t < 0.85 else 2.5 if t < 1.65 else 2.0) - 1.0},
                      {"g": "Grid strength", "t": 2.45, "probe_every": 0.05, "v": ["z_est_impedance", "z_est_probe", "z_est_inductance", "scr_tracking"], "check": weak_check([(0.85, 5.0), (1.65, 2.5), (2.45, 2.0)])}),
    "PROT_PRT01_OVERVOLTAGE": ("PRT-01: Link over-voltage", "Module 1 is forced to 1,900 V at 0.1 s. A spare replaces it at 0.3 s.",
                               lambda t: {"load": 0.5, "fi_pebb_id": 1, "fi_pebb_type": 7 if on(t, 0.1, 0.102) else 0, "maint_reset": on(t, 0.3, 0.302)},
                               {"g": "Protection tests", "t": 0.45, "v": ["prot_pebb", "pebb_link", "dc_bus", "grid_vi"], "check": bypassed("t_ov", True)}),
    "PROT_PRT02_NP_IMBALANCE": ("PRT-02: Unequal half-links", "Module 1 is forced to 950 / 550 V at 0.1 s. A spare replaces it at 0.3 s.",
                                lambda t: {"load": 0.5, "fi_pebb_id": 1, "fi_pebb_type": 8 if on(t, 0.1, 0.102) else 0, "maint_reset": on(t, 0.3, 0.302)},
                                {"g": "Protection tests", "t": 0.45, "v": ["prot_pebb", "pebb_np", "dc_bus", "grid_vi"], "check": bypassed("t_np", True)}),
    "PROT_PRT05_GROUND_FAULT": ("PRT-05: Earth fault, negative pole", "10 Ω from the negative pole to earth at 0.1 s.",
                                lambda t: {"load": 0.5, "gnd_fault_pole": 2 * int(t >= 0.1), "R_fault_gnd": 10.0},
                                {"g": "Protection tests", "t": 0.3, "v": ["prot_dc", "dc_bus", "dc_current", "grid_pq"], "check": ground}),
    "PROT_PRT11_ROCOF": ("PRT-11: Fast frequency change (81R)", "Grid frequency rises from 50 to 51.4 Hz at 10 Hz/s, from 0.1 s.",
                         lambda t: {"load": 0.5, "f_grid_Hz": 50.0 + min(1.4, 10.0 * max(0.0, t - 0.1))},
                         {"g": "Protection tests", "t": 0.35, "v": ["prot_grid", "pll_freq", "pll_angle", "grid_pq"], "check": rocof}),
    "PROT_PRT11_NEGSEQ": ("PRT-11: Negative-sequence voltage (47)", "0.15 pu negative sequence from 0.1 s. The trip delay is shortened from 2 s to 0.15 s.",
                          lambda t: {"load": 0.5, "V_pos_seq_pu": 0.9 if t >= 0.1 else 1.0, "V_neg_seq_pu": 0.15 if t >= 0.1 else 0.0},
                          {"g": "Protection tests", "t": 0.45, "t47": 0.15, "v": ["prot_grid", "pll_seq", "dc_bus", "grid_vi"], "check": negseq}),
    "PROT_PRT12_SFS_ISLAND": ("PRT-12: Active island detection", "2 MW export into a resonant load of about that size. The breaker opens at 0.4 s but its contact does not report it, so only the frequency shift can find the island.",
                              lambda t: {"load": 0.0, "P_ref_pu": -0.25, "breaker_open_ext": t >= 0.4},
                              {"g": "Protection tests", "t": 1.0, "island": 1, "island_mw": 2.33, "sfs": True, "contact_stuck": True, "v": ["prot_grid", "pll_freq", "grid_vi", "dc_bus"], "check": island(0.4, 0.95, "sfs")}),
    "PROT_SSDCB_FAULT": ("DC breaker: short circuit on the 800 V bus", "1 mΩ from 0.1 to 0.15 s, half load. The breaker separates the fault and the converter from the bus. "
                         "The battery carries a reduced load until the converter reconnects.",
                         lambda t: {"load": 0.5, "dc_fault_active": on(t, 0.1, 0.15), "R_fault_dc": 1e-3},
                         {"g": "Protection tests", "t": 0.4, "v": ["prot_ssdc", "dc_bus", "power", "served"], "check": dc_short(False)}),
}
