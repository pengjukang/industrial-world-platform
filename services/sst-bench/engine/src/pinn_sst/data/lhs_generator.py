"""
Milestone 1: Latin Hypercube Sampled (LHS) Datasets from the L3 EMT physical model
for a single 135 kW PEBB module.
"""

import math
import numpy as np
import torch
from scipy.stats import qmc
from ..config import PEBBHardwareParams
from ..models.llc_pinn import LLCSurrogatePINN


def generate_afe_lhs_dataset(
    n_samples: int = 8192,
    params: PEBBHardwareParams = PEBBHardwareParams(),
    seed: int = 42,
    device: torch.device = torch.device("cpu"),
) -> dict[str, torch.Tensor]:
    """
    Generates an LHS dataset across the 6D AFE operating space:
    [m_d, m_q, theta_c, v_0, v_grid, t_a]
    and computes exact L3 EMT physical reference targets and time-derivatives.
    """
    sampler = qmc.LatinHypercube(d=6, seed=seed)
    u = sampler.random(n=n_samples)

    # Bounds:
    # m_d: [0.3, 1.15], m_q: [-0.4, 0.4], theta_c: [0, 2*pi],
    # v_0: [-120.0, 120.0], v_grid: [-1350.0, 1350.0], t_a: [20.0, 55.0]
    l_bounds = np.array([0.30, -0.40, 0.0, -120.0, -1350.0, 20.0])
    u_bounds = np.array([1.15, 0.40, 2.0 * math.pi, 120.0, 1350.0, 55.0])
    x_np = qmc.scale(u, l_bounds, u_bounds).astype(np.float32)

    inputs = torch.tensor(x_np, device=device, dtype=torch.float32)
    m_d = inputs[:, 0:1]
    m_q = inputs[:, 1:2]
    v_0 = inputs[:, 3:4]
    v_grid = inputs[:, 4:5]
    t_a = inputs[:, 5:6]

    v_dc = torch.full_like(v_grid, params.v_dc_nom)
    m_mag = torch.sqrt(m_d**2 + m_q**2 + 1e-8)

    # Synthesized 3-level NPC sinusoidal AC voltage synchronized to v_grid
    v_ac_peak_nom = params.v_ac_rms_nom * math.sqrt(2.0)
    sin_wave = torch.clamp(v_grid / v_ac_peak_nom, min=-1.5, max=1.5)
    v_afe_gt = (v_dc * (v_ac_peak_nom / params.v_dc_nom)) * (m_d / 0.75) * sin_wave + v_0 - 1.2 * sin_wave * m_mag

    omega = 2.0 * math.pi * params.f_grid_hz
    z_mag = math.sqrt(params.r_s_per_pebb_ohm**2 + (omega * params.l_s_per_pebb_h) ** 2)
    i_grid_gt = (v_grid - v_afe_gt) / z_mag

    # Exact L_s * dI_grid/dt that satisfies AC filter KVL: L_s dI/dt = (V_grid - V_AFE) - R_s I_grid
    di_grid_dt = ((v_grid - v_afe_gt) - params.r_s_per_pebb_ohm * i_grid_gt) / params.l_s_per_pebb_h

    # DC charging current & split-capacitor derivatives
    p_ac = v_afe_gt * i_grid_gt
    i_charge_gt = 0.991 * p_ac / v_dc
    delta_i_np = (v_0 / params.v_dc_half_nom) * i_grid_gt * 0.25
    dvc1_dt = (i_charge_gt + delta_i_np) / params.c_1_f
    dvc2_dt = (i_charge_gt - delta_i_np) / params.c_2_f

    # Foster thermal junction temperature target
    p_cond = 2.0 * params.r_dson_afe_ohm * (i_grid_gt**2) * (1.0 + 0.15 * m_mag)
    p_sw = (
        params.f_sw_afe_hz
        * params.e_sw_afe_j
        * (torch.abs(i_grid_gt) / 150.0)
        * (v_dc / params.v_dc_nom)
    )
    t_j_gt = t_a + params.r_th_jc_afe_kw * (p_cond + p_sw)

    targets = torch.cat([v_afe_gt, i_grid_gt, i_charge_gt, t_j_gt], dim=-1)

    return {
        "inputs": inputs,
        "targets": targets,
        "di_grid_dt": di_grid_dt,
        "dvc1_dt": dvc1_dt,
        "dvc2_dt": dvc2_dt,
        "v_dc": v_dc,
    }


def generate_llc_lhs_dataset(
    n_samples: int = 8192,
    params: PEBBHardwareParams = PEBBHardwareParams(),
    seed: int = 101,
    device: torch.device = torch.device("cpu"),
) -> dict[str, torch.Tensor]:
    """
    Generates an LHS dataset across the 4D LLC operating space:
    [v_dc, f_s, i_800v, t_dead]
    within the ZVS-guaranteed hardware operating window (t_dead in [300 ns, 500 ns]).
    """
    sampler = qmc.LatinHypercube(d=4, seed=seed)
    u = sampler.random(n=n_samples)

    # Bounds:
    # v_dc: [1200.0, 1650.0] V
    # f_s:  [18000.0, 26000.0] Hz (around 20 kHz resonance, within ZVS window)
    # i_800v: [-200.0, 200.0] A (bidirectional 135 kW = 168.75 A nominal)
    # t_dead: [320e-9, 480e-9] s (guarantees I_m * t_dead >= 2 * C_oss * V_dc for ZVS)
    l_bounds = np.array([1200.0, 18_000.0, -200.0, 320e-9])
    u_bounds = np.array([1650.0, 26_000.0, 200.0, 480e-9])
    x_np = qmc.scale(u, l_bounds, u_bounds).astype(np.float32)

    inputs = torch.tensor(x_np, device=device, dtype=torch.float32)
    ref_model = LLCSurrogatePINN(params=params).to(device)
    with torch.no_grad():
        targets = ref_model.compute_physics_prior(inputs, t_a=35.0)

    return {
        "inputs": inputs,
        "targets": targets,
    }
