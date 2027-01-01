"""
Section 1.2: LLC Surrogate (Resonant DCX Pass-Through)
The LLC PINN replaces high-frequency (20 kHz) differential solvers with First
Harmonic Approximation (FHA) constraints, mapping fixed-duty square waves to
physical power transfer across dual 67.5 kW parallel CLLC tanks.

Inputs (4 features):
    - v_dc: Internal DC Link Voltage (V) [1000, 1800] (nominal 1490 V)
    - f_s: Switching Frequency (Hz) [15000, 35000] (nominal 20 kHz)
    - i_800v: Output Load Current per PEBB (A) [-250, 250] (nominal 168.75 A at 135 kW)
    - t_dead: Dead-time (s) [250e-9, 500e-9] (nominal 300 ns)

Outputs (4 features):
    - i_discharge: Discharging Current from 1490 V DC link (A)
    - v_sec: Secondary Output Voltage (V) (800 V bus / 400 V bipolar pole)
    - i_r: Resonant RMS Current per module (A)
    - t_j_llc: SiC Junction Temperature of LLC MOSFETs (deg C)
"""

import math
import torch
import torch.nn as nn
from ..config import PEBBHardwareParams


class LLCSurrogatePINN(nn.Module):
    """
    Physics-Informed Neural Network for the Dual 67.5 kW CLLC Resonant Converter (DCX)
    with Medium Frequency Transformer (n = 1.8625).
    Supports per-module resonant tank tolerances (Lr, Cr deviations) for Milestone 2.
    """

    def __init__(
        self,
        params: PEBBHardwareParams = PEBBHardwareParams(),
        hidden_dim: int = 64,
        num_layers: int = 3,
    ):
        super().__init__()
        self.params = params

        # Input normalization buffers: [v_dc, f_s, i_800v, t_dead]
        self.register_buffer(
            "in_mean",
            torch.tensor([1490.0, 20_000.0, 168.75, 300e-9], dtype=torch.float32),
        )
        self.register_buffer(
            "in_scale",
            torch.tensor([300.0, 5_000.0, 150.0, 100e-9], dtype=torch.float32),
        )

        # Output scaling buffers: [i_discharge, v_sec, i_r, t_j_llc]
        self.register_buffer(
            "out_scale",
            torch.tensor([100.0, 100.0, 120.0, 40.0], dtype=torch.float32),
        )

        layers = [nn.Linear(4, hidden_dim), nn.SiLU()]
        for _ in range(num_layers - 1):
            layers.extend([nn.Linear(hidden_dim, hidden_dim), nn.SiLU()])
        layers.append(nn.Linear(hidden_dim, 4))
        self.net = nn.Sequential(*layers)

        nn.init.normal_(self.net[-1].weight, mean=0.0, std=1e-3)
        nn.init.zeros_(self.net[-1].bias)

    def compute_fha_gain(
        self,
        f_s: torch.Tensor,
        i_800v: torch.Tensor,
        f_r_override: torch.Tensor | None = None,
    ) -> torch.Tensor:
        """
        First Harmonic Approximation (FHA) voltage conversion gain M(f_s)
        for the CLLC resonant tank.
        At f_s == f_r (20 kHz), M(f_r) = 1.0 (hardware-locked DCX mode).
        Above f_r, M(f_s) drops to choke short-circuit currents (PRT-03).
        """
        f_r = (
            torch.full_like(f_s, self.params.f_r_hz)
            if f_r_override is None
            else f_r_override.view_as(f_s)
        )
        f_n = torch.clamp(f_s / f_r, min=0.5, max=3.0)
        l_n = self.params.l_m_ratio  # Lm / Lr = 6.0

        # Characteristic impedance Z_0 = sqrt(L_r / C_r)
        z_0 = math.sqrt(self.params.l_r_h / self.params.c_r_f)
        # Equivalent AC resistance reflected to primary per tank (2 parallel tanks)
        n = self.params.mft_turns_ratio_n
        i_tank = torch.clamp(torch.abs(i_800v) / 2.0, min=5.0)
        r_load = self.params.v_bus_lv_nom / i_tank
        r_ac = (8.0 / (math.pi**2)) * (n**2) * r_load
        q_e = z_0 / torch.clamp(r_ac, min=0.5)

        real_part = 1.0 + (1.0 / l_n) * (1.0 - 1.0 / (f_n**2))
        imag_part = q_e * (f_n - 1.0 / f_n)
        m_gain = 1.0 / torch.sqrt(real_part**2 + imag_part**2 + 1e-8)
        return m_gain

    def compute_physics_prior(
        self,
        x: torch.Tensor,
        t_a: float = 35.0,
        f_r_override: torch.Tensor | None = None,
    ) -> torch.Tensor:
        """
        Analytical FHA baseline for the Dual 67.5 kW LLC Resonant Converter.
        x: [batch, 4] -> [v_dc, f_s, i_800v, t_dead]
        """
        v_dc = x[:, 0:1]
        f_s = x[:, 1:2]
        i_800v = x[:, 2:3]
        t_dead = x[:, 3:4]

        m_gain = self.compute_fha_gain(f_s, i_800v, f_r_override=f_r_override)
        n = self.params.mft_turns_ratio_n

        # Secondary output voltage (nominal 800 V bus across bipolar +/-400 V poles)
        v_sec_prior = v_dc * m_gain / n

        # Discharging current from 1490 V DC link (power conservation + tank impedance effect)
        # When f_r is perturbed relative to f_s, gain M(f_s) shifts, altering power transfer
        i_discharge_prior = i_800v * (m_gain / n) / 0.992

        # Resonant RMS current (includes 1.22 RMS multiplier from 120 Hz + 20 kHz ripple, plus magnetizing current)
        i_m_peak = (v_dc / n) * n / (4.0 * self.params.l_m_h * torch.clamp(f_s, min=10_000.0))
        i_r_prior = torch.sqrt((1.11 * i_discharge_prior) ** 2 + (i_m_peak / math.sqrt(2.0)) ** 2 + 1e-6)

        # Junction temperature T_j,LLC (conduction + ZVS switching penalty if t_dead too small/large)
        q_oss = 2.0 * self.params.c_oss_sic_f * v_dc
        q_avail = i_m_peak * t_dead
        zvs_deficit = torch.relu(q_oss - q_avail) / (q_oss + 1e-9)
        p_loss_llc = 0.018 * (i_r_prior**2) + 80.0 * zvs_deficit
        t_j_llc_prior = t_a + self.params.r_th_jc_llc_kw * p_loss_llc

        return torch.cat([i_discharge_prior, v_sec_prior, i_r_prior, t_j_llc_prior], dim=-1)

    def forward(
        self,
        x: torch.Tensor,
        t_a: float = 35.0,
        f_r_override: torch.Tensor | None = None,
    ) -> torch.Tensor:
        """
        Forward pass for [Batch (3N), 4] -> [Batch (3N), 4]:
        Outputs: [i_discharge, v_sec, i_r, t_j_llc]
        """
        x_norm = (x - self.in_mean) / self.in_scale
        prior = self.compute_physics_prior(x, t_a=t_a, f_r_override=f_r_override)
        residual = self.net(x_norm) * self.out_scale
        return prior + residual
