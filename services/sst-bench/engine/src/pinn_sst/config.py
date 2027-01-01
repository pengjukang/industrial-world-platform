"""
Hardware Specification & Discrete Component Parameters for the 135 kW PEBB
and 11-35 kV Cascaded ISOP Solid-State Transformer (SST).

Document Version: 1.0.0
"""

import math
from dataclasses import dataclass, field
from typing import Dict


@dataclass
class PEBBHardwareParams:
    """
    Discrete component parameters and ratings for a single 135 kW PEBB module.
    Matches Hardware Specification v1.0.0 & Component Parameter Addendum.
    """
    # 1. System-Level Ratings (Per PEBB)
    p_nom_w: float = 135_000.0               # 135 kW continuous bidirectional
    overload_pu: float = 1.2                 # 162 kW for 60s
    short_circuit_pu: float = 1.5            # 1.5 pu (10 ms) choked by LLC f_s shift
    v_ac_rms_min: float = 794.0              # V RMS synthesized continuous AC per module
    v_ac_rms_max: float = 850.0              # V RMS synthesized continuous AC per module
    v_ac_rms_nom: float = 794.0              # V RMS nominal on 11 kV (11000 / sqrt(3) / 8)
    v_dc_nom: float = 1490.0                 # Internal MV DC link (V)
    v_dc_half_nom: float = 745.0             # Split capacitor nominal voltage (+745V / -745V)
    v_bus_lv_nom: float = 800.0              # Output LV DC bus voltage (800V, +/-400V bipolar)
    v_sec_half_nom: float = 400.0            # Secondary half-bus nominal voltage (400V)
    f_grid_hz: float = 60.0                  # Nominal grid frequency (Hz)

    # 2. Active Front End (AFE) Subsystem & Passives
    f_sw_afe_hz: float = 5_000.0             # 5 kHz base carrier frequency
    c_dc_equiv_f: float = 600e-6             # 600 uF total across 1490 V (4.9 ms buffer)
    c_1_f: float = 1200e-6                   # 1200 uF upper split-link capacitor
    c_2_f: float = 1200e-6                   # 1200 uF lower split-link capacitor
    l_s_total_11kv_h: float = 120e-3         # 120 mH total per phase on 11 kV base (N=8)
    l_s_per_pebb_h: float = 15e-3            # 15 mH equivalent series inductance per module
    r_s_per_pebb_ohm: float = 0.08           # Equivalent series resistance per module (Ohm)

    # SiC MOSFET 1.7 kV (AFE) Thermal & Loss Parameters (Multi-chip 135 kW NPC module)
    r_dson_afe_ohm: float = 0.012            # Effective parallel die on-state resistance (12 mOhm)
    e_sw_afe_j: float = 4.5e-3               # Switching energy factor at nominal V/I
    r_th_jc_afe_kw: float = 0.075            # Composite module junction-to-coolant thermal impedance (K/W)
    tau_th_afe_s: float = 0.08               # Foster network dominant thermal time constant (s)
    t_j_max_c: float = 175.0                 # Destruction threshold (175 C)
    t_j_curtail_c: float = 148.0             # CTL-14 active power curtailment trigger (C)

    # 3. Dual LLC Resonant Converter (DCX) Subsystem (2 x 67.5 kW parallel tanks)
    num_llc_tanks: int = 2                   # Dual parallel 67.5 kW symmetric CLLC tanks
    p_tank_nom_w: float = 67_500.0           # 67.5 kW nominal per tank (75 kW peak)
    f_r_hz: float = 20_000.0                 # 20 kHz hardware-locked resonant frequency
    l_r_h: float = 30e-6                     # 30 uH resonant inductor per tank (+/- 1% tol)
    c_r_f: float = 1.0 / ((2.0 * math.pi * 20_000.0) ** 2 * 30e-6)  # ~2.1108 uF
    l_m_ratio: float = 6.0                   # Lm / Lr = 6 (within 5 to 7 spec)
    l_m_h: float = 180e-6                    # 180 uH magnetizing inductance per tank
    t_dead_nom_s: float = 300e-9             # 300 ns nominal dead-time (300-500 ns)
    c_oss_sic_f: float = 1.5e-9              # Effective SiC MOSFET output capacitance (1.5 nF)
    r_th_jc_llc_kw: float = 0.25             # LLC SiC thermal resistance (K/W)

    # 4. Medium Frequency Transformer (MFT)
    mft_turns_ratio_n: float = 1.8625        # n = 1490 V / 800 V = 1.8625

    # 5. 800 V DC Data Center Bus Filter
    c_bus_pole_f: float = 1200e-6            # >= 1200 uF per pole (+400V to N, -400V to N)
    c_bus_total_f: float = 1200e-6           # Effective bus capacitance across 800 V bus


@dataclass
class SystemConfig:
    """
    ISOP Cascaded SST System Configuration (11 kV N=8/phase or 35 kV N=24/phase).
    """
    variant: str = "35kV"                    # "11kV" (N=8, 24 total) or "35kV" (N=24, 72 total)
    n_per_phase: int = 24                    # Number of series PEBBs per phase (N=8 or N=24)
    dt_sim_s: float = 10e-6                  # 10 us real-time EMT step (100 kHz)
    dt_dsp_s: float = 25e-6                  # 40 kHz local DSP control period
    pebb: PEBBHardwareParams = field(default_factory=PEBBHardwareParams)

    @property
    def total_modules(self) -> int:
        """Total number of PEBBs across all 3 phases (3N)."""
        return 3 * self.n_per_phase

    @property
    def v_grid_ll_rms(self) -> float:
        """Nominal line-to-line RMS grid voltage (V)."""
        return 11_000.0 if self.n_per_phase == 8 else 35_000.0

    @property
    def v_grid_ln_peak(self) -> float:
        """Nominal line-to-neutral peak grid voltage (V)."""
        return self.v_grid_ll_rms * math.sqrt(2.0 / 3.0)

    @property
    def l_s_phase_h(self) -> float:
        """Total series AC filter inductance per phase string (H)."""
        return self.n_per_phase * self.pebb.l_s_per_pebb_h

    @property
    def r_s_phase_ohm(self) -> float:
        """Total series AC filter resistance per phase string (Ohm)."""
        return self.n_per_phase * self.pebb.r_s_per_pebb_ohm

    @classmethod
    def config_11kv(cls) -> "SystemConfig":
        """Factory for 11 kV Variant A (N=8 per phase, 24 modules total, 3.24 MW)."""
        return cls(variant="11kV", n_per_phase=8)

    @classmethod
    def config_35kv(cls) -> "SystemConfig":
        """Factory for 35 kV Variant B (N=24 per phase, 72 modules total, 9.72 MW)."""
        return cls(variant="35kV", n_per_phase=24)
