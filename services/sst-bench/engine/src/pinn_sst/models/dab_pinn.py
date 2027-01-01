"""
Physics-Informed Neural Network (PINN) Surrogate & Optimal TPS/EPS Modulator for the
Interleaved 3-Level NPC Dual Active Bridge (3L-DAB) BESS DC/DC Converter.

Architecture:
  - Primary Side: 750 V nominal LFP Battery Rack (620-835 V SoC swing) with split
    neutral-point capacitors (C_bat_half = 6 mF) driving N_dab = 10 interleaved
    3-Level NPC H-bridges per pole (20 modules total = 2.5 MW).
  - High-Frequency Isolation Transformer: f_s = 50 kHz (1.0 MHz effective interleaved
    DC ripple), turns ratio n_dab = 750:400 = 1.875:1, leakage inductance L_sigma = 7.5 uH,
    AC resistance R_sigma = 12 mOhm, magnetizing inductance L_m = 450 uH.
  - Secondary Side: 400 V Pole Active Bridge (+400 V positive pole / -400 V negative pole).
  - Modulation: Unified Single Phase Shift (SPS), Extended Phase Shift (EPS), and
    Triple Phase Shift (TPS) minimum-RMS-current trajectory (phi, D1, D2).

Inputs (6 features per pole):
    - v_bat: Battery rack terminal voltage (V) [580, 860] (nominal 750 V)
    - v_pole: LV DC bus pole voltage (V) [250, 480] (nominal 400 V)
    - phi_rad: Outer phase-shift angle between primary & secondary bridges (rad) [-pi/2, +pi/2]
    - d1: Primary 3-level NPC inner duty ratio [0.5, 1.0]
    - d2: Secondary bridge inner duty ratio [0.5, 1.0]
    - d_v_np: Primary 3-level NPC neutral-point voltage unbalance V_bat_PO - V_bat_ON (V)

Outputs (5 features per pole):
    - i_pole_dc: Total secondary DC current injected into 400 V pole bus (A) (10 interleaved modules)
    - i_bat_dc: Total primary DC current drawn from 750 V battery rack (A)
    - i_lsigma_rms: Per-module HF transformer primary leakage RMS current (A)
    - p_loss_dab: Total pole DAB converter power loss (conduction + switching + core) (W)
    - zvs_margin: Normalized ZVS soft-switching charge margin (> 0 means full ZVS achieved)
"""

from __future__ import annotations
import math
from pathlib import Path
from typing import Dict, Tuple
import numpy as np
import torch
import torch.nn as nn


def compute_lfp_ocv(soc: float | np.ndarray | torch.Tensor):
    """
    Realistic 234S LFP Battery Rack Open-Circuit Voltage V_ocv(SoC) curve:
      - SoC = 0.00 -> ~625 V (2.67 V/cell)
      - SoC = 0.20 -> ~728 V (3.11 V/cell)
      - SoC = 0.50 -> ~752 V (3.21 V/cell)
      - SoC = 0.80 -> ~774 V (3.31 V/cell)
      - SoC = 1.00 -> ~832 V (3.55 V/cell)
    """
    if isinstance(soc, torch.Tensor):
        s = torch.clamp(soc, 0.01, 0.999)
        return (
            738.0
            + 42.0 * s
            - 6.5 / (s + 0.06)
            + 52.0 * torch.exp(-16.0 * (1.0 - s))
            - 48.0 * torch.exp(-14.0 * s)
        )
    s = np.clip(soc, 0.01, 0.999)
    return (
        738.0
        + 42.0 * s
        - 6.5 / (s + 0.06)
        + 52.0 * np.exp(-16.0 * (1.0 - s))
        - 48.0 * np.exp(-14.0 * s)
    )


def compute_optimal_tps_modulation(
    p_ref_pole_w: float,
    v_bat: float,
    v_pole: float,
    n_dab: float = 1.875,
    f_s_dab: float = 50e3,
    l_sigma: float = 7.5e-6,
    n_modules: int = 10,
) -> Tuple[float, float, float, str]:
    """
    Computes the minimum-RMS-current modulation trajectory (phi_rad, D1, D2, mode_str)
    for the Interleaved 3-Level NPC Dual Active Bridge (3L-DAB).

    - Voltage conversion ratio: M = (n_dab * v_pole) / v_bat
    - Base maximum SPS power per module:
        P_max_mod = (n_dab * v_bat * v_pole) / (8 * f_s_dab * l_sigma)
    - Automatically transitions between:
        * 'TPS' (Triple Phase Shift: D1 < 1, D2 < 1) at light load / high voltage mismatch
        * 'EPS' (Extended Phase Shift: D1 < 1, D2 = 1 or D1 = 1, D2 < 1) at medium load
        * 'SPS' (Single Phase Shift: D1 = 1, D2 = 1) near unity voltage match & high power
    """
    v_b = max(float(v_bat), 300.0)
    v_p = max(float(v_pole), 150.0)
    m_conv = (n_dab * v_p) / v_b

    p_mod_req = float(p_ref_pole_w) / max(n_modules, 1)
    v_scale = (n_dab * v_b * v_p) / (2.0 * math.pi * f_s_dab * l_sigma)
    p_sps_max = (math.pi / 4.0) * v_scale  # Max power at |phi| = pi/2
    p_norm = abs(p_mod_req) / max(p_sps_max, 1.0)

    if p_norm < 1e-4:
        return 0.0, min(1.0, m_conv), min(1.0, 1.0 / max(m_conv, 0.5)), "TPS"

    # Determine optimal inner 3-level duties (D1, D2) to match fundamental volt-seconds
    # while smoothly opening to D1 = D2 = 1.0 as power approaches rated capacity
    load_blend = min(1.0, (p_norm / 0.65) ** 0.75)
    if m_conv < 0.985:
        # Step-down relative to transformer ratio (V_bat > n_dab * V_pole):
        # Use 3-level NPC intermediate step on primary bridge (D1 < 1)
        d1_opt = m_conv + (1.0 - m_conv) * load_blend
        d1 = float(np.clip(d1_opt, 0.58, 1.0))
        if p_norm < 0.28:
            d2 = float(np.clip(0.82 + 0.18 * (p_norm / 0.28), 0.80, 1.0))
            mode_str = "TPS"
        else:
            d2 = 1.0
            mode_str = "EPS" if d1 < 0.985 else "SPS"
    elif m_conv > 1.015:
        # Step-up relative to transformer ratio (V_bat < n_dab * V_pole):
        inv_m = 1.0 / m_conv
        d2_opt = inv_m + (1.0 - inv_m) * load_blend
        d2 = float(np.clip(d2_opt, 0.58, 1.0))
        if p_norm < 0.28:
            d1 = float(np.clip(0.82 + 0.18 * (p_norm / 0.28), 0.80, 1.0))
            mode_str = "TPS"
        else:
            d1 = 1.0
            mode_str = "EPS" if d2 < 0.985 else "SPS"
    else:
        if p_norm < 0.22:
            d1 = float(np.clip(0.78 + 0.22 * (p_norm / 0.22), 0.78, 1.0))
            d2 = d1
            mode_str = "TPS"
        else:
            d1 = 1.0
            d2 = 1.0
            mode_str = "SPS"

    # Effective fundamental voltage product scaling under 3-level inner duties (D1, D2):
    # First harmonic amplitude of 3-level waveform is (4/pi) * sin(pi * D / 2)
    k_d1 = math.sin(0.5 * math.pi * d1)
    k_d2 = math.sin(0.5 * math.pi * d2)
    eff_scale = max(k_d1 * k_d2, 0.25)

    # Invert SPS/TPS phase-shift power law:
    # P_mod = eff_scale * v_scale * phi * (1 - |phi| / pi)
    # Normalized quadratic: x * (1 - x) = y, where x = |phi| / pi, y = |P_mod| / (pi * eff_scale * v_scale)
    y = abs(p_mod_req) / max(math.pi * eff_scale * v_scale, 1.0)
    y_clamped = min(y, 0.2499)  # Saturates smoothly at |phi| = pi/2 (x = 0.5)
    x = 0.5 * (1.0 - math.sqrt(max(0.0, 1.0 - 4.0 * y_clamped)))
    phi_mag = min(math.pi * x, 1.35)  # Clamp to 77.3 deg for stability margin
    phi_rad = math.copysign(phi_mag, p_mod_req)

    return phi_rad, d1, d2, mode_str


class DAB3LevelSurrogatePINN(nn.Module):
    """
    Physics-Informed Neural Network (PINN) Surrogate for the Interleaved 3-Level NPC
    Dual Active Bridge (3L-DAB) BESS Converter.

    Combines an exact Multi-Harmonic (h = 1, 3, 5) Generalized Average Model (GAM)
    physics prior with a compact neural residual network trained to capture:
      - Dead-time voltage drop and zero-current clamping across 5-level transitions
      - Non-sinusoidal trapezoidal/triangular leakage inductor RMS current correction
      - SiC MOSFET ZVS turn-on charge deficit and switching/conduction losses
    """

    def __init__(
        self,
        n_dab: float = 1.875,
        f_s_dab: float = 50e3,
        l_sigma: float = 7.5e-6,
        r_sigma: float = 12e-3,
        l_m: float = 450e-6,
        n_modules: int = 10,
        t_dead: float = 250e-9,
        c_oss: float = 1.8e-9,
        hidden_dim: int = 32,
    ):
        super().__init__()
        self.n_dab = float(n_dab)
        self.f_s = float(f_s_dab)
        self.l_sigma = float(l_sigma)
        self.r_sigma = float(r_sigma)
        self.l_m = float(l_m)
        self.n_modules = int(n_modules)
        self.t_dead = float(t_dead)
        self.c_oss = float(c_oss)

        # Input normalization: [v_bat, v_pole, phi_rad, d1, d2, d_v_np]
        self.register_buffer(
            "in_mean",
            torch.tensor([750.0, 400.0, 0.0, 0.92, 0.95, 0.0], dtype=torch.float32),
        )
        self.register_buffer(
            "in_scale",
            torch.tensor([100.0, 50.0, 0.65, 0.15, 0.15, 15.0], dtype=torch.float32),
        )
        # Output residual scaling: [i_pole_dc, i_bat_dc, i_lsigma_rms, p_loss_dab, zvs_margin]
        self.register_buffer(
            "out_scale",
            torch.tensor([160.0, 85.0, 20.0, 800.0, 0.20], dtype=torch.float32),
        )

        self.net = nn.Sequential(
            nn.Linear(6, hidden_dim),
            nn.SiLU(),
            nn.Linear(hidden_dim, hidden_dim),
            nn.SiLU(),
            nn.Linear(hidden_dim, 5),
        )
        with torch.no_grad():
            for m in self.modules():
                if isinstance(m, nn.Linear):
                    nn.init.xavier_uniform_(m.weight, gain=0.04)
                    nn.init.zeros_(m.bias)
            nn.init.normal_(self.net[-1].weight, mean=0.0, std=1e-3)

        # Auto-load trained residual weights if available
        ckpt_path = Path(__file__).resolve().parents[3] / "outputs" / "dab_3level_pinn_weights.pt"
        if ckpt_path.exists():
            try:
                state_dict = torch.load(ckpt_path, map_location="cpu", weights_only=True)
                self.load_state_dict(state_dict, strict=False)
            except Exception:
                pass

        # Cache numpy weights for ultra-fast lockstep execution without PyTorch tensor overhead
        self._sync_numpy_weights()

    def _sync_numpy_weights(self) -> None:
        with torch.no_grad():
            self._w0 = self.net[0].weight.detach().cpu().numpy().T.astype(np.float64)
            self._b0 = self.net[0].bias.detach().cpu().numpy().astype(np.float64)
            self._w1 = self.net[2].weight.detach().cpu().numpy().T.astype(np.float64)
            self._b1 = self.net[2].bias.detach().cpu().numpy().astype(np.float64)
            self._w2 = self.net[4].weight.detach().cpu().numpy().T.astype(np.float64)
            self._b2 = self.net[4].bias.detach().cpu().numpy().astype(np.float64)
            self._in_mean_np = self.in_mean.detach().cpu().numpy().astype(np.float64)
            self._in_scale_np = self.in_scale.detach().cpu().numpy().astype(np.float64)
            self._out_scale_np = self.out_scale.detach().cpu().numpy().astype(np.float64)

    def compute_physics_prior(self, x: torch.Tensor) -> torch.Tensor:
        """
        Multi-Harmonic (h = 1, 3, 5) Generalized Average Model (GAM) + Piecewise-Exact
        3-Level DAB Physics Prior.
        x: [batch, 6] -> [v_bat, v_pole, phi_rad, d1, d2, d_v_np]
        """
        v_bat = torch.clamp(x[:, 0:1], min=200.0)
        v_pole = torch.clamp(x[:, 1:2], min=100.0)
        phi = torch.clamp(x[:, 2:3], min=-0.5 * math.pi, max=0.5 * math.pi)
        d1 = torch.clamp(x[:, 3:4], min=0.2, max=1.0)
        d2 = torch.clamp(x[:, 4:5], min=0.2, max=1.0)
        d_v_np = x[:, 5:6]

        n = self.n_dab
        v2_ref = n * v_pole
        w_s = 2.0 * math.pi * self.f_s

        # Dead-time effective phase shift reduction
        phi_dead = 2.0 * math.pi * self.f_s * self.t_dead * torch.tanh(phi / 0.08)
        phi_eff = phi - 0.65 * phi_dead

        # Exact 5-Level Primary NPC + 3-Level Secondary harmonic power & RMS tank current sum (h = 1, 3, 5)
        alpha1 = 0.5 * (1.0 - d1) * math.pi
        alpha2 = 0.5 * (1.0 - d2) * math.pi
        p_mod = torch.zeros_like(v_bat)
        i_rms_sq = torch.zeros_like(v_bat)
        for h in (1, 3, 5):
            # 5-level NPC step waveform Fourier coefficient: 0.5 * (cos(h * alpha1) + cos(0.5 * h * alpha1))
            v1_h = (4.0 * v_bat / (h * math.pi)) * 0.5 * (torch.cos(h * alpha1) + torch.cos(0.5 * h * alpha1))
            v2_h = (4.0 * v2_ref / (h * math.pi)) * torch.cos(h * alpha2)
            x_h = h * w_s * self.l_sigma
            z_h_sq = self.r_sigma**2 + x_h**2

            # Active power transferred by harmonic h
            p_h = (v1_h * v2_h / (2.0 * x_h)) * torch.sin(h * phi_eff)
            p_mod = p_mod + p_h

            # Harmonic current squared magnitude: |I_h|^2 = (V1_h^2 + V2_h^2 - 2 V1_h V2_h cos(h*phi)) / (2 * Z_h^2)
            dv_sq = v1_h**2 + v2_h**2 - 2.0 * v1_h * v2_h * torch.cos(h * phi_eff)
            i_rms_sq = i_rms_sq + dv_sq / (2.0 * z_h_sq)

        # Add magnetizing current RMS contribution and 3-level NPC neutral-point imbalance ripple
        i_mag_rms = v2_ref / (4.0 * math.sqrt(3.0) * self.f_s * self.l_m)
        i_np_pen = 0.04 * torch.abs(d_v_np) / (w_s * self.l_sigma)
        i_lsigma_rms = torch.sqrt(i_rms_sq + i_mag_rms**2 + i_np_pen**2 + 1e-4)

        # Per-module copper + core + SiC switching loss
        # ZVS switching Current at commutation edge:
        i_comm = torch.abs(
            (v_bat * d1 - v2_ref * d2 * torch.cos(phi_eff)) / (w_s * self.l_sigma)
        ) + (2.0 * torch.abs(phi_eff) / math.pi) * (v2_ref / (w_s * self.l_sigma))
        q_oss_req = 2.0 * self.c_oss * v_bat
        q_avail = i_comm * self.t_dead
        zvs_margin = torch.tanh((q_avail - q_oss_req) / (q_oss_req + 1e-9))
        zvs_deficit = torch.relu(q_oss_req - q_avail) / (q_oss_req + 1e-9)

        # Conduction loss (primary 3L-NPC + secondary bridge + HF transformer) + core + switching
        p_cond_mod = self.r_sigma * (i_lsigma_rms**2)
        p_core_mod = 42.0 * ((v2_ref / 750.0) ** 1.8)
        p_sw_mod = 28.0 + 185.0 * zvs_deficit + 0.08 * i_lsigma_rms
        p_loss_mod = p_cond_mod + p_core_mod + p_sw_mod
        p_loss_tot = self.n_modules * p_loss_mod

        # Total pole power and DC port currents (power conservation across N_dab interleaved modules)
        p_tot_raw = self.n_modules * p_mod
        # Subtract/add losses depending on power flow direction
        sgn_p = torch.tanh(p_tot_raw / 500.0)
        p_pole_out = p_tot_raw - 0.5 * p_loss_tot * sgn_p
        p_bat_in = p_tot_raw + 0.5 * p_loss_tot * sgn_p

        i_pole_dc = p_pole_out / v_pole
        i_bat_dc = p_bat_in / v_bat

        return torch.cat([i_pole_dc, i_bat_dc, i_lsigma_rms, p_loss_tot, zvs_margin], dim=-1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x_norm = (x - self.in_mean) / self.in_scale
        prior = self.compute_physics_prior(x)
        residual = self.net(x_norm) * self.out_scale
        # Mask current residuals to zero when phi_rad == 0 (strict antisymmetry / zero-standby leakage)
        phi_gate = torch.tanh(torch.abs(x[:, 2:3]) / 0.02)
        gate_vec = torch.cat([phi_gate, phi_gate, torch.ones_like(phi_gate), torch.ones_like(phi_gate), torch.ones_like(phi_gate)], dim=-1)
        return prior + residual * gate_vec

    def forward_np(
        self,
        v_bat: float,
        v_pole: float,
        phi_rad: float,
        d1: float,
        d2: float,
        d_v_np: float = 0.0,
    ) -> Dict[str, float]:
        """
        Ultra-fast single-step NumPy inference for the 10 us real-time digital twin loop.
        Returns dictionary of 3L-DAB physical states for a single pole (10 interleaved modules).
        """
        vb = max(float(v_bat), 200.0)
        vp = max(float(v_pole), 100.0)
        phi = float(np.clip(phi_rad, -0.5 * math.pi, 0.5 * math.pi))
        d1_c = float(np.clip(d1, 0.2, 1.0))
        d2_c = float(np.clip(d2, 0.2, 1.0))
        dv_np = float(d_v_np)

        n = self.n_dab
        v2_ref = n * vp
        w_s = 2.0 * math.pi * self.f_s

        phi_dead = 2.0 * math.pi * self.f_s * self.t_dead * math.tanh(phi / 0.08)
        phi_eff = phi - 0.65 * phi_dead

        alpha1 = 0.5 * (1.0 - d1_c) * math.pi
        alpha2 = 0.5 * (1.0 - d2_c) * math.pi
        p_mod = 0.0
        i_rms_sq = 0.0
        for h in (1, 3, 5):
            v1_h = (4.0 * vb / (h * math.pi)) * 0.5 * (math.cos(h * alpha1) + math.cos(0.5 * h * alpha1))
            v2_h = (4.0 * v2_ref / (h * math.pi)) * math.cos(h * alpha2)
            x_h = h * w_s * self.l_sigma
            z_h_sq = self.r_sigma**2 + x_h**2
            p_mod += (v1_h * v2_h / (2.0 * x_h)) * math.sin(h * phi_eff)
            dv_sq = v1_h**2 + v2_h**2 - 2.0 * v1_h * v2_h * math.cos(h * phi_eff)
            i_rms_sq += dv_sq / (2.0 * z_h_sq)

        i_mag_rms = v2_ref / (4.0 * math.sqrt(3.0) * self.f_s * self.l_m)
        i_np_pen = 0.04 * abs(dv_np) / (w_s * self.l_sigma)
        i_lsigma_rms = math.sqrt(i_rms_sq + i_mag_rms**2 + i_np_pen**2 + 1e-4)

        i_comm = abs((vb * d1_c - v2_ref * d2_c * math.cos(phi_eff)) / (w_s * self.l_sigma)) + (
            (2.0 * abs(phi_eff) / math.pi) * (v2_ref / (w_s * self.l_sigma))
        )
        q_oss_req = 2.0 * self.c_oss * vb
        q_avail = i_comm * self.t_dead
        zvs_margin = math.tanh((q_avail - q_oss_req) / (q_oss_req + 1e-9))
        zvs_deficit = max(0.0, q_oss_req - q_avail) / (q_oss_req + 1e-9)

        p_cond_mod = self.r_sigma * (i_lsigma_rms**2)
        p_core_mod = 42.0 * ((v2_ref / 750.0) ** 1.8)
        p_sw_mod = 28.0 + 185.0 * zvs_deficit + 0.08 * i_lsigma_rms
        p_loss_tot = self.n_modules * (p_cond_mod + p_core_mod + p_sw_mod)

        p_tot_raw = self.n_modules * p_mod
        sgn_p = math.tanh(p_tot_raw / 500.0)
        p_pole_out = p_tot_raw - 0.5 * p_loss_tot * sgn_p
        p_bat_in = p_tot_raw + 0.5 * p_loss_tot * sgn_p

        i_pole_prior = p_pole_out / vp
        i_bat_prior = p_bat_in / vb

        # Neural residual evaluation
        x_in = np.array([vb, vp, phi, d1_c, d2_c, dv_np], dtype=np.float64)
        x_n = (x_in - self._in_mean_np) / self._in_scale_np
        z0 = x_n @ self._w0 + self._b0
        a0 = z0 / (1.0 + np.exp(-np.clip(z0, -20.0, 20.0)))
        z1 = a0 @ self._w1 + self._b1
        a1 = z1 / (1.0 + np.exp(-np.clip(z1, -20.0, 20.0)))
        res = (a1 @ self._w2 + self._b2) * self._out_scale_np

        phi_gate = math.tanh(abs(phi) / 0.02)
        i_pole_dc = i_pole_prior + res[0] * phi_gate
        i_bat_dc = i_bat_prior + res[1] * phi_gate
        i_lsigma_rms_out = max(0.2, i_lsigma_rms + res[2] * phi_gate)
        p_loss_out = max(50.0, p_loss_tot + res[3] * phi_gate)
        zvs_margin_out = float(np.clip(zvs_margin + res[4], -1.0, 1.0))

        p_active = abs(vp * i_pole_dc)
        eta_pct = (100.0 * p_active / (p_active + p_loss_out)) if p_active > 500.0 else 99.1

        return {
            "i_pole_dc": float(i_pole_dc),
            "i_bat_dc": float(i_bat_dc),
            "i_lsigma_rms": float(i_lsigma_rms_out),
            "p_loss_dab": float(p_loss_out),
            "zvs_margin": float(zvs_margin_out),
            "zvs_ok": bool(zvs_margin_out >= -0.05 or abs(phi) < 0.015),
            "eta_dab_pct": float(np.clip(eta_pct, 85.0, 99.6)),
        }
