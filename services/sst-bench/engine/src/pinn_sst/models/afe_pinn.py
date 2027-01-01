"""
Section 1.1: AFE Surrogate (Grid Synchronization & Rectification)
Models the 3-level Neutral-Point Clamped (NPC) continuous dynamics, capturing
phase-shifted PWM effects, inner current loops, and neutral-point drift.

Latent Space Mapping:
Moving-average state space (continuous envelope) with deterministic 180 deg / N
switching ripple re-injected during post-processing.

Inputs (6 features):
    - m_d: d-axis modulation index [-1.2, 1.2]
    - m_q: q-axis modulation index [-1.2, 1.2]
    - theta_c: carrier phase shift (rad) [0, 2*pi]
    - v_0: zero-sequence injection (V) [-200, 200]
    - v_grid: local module equivalent AC grid voltage (V) [-1500, 1500]
    - t_a: local ambient / coolant temperature (deg C) [20, 60]

Outputs (4 features):
    - v_afe: Synthesized AC voltage (V)
    - i_grid: Grid current (A)
    - i_charge: DC charging current into the 1490 V split link (A)
    - t_j_afe: SiC Junction Temperature (deg C)
"""

import math
import torch
import torch.nn as nn
from ..config import PEBBHardwareParams


class AFESurrogatePINN(nn.Module):
    """
    Physics-Informed Neural Network for the 3-Level NPC Active Front End (AFE).
    Combines a fast residual MLP in normalized space with a physics-informed
    prior structure so batched [3N x 6] inference completes in microseconds.
    """

    def __init__(
        self,
        params: PEBBHardwareParams = PEBBHardwareParams(),
        hidden_dim: int = 64,
        num_layers: int = 3,
    ):
        super().__init__()
        self.params = params

        # Input normalization buffers: [m_d, m_q, theta_c, v_0, v_grid, t_a]
        self.register_buffer(
            "in_mean",
            torch.tensor([0.75, 0.0, math.pi, 0.0, 0.0, 35.0], dtype=torch.float32),
        )
        self.register_buffer(
            "in_scale",
            torch.tensor([0.5, 0.5, math.pi, 100.0, 1200.0, 20.0], dtype=torch.float32),
        )

        # Output scaling buffers: [v_afe, i_grid, i_charge, t_j_afe]
        self.register_buffer(
            "out_scale",
            torch.tensor([1200.0, 200.0, 120.0, 50.0], dtype=torch.float32),
        )

        layers = [nn.Linear(6, hidden_dim), nn.SiLU()]
        for _ in range(num_layers - 1):
            layers.extend([nn.Linear(hidden_dim, hidden_dim), nn.SiLU()])
        layers.append(nn.Linear(hidden_dim, 4))
        self.net = nn.Sequential(*layers)

        # Initialize output layer with small weights so physics baseline dominates initially
        nn.init.normal_(self.net[-1].weight, mean=0.0, std=1e-3)
        nn.init.zeros_(self.net[-1].bias)

    def compute_physics_prior(
        self, x: torch.Tensor, v_dc: torch.Tensor | None = None
    ) -> torch.Tensor:
        """
        Analytical moving-average envelope baseline for the 3-level NPC AFE.
        x: [batch, 6] -> [m_d, m_q, theta_c, v_0, v_grid, t_a]
        """
        m_d = x[:, 0:1]
        m_q = x[:, 1:2]
        theta_c = x[:, 2:3]
        v_0 = x[:, 3:4]
        v_grid = x[:, 4:5]
        t_a = x[:, 5:6]

        v_dc_val = (
            torch.full_like(v_grid, self.params.v_dc_nom)
            if v_dc is None
            else v_dc.view(-1, 1)
        )

        # Effective modulation projection along grid phase angle
        m_mag = torch.sqrt(m_d**2 + m_q**2 + 1e-8)
        # Sinusoidal AC voltage synthesis synchronized to grid phase angle:
        # Nominal peak grid voltage per module is 794 * sqrt(2) = 1122.9 V (at m_d_nom = 0.75)
        v_ac_peak_nom = self.params.v_ac_rms_nom * math.sqrt(2.0)
        sin_wave = torch.clamp(v_grid / v_ac_peak_nom, min=-1.5, max=1.5)
        v_afe_prior = (v_dc_val * (v_ac_peak_nom / self.params.v_dc_nom)) * (m_d / 0.75) * sin_wave + v_0

        # Quasi-steady / dynamic AC filter current envelope: (V_grid - V_afe) / Z_eff
        omega = 2.0 * math.pi * self.params.f_grid_hz
        z_mag = math.sqrt(
            self.params.r_s_per_pebb_ohm**2 + (omega * self.params.l_s_per_pebb_h) ** 2
        )
        i_grid_prior = (v_grid - v_afe_prior) / z_mag

        # Power balance across NPC rectifier to 1490 V link
        # P_ac_inst = v_afe * i_grid, with ~99.1% SiC NPC efficiency
        p_ac = v_afe_prior * i_grid_prior
        i_charge_prior = 0.991 * p_ac / torch.clamp(v_dc_val, min=400.0)

        # Foster thermal steady-state envelope: T_j = T_a + Z_th * P_loss(i_grid, m)
        i_rms_sq = i_grid_prior**2
        p_cond = 2.0 * self.params.r_dson_afe_ohm * i_rms_sq * (1.0 + 0.15 * m_mag)
        p_sw = (
            self.params.f_sw_afe_hz
            * self.params.e_sw_afe_j
            * (torch.abs(i_grid_prior) / 150.0)
            * (v_dc_val / self.params.v_dc_nom)
        )
        p_loss = p_cond + p_sw
        t_j_prior = t_a + self.params.r_th_jc_afe_kw * p_loss

        return torch.cat([v_afe_prior, i_grid_prior, i_charge_prior, t_j_prior], dim=-1)

    def forward(
        self, x: torch.Tensor, v_dc: torch.Tensor | None = None
    ) -> torch.Tensor:
        """
        Forward pass for [Batch (3N), 6] -> [Batch (3N), 4]:
        Outputs: [v_afe, i_grid, i_charge, t_j_afe]
        """
        x_norm = (x - self.in_mean) / self.in_scale
        prior = self.compute_physics_prior(x, v_dc=v_dc)
        residual = self.net(x_norm) * self.out_scale
        return prior + residual


def inject_pspwm_ripple(
    v_afe_envelope: torch.Tensor,
    theta_c: torch.Tensor,
    t_s: float,
    n_per_phase: int = 8,
    f_sw_hz: float = 5_000.0,
    v_dc: float = 1490.0,
) -> torch.Tensor:
    """
    Post-processing function that re-injects deterministic 180 deg / N
    Phase-Shifted PWM (PS-PWM) switching ripple onto the continuous moving-average
    state-space envelope (Section 1.1).
    """
    omega_sw = 2.0 * math.pi * f_sw_hz
    # Apparent harmonic carrier at 2 * f_sw per 3-level NPC H-bridge cell
    phase = 2.0 * (omega_sw * t_s + theta_c)
    ripple_amp = 0.035 * (v_dc / max(n_per_phase, 1))
    ripple = ripple_amp * torch.cos(phase)
    return v_afe_envelope + ripple
