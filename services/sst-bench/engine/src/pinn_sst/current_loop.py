"""Exact small-signal model of the CTL-01 current loop as this code executes it.

One axis of the stationary frame. The plant, the FPGA damping (CTL-18) and the delay line run at the 10 us
plant step; the regulator runs every fifth step (20 kHz). The plant seen by the regulator is lifted to 20 kHz
without approximation, so margins and closed-loop poles include sampling, hold, filters and delay.
"""
from __future__ import annotations

import math
from typing import Dict, Optional

import numpy as np

from .elem_blocks import prwarp_coefs

N_SUB = 5  # plant steps per regulator step


def grid_inductance(P, scr: float) -> tuple:
    """(L_g, R_g) for a short-circuit ratio; scr = inf is a stiff grid."""
    if math.isinf(scr):
        return 0.0, 0.0
    z = P.grid.Z_base / scr
    r = z / math.sqrt(1.0 + P.grid.XR_design ** 2)
    return r * P.grid.XR_design / P.grid.w_nom, r


def _lifted_plant(P, scr: float, n_delay: int, aa: bool, cable: bool, k_ls: float):
    """State space (A, B, C) at 20 kHz from regulator voltage u to measured current."""
    h, g, c18 = float(P.sim.Ts_plant_avg), P.grid, P.ctl.ctl18
    Ls, Rs = k_ls * float(g.L_s), float(g.R_s)
    Lg, Rg = grid_inductance(P, scr)
    cable = cable and Lg > 0.0  # on a stiff grid the cable is short-circuited by the source
    a_hp = 1.0 / (1.0 + 2.0 * math.pi * c18.f_hp_damp * h)
    b_lp = 2.0 * math.pi * c18.f_lp_damp * h
    c_lp = 1.0 / (1.0 + b_lp)
    bq = P.hw.sens.bq_aa_mv_avg
    n = 10 + n_delay  # i, i_g, v_c, aa1, aa2, x_prev, y1, y2, d0, d1, delay line

    def step(x, u):
        x = x.copy()
        # controller side of the step: FPGA damping on the present current
        y1 = a_hp * (x[6] + x[0] - x[5])
        y2 = c_lp * (x[7] + b_lp * y1)
        damp = x[8]
        x[5], x[6], x[7], x[8], x[9] = x[0], y1, y2, x[9], c18.R_d_damp * y2
        line = x[10:]
        u_now = line[0] if n_delay else u
        if n_delay:
            x[10:-1], x[-1] = line[1:].copy(), u
        v = u_now + damp
        i, ig, vc = x[0], x[1], x[2]
        if cable:  # semi-implicit, as an accurate stand-in for the physical LC network
            i = i + h / Ls * (vc - v - Rs * i)
            ig = ig + h / Lg * (-vc - Rg * ig)
            vc = vc + h / float(g.C_f_cable) * (ig - i)
        else:
            i, ig, vc = i + h / (Ls + Lg) * (-v - (Rs + Rg) * i), 0.0, 0.0
        x[0], x[1], x[2] = i, ig, vc
        if aa:
            y = bq[0] * i + x[3]
            x[3], x[4] = bq[1] * i - bq[3] * y + x[4], bq[2] * i - bq[4] * y
        else:
            y, x[3], x[4] = i, 0.0, 0.0
        return x, y

    # The regulator samples the output of the last plant step, so that output is made a state.
    A1 = np.zeros((n + 1, n + 1)); B1 = np.zeros((n + 1, 1))
    for k in range(n):
        e = np.zeros(n); e[k] = 1.0
        xn, y = step(e, 0.0)
        A1[:n, k], A1[n, k] = xn, y
    xn, y = step(np.zeros(n), 1.0)
    B1[:n, 0], B1[n, 0] = xn, y
    A, B = np.eye(n + 1), np.zeros((n + 1, 1))
    for _ in range(N_SUB):
        B = A1 @ B + B1
        A = A1 @ A
    C = np.zeros((1, n + 1)); C[0, n] = 1.0
    return A, B, C


def _regulator_sections(P):
    c, w1, h = P.ctl.ctl01, float(P.grid.w_nom), float(P.ctl.rates.Ts_fast)
    wc = 2.0 * math.pi * c.wc_pr
    out = [prwarp_coefs(w1, 0.0, 2.0 * c.Ki_i, 0.0, 0.0, w1 * w1, h)]
    for m, kr, phi in ((5.0, c.Kr_5, c.phi_5), (7.0, c.Kr_7, c.phi_7)):
        w = m * w1
        out.append(prwarp_coefs(w, 0.0, 2.0 * kr * wc * math.cos(phi), -2.0 * kr * wc * w * math.sin(phi),
                                2.0 * wc, w * w, h))
    return out


def analyse(P, scr: float = math.inf, n_delay: Optional[int] = None, aa: bool = True, cable: bool = False,
            k_ls: float = 1.0) -> Dict[str, float]:
    """Closed-loop stability and margins of the current loop.

    n_delay: transport delay in plant steps (default: the delay of the hardware).
    Returns pole radius (< 1 is stable), modulus margin min|1+L|, crossover, phase and gain margins.
    """
    n_delay = int(P.ctl.ctl01.n_delay_loop) if n_delay is None else int(n_delay)
    A, B, C = _lifted_plant(P, scr, n_delay, aa, cable, k_ls)
    secs, Kp, T = _regulator_sections(P), float(P.ctl.ctl01.Kp_i), float(P.ctl.rates.Ts_fast)

    # closed loop: u = -(Kp e + sum res(e)), e = -i  (v_ref = -u_pr, i falls when v rises)
    n, m = A.shape[0], 2 * len(secs)
    Acl = np.zeros((n + m, n + m))
    K = np.zeros((1, n + m)); K[0, :n] = Kp * C
    for j, (b0, b1, b2, a1, a2) in enumerate(secs):
        s = n + 2 * j
        K[0, :n] += b0 * C[0]; K[0, s] += 1.0
        Acl[s, :n] = (b1 - a1 * b0) * C[0]; Acl[s, s], Acl[s, s + 1] = -a1, 1.0
        Acl[s + 1, :n] = (b2 - a2 * b0) * C[0]; Acl[s + 1, s] = -a2
    Acl[:n, :n] = A
    Acl[:n, :] += B @ K
    radius = float(np.max(np.abs(np.linalg.eigvals(Acl))))

    f = np.unique(np.concatenate([np.geomspace(5.0, 0.4999 / T, 1500)]
                                 + [k * P.grid.f_nom + np.linspace(-6, 6, 121) for k in (1, 5, 7)]))
    z = np.exp(2j * math.pi * f * T)
    G = np.linalg.solve(z[:, None, None] * np.eye(n) - A, B.astype(complex)[None])[:, -1, 0]  # C picks the last state
    H = Kp + sum((b0 + b1 / z + b2 / z ** 2) / (1 + a1 / z + a2 / z ** 2) for b0, b1, b2, a1, a2 in secs)
    L = -G * H
    mag, ph = np.abs(L), np.angle(L)
    down = np.where((mag[:-1] >= 1.0) & (mag[1:] < 1.0))[0]
    up = np.where((mag[:-1] < 1.0) & (mag[1:] >= 1.0))[0]
    crossings = np.concatenate([down, up])
    pm = min((abs(math.degrees((ph[k] + 2 * math.pi) % (2 * math.pi)) - 180.0) for k in crossings), default=180.0)
    wrap = np.where((np.abs(ph[:-1]) > 2.0) & (np.abs(ph[1:]) > 2.0) & (np.sign(ph[:-1]) != np.sign(ph[1:])))[0]
    gm = min((-20 * math.log10(mag[k]) for k in wrap if mag[k] < 1.0), default=math.inf)
    return {"stable": radius < 1.0, "radius": radius, "modulus_margin": float(np.min(np.abs(1 + L))),
            "f_cross_Hz": float(f[down[-1]]) if len(down) else 0.0, "pm_deg": pm, "gm_db": gm}
