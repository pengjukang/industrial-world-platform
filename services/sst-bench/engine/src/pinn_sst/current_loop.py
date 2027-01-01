"""Exact small-signal model of the CTL-01 current loop as this code executes it.

One axis of the stationary frame. The plant, the FPGA damping (CTL-18) and the delay line run at the 10 us
plant step; the regulator runs every fifth step (20 kHz). The plant seen by the regulator is lifted to 20 kHz
without approximation, so margins and closed-loop poles include sampling, hold, filters and delay. The regulator sees the
string current behind the 3 kHz control filter, the damping the module current behind its 8 kHz filter.
"""
from __future__ import annotations

import math
from typing import Dict, Optional, Union

import numpy as np

from .elem_blocks import prwarp_coefs
from .plant.components import PLGridCable
from .sst_params import AttrDict

N_SUB = 5  # plant steps per regulator step


def grid_inductance(P, scr: float) -> tuple:
    """(L_g, R_g) for a short-circuit ratio; scr = inf is a stiff grid."""
    if math.isinf(scr):
        return 0.0, 0.0
    z = P.grid.Z_base / scr
    r = z / math.sqrt(1.0 + P.grid.XR_design ** 2)
    return r * P.grid.XR_design / P.grid.w_nom, r


def _lifted_plant(P, scr: float, n_delay: int, aa: bool, c_cable: float, branch: tuple, k_ls: float):
    """State space (A, B) at 20 kHz from regulator voltage u; the last two states are the measured current and PCC voltage."""
    h, g, c18 = float(P.sim.Ts_plant_avg), P.grid, P.ctl.ctl18
    Ls, Rs = k_ls * float(g.L_s), float(g.R_s)
    Lg, Rg = grid_inductance(P, scr)
    c_d, r_d = branch
    node = (c_cable > 0.0 or c_d > 0.0) and Lg > 0.0  # a stiff source fixes the voltage at the connection point
    a_hp = 1.0 / (1.0 + 2.0 * math.pi * c18.f_hp_damp * h)
    b_lp = 2.0 * math.pi * c18.f_lp_damp * h
    c_lp = 1.0 / (1.0 + b_lp)
    bq, bq8 = P.hw.sens.bq_aa_mv_avg, P.hw.sens.bq_aa_pebb_avg
    if node:  # the same step as the plant (PLGridCable)
        q = AttrDict(P); q.grid = AttrDict(g)
        q.grid.C_f, q.grid.C_damp, q.grid.R_damp = c_cable, c_d, r_d
        M = PLGridCable(q, cable=c_cable > 0.0)._transition(Lg, Rg)
    # i, i_g, v_c, v_d | current filter (2), voltage filter (2) | x_prev, y1, y2, d0, d1 | module sensor: output, filter (2) | delay line
    n0 = 16
    n = n0 + n_delay

    def filt(x, k, bq, u):
        y = bq[0] * u + x[k]
        x[k], x[k + 1] = bq[1] * u - bq[3] * y + x[k + 1], bq[2] * u - bq[4] * y
        return y

    def step(x, u):
        x = x.copy()
        # controller side of the step: FPGA damping on the module sensor's last value
        i_mod = x[13] if aa else x[0]
        y1 = a_hp * (x[9] + i_mod - x[8])
        y2 = c_lp * (x[10] + b_lp * y1)
        damp = x[11]
        x[8], x[9], x[10], x[11], x[12] = i_mod, y1, y2, x[12], c18.R_d_damp * y2
        u_now = x[n0] if n_delay else u
        if n_delay:
            x[n0:-1], x[-1] = x[n0 + 1:].copy(), u
        v, i = u_now + damp, x[0]
        if node:
            i = i + h / Ls * (x[2] - v - Rs * i)
            ig, vc, vd = (M @ np.array([x[1], x[2], x[3], 0.0, -i]))[:3]
            if not c_cable:
                vc = vd + r_d * (ig - i)
            x[1], x[2], x[3], v_pcc = ig, vc, vd if c_d else 0.0, vc
        else:
            di = (-v - (Rs + Rg) * i) / (Ls + Lg)
            v_pcc = -Rg * i - Lg * di
            i = i + h * di
            x[1:4] = 0.0
        x[0] = i
        if not aa:
            x[4:8] = x[13:16] = 0.0
            return x, i, v_pcc
        y, yv = filt(x, 4, bq, i), filt(x, 6, bq, v_pcc)
        x[13] = filt(x, 14, bq8, i)
        return x, y, yv

    # The regulator samples the outputs of the last plant step, so those outputs are made states.
    A1 = np.zeros((n + 2, n + 2)); B1 = np.zeros((n + 2, 1))
    for k in range(n):
        e = np.zeros(n); e[k] = 1.0
        A1[:, k] = np.r_[step(e, 0.0)]
    B1[:, 0] = np.r_[step(np.zeros(n), 1.0)]
    A, B = np.eye(n + 2), np.zeros((n + 2, 1))
    for _ in range(N_SUB):
        B = A1 @ B + B1
        A = A1 @ A
    return A, B


def _regulator_sections(P):
    c, w1, h = P.ctl.ctl01, float(P.grid.w_nom), float(P.ctl.rates.Ts_fast)
    wc = 2.0 * math.pi * c.wc_pr
    out = [prwarp_coefs(w1, 0.0, 2.0 * c.Ki_i, 0.0, 0.0, w1 * w1, h)]
    for m, kr, phi in ((5.0, c.Kr_5, c.phi_5), (7.0, c.Kr_7, c.phi_7)):
        w = m * w1
        out.append(prwarp_coefs(w, 0.0, 2.0 * kr * wc * math.cos(phi), -2.0 * kr * wc * w * math.sin(phi),
                                2.0 * wc, w * w, h))
    return out


def analyse(P, scr: float = math.inf, n_delay: Optional[int] = None, aa: bool = True, cable: Union[bool, float] = False,
            k_ls: float = 1.0, branch: Union[bool, tuple] = True, ride_through: bool = False) -> Dict[str, float]:
    """Closed-loop stability and margins of the current loop.

    n_delay: transport delay in plant steps (default: the delay of the hardware).
    cable: capacitance at the connection point in F; True takes the value of the class.
    branch: damping branch at the connection point; True takes that of the class, or give (C, R).
    ride_through: adds the feedforward of the fast part of the grid voltage. Its slow part is taken out by a first-order
        complex filter, which stands in for the sequence filter of the controller, so this case is approximate.
    Returns pole radius (< 1 is stable), frequency and growth rate of the least damped pole, modulus margin min|1+L|,
    crossover, phase and gain margins. Positive and negative frequencies differ with the feedforward; both are covered.
    """
    n_delay = int(P.ctl.ctl01.n_delay_loop) if n_delay is None else int(n_delay)
    c_cable = (float(P.grid.C_f_cable) if cable else 0.0) if isinstance(cable, bool) else float(cable)
    if isinstance(branch, bool):
        branch = (float(P.grid.get("C_damp", 0.0)), float(P.grid.get("R_damp", 0.0))) if branch else (0.0, 0.0)
    A, B = _lifted_plant(P, scr, n_delay, aa, c_cable, branch, k_ls)
    secs, c1, T = _regulator_sections(P), P.ctl.ctl01, float(P.ctl.rates.Ts_fast)

    # regulator: u = -(Kp e + sum res(e)) + feedforward, e = -i  (v_ref = -u_pr, i falls when v rises)
    n, m = A.shape[0], 2 * len(secs)
    N = n + m + 1
    Ao, Bo, K = np.zeros((N, N), complex), np.zeros((N, 1), complex), np.zeros((1, N), complex)
    Ao[:n, :n], Bo[:n] = A, B
    i_m, v_m, slow = n - 2, n - 1, N - 1
    K[0, i_m] = float(c1.Kp_i)
    for j, (b0, b1, b2, a1, a2) in enumerate(secs):
        s = n + 2 * j
        K[0, i_m] += b0; K[0, s] = 1.0
        Ao[s, i_m], Ao[s, s], Ao[s, s + 1] = b1 - a1 * b0, -a1, 1.0
        Ao[s + 1, i_m], Ao[s + 1, s] = b2 - a2 * b0, -a2
    w1, w_slow = float(P.grid.w_nom), float(P.grid.w_nom)
    Ao[slow, slow], Ao[slow, v_m] = np.exp((1j * w1 - w_slow) * T), 1.0 - math.exp(-w_slow * T)
    if ride_through:
        k_ff = float(c1.k_ff_rt) * np.exp(1j * w1 * float(c1.t_lead))
        K[0, v_m] += k_ff; K[0, slow] -= k_ff
    ev = np.linalg.eigvals(Ao + Bo @ K)
    p = ev[np.argmax(np.abs(ev))]
    radius = float(abs(p))

    f = np.unique(np.concatenate([np.geomspace(5.0, 0.4999 / T, 1500)]
                                 + [k * P.grid.f_nom + np.linspace(-6, 6, 121) for k in (1, 5, 7)]))

    def loop(f):
        z = np.exp(2j * math.pi * f * T)
        return -(K @ np.linalg.solve(z[:, None, None] * np.eye(N) - Ao, Bo[None]))[:, 0, 0]

    L = loop(f)
    mag, ph = np.abs(L), np.angle(L)
    down = np.where((mag[:-1] >= 1.0) & (mag[1:] < 1.0))[0]
    up = np.where((mag[:-1] < 1.0) & (mag[1:] >= 1.0))[0]
    crossings = np.concatenate([down, up])
    pm = min((abs(math.degrees((ph[k] + 2 * math.pi) % (2 * math.pi)) - 180.0) for k in crossings), default=180.0)
    wrap = np.where((np.abs(ph[:-1]) > 2.0) & (np.abs(ph[1:]) > 2.0) & (np.sign(ph[:-1]) != np.sign(ph[1:])))[0]
    gm = min((-20 * math.log10(mag[k]) for k in wrap if mag[k] < 1.0), default=math.inf)
    margin = min(np.min(np.abs(1 + L)), np.min(np.abs(1 + loop(-f)))) if ride_through else np.min(np.abs(1 + L))
    return {"stable": radius < 1.0, "radius": radius, "f_pole_Hz": abs(float(np.angle(p))) / (2 * math.pi * T),
            "growth": math.log(radius) / T, "modulus_margin": float(margin),
            "f_cross_Hz": float(f[down[-1]]) if len(down) else 0.0, "pm_deg": pm, "gm_db": gm}
