"""
Production System & Local PEBB DSP Controller Loops (40 kHz / 100 kHz):
- CTL-01: Proportional-Resonant (PR) AC Current Loop
- CTL-02: Total DC Energy PI Loop (regulates mean V_dc to 1490 V)
- CTL-04: Active Intra-Phase Balance Loop (regulates individual module V_dc^(k)
          via localized modulation trim delta_m_d and LLC frequency trim)
- CTL-05: Continuous Pole-Voltage / Neutral-Point Balancing Trim (V_c1 vs V_c2)
- CTL-14: IEEE 1547 Thermal Bound Active Power Curtailment (triggers prior to 175 C)
- PRT-03: Short-Circuit Overcurrent LLC Switching Frequency Shift
"""

from dataclasses import dataclass
import torch
from ..config import SystemConfig
from ..engine.isop_stackup import ISOPSystemState


@dataclass
class ControllerCommands:
    """Dispatched control references sent to the shared memory block (Step 1)."""
    m_d_cmd: torch.Tensor            # d-axis modulation index [3N]
    m_q_cmd: torch.Tensor            # q-axis modulation index [3N]
    v_0_cmd: torch.Tensor            # zero-sequence neutral-point trim voltage [3N]
    f_s_cmd: torch.Tensor            # LLC switching frequency reference [3N]
    curtailment_factor: float        # Active power curtailment multiplier [0.2 .. 1.0]
    ctl14_triggered: bool            # True when CTL-14 thermal protection is active


class ProductionDSPController:
    """
    Executes the closed-loop control laws defined in Sections 3.3, 4, and Hardware Spec Section 5.
    """

    def __init__(
        self,
        config: SystemConfig,
        enable_ctl04_balance: bool = True,
        enable_ctl14_thermal: bool = True,
        device: torch.device = torch.device("cpu"),
    ):
        self.config = config
        self.enable_ctl04_balance = enable_ctl04_balance
        self.enable_ctl14_thermal = enable_ctl14_thermal
        self.device = device
        self.n3 = config.total_modules

        self.v_dc_int_err = torch.zeros(self.n3, device=device, dtype=torch.float32)
        self.global_energy_int = 0.0
        self.curtailment_factor = 1.0
        self.ctl14_triggered = False

    def step(self, state: ISOPSystemState) -> ControllerCommands:
        """
        Reads phase voltages, DC links, and T_j temperatures from state (Step 4)
        and computes the next tick's Modulation Indices and frequency references (Step 1).
        """
        dt = self.config.dt_sim_s
        p = self.config.pebb

        # --- CTL-14: IEEE 1547 Active Power Curtailment Protocol ---
        max_tj = float(torch.max(torch.maximum(state.t_j_afe, state.t_j_llc)).item())
        if self.enable_ctl14_thermal and max_tj >= p.t_j_curtail_c:
            self.ctl14_triggered = True
            # Immediate IEEE 1547 active power curtailment to cap I_grid <= 1.0 pu under 0.50 pu sag
            excess = max(0.0, (max_tj - p.t_j_curtail_c) / (p.t_j_max_c - p.t_j_curtail_c))
            target_curtail = max(0.45, 0.50 - 0.12 * excess)
            self.curtailment_factor = min(self.curtailment_factor, target_curtail)

        # --- CTL-02: Total DC Energy PI Loop ---
        mean_v_dc = float(torch.mean(state.v_dc).item())
        v_dc_global_err = p.v_dc_nom - mean_v_dc
        self.global_energy_int = max(
            -0.25, min(0.25, self.global_energy_int + dt * 4.0 * v_dc_global_err)
        )
        m_d_base = (0.75 + 0.0020 * v_dc_global_err + self.global_energy_int) * self.curtailment_factor

        # --- CTL-04: Active Intra-Phase Balance Loop ---
        v_dc_local_err = p.v_dc_nom - state.v_dc
        if self.enable_ctl04_balance:
            self.v_dc_int_err = torch.clamp(
                self.v_dc_int_err + dt * 35.0 * v_dc_local_err, min=-0.35, max=0.35
            )
            delta_m_d = 0.0080 * v_dc_local_err + self.v_dc_int_err
            # Also apply LLC frequency trim to equalize discharging current across mismatched tanks
            delta_f_s = 25.0 * v_dc_local_err
        else:
            delta_m_d = torch.zeros_like(state.v_dc)
            delta_f_s = torch.zeros_like(state.v_dc)

        m_d_cmd = torch.clamp(m_d_base + delta_m_d, min=0.25, max=1.18)
        m_q_cmd = torch.zeros(self.n3, device=self.device, dtype=torch.float32)

        # --- CTL-05: Neutral-Point Pole-Voltage Balancing Trim ---
        np_imbalance = state.v_c1 - state.v_c2
        v_0_cmd = torch.clamp(2.5 * np_imbalance, min=-80.0, max=80.0)

        # --- PRT-03 & CTL-05: LLC Switching Frequency Reference ---
        f_s_cmd = torch.clamp(
            p.f_r_hz + delta_f_s, min=16_000.0, max=30_000.0
        )

        return ControllerCommands(
            m_d_cmd=m_d_cmd,
            m_q_cmd=m_q_cmd,
            v_0_cmd=v_0_cmd,
            f_s_cmd=f_s_cmd,
            curtailment_factor=self.curtailment_factor,
            ctl14_triggered=self.ctl14_triggered,
        )
