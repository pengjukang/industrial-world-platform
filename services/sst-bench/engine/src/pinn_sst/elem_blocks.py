"""
Discrete Elementary Building Blocks (`lib_src/elem/el_*.m`) for the SST Plant and Controller.
Implements exact vectorized NumPy/PyTorch difference equations matching the Simulink library:
  - Clarke / Inverse Clarke (amplitude-invariant with zero-sequence)
  - Park / Inverse Park (+th and -th frames)
  - DDSRF decoupling network (`el_ddsrf.m`)
  - Tustin pre-warped resonator / notch coefficient generator (`el_prwarp.m`, `el_notch_coef.m`)
  - Direct-Form II Transposed Biquad with reset & hold (`el_biquad.m`, `el_biquad_r.m`)
  - Back-calculation / Clamped PI with anti-windup (`el_pi_aw.m`)
  - Exact ZOH first-order lag (`el_lag_zoh.m`)
  - Windowed moving average (`el_movavg.m`)
  - On-delay timer (`el_timer_on.m`)
  - Hysteresis relay (`el_hyst.m`)
"""

from __future__ import annotations
import math
from typing import Tuple, Union
import numpy as np


# Amplitude-invariant Clarke / inverse Clarke matrices (el_clarke.m, el_iclarke.m)
CLARKE_M = (2.0 / 3.0) * np.array([
    [1.0, -0.5, -0.5],
    [0.0, math.sqrt(3.0) / 2.0, -math.sqrt(3.0) / 2.0],
    [0.5, 0.5, 0.5],
], dtype=np.float64)

ICLARKE_M = np.array([
    [1.0, 0.0, 1.0],
    [-0.5, math.sqrt(3.0) / 2.0, 1.0],
    [-0.5, -math.sqrt(3.0) / 2.0, 1.0],
], dtype=np.float64)


def clarke(abc: np.ndarray) -> np.ndarray:
    """abc (3,) -> alpha_beta_0 (3,)."""
    return CLARKE_M @ abc


def iclarke(ab0: np.ndarray) -> np.ndarray:
    """alpha_beta_0 (3,) -> abc (3,)."""
    return ICLARKE_M @ ab0


def park(ab: np.ndarray, sin_th: float, cos_th: float) -> np.ndarray:
    """
    el_park.m:
      d =  a * cos(th) + b * sin(th)
      q = -a * sin(th) + b * cos(th)
    """
    a, b = float(ab[0]), float(ab[1])
    return np.array([a * cos_th + b * sin_th, -a * sin_th + b * cos_th], dtype=np.float64)


def ipark(dq: np.ndarray, sin_th: float, cos_th: float) -> np.ndarray:
    """
    el_ipark.m:
      a = d * cos(th) - q * sin(th)
      b = d * sin(th) + q * cos(th)
    """
    d, q = float(dq[0]), float(dq[1])
    return np.array([d * cos_th - q * sin_th, d * sin_th + q * cos_th], dtype=np.float64)


def prwarp_coefs(w0: float, n2: float, n1: float, n0: float, d1: float, d0: float, h: float) -> np.ndarray:
    """
    el_prwarp.m: Tustin pre-warped at w0 for (n2 s^2 + n1 s + n0) / (s^2 + d1 s + d0).
    Returns [b0, b1, b2, a1, a2] for Direct-Form II Transposed biquad.
    """
    w = max(float(w0), 1.0)
    half_wh = min(max(0.5 * w * h, 1e-6), 1.5)
    K = w / math.tan(half_wh)
    K2 = K * K
    D = K2 + d1 * K + d0
    b0 = (n2 * K2 + n1 * K + n0) / D
    b1 = 2.0 * (n0 - n2 * K2) / D
    b2 = (n2 * K2 - n1 * K + n0) / D
    a1 = 2.0 * (d0 - K2) / D
    a2 = (K2 - d1 * K + d0) / D
    return np.array([b0, b1, b2, a1, a2], dtype=np.float64)


def notch_coefs(w0: float, bw_hz: float, depth: float, h: float) -> np.ndarray:
    """
    el_notch_coef.m: Tustin pre-warped notch at w0 with bandwidth bw_hz and residual depth.
    """
    w = max(float(w0), 1.0)
    half_wh = min(max(0.5 * w * h, 1e-6), 1.5)
    K = w / math.tan(half_wh)
    K2 = K * K
    w2 = w * w
    bwr = 2.0 * math.pi * bw_hz
    D = K2 + bwr * K + w2
    b0 = (K2 + depth * bwr * K + w2) / D
    b1 = 2.0 * (w2 - K2) / D
    b2 = (K2 - depth * bwr * K + w2) / D
    a1 = 2.0 * (w2 - K2) / D
    a2 = (K2 - bwr * K + w2) / D
    return np.array([b0, b1, b2, a1, a2], dtype=np.float64)


class BiquadFilter:
    """
    el_biquad.m / el_biquad_r.m: Direct-Form II Transposed second-order section
    supporting scalar or vector channels, reset (rst), and state hold (hold).
      y[k]  = b0 * u[k] + s1[k-1]
      s1[k] = b1 * u[k] - a1 * y[k] + s2[k-1]
      s2[k] = b2 * u[k] - a2 * y[k]
    """
    def __init__(self, shape: Union[int, Tuple[int, ...]] = (), s0: float = 0.0):
        self.shape = (shape,) if isinstance(shape, int) else shape
        self.s1 = np.full(self.shape, s0, dtype=np.float64)
        self.s2 = np.full(self.shape, s0, dtype=np.float64)

    def reset(self, s0: float = 0.0) -> None:
        self.s1.fill(s0)
        self.s2.fill(s0)

    def step(self, u: np.ndarray, c: np.ndarray, rst: bool = False, hold: bool = False) -> np.ndarray:
        if rst:
            self.s1.fill(0.0)
            self.s2.fill(0.0)
            return np.zeros(self.shape, dtype=np.float64)
        b0, b1, b2, a1, a2 = c[0], c[1], c[2], c[3], c[4]
        u_arr = np.asarray(u, dtype=np.float64)
        y = b0 * u_arr + self.s1
        if not hold:
            s1_next = b1 * u_arr - a1 * y + self.s2
            s2_next = b2 * u_arr - a2 * y
            self.s1 = s1_next
            self.s2 = s2_next
        return y


class LagZOH:
    """
    el_lag_zoh.m: Exact zero-order-hold first-order low-pass filter:
      y[k] = a * y[k-1] + (1 - a) * u[k-1]   or   y[k] = a * y[k-1] + (1 - a) * u[k]
      Wait: let's match el_lag_zoh.m where y is the state (no feedthrough) or standard ZOH update:
      In Simulink el_lag_zoh: y_out = state x[k], x[k+1] = a*x[k] + (1-a)*u[k], where a = exp(-h/tau).
    """
    def __init__(self, h: float, tau: float, y0: Union[float, np.ndarray] = 0.0):
        self.h = float(h)
        self.tau = max(float(tau), 1e-9)
        self.a = math.exp(-self.h / self.tau)
        self.b = 1.0 - self.a
        self.x = np.array(y0, dtype=np.float64, copy=True)

    def step(self, u: Union[float, np.ndarray]) -> np.ndarray:
        y = self.x.copy() if isinstance(self.x, np.ndarray) else float(self.x)
        self.x = self.a * self.x + self.b * np.asarray(u, dtype=np.float64)
        return y


class DDSRFDecoupler:
    """
    el_ddsrf.m: Decoupled Double Synchronous Reference Frame network.
    Cross-cancels 2*w1 oscillation between positive and negative synchronous frames
    and low-passes at w_f = w1 / sqrt(2) (tau = sqrt(2) / w1).
    """
    def __init__(self, h: float, tau: float, x0p: Tuple[float, float] = (1.0, 0.0), x0n: Tuple[float, float] = (0.0, 0.0)):
        self.lag_p = LagZOH(h, tau, np.array(x0p, dtype=np.float64))
        self.lag_n = LagZOH(h, tau, np.array(x0n, dtype=np.float64))

    def step(
        self, vdq_p_raw: np.ndarray, vdq_n_raw: np.ndarray, sin_2th: float, cos_2th: float
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """
        Returns (vdq_p_decoupled, vdq_n_decoupled, fp_filtered, fn_filtered).
        """
        fp = self.lag_p.x.copy()
        fn = self.lag_n.x.copy()
        # Rotate fn by +2*th to subtract from vdq_p_raw; rotate fp by -2*th to subtract from vdq_n_raw
        # Park(+2th) on fn: [fn_d cos2th + fn_q sin2th, -fn_d sin2th + fn_q cos2th]
        rot_fn = np.array([
            fn[0] * cos_2th + fn[1] * sin_2th,
            -fn[0] * sin_2th + fn[1] * cos_2th,
        ], dtype=np.float64)
        rot_fp = np.array([
            fp[0] * cos_2th - fp[1] * sin_2th,
            fp[0] * sin_2th + fp[1] * cos_2th,
        ], dtype=np.float64)

        vdq_p = vdq_p_raw - rot_fn
        vdq_n = vdq_n_raw - rot_fp

        self.lag_p.step(vdq_p)
        self.lag_n.step(vdq_n)
        return vdq_p, vdq_n, fp, fn


class PIAntiWindup:
    """
    el_pi_aw.m: Discrete PI controller with dynamic output & integrator clamping and reset:
      x_cand = x[k-1] + h * Ki * e[k]
      x[k]   = clip(x_cand, lo, hi)
      y[k]   = clip(Kp * e[k] + x[k], lo, hi)
    """
    def __init__(self, h: float, x0: Union[float, np.ndarray] = 0.0):
        self.h = float(h)
        self.x = np.array(x0, dtype=np.float64, copy=True)

    def step(
        self,
        e: Union[float, np.ndarray],
        Kp: Union[float, np.ndarray],
        Ki: Union[float, np.ndarray],
        lo: Union[float, np.ndarray],
        hi: Union[float, np.ndarray],
        rst: Union[bool, np.ndarray] = False,
        x_rst: Union[float, np.ndarray] = 0.0,
    ) -> np.ndarray:
        e_a = np.asarray(e, dtype=np.float64)
        Kp_a = np.asarray(Kp, dtype=np.float64)
        Ki_a = np.asarray(Ki, dtype=np.float64)
        lo_a = np.asarray(lo, dtype=np.float64)
        hi_a = np.asarray(hi, dtype=np.float64)
        hi_safe = np.maximum(lo_a, hi_a)

        x_next = np.clip(self.x + self.h * Ki_a * e_a, lo_a, hi_safe)
        if np.any(rst):
            x_next = np.where(rst, x_rst, x_next)
        self.x = x_next
        y = np.clip(Kp_a * e_a + self.x, lo_a, hi_safe)
        return y


class MovingAverage:
    """
    el_movavg.m: Exact N-sample circular-buffer moving average.
    """
    def __init__(self, N: int, shape: Union[int, Tuple[int, ...]] = (), y0: float = 0.0):
        self.N = max(1, int(N))
        self.shape = (shape,) if isinstance(shape, int) else shape
        self.buf = np.full((self.N,) + self.shape, y0, dtype=np.float64)
        self.sum = np.full(self.shape, y0 * self.N, dtype=np.float64)
        self.ptr = 0

    def reset(self, y0: float = 0.0) -> None:
        self.buf.fill(y0)
        self.sum.fill(y0 * self.N)
        self.ptr = 0

    def step(self, u: Union[float, np.ndarray]) -> np.ndarray:
        u_a = np.asarray(u, dtype=np.float64)
        old = self.buf[self.ptr].copy()  # a view would be overwritten on the next line
        self.buf[self.ptr] = u_a
        self.sum = self.sum + u_a - old
        self.ptr = (self.ptr + 1) % self.N
        return self.sum / self.N


class OnDelayTimer:
    """
    el_timer_on.m: Qualification timer that outputs True once input stays True for T seconds.
    """
    def __init__(self, T: float, h: float, shape: Union[int, Tuple[int, ...]] = (), init_expired: bool = False):
        self.n_ticks = max(1, round(float(T) / float(h)))
        self.shape = (shape,) if isinstance(shape, int) else shape
        self.cnt = np.full(self.shape, self.n_ticks if init_expired else 0, dtype=np.int32)

    def step(self, u: Union[bool, np.ndarray]) -> np.ndarray:
        u_b = np.asarray(u, dtype=bool)
        self.cnt = np.where(u_b, np.minimum(self.cnt + 1, self.n_ticks), 0)
        return self.cnt >= self.n_ticks
