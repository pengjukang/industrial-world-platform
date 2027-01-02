"""
Online estimation of grid and plant parameters from signals a real controller has. Same methods as the C controller
(src/c/sst_grid_functions.c, src/c/sst_param_est.c):

  GridImpedanceEstimator   grid impedance, from the voltage answer to a small reactive-current pattern
  ReactorEstimator         converter reactor inductance -> current-loop gain factor k_l
  StorageEstimator         energy storage of links and bus -> energy-loop gain factor k_c
  TankEstimator            per module: DC-DC resistance, resonant frequency, winding temperature, health alarms
  PrechargeCapEstimator    link capacitance of every module, from the charge drawn while pre-charging

Resistances and inductances come from the slope of voltage against current while the load changes. The offset of the same
line takes up sensor and timing errors. At constant load there is no slope and the last accepted value is kept.
"""
from __future__ import annotations

import itertools
import math
from typing import Any, Dict, Optional, Tuple

import numpy as np

from pinn_sst.sst_params import AttrDict


class LineFit:
    """Weighted complex line y = slope * x + offset; a point loses its weight after about n_mem further points."""

    def __init__(self, n: int, n_mem: float):
        self.g = 1.0 - 1.0 / n_mem
        self.w = np.zeros(n)
        self.mx, self.my = np.zeros(n, dtype=complex), np.zeros(n, dtype=complex)
        self.sxx, self.sxy, self.syy = np.zeros(n), np.zeros(n, dtype=complex), np.zeros(n)

    def add(self, x: np.ndarray, y: np.ndarray, use: np.ndarray) -> None:
        g = np.where(use, self.g, 1.0)
        self.w = g * self.w + use
        a = np.where(use, 1.0 / np.maximum(self.w, 1.0), 0.0)
        dx, dy = x - self.mx, y - self.my
        self.sxx = g * self.sxx + use * (1.0 - a) * np.abs(dx) ** 2
        self.sxy = g * self.sxy + use * (1.0 - a) * dy * np.conj(dx)
        self.syy = g * self.syy + use * (1.0 - a) * np.abs(dy) ** 2
        self.mx = self.mx + a * dx
        self.my = self.my + a * dy

    def tilt(self, d: np.ndarray) -> None:
        """Change the slope of all points so far by d (real)."""
        self.syy = self.syy + 2.0 * d * self.sxy.real + d ** 2 * self.sxx
        self.sxy = self.sxy + d * self.sxx
        self.my = self.my + d * self.mx

    @property
    def slope(self) -> np.ndarray:
        return self.sxy / np.maximum(self.sxx, 1e-30)

    @property
    def slope_error(self) -> np.ndarray:
        """Standard error of the slope, from the scatter of the points about the line."""
        sxx = np.maximum(self.sxx, 1e-30)
        rest = np.maximum(self.syy - np.abs(self.sxy) ** 2 / sxx, 0.0)
        return np.sqrt(rest / np.maximum(self.w - 2.0, 0.1) / sxx)


class PlaneFit:
    """Weighted plane y = a * x + b * z + offset for real quantities; b is held near zero (b_max) while z hardly varies."""

    def __init__(self, n: int, n_mem: float, b_max: float, y_noise: float):
        self.g, self.ridge = 1.0 - 1.0 / n_mem, (y_noise / b_max) ** 2
        self.w = np.zeros(n)
        self.m = np.zeros((3, n))                            # means of x, z, y
        self.s = np.zeros((3, 3, n))                         # sums of products about the means

    def add(self, x: np.ndarray, z: np.ndarray, y: np.ndarray, use: np.ndarray) -> None:
        g = np.where(use, self.g, 1.0)
        self.w = g * self.w + use
        a = np.where(use, 1.0 / np.maximum(self.w, 1.0), 0.0)
        d = np.stack([x, z, y]) - self.m
        self.s = g * self.s + use * (1.0 - a) * d[:, None] * d[None]
        self.m = self.m + a * d

    def solve(self) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Slope a, its standard error, and the variation of x that z does not explain (sum of squares)."""
        s, szz = self.s, self.s[1, 1] + self.ridge
        sxx = np.maximum(s[0, 0] - s[0, 1] ** 2 / szz, 1e-30)
        a = (s[0, 2] - s[0, 1] * s[1, 2] / szz) / sxx
        rest = np.maximum(s[2, 2] - s[1, 2] ** 2 / szz - a ** 2 * sxx, 0.0)
        return a, np.sqrt(rest / np.maximum(self.w - 3.0, 0.1) / sxx), sxx


class GridImpedanceEstimator:
    """
    CTL-27. Reactive-current pattern + - - +, two grid cycles each. Voltage and current phasors of the second cycle are
    taken in a frame that runs freely at the frequency measured at the start, so that the PLL following the probe does
    not hide the voltage step. The signed sum cancels constant and linear drift of angle and load. Z = -dV/dI.
    A result counts when three of the last four agree, the newest among them; until then the declared strength is used.
    """
    SIGN = (1.0, -1.0, -1.0, 1.0)

    def __init__(self, P: AttrDict, dt: float):
        c = self.c = P.ctl.ctl27
        self.dt = float(dt)
        self.Z_base = float(P.grid.Z_base)
        self.amp = float(c.est_iq_pu) * float(P.sys.I_rated_pk)
        self.period, self.first = float(c.est_period), float(c.est_first)
        self.n_cyc = int(round(1.0 / (P.grid.f_nom * dt)))
        self.w_free = float(P.grid.w_nom)
        self.scr = float(P.grid.SCR_declared)
        z = self.Z_base / self.scr
        xr = float(P.grid.XR_declared)
        self.z = complex(z, z * xr) / math.sqrt(1.0 + xr * xr)
        self.count = 0
        self.rejected = 0
        self.iq_probe = 0.0
        self.dv, self.di = 0j, 0j
        self.win, self.t_next, self.sets = -1, self.first, []
        self.request = False
        self.fresh = False                                  # measured since the last interruption

    def step(self, t: float, v_ab: np.ndarray, i_ab: np.ndarray, w_pll: float, allowed: bool) -> float:
        """Every fast step. Returns the reactive current to add to the reference (A)."""
        self.iq_probe = 0.0
        if not allowed:
            self.win, self.sets, self.t_next = -1, [], t + self.first
            self.fresh = False
            return 0.0
        if self.win < 0:
            self.w_free += self.dt / self.c.tau_w_free * (w_pll - self.w_free)
            if t < self.t_next and not self.request:
                return 0.0
            self.request = False
            self.win, self.k, self.th = 0, 0, 0.0
            self.sv = self.si = self.av = self.ai = 0j
        self.iq_probe = self.SIGN[self.win] * self.amp
        self.th += self.w_free * self.dt
        if self.k >= self.n_cyc:                            # second cycle: the current has settled
            r = complex(math.cos(self.th), -math.sin(self.th))
            self.av += complex(v_ab[0], v_ab[1]) * r
            self.ai += complex(i_ab[0], i_ab[1]) * r
        self.k += 1
        if self.k < 2 * self.n_cyc:
            return self.iq_probe
        self.sv += self.SIGN[self.win] * self.av / self.n_cyc
        self.si += self.SIGN[self.win] * self.ai / self.n_cyc
        self.av = self.ai = 0j
        self.k = 0
        self.win += 1
        if self.win == 4:
            self.win = -1
            self._evaluate(t)
        return self.iq_probe

    @staticmethod
    def _spread(zs) -> float:
        z = sum(zs) / len(zs)
        return max(abs(q - z) for q in zs)

    def _evaluate(self, t: float) -> None:
        self.t_next = t + self.c.est_retry
        self.dv, self.di = self.sv / 4.0, self.si / 4.0
        if abs(self.si) < self.amp:                         # the current did not follow (expected 4 x amp)
            self.sets = []
            self.rejected += 1
            return
        if abs(self.si) < self.c.k_di_min * self.amp:                   # hidden by a power swing: skip this one, keep the others
            self.rejected += 1
            return
        self.sets = (self.sets + [-self.sv / self.si])[-4:]
        if len(self.sets) < 3:
            return
        # The newest and two of the three before it: one reading spoiled by a load change does not cost three more
        *old, new = self.sets
        trio = min(((new, p, q) for p, q in itertools.combinations(old, 2)), key=self._spread)
        z = sum(trio) / 3.0
        size = sum(abs(q) for q in trio) / 3.0
        # Only the size sets the gains, so it must agree closely. Power swings on a weak grid turn the readings by 20 degrees or
        # so; more than that is a reading taken across a change of the grid
        if (max(abs(abs(q) - size) for q in trio) > self.c.tol_size * size + self.c.tol_z * self.Z_base
                or self._spread(trio) > self.c.tol_spread * size + self.c.tol_z * self.Z_base):
            self.rejected += 1
            return
        self.sets = []
        self.count += 1
        self.fresh = True
        self.t_next = t + self.period
        self.z = z * size / max(abs(z), 1e-9)
        self.scr = min(max(self.Z_base / max(size, 1e-3 * self.Z_base), 0.5), 100.0)


class ReactorEstimator:
    """L_s from v_pcc - v_converter = L di/dt + R i, in half-cycle means of the rotating frame."""

    def __init__(self, P: AttrDict, dt: float):
        self.P, self.dt = P, float(dt)
        self.L_nom = float(P.grid.L_s)
        self.L = self.L_nom
        self.k = 1.0
        self.valid = False
        self.n_win = int(round(1.0 / (2.0 * P.grid.f_nom * dt)))
        self.fit = LineFit(1, P.ctl.est.n_mem_l)
        self.v_prev: Optional[complex] = None
        self.i_prev = 0j
        self._clear()

    def _clear(self) -> None:
        self.n, self.d, self.u = 0, 0j, 0j

    def step(self, v_ab: np.ndarray, i_ab: np.ndarray, v_next_ab: np.ndarray, theta: float, w: float, enabled: bool) -> None:
        """v_next_ab: converter voltage commanded for the coming step."""
        c, dt = self.P.ctl.est, self.dt
        i = complex(i_ab[0], i_ab[1])
        if enabled and self.v_prev is not None:
            th = theta - 0.5 * w * dt                       # middle of the step that ends now
            r = complex(math.cos(th), -math.sin(th))
            self.d += r * (complex(v_ab[0], v_ab[1]) - self.v_prev)
            self.u += r * (i - self.i_prev) / dt
            self.n += 1
            if self.n >= self.n_win:
                self.fit.add(np.array([self.u / self.n]), np.array([self.d / self.n]), np.array([True]))
                self._clear()
                s_min = c.dI_min_l * self.P.sys.I_rated_pk * self.P.grid.w_nom      # the current has varied by this much
                if self.fit.w[0] > c.n_min_l and self.fit.sxx[0] > s_min ** 2 * self.fit.w[0]:
                    L = float(self.fit.slope[0].real)
                    if c.rng_l[0] * self.L_nom < L < c.rng_l[1] * self.L_nom:
                        self.L, self.valid = L, True
        elif not enabled:
            self._clear()
        if self.valid and c.gains_en:
            goal = min(max(self.L / self.L_nom, c.k_l_min), c.k_l_max)
            self.k += min(max(goal - self.k, -c.k_slew * dt), c.k_slew * dt)
        self.v_prev = complex(v_next_ab[0], v_next_ab[1]) if enabled else None
        self.i_prev = i


class StorageEstimator:
    """
    Link capacitance as the energy loop sees it: C d(sum of V_half^2 / 2)/dt = net power - power into the bus capacitors.
    Both sides pass the same low-pass and high-pass, so steady losses drop out.
    """

    def __init__(self, P: AttrDict, dt: float):
        self.P, self.dt = P, float(dt)
        pb = P.hw.pebb
        self.C_nom = float(pb.C_half)
        self.C = self.C_nom
        self.C_bus = 0.5 * 3 * P.grid.N_inst * pb.C_dc + P.bus.C_bus_ext      # pole capacitors in series, whole bus
        self.k = 1.0
        self.valid = False
        self.t_on = 0.0
        self.see = self.sep = 0.0
        self.ef = self.pf = self.eh = self.ph = 0.0

    def step(self, p_net: float, half_v2: float, v_bus: float, enabled: bool) -> None:
        """half_v2: sum of V_half^2 / 2 over all half links in service."""
        c, dt, (t1, t2) = self.P.ctl.est, self.dt, self.P.ctl.est.tau_c
        e = half_v2 + 0.5 * v_bus * v_bus * self.C_bus / self.C_nom
        self.t_on = self.t_on + dt if enabled else 0.0
        if self.t_on < c.t_wait_c:                                # let a sag or start-up settle first
            self.ef, self.pf, self.eh, self.ph = e, p_net, 0.0, p_net
            return
        de = (e - self.ef) / t1
        self.ef += dt * de
        self.pf += dt / t1 * (p_net - self.pf)
        self.eh += dt / t2 * (de - self.eh)
        self.ph += dt / t2 * (self.pf - self.ph)
        x, y = de - self.eh, self.pf - self.ph
        x_min = c.dP_min_c * self.P.sys.P_rated / self.C_nom      # only real transients count
        if abs(x) > x_min:
            g = 1.0 - dt / c.t_mem_c
            self.see = g * self.see + x * x * dt
            self.sep = g * self.sep + x * y * dt
            if self.see > 4.0e-3 * x_min * x_min:
                C = self.sep / self.see
                if c.rng_c[0] * self.C_nom < C < c.rng_c[1] * self.C_nom:
                    self.C, self.valid = C, True
        if self.valid and c.gains_en:
            goal = min(max(self.C / self.C_nom, c.k_c_min), c.k_c_max)
            self.k += min(max(goal - self.k, -c.k_slew * dt), c.k_slew * dt)


class TankEstimator:
    """
    Two resonant tanks per module, arrays of shape (Np, 2).

    R: slope of V_half/n cos(phi) - V_pole cos(psi), the voltages in phase with the tank current, against the DC output current
    (ohm, 400 V side). The switching frequency is a second variable of the fit, so its effect on the gain need not be known.
    f_res: V1 sin(-phi) - V2 sin(psi) = X |I|, with phi the angle of the tank current against the primary bridge and psi that of
    the secondary bridge against the current; X gives the resonance.
    """

    def __init__(self, P: AttrDict, Np: int):
        pb, c = P.hw.pebb, P.ctl.est
        self.P, self.Np = P, Np
        self.f_nom = float(pb.f_r)
        self.T_win = 1.0 / float(P.grid.f_nom)
        self.R_nom = float(pb.R_out)
        self.fit_r, self.fit_x = PlaneFit(2 * Np, c.n_mem_t, c.n_mem_t2, c.df_mem_t), LineFit(2 * Np, c.n_mem_t)
        self.R = np.full((Np, 2), self.R_nom)
        self.R_valid = np.zeros((Np, 2), dtype=bool)
        self.f_res = np.full((Np, 2), self.f_nom)
        self.f_rel = np.ones(Np)                             # one frequency per module: mean of its two tanks
        self.T_model = np.full((Np, 2), float(P.test.init.T_0))
        self.T_res = self.T_model.copy()
        self.n_hot, self.n_drift = np.zeros((Np, 2), dtype=int), np.zeros((Np, 2), dtype=int)
        self.alarm_r, self.alarm_f = np.zeros(Np, dtype=bool), np.zeros(Np, dtype=bool)
        self.I_last = np.zeros((Np, 2))
        self.t_acc, self.n = 0.0, 0
        self.acc = np.zeros((6, Np, 2))

    def step(self, V_half: np.ndarray, V_pole: np.ndarray, I_dc: np.ndarray, phi: np.ndarray, psi: np.ndarray, T_j: np.ndarray,
             T_cool: float, on: np.ndarray, f_now: np.ndarray, dt: float) -> None:
        """
        f_now: switching frequency in use over nominal. Over-current protection raises it at the crest of the power
        pulsation; the known effect on the reactance is taken out here, sample by sample.
        """
        pb0, w0 = self.P.hw.pebb, 2.0 * math.pi * self.f_nom
        y_r = V_half * np.cos(phi) / pb0.n_llc - V_pole * np.cos(psi)
        i1 = 0.5 * math.pi * I_dc / pb0.n_llc
        q = (self.f_res / self.f_nom) ** 2
        react = lambda f: w0 * pb0.L_r * (f - q / f)
        y_x = -4.0 / math.pi * (V_half * np.sin(phi) + pb0.n_llc * V_pole * np.sin(psi)) - (react(f_now[:, None]) - react(self.f_rel[:, None])) * i1
        use = I_dc > 1.0                                     # the rectifier conducts: only then do the equations hold
        self.acc += np.stack([y_r * I_dc, y_x * I_dc, I_dc, use, I_dc ** 2, np.broadcast_to(f_now[:, None], I_dc.shape) * I_dc]) * use
        self.n += 1
        self.t_acc += dt
        if self.t_acc < self.T_win - 0.5 * dt:
            return
        n_use = np.maximum(self.acc[3], 1.0)
        I = self.acc[2] / n_use
        # Samples are weighted with the current, so moments when the rectifier hardly conducts do not count
        y_r, y_x, I_w, f_w = self.acc[[0, 1, 4, 5]] / np.maximum(self.acc[2], 1.0)
        I_sq = self.acc[4] / self.n
        full = self.acc[3] > 0.3 * self.n
        self.acc[:] = 0.0
        self.n, self.t_acc = 0, 0.0
        pb, c, shape = self.P.hw.pebb, self.P.ctl.est, self.R.shape
        I_rated = 0.5 * pb.P_pebb_rated / self.P.bus.V_pole_nom
        ok = on[:, None] & full & (I > c.I_min_t * I_rated) & (np.abs(I - self.I_last) < c.dI_max_t * I_rated)
        self.I_last = I
        s_min = (c.dI_min_t * I_rated) ** 2                  # the current has varied by this much (rms)

        # Resistance. A line needs points that lie on it: with switching ripple a few of them can give any slope
        # Not while over-current protection raises the frequency at the crest: gain and current then move together
        ok_r = ok & (np.abs(f_w - self.f_rel[:, None]) < c.df_max_t)
        self.fit_r.add(I_w.ravel(), f_w.ravel(), y_r.ravel(), ok_r.ravel())
        r, err, sxx = (q.reshape(shape) for q in self.fit_r.solve())
        w = self.fit_r.w.reshape(shape)
        good = ok_r & (w > c.n_min_t) & (sxx > s_min * w) & (r > c.rng_r[0] * self.R_nom) & (r < c.rng_r[1] * self.R_nom) & (err < c.r_err_max * self.R_nom)
        self.R = np.where(good, r, self.R)
        self.R_valid |= good

        # Reactance at the switching frequency, then the resonance. Primary fundamental quantities
        I1 = 0.5 * math.pi * I_w / pb.n_llc
        self.fit_x.add(I1.ravel().astype(complex), y_x.ravel().astype(complex), ok.ravel())
        good = ok & (self.fit_x.w.reshape(shape) > c.n_min_t) & (self.fit_x.sxx.reshape(shape)
                                                         > (0.5 * math.pi / pb.n_llc) ** 2 * s_min * self.fit_x.w.reshape(shape))
        good &= self.fit_x.slope_error.reshape(shape) < 4.0 * math.pi * self.f_nom * pb.L_r * c.f_err_max
        X = self.fit_x.slope.real.reshape(shape)
        f_s = self.f_rel[:, None] * self.f_nom
        f_r = f_s * np.sqrt(np.clip(1.0 - X / (2.0 * math.pi * f_s * pb.L_r), 0.5, 1.5))
        self.f_res = np.where(good, self.f_res + c.k_f * (f_r - self.f_res), self.f_res)
        if c.trim_en:
            goal = np.clip(self.f_res.mean(axis=1) / self.f_nom, 1.0 - c.f_trim_max, 1.0 + c.f_trim_max)
            d = np.clip(c.k_f * (goal - self.f_rel), -c.f_trim_slew * self.T_win, c.f_trim_slew * self.T_win)
            self.f_rel = self.f_rel + d
            # The reactance moves with the frequency: carry the old points over
            dX = np.repeat(4.0 * math.pi * pb.L_r * d * self.f_nom, 2)
            self.fit_x.tilt(dX)

        # Winding temperature two ways: heat balance, and what the resistance says
        P_mft = pb.w_R_mft * self.R_nom * I_sq + (pb.w_R_mft * pb.P_mag_nom + 0.5 * pb.P_core_nom) * on[:, None]
        self.T_model += self.T_win / pb.tau_mft * (pb.R_th_mft * P_mft - (self.T_model - T_cool))
        r_mos = (1.0 - pb.w_R_mft) * (1.0 + pb.alpha_mos * (T_j - pb.T_R_ref))
        T_res = pb.T_R_ref + ((self.R / self.R_nom - r_mos) / pb.w_R_mft - 1.0) / pb.alpha_cu
        self.T_res = np.where(self.R_valid, self.T_res + c.k_T * (np.clip(T_res, -20.0, 300.0) - self.T_res), self.T_model)

        self.n_hot = np.where(self.R_valid & (self.T_res - self.T_model > c.dT_alarm), self.n_hot + 1, 0)
        self.n_drift = np.where(np.abs(self.f_res / self.f_nom - 1.0) > c.drift_alarm, self.n_drift + 1, 0)
        self.alarm_r = np.any(self.n_hot > c.n_hot, axis=1)
        self.alarm_f = np.any(self.n_drift > c.n_drift, axis=1)


class PrechargeCapEstimator:
    """A string's modules share one current: C = charge / voltage rise (F, whole link of each module)."""

    def __init__(self, P: AttrDict, Np: int):
        self.dV_min = float(P.ctl.est.dV_min_pre)
        self.C = np.zeros(Np)                                # 0 until the first pre-charge
        self.Ng = Np // 3
        self.on = False

    def step(self, i_abc: np.ndarray, V_link: np.ndarray, precharging: bool, dt: float) -> None:
        if precharging and not self.on:
            self.q, self.v0 = np.zeros(3), V_link.copy()
        elif precharging:
            self.q += np.abs(i_abc) * dt
        elif self.on:
            dv = V_link - self.v0
            self.C = np.where(dv > self.dV_min, np.repeat(self.q, self.Ng) / np.maximum(dv, 1.0), self.C)
        self.on = precharging


def status(grid: GridImpedanceEstimator, reactor: ReactorEstimator, storage: StorageEstimator, tank: TankEstimator,
           pre: PrechargeCapEstimator) -> Dict[str, Any]:
    """Values for the diagnostics dictionary."""
    return {
        "L_s_est_mH": reactor.L * 1e3, "k_l": reactor.k, "L_s_valid": reactor.valid,
        "C_eq_est_mF": storage.C * 1e3, "k_c": storage.k, "C_eq_valid": storage.valid,
        "f_res_kHz": tank.f_res * 1e-3, "f_trim": tank.f_rel, "R_dcx_mOhm": tank.R * 1e3, "R_dcx_valid": tank.R_valid,
        "T_mft_model": tank.T_model, "T_mft_res": tank.T_res, "mft_alarm_r": tank.alarm_r, "mft_alarm_f": tank.alarm_f,
        "C_link_est_mF": pre.C * 1e3,
    }
