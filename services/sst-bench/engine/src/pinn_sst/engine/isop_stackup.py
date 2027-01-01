"""
Section 2: The ISOP Stackup Engine (Topology Constraint Layer)
Individual PEBB PINNs are instantiated identically into a batched tensor space.
A deterministic physics solver wraps the batched inference, enforcing Kirchhoff's
Laws (KVL/KCL) to bind the floating Y-connected Input-Series Output-Parallel (ISOP)
Cascaded Solid-State Transformer (SST) architecture.

Supports:
- 11 kV Variant A: N = 8 per phase (3N = 24 modules, 3.24 MW)
- 35 kV Variant B: N = 24 per phase (3N = 72 modules, 9.72 MW)
"""

import math
from dataclasses import dataclass
import torch
from ..config import SystemConfig
from ..models.afe_pinn import AFESurrogatePINN, inject_pspwm_ripple
from ..models.llc_pinn import LLCSurrogatePINN


@dataclass
class ISOPSystemState:
    """
    Batched state tensors for all 3N modules and macroscopic AC/DC busbars.
    Phase indices:
        0 .. N-1     : Phase A
        N .. 2N-1    : Phase B
        2N .. 3N-1   : Phase C
    """
    t_s: float
    # Per-module states [3N]
    v_dc: torch.Tensor               # 1490 V internal MV DC link voltage per module [3N]
    v_c1: torch.Tensor               # Upper split-link capacitor voltage (+745 V nom) [3N]
    v_c2: torch.Tensor               # Lower split-link capacitor voltage (+745 V nom) [3N]
    v_afe: torch.Tensor              # Synthesized AC voltage per module [3N]
    i_charge: torch.Tensor           # AFE DC charging current per module [3N]
    i_discharge: torch.Tensor        # LLC DC discharging current per module [3N]
    v_sec: torch.Tensor              # LLC secondary voltage per module [3N]
    i_r: torch.Tensor                # LLC resonant RMS current per module [3N]
    t_j_afe: torch.Tensor            # AFE SiC junction temperature (deg C) [3N]
    t_j_llc: torch.Tensor            # LLC SiC junction temperature (deg C) [3N]
    f_r_modules: torch.Tensor        # Per-module resonant tank frequency (20 kHz +/- tol) [3N]

    # Macroscopic 3-phase variables [3] (Phases A, B, C)
    v_phase_stack: torch.Tensor      # Series-stacked AC voltage per phase [3]
    v_grid_phase: torch.Tensor       # Utility grid phase-to-ground voltage [3]
    i_phase_grid: torch.Tensor       # Global phase AC inductor current [3]
    v_star_neutral: torch.Tensor     # Floating Y-point zero-sequence displacement [1]

    # Shared 800 V Data Center LV DC Bus [1]
    v_bus_800v: torch.Tensor         # Shared 800 V output bus voltage [1]
    i_total_llc_out: torch.Tensor    # Sum of all 3N LLC secondary currents [1]


class ISOPStackupEngine:
    """
    Batched Tensor Execution & Algebraic Coupling (KVL / KCL) Engine.
    Executes a single forward pass across [3N x Features] for both AFE and LLC PINNs,
    followed by deterministic Kirchhoff coupling across the floating-star AC input
    and parallel 800 V DC output bus.
    """

    def __init__(
        self,
        config: SystemConfig,
        afe_pinn: AFESurrogatePINN,
        llc_pinn: LLCSurrogatePINN,
        device: torch.device = torch.device("cpu"),
    ):
        self.config = config
        self.afe_pinn = afe_pinn.to(device)
        self.llc_pinn = llc_pinn.to(device)
        self.device = device
        self.n = config.n_per_phase
        self.total_n = config.total_modules

        # Precompute deterministic 180 deg / N carrier phase shifts [3N]
        idx_in_phase = torch.arange(self.n, device=device, dtype=torch.float32)
        shift_per_mod = (math.pi / self.n) * idx_in_phase
        self.theta_c_default = shift_per_mod.repeat(3)

    def init_state(self, t_a: float = 35.0) -> ISOPSystemState:
        """Initialize balanced nominal operating state for all 3N PEBB modules."""
        p = self.config.pebb
        n3 = self.total_n
        return ISOPSystemState(
            t_s=0.0,
            v_dc=torch.full((n3,), p.v_dc_nom, device=self.device, dtype=torch.float32),
            v_c1=torch.full((n3,), p.v_dc_half_nom, device=self.device, dtype=torch.float32),
            v_c2=torch.full((n3,), p.v_dc_half_nom, device=self.device, dtype=torch.float32),
            v_afe=torch.zeros(n3, device=self.device, dtype=torch.float32),
            i_charge=torch.full((n3,), 90.6, device=self.device, dtype=torch.float32),
            i_discharge=torch.full((n3,), 90.6, device=self.device, dtype=torch.float32),
            v_sec=torch.full((n3,), p.v_bus_lv_nom, device=self.device, dtype=torch.float32),
            i_r=torch.full((n3,), 102.0, device=self.device, dtype=torch.float32),
            t_j_afe=torch.full((n3,), t_a + 15.0, device=self.device, dtype=torch.float32),
            t_j_llc=torch.full((n3,), t_a + 12.0, device=self.device, dtype=torch.float32),
            f_r_modules=torch.full((n3,), p.f_r_hz, device=self.device, dtype=torch.float32),
            v_phase_stack=torch.zeros(3, device=self.device, dtype=torch.float32),
            v_grid_phase=torch.zeros(3, device=self.device, dtype=torch.float32),
            i_phase_grid=torch.zeros(3, device=self.device, dtype=torch.float32),
            v_star_neutral=torch.zeros(1, device=self.device, dtype=torch.float32),
            v_bus_800v=torch.full((1,), p.v_bus_lv_nom, device=self.device, dtype=torch.float32),
            i_total_llc_out=torch.full(
                (1,), n3 * (p.p_nom_w / p.v_bus_lv_nom), device=self.device, dtype=torch.float32
            ),
        )

    @torch.no_grad()
    def step(
        self,
        state: ISOPSystemState,
        m_d_cmd: torch.Tensor,
        m_q_cmd: torch.Tensor,
        v_0_cmd: torch.Tensor,
        f_s_cmd: torch.Tensor,
        i_dc_load_total: float,
        grid_pu: float = 1.0,
        t_a: float = 35.0,
        t_dead: float = 300e-9,
        enable_pspwm_ripple: bool = True,
    ) -> ISOPSystemState:
        """
        Executes a single real-time EMT step (Section 2.1 & 2.2):
        1. Batched Tensor Execution [3N x Features] through AFE & LLC PINNs
        2. Series AC Stacking (KVL) & Global Grid Filter ODE update
        3. Floating Star Point Calculation (zero-sequence neutral displacement)
        4. 1490 V Boundary Calculation (split-capacitor & total DC link ODE)
        5. Parallel DC Output (KCL) on shared 800 V data center bus capacitance
        """
        dt = self.config.dt_sim_s
        p = self.config.pebb
        n = self.n
        n3 = self.total_n

        t_next = state.t_s + dt
        omega = 2.0 * math.pi * p.f_grid_hz

        # Three-phase utility grid voltage [3]
        phase_angles = torch.tensor(
            [
                omega * t_next,
                omega * t_next - 2.0 * math.pi / 3.0,
                omega * t_next + 2.0 * math.pi / 3.0,
            ],
            device=self.device,
            dtype=torch.float32,
        )
        v_grid_phase = grid_pu * self.config.v_grid_ln_peak * torch.sin(phase_angles)

        # Per-module equivalent AC grid voltage share [3N]
        v_grid_per_mod = (v_grid_phase / n).repeat_interleave(n)

        # Construct batched AFE input tensor [3N x 6]:
        # [m_d, m_q, theta_c, v_0, v_grid, t_a]
        t_a_tensor = torch.full((n3,), t_a, device=self.device, dtype=torch.float32)
        afe_in = torch.stack(
            [
                m_d_cmd,
                m_q_cmd,
                self.theta_c_default,
                v_0_cmd,
                v_grid_per_mod,
                t_a_tensor,
            ],
            dim=-1,
        )

        # Batched AFE forward pass [3N x 4] -> [v_afe, i_grid_local, i_charge, t_j_afe]
        afe_out = self.afe_pinn(afe_in, v_dc=state.v_dc)
        v_afe_env = afe_out[:, 0]
        i_charge_raw = afe_out[:, 2]
        t_j_afe_ss = afe_out[:, 3]

        if enable_pspwm_ripple:
            v_afe = inject_pspwm_ripple(
                v_afe_env,
                self.theta_c_default,
                t_next,
                n_per_phase=n,
                f_sw_hz=p.f_sw_afe_hz,
                v_dc=p.v_dc_nom,
            )
        else:
            v_afe = v_afe_env

        # Construct batched LLC input tensor [3N x 4]:
        # [v_dc, f_s, i_800v_per_mod, t_dead]
        # Current sharing across parallel LLC tanks depends on relative resonant gain M(f_s; f_r_k)
        i_nom_per_mod = i_dc_load_total / n3
        i_mod_est = torch.full((n3,), i_nom_per_mod, device=self.device, dtype=torch.float32)
        m_gains = self.llc_pinn.compute_fha_gain(
            f_s_cmd.unsqueeze(-1),
            i_mod_est.unsqueeze(-1),
            f_r_override=state.f_r_modules.unsqueeze(-1),
        ).squeeze(-1)

        # Modules with higher effective gain or higher V_dc naturally source a larger share of parallel bus current
        drive_potential = state.v_dc * m_gains / p.mft_turns_ratio_n
        mean_potential = torch.mean(drive_potential)
        sharing_factor = torch.clamp(
            1.0 + 4.5 * (drive_potential - mean_potential) / (mean_potential + 1e-6),
            min=0.2,
            max=2.2,
        )
        i_800v_mod = i_nom_per_mod * sharing_factor

        t_dead_tensor = torch.full((n3,), t_dead, device=self.device, dtype=torch.float32)
        llc_in = torch.stack([state.v_dc, f_s_cmd, i_800v_mod, t_dead_tensor], dim=-1)

        # Batched LLC forward pass [3N x 4] -> [i_discharge, v_sec, i_r, t_j_llc]
        llc_out = self.llc_pinn(llc_in, t_a=t_a, f_r_override=state.f_r_modules)
        i_discharge = llc_out[:, 0]
        v_sec = llc_out[:, 1]
        i_r = llc_out[:, 2]
        t_j_llc_ss = llc_out[:, 3]

        # --- Section 2.2 Algebraic Coupling (KVL / KCL) ---
        # 1. Series AC Stacking (KVL): V_Phase = sum_{k=1}^N V_AFE,k
        v_afe_3xN = v_afe.view(3, n)
        v_phase_stack = torch.sum(v_afe_3xN, dim=1)  # [3]

        # 2. Floating Star Point Calculation:
        # Instantaneous zero-sequence displacement of the ungrounded neutral point
        v_star_neutral = (torch.sum(v_grid_phase - v_phase_stack) / 3.0).unsqueeze(0)

        # Global Grid Filter Differential Equation per phase:
        # L_s_phase * dI_phase/dt + R_s_phase * I_phase = V_grid_phase - V_phase_stack - V_star_neutral
        l_phase = self.config.l_s_phase_h
        r_phase = self.config.r_s_phase_ohm
        di_phase_dt = (
            v_grid_phase - v_phase_stack - v_star_neutral - r_phase * state.i_phase_grid
        ) / l_phase
        i_phase_next = state.i_phase_grid + dt * di_phase_dt

        # Continuous moving-average envelope power transfer into the 1490 V DC link:
        # At m_d = 0.75 (nominal), each module delivers 135 kW (i_charge = 90.6 A at 1490 V).
        # Under CTL-02 / CTL-04 modulation adjustments, active power scales with m_d_cmd / 0.75.
        p_mod_ac = p.p_nom_w * (m_d_cmd / 0.75)
        i_charge_env = 0.991 * p_mod_ac / torch.clamp(state.v_dc, min=600.0)
        i_charge = 0.05 * i_charge_raw.abs() + 0.95 * i_charge_env

        # 3. 1490 V Boundary Calculation:
        # V_dc_new^(k) = V_dc_old^(k) + (dt / C_dc) * (i_charge^(k) - i_discharge^(k))
        dv_dc = (dt / p.c_dc_equiv_f) * (i_charge - i_discharge)
        v_dc_next = torch.clamp(state.v_dc + dv_dc, min=400.0, max=2200.0)

        # Update NPC split capacitors C1, C2 (with v_0 neutral-point balancing current)
        i_np_trim = -0.15 * v_0_cmd
        v_c1_next = 0.5 * v_dc_next + 0.5 * (state.v_c1 - state.v_c2) + (dt / p.c_1_f) * i_np_trim
        v_c2_next = v_dc_next - v_c1_next

        # Foster thermal RC filter update for junction temperatures T_j,AFE and T_j,LLC
        # Nominal RMS AC current per PEBB is I_nom = 135 kW / 794 V = 170.0 A.
        # During a grid sag (grid_pu = 0.50), required grid current scales as (power_dispatch / grid_pu).
        power_dispatch_pu = m_d_cmd / 0.75
        i_rms_mod = 170.0 * (power_dispatch_pu / max(grid_pu, 0.25))
        p_cond_afe = 2.0 * p.r_dson_afe_ohm * (i_rms_mod**2) * (1.0 + 0.15 * m_d_cmd)
        p_sw_afe = p.f_sw_afe_hz * p.e_sw_afe_j * (i_rms_mod / 170.0) * (state.v_dc / p.v_dc_nom)
        p_afe_dyn = p_cond_afe + p_sw_afe
        t_j_afe_target = t_a + p.r_th_jc_afe_kw * p_afe_dyn
        alpha_th = min(dt / 0.0025, 1.0)
        t_j_afe_next = state.t_j_afe + alpha_th * (t_j_afe_target - state.t_j_afe)
        t_j_llc_next = state.t_j_llc + alpha_th * (t_j_llc_ss - state.t_j_llc)

        # 4. Parallel DC Output (KCL):
        # Sum the resulting output currents from all 3N LLC networks on shared 800 V bus capacitance
        i_total_llc_out = torch.sum(i_800v_mod).unsqueeze(0)
        dv_bus_800v = (dt / (p.c_bus_total_f * n)) * (
            i_total_llc_out - i_dc_load_total
        ) + 0.1 * (torch.mean(v_sec) - state.v_bus_800v)
        v_bus_800v_next = torch.clamp(state.v_bus_800v + dv_bus_800v, min=200.0, max=1200.0)

        return ISOPSystemState(
            t_s=t_next,
            v_dc=v_dc_next,
            v_c1=v_c1_next,
            v_c2=v_c2_next,
            v_afe=v_afe,
            i_charge=i_charge,
            i_discharge=i_discharge,
            v_sec=v_sec,
            i_r=i_r,
            t_j_afe=t_j_afe_next,
            t_j_llc=t_j_llc_next,
            f_r_modules=state.f_r_modules,
            v_phase_stack=v_phase_stack,
            v_grid_phase=v_grid_phase,
            i_phase_grid=i_phase_next,
            v_star_neutral=v_star_neutral,
            v_bus_800v=v_bus_800v_next,
            i_total_llc_out=i_total_llc_out,
        )
