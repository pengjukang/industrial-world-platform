"""
Modular Plant Component Library (`sst_plant_lib`) for the Cascaded Solid-State Transformer.

Every class in this module corresponds 1-to-1 with the Simulink plant blocks in:
  - `/home/pj/Documents/SST/docs/03_Plant_Model_Spec.md` (Sections 1–11)
  - `/home/pj/Documents/SST/lib_src/plant/pl_*.m` (all 29 plant files)

Component Hierarchy:
  1. PEBB Sub-components (`PMS 4`):
     - `PLGateDecode`   (`pl_gate_decode.m`)
     - `PLAFELegAvg`    (`pl_afe_leg_avg.m`)
     - `PLAFELegSw`     (`pl_afe_leg_sw.m`)
     - `PLAFEBlock`     (`pl_afe_block.m`)
     - `PLHalfLink`     (`pl_half_link.m`)
     - `PLDCXAvg`       (`pl_dcx_avg.m`)
     - `PLCLLCTankSw`   (`pl_cllc_tank_sw.m`)
     - `PLPoleCap`      (`pl_pole_cap.m`)
     - `PLLoss`         (`pl_loss.m`)
     - `PLThermal`      (`pl_thermal.m`)
     - `PLBypass`       (`pl_bypass.m`)
     - `PLPebbHw`       (`pl_pebb_hw.m`)
     - `PLPebb`         (`pl_pebb.m` / `sst_pebb_plant`)
  2. Phase String Sub-components (`PMS 5`):
     - `PLPrecharge`     (`pl_precharge.m`)
     - `PLStringReactor` (`pl_string_reactor.m` + `LCL` & `GRID_COMMONMODE`)
     - `PLStringNet`     (`pl_string_net.m`)
     - `PLPhase`         (`pl_phase.m` / `sst_phase_plant`)
  3. MV Grid, Breaker, Fault & Island Sub-components (`PMS 6.1, 6.2, 6.6, 7.2`):
     - `PLGridSource`    (`pl_grid_source.m`)
     - `PLFaultGen`      (`pl_fault_gen.m`)
     - `PLMVBreaker`     (`pl_mv_breaker.m`)
     - `PLGridCable`     (`pl_grid_cable.m`)
     - `PLIslandRLC`     (`pl_island_rlc.m`)
     - `PLIslandDead`    (`pl_island_dead.m`)
     - `PLIslandGenset`  (`pl_island_genset.m`)
     - `PLIslandSST2`    (`PMS 6.6.4`)
     - `PLPCC`           (`pl_pcc.m`)
     - `PLGrid`          (`pl_grid.m`)
  4. +-400 V LV DC Bus, BESS, Grounding, DC Breaker & Load Sub-components (`PMS 6.3, 6.4, 7.1, 7.3`):
     - `PLBusPole`        (`pl_bus_pole.m` - `BUS_LUMPED` & `BUS_SECTIONED`)
     - `PLBess`           (`pl_bess.m` - `BESS_DROOP` & `BESS_LOOP`)
     - `PLLoadCPL`        (`pl_load_cpl.m` with PSU hold-up dropout & re-enable)
     - `PLLoadRes`        (`pl_load_res.m` with EMS load-shedding contactor)
     - `PLGroundingHRG`   (`PMS 7.1` midpoint HRG + pole-to-earth fault + insulation monitor)
     - `PLDCFaultBreaker` (`PMS 7.3` pole-to-pole / pole short-circuit + solid-state DC breaker + MOV clamp)
     - `PLBus`            (`pl_bus.m`)
  5. Sensors & Optical Fiber Communication Sub-components (`PMS 6.5, 6.7`):
     - `PLSensor`         (`pl_sensor.m` - `IDEAL` & `REAL` + fault injection)
     - `PLFiber`          (`pl_fiber.m` - `IDEAL` & `REAL` + jitter/frame-loss/sync-drift/trip-loop)
"""

from __future__ import annotations
import math
from typing import Any, Dict, List, Optional, Tuple
import numpy as np

from pinn_sst.sst_params import AttrDict
from pinn_sst.elem_blocks import BiquadFilter
from pinn_sst.models.dab_pinn import (
    DAB3LevelSurrogatePINN,
    compute_lfp_ocv,
    compute_optimal_tps_modulation,
)


# ==============================================================================
# 1. PEBB SUB-COMPONENTS (`PMS 4`, `pl_afe_*`, `pl_half_link`, `pl_dcx_avg`,
#    `pl_cllc_tank_sw`, `pl_loss`, `pl_thermal`, `pl_bypass`, `pl_pebb_hw`)
# ==============================================================================

class PLGateDecode:
    """
    `pl_gate_decode.m` (`PMS 4.5`):
    Generates phase-shifted triangular carriers for Leg A and Leg B (`180 deg` apart),
    ternary switching commands `s_a_raw, s_b_raw in {-1, 0, +1}`, and 50% duty square waves
    for LLC1 and LLC2 at `f_s = f_s_rel * f_r`.
    """
    def __init__(self, P: AttrDict, Np: int):
        self.P = P
        self.Np = Np
        self.f_c = float(P.hw.pebb.f_c)
        self.f_r = float(P.hw.pebb.f_r)
        self.f_lim = (P.hw.pebb.f_s_rel[0], P.bus.f_soft_max)
        self.llc_phase = np.zeros(Np, dtype=np.float64)  # cycles
        self.t_prev: Optional[float] = None

    def decode(
        self,
        t: float,
        m_a_tot: np.ndarray,
        m_b_tot: np.ndarray,
        phi_c: np.ndarray,
        f_s_rel: np.ndarray,
        gate_mask: np.ndarray,
        llc_mask: np.ndarray,
        duty: Any = 1.0,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        ph_a = (2.0 * math.pi * self.f_c * t + phi_c) % (2.0 * math.pi)
        ph_b = (ph_a + math.pi) % (2.0 * math.pi)
        tri_a = 1.0 - np.abs(ph_a / math.pi - 1.0)
        tri_b = 1.0 - np.abs(ph_b / math.pi - 1.0)

        s_a_raw = ((m_a_tot >= tri_a).astype(np.float64) - ((-m_a_tot) > tri_a).astype(np.float64)) * gate_mask
        s_b_raw = ((m_b_tot >= tri_b).astype(np.float64) - ((-m_b_tot) > tri_b).astype(np.float64)) * gate_mask

        f_s_hz = np.clip(f_s_rel, *self.f_lim) * self.f_r
        # Integrate frequency: t * f_s jumps in phase whenever f_s changes
        if self.t_prev is None or t < self.t_prev:
            self.llc_phase = (t * f_s_hz) % 1.0
        else:
            self.llc_phase = (self.llc_phase + (t - self.t_prev) * f_s_hz) % 1.0
        self.t_prev = t
        # The two legs of the primary bridge, shifted against each other: pulses of width duty / 2 per half cycle
        lag = (self.llc_phase + 0.5 * (1.0 - duty)) % 1.0
        sq_llc = 0.5 * (np.where(self.llc_phase < 0.5, 1.0, -1.0) + np.where(lag < 0.5, 1.0, -1.0)) * llc_mask
        return s_a_raw, s_b_raw, sq_llc


class PLAFELegAvg:
    """
    `pl_afe_leg_avg.m` (`PMS 4.1.2`):
    Switching-cycle averaged 3-level NPC leg.
    Maps modulation index `m_x in [-1, 1]` to positive/negative rail duties `d_{x,p}, d_{x,n}`.
    """
    @staticmethod
    def step(m_x: np.ndarray, gate_mask: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        m_c = np.clip(m_x, -1.0, 1.0) * gate_mask
        d_xp = np.maximum(m_c, 0.0)
        d_xn = np.maximum(-m_c, 0.0)
        return d_xp, d_xn


class PLAFELegSw:
    """
    `pl_afe_leg_sw.m` (`PMS 4.1.1`):
    Switched 3-level NPC leg with dead-time blanking (`t_dead_afe = 500 ns`) and
    freewheeling diode current routing during blanking intervals.
    """
    def __init__(self, P: AttrDict, Np: int):
        self.Np = Np
        self.h_sw = float(P.sim.Ts_tank_sw)
        self.n_blank = max(1, round(float(P.hw.pebb.t_dead_afe) / self.h_sw))
        self.reset()

    def reset(self) -> None:
        self.s_hist = np.zeros((self.n_blank, self.Np), dtype=np.float64)
        self.ptr = 0

    def step(self, s_raw: np.ndarray, i_leg_out: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """
        Applies dead-time blanking to `s_raw` where `i_leg_out > 0` means current leaves leg terminal.
        Returns `(s_eff, d_p, d_n)`.
        """
        s_old = self.s_hist[self.ptr].copy()
        self.s_hist[self.ptr] = s_raw
        self.ptr = (self.ptr + 1) % self.n_blank

        out_pos = i_leg_out > 0.0
        s_bl = np.where(out_pos, np.minimum(s_raw, s_old), np.maximum(s_raw, s_old))
        s_eff = np.where(s_raw != s_old, s_bl, s_raw)
        d_p = np.maximum(s_eff, 0.0)
        d_n = np.maximum(-s_eff, 0.0)
        return s_eff, d_p, d_n


class PLAFEBlock:
    """
    `pl_afe_block.m` (`PMS 4.1`):
    2-leg 3-level NPC H-bridge (Leg A + Leg B) supporting `'AVG'`, `'SW'`, and `'PINN'` variants.
    """
    def __init__(self, P: AttrDict, Np: int, pinn_surrogate: Optional[Any] = None):
        self.P = P
        self.Np = Np
        self.gate_decode = PLGateDecode(P, Np)
        self.leg_a_sw = PLAFELegSw(P, Np)
        self.leg_b_sw = PLAFELegSw(P, Np)
        self.pinn_surrogate = pinn_surrogate

    def reset(self) -> None:
        self.leg_a_sw.reset()
        self.leg_b_sw.reset()

    def step_avg(
        self,
        m_a_tot: np.ndarray,
        m_b_tot: np.ndarray,
        V_PO: np.ndarray,
        V_ON: np.ndarray,
        i_s_pebb: np.ndarray,
        gate_mask: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        da_p, da_n = PLAFELegAvg.step(m_a_tot, gate_mask)
        db_p, db_n = PLAFELegAvg.step(m_b_tot, gate_mask)
        dp = da_p - db_p
        dn = da_n - db_n
        v_ab = (dp * V_PO - dn * V_ON) * gate_mask
        i_P = i_s_pebb * dp * gate_mask
        i_N = i_s_pebb * dn * gate_mask
        return v_ab, i_P, i_N

    def step_pinn(
        self,
        m_a_tot: np.ndarray,
        m_b_tot: np.ndarray,
        V_PO: np.ndarray,
        V_ON: np.ndarray,
        i_s_pebb: np.ndarray,
        gate_mask: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        return self.pinn_surrogate.forward_afe_np(m_a_tot, m_b_tot, V_PO, V_ON, i_s_pebb, gate_mask)

    def step_sw_substep(
        self,
        t_sub: float,
        m_a_tot: np.ndarray,
        m_b_tot: np.ndarray,
        phi_c: np.ndarray,
        f_s_rel: np.ndarray,
        V_PO: np.ndarray,
        V_ON: np.ndarray,
        i_s_pebb: np.ndarray,
        gate_mask: np.ndarray,
        llc_mask: np.ndarray,
        duty: Any = 1.0,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        s_a_raw, s_b_raw, sq_llc = self.gate_decode.decode(
            t_sub, m_a_tot, m_b_tot, phi_c, f_s_rel, gate_mask, llc_mask, duty
        )
        _, da_p, da_n = self.leg_a_sw.step(s_a_raw, -i_s_pebb)  # i_s enters leg A
        _, db_p, db_n = self.leg_b_sw.step(s_b_raw, i_s_pebb)
        dp_s = da_p - db_p
        dn_s = da_n - db_n
        v_ab_sub = dp_s * V_PO - dn_s * V_ON
        i_P_sub = i_s_pebb * dp_s
        i_N_sub = i_s_pebb * dn_s
        return v_ab_sub, i_P_sub, i_N_sub, sq_llc


class PLHalfLink:
    """
    `pl_half_link.m` (`PMS 4.2`):
    Split MV DC-link capacitor bank ($C_{PO}, C_{ON}$) with bleeder resistors
    ($R_{bleed,PO}, R_{bleed,ON}$) and fault leakage conductance $G_{leak}$.
    """
    def __init__(self, P: AttrDict, Np: int, use_spread: bool = False):
        self.P = P
        self.Np = Np
        self.h = float(P.sim.Ts_plant_avg)
        pb = P.hw.pebb
        if use_spread:
            self.C_half_po = P.spread.C_half[:, 0].copy()
            self.C_half_on = P.spread.C_half[:, 1].copy()
            self.R_bleed_po = P.spread.R_bleed[:, 0].copy()
            self.R_bleed_on = P.spread.R_bleed[:, 1].copy()
        else:
            self.C_half_po = np.full(Np, pb.C_half, dtype=np.float64)
            self.C_half_on = np.full(Np, pb.C_half, dtype=np.float64)
            self.R_bleed_po = np.full(Np, pb.R_bleed, dtype=np.float64)
            self.R_bleed_on = np.full(Np, pb.R_bleed, dtype=np.float64)
        self.reset()

    def reset(self, V_half_0: Optional[float] = None) -> None:
        vh0 = float(self.P.hw.pebb.V_half_nom) if V_half_0 is None else float(V_half_0)
        self.V_PO = np.full(self.Np, vh0, dtype=np.float64)
        self.V_ON = np.full(self.Np, vh0, dtype=np.float64)

    def step(
        self,
        i_P_tot: np.ndarray,
        i_N_tot: np.ndarray,
        i_LLC1: np.ndarray,
        i_LLC2: np.ndarray,
        active_mask: np.ndarray,
        G_leak_po: np.ndarray,
        G_leak_on: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray]:
        i_net_po = (i_P_tot - i_LLC1) * active_mask - self.V_PO / self.R_bleed_po - G_leak_po * self.V_PO
        i_net_on = (-i_N_tot - i_LLC2) * active_mask - self.V_ON / self.R_bleed_on - G_leak_on * self.V_ON
        self.V_PO = np.clip(self.V_PO + (self.h / self.C_half_po) * i_net_po, 0.0, 1900.0)
        self.V_ON = np.clip(self.V_ON + (self.h / self.C_half_on) * i_net_on, 0.0, 1900.0)
        return self.V_PO, self.V_ON


class PLDCXAvg:
    """
    `pl_dcx_avg.m` (`PMS 4.3.2`):
    Backward-Euler averaged CLLC DCX model with FHA voltage gain curve $M(f_s/f_r)$,
    equivalent output inductance $L_{eq}$, spread output resistance $R_{out}$,
    and directional synchronous rectifier clamping.
    Also supports single-stage LLC fault disable (`llc1_en`, `llc2_en`).
    """
    def __init__(self, P: AttrDict, Np: int, use_spread: bool = False):
        self.P = P
        self.Np = Np
        self.h = float(P.sim.Ts_plant_avg)
        pb = P.hw.pebb
        if use_spread:
            self.R_out_1 = P.spread.R_out[:, 0].copy()
            self.R_out_2 = P.spread.R_out[:, 1].copy()
        else:
            self.R_out_1 = np.full(Np, pb.R_out, dtype=np.float64)
            self.R_out_2 = np.full(Np, pb.R_out, dtype=np.float64)
        # Condition of each tank relative to new: resistance, resonant frequency. Tests and studies change these.
        self.r_scale = np.ones((Np, 2), dtype=np.float64)
        self.f_r_scale = np.ones((Np, 2), dtype=np.float64)
        if use_spread:
            self.f_r_scale = np.sqrt(pb.L_r_half * pb.C_r / (P.spread.L_r_half * P.spread.C_r))
        self.reset()

    def reset(self) -> None:
        self.I_pole1 = np.zeros(self.Np, dtype=np.float64)
        self.I_pole2 = np.zeros(self.Np, dtype=np.float64)
        self.i_LLC1 = np.zeros(self.Np, dtype=np.float64)
        self.i_LLC2 = np.zeros(self.Np, dtype=np.float64)
        self.phi_tank = np.zeros((self.Np, 2), dtype=np.float64)
        self.psi_sec = np.zeros((self.Np, 2), dtype=np.float64)  # the diode bridge is in phase with the current
        self.R_now = np.column_stack([self.R_out_1, self.R_out_2])

    def set_temperature(self, T_mft: np.ndarray, T_j_llc: np.ndarray) -> None:
        """Resistance at the present winding and junction temperatures."""
        pb = self.P.hw.pebb
        k = (pb.w_R_mft * (1.0 + pb.alpha_cu * (T_mft - pb.T_R_ref))
             + (1.0 - pb.w_R_mft) * (1.0 + pb.alpha_mos * (T_j_llc - pb.T_R_ref)))
        self.R_now = np.column_stack([self.R_out_1, self.R_out_2]) * self.r_scale * k

    def _tank_angle(self, I: np.ndarray, V_pole: Any, f_rel: np.ndarray, R: np.ndarray) -> np.ndarray:
        """Angle of the tank current behind the primary bridge voltage, fundamental components (rad)."""
        pb = self.P.hw.pebb
        X = 2.0 * math.pi * pb.f_r * pb.L_r * (f_rel - 1.0 / f_rel)       # f_rel: switching over resonant frequency
        I1 = 0.5 * math.pi * I / pb.n_llc
        V2 = 4.0 / math.pi * pb.n_llc * V_pole + 8.0 / math.pi ** 2 * pb.n_llc ** 2 * R * I1
        return -np.arctan2(X * I1, np.maximum(V2, 1.0))

    def step(
        self,
        V_PO: np.ndarray,
        V_ON: np.ndarray,
        V_pos: np.ndarray,
        V_neg: np.ndarray,
        f_s_rel: np.ndarray,
        llc_rev: np.ndarray,
        llc1_mask: np.ndarray,
        llc2_mask: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        pb = self.P.hw.pebb
        h = self.h
        f_rel = np.clip(f_s_rel, *pb.f_s_rel)[:, None] / self.f_r_scale       # gain follows the distance to resonance
        k_v = np.interp(f_rel, self.P.curves.llc_gain.bp1, self.P.curves.llc_gain.table) / pb.n_llc
        denom1 = pb.L_eq + h * self.R_now[:, 0]
        denom2 = pb.L_eq + h * self.R_now[:, 1]

        I_p1_raw = (pb.L_eq * self.I_pole1 + h * (k_v[:, 0] * V_PO - V_pos)) / denom1
        I_p2_raw = (pb.L_eq * self.I_pole2 + h * (k_v[:, 1] * V_ON - V_neg)) / denom2
        I_p1_dir = np.where(llc_rev, np.minimum(I_p1_raw, 0.0), np.maximum(I_p1_raw, 0.0))
        I_p2_dir = np.where(llc_rev, np.minimum(I_p2_raw, 0.0), np.maximum(I_p2_raw, 0.0))

        self.I_pole1 = I_p1_dir * llc1_mask
        self.I_pole2 = I_p2_dir * llc2_mask

        # Conduction loss is the voltage drop across R; core loss is drawn from the links by the plant
        self.i_LLC1 = self.I_pole1 * k_v[:, 0]
        self.i_LLC2 = self.I_pole2 * k_v[:, 1]
        self.phi_tank = np.column_stack([
            self._tank_angle(self.I_pole1, V_pos, f_rel[:, 0], self.R_now[:, 0]),
            self._tank_angle(self.I_pole2, V_neg, f_rel[:, 1], self.R_now[:, 1])])
        return self.I_pole1, self.I_pole2, self.i_LLC1, self.i_LLC2

    def step_soft(self, V_PO: np.ndarray, V_ON: np.ndarray, V_pos: float, V_neg: float, f_s_rel: np.ndarray, duty: np.ndarray,
                  llc1_mask: np.ndarray, llc2_mask: np.ndarray, C_pole: float, llc_rev: Any = False) -> None:
        """
        Current-controlled operation above resonance: a current source. Fundamental component, current in phase with the diode
        bridge. Near full bus voltage the current is no longer a sine and this reads too high.
        """
        pb = self.P.hw.pebb
        k = 4.0 / math.pi
        for j, (V_half, V_pole, mask) in enumerate(((V_PO, V_pos, llc1_mask), (V_ON, V_neg, llc2_mask))):
            r = np.clip(f_s_rel, pb.f_s_rel[0], self.P.bus.f_soft_max) / self.f_r_scale[:, j]
            X = pb.Z_r * (r - 1.0 / r)
            R = 8.0 / math.pi ** 2 * pb.n_llc ** 2 * self.R_now[:, j]
            v1 = V_half * np.sin(0.5 * math.pi * duty)
            I = pb.n_llc * 2.0 / math.pi * k * np.sqrt(np.maximum(v1 ** 2 - (pb.n_llc * V_pole) ** 2, 0.0) / (X ** 2 + R ** 2))
            # One step may not carry the bus past the voltage at which the current ends
            I = np.minimum(I, 0.3 * np.maximum(v1 / pb.n_llc - V_pole, 0.0) * C_pole / (self.h * self.Np)) * mask
            i_link = I * (V_pole + self.R_now[:, j] * I) / np.maximum(V_half, 50.0)
            if np.any(llc_rev):                 # from the bus into the links
                v1 = pb.n_llc * V_pole * np.sin(0.5 * math.pi * duty)
                I_l = 2.0 / math.pi * k * np.sqrt(np.maximum(v1 ** 2 - V_half ** 2, 0.0) / (X ** 2 + R ** 2))
                # Small currents: separate triangular pulses, one per half cycle
                vi = pb.n_llc * max(V_pole, 1.0)
                vo = np.clip(V_half, 1.0, vi)
                I_l = np.maximum(I_l, 0.5 * math.pi * (vi - vo) * vi / vo * np.minimum(duty, vo / vi) ** 2 / np.maximum(X, 1e-3))
                I_l = np.minimum(I_l, 0.3 * np.maximum(vi - V_half, 0.0) * pb.C_half / self.h) * mask
                I = np.where(llc_rev, -I_l * (V_half + R * I_l) / max(V_pole, 50.0), I)
                i_link = np.where(llc_rev, -I_l, i_link)
            if j == 0:
                self.I_pole1, self.i_LLC1 = I, i_link
            else:
                self.I_pole2, self.i_LLC2 = I, i_link
        self.phi_tank = np.zeros((self.Np, 2), dtype=np.float64)


class PLCLLCTankSw:
    """
    `pl_cllc_tank_sw.m` (`PMS 4.3.1`):
    4-state trapezoidal CLLC resonant tank (`x = [i_2, v_Cr1, lam_m, v_Cr2]`) on `h_sw = 100 ns`
    with MFT core saturation LUT and predictor-corrector diode/SR zero-crossing commutation.
    """
    def __init__(self, P: AttrDict, Np: int):
        self.P = P
        self.Np = Np
        self.h_sw = float(P.sim.Ts_tank_sw)
        pb = P.hw.pebb
        # One set of matrices per tank and module (tank, module, 4, 4 or 3); the _T ones are views of the same memory
        self.Ad_tank, self.Bd_tank = np.zeros((2, Np, 4, 4)), np.zeros((2, Np, 4, 3))
        self.Ad_T, self.Bd_T = self.Ad_tank.swapaxes(2, 3), self.Bd_tank.swapaxes(2, 3)
        self.set_condition(np.ones((Np, 2)), np.ones((Np, 2)))
        self.reset()

    def set_condition(self, r_scale: np.ndarray, f_r_scale: np.ndarray) -> None:
        """Condition of each tank (module, tank) relative to new: resistance, and resonant frequency through its capacitors."""
        pb, I4 = self.P.hw.pebb, np.eye(4)
        self.r_scale, self.f_r_scale = np.array(r_scale, dtype=np.float64), np.array(f_r_scale, dtype=np.float64)
        for r, f in {(1.0, 1.0), *zip(self.r_scale.flat, self.f_r_scale.flat)}:
            Ac, Bc = pb.Ac.copy(), pb.Bc.copy()
            Ac[0, 0] *= r
            Ac[[1, 3], 0] *= f ** 2
            Bc[[0, 2], 2] *= r
            M_lhs = I4 - 0.5 * self.h_sw * Ac
            at = ((self.r_scale == r) & (self.f_r_scale == f)).T
            self.Ad_tank[at] = np.linalg.solve(M_lhs, I4 + 0.5 * self.h_sw * Ac)
            self.Bd_tank[at] = np.linalg.solve(M_lhs, self.h_sw * Bc)

    def reset(self) -> None:
        pb = self.P.hw.pebb
        self.x_tank1 = np.zeros((self.Np, 4), dtype=np.float64)
        self.x_tank2 = np.zeros((self.Np, 4), dtype=np.float64)
        self.x_tank1[:, 2] = pb.lam_init
        self.x_tank2[:, 2] = pb.lam_init
        self.acc = np.zeros((2, 4, self.Np), dtype=np.float64)   # tank; demodulated current (sine, cosine), secondary bridge (same)
        self.s_sec = np.zeros((2, self.Np), dtype=np.float64)    # voltage of the secondary bridge over that of its DC side
        self.phi_tank = np.zeros((self.Np, 2), dtype=np.float64)
        self.psi_sec = np.zeros((self.Np, 2), dtype=np.float64)
        self.n_acc = 0

    def end_step(self) -> None:
        """
        Once per millisecond: angle of the tank current against the primary gate signal, and of the secondary bridge
        voltage against that current. Off resonance the current is no sine, and its zero crossings are not those of its fundamental.
        """
        self.n_acc += 1
        if self.n_acc >= round(1e-3 / float(self.P.sim.Ts_plant_avg)):
            self.phi_tank = np.arctan2(self.acc[:, 1], np.maximum(self.acc[:, 0], 1e-9)).T.copy()
            psi = np.arctan2(self.acc[:, 3], np.maximum(self.acc[:, 2], 1e-9)).T - self.phi_tank
            self.psi_sec = np.where(self.acc[:, 0].T > 1e-6, psi, 0.0)
            self.acc[:] = 0.0
            self.n_acc = 0

    def _step_one_tank(
        self,
        x: np.ndarray,
        v1: np.ndarray,
        V_half: np.ndarray,
        V_pole: np.ndarray,
        rev: np.ndarray,
        tank: int,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        pb = self.P.hw.pebb
        n = pb.n_llc
        i_eps = 1e-3
        Ad_T, Bd_T = self.Ad_T[tank], self.Bd_T[tank]
        advance = lambda x, u: (x[:, None] @ Ad_T + u[:, None] @ Bd_T)[:, 0]

        sat = self.P.curves.mft_sat
        i_mag = lambda lam: np.interp(lam / pb.lam_base, sat.bp1, sat.table) * pb.im_base
        im = i_mag(x[:, 2])

        V2_mag = np.where(rev, V_half, n * V_pole)
        i2_prev = x[:, 0]
        s0 = np.where(np.abs(i2_prev) > i_eps, np.sign(i2_prev), 0.0)
        u0 = np.column_stack([v1, s0 * V2_mag, im])
        x_try = advance(x, u0)
        i2_try = x_try[:, 0]

        open_or_cross = (s0 == 0.0) | ((i2_prev * i2_try) < 0.0)
        u_open = np.column_stack([v1, np.zeros_like(v1), im])
        x_open = advance(x, u_open)
        v_open = x_open[:, 0] * (pb.L_r / self.h_sw)
        s_start = np.where(np.abs(v_open) > V2_mag, np.sign(v_open), 0.0)

        s_eff = np.where(open_or_cross, s_start, s0)
        still_off = open_or_cross & (s_start == 0.0)

        u_eff = np.column_stack([v1, s_eff * V2_mag, im])
        x_next = np.where(still_off[:, None], x_open, advance(x, u_eff))
        x_next[:, 0] = np.where(still_off, 0.0, x_next[:, 0])

        # While no current flows the secondary bridge blocks and its voltage floats: it is the open-circuit voltage, not zero
        self.s_sec[tank] = np.where(still_off, v_open / np.maximum(V2_mag, 1e-9), s_eff)

        # Mean over the step: the value at its start, times the voltage, would bring power into the tank from nowhere
        i1 = x_next[:, 0] + 0.5 * (im + i_mag(x_next[:, 2]))
        s1 = np.sign(v1)
        i_pri_rect = s1 * i1
        i_sec_rect = n * np.abs(x_next[:, 0])

        i_LLC = np.where(rev, -i_sec_rect / n, i_pri_rect)
        i_dc_raw = np.where(rev, -n * i_pri_rect, i_sec_rect)
        return x_next, i_LLC, i_dc_raw, i1

    def step_substep(
        self,
        sq_llc: np.ndarray,
        V_PO: np.ndarray,
        V_ON: np.ndarray,
        V_pos: np.ndarray,
        V_neg: np.ndarray,
        llc_rev: np.ndarray,
        llc1_mask: np.ndarray,
        llc2_mask: np.ndarray,
        phase: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        pb = self.P.hw.pebb
        v1_1 = np.where(llc_rev, pb.n_llc * V_pos, V_PO) * sq_llc * llc1_mask
        v1_2 = np.where(llc_rev, pb.n_llc * V_neg, V_ON) * sq_llc * llc2_mask
        self.x_tank1, i_l1, i_dc1, _ = self._step_one_tank(self.x_tank1, v1_1, V_PO, V_pos, llc_rev, 0)
        self.x_tank2, i_l2, i_dc2, _ = self._step_one_tank(self.x_tank2, v1_2, V_ON, V_neg, llc_rev, 1)
        ph = 2.0 * math.pi * phase
        for k, x in enumerate((self.x_tank1, self.x_tank2)):
            self.acc[k, 0] += x[:, 0] * np.sin(ph)
            self.acc[k, 1] += x[:, 0] * np.cos(ph)
            self.acc[k, 2] += self.s_sec[k] * np.sin(ph)
            self.acc[k, 3] += self.s_sec[k] * np.cos(ph)
        return i_l1 * llc1_mask, i_l2 * llc2_mask, i_dc1 * llc1_mask, i_dc2 * llc2_mask


class PLPoleCap:
    r"""
    `pl_pole_cap.m` (`PMS 4.4`):
    Accounts for per-PEBB output pole filter capacitor ($C_{dc} = 1\text{ mF}$, $R_{esr,dc} = 1\text{ m}\Omega$)
    and active module decoupling when a PEBB is bypassed (`OutputOpen`).
    """
    def __init__(self, P: AttrDict, Np: int):
        self.C_dc = float(P.hw.pebb.C_dc)
        self.R_esr = float(P.hw.pebb.R_esr_dc)
        self.Np = Np

    def compute(self, I_pole1: np.ndarray, I_pole2: np.ndarray, active_mask: np.ndarray) -> Tuple[np.ndarray, np.ndarray, float]:
        i_dc1_out = I_pole1 * active_mask
        i_dc2_out = I_pole2 * active_mask
        C_pebb_total = float(np.sum(active_mask)) * self.C_dc
        return i_dc1_out, i_dc2_out, C_pebb_total


class PLLoss:
    """
    `pl_loss.m` (`PMS 4.6.1`):
    Computes instantaneous semiconductor and magnetic power losses `[P_afe, P_llc1, P_llc2]` (W)
    including IGBT junction temperature coefficient (`+0.003 / degC` above `25 degC`).
    The same losses leave the electrical side: conduction loss of the DC-DC stage is the drop across its resistance, and
    `link_current` draws bridge and core losses from the link capacitors. Heat and efficiency therefore agree.
    The magnetizing current flows in the primary resistance only, a quarter period behind the load current, so its loss adds to
    that of the load. A switched tank takes this power from the link by itself (`switched`), otherwise `link_current` does.
    """
    def __init__(self, P: AttrDict, Np: int, use_spread: bool = False, switched: bool = False):
        self.switched = switched
        self.P = P
        self.Np = Np
        pb = P.hw.pebb
        if use_spread:
            self.R_on_afe = P.spread.R_on_afe[:, 0].copy()
        else:
            self.R_on_afe = np.full(Np, pb.R_on_afe, dtype=np.float64)
        self.i_link = np.zeros(Np, dtype=np.float64)

    def compute(
        self,
        i_s_pebb: np.ndarray,
        V_PO: np.ndarray,
        V_ON: np.ndarray,
        I_pole1: np.ndarray,
        I_pole2: np.ndarray,
        T_j: np.ndarray,
        gate_mask: np.ndarray,
        llc1_mask: np.ndarray,
        llc2_mask: np.ndarray,
        active_mask: np.ndarray,
        R_dcx: np.ndarray,
        f_s_rel: Any = 1.0,
        duty: Any = 1.0,
        soft: Any = False,
    ) -> np.ndarray:
        pb = self.P.hw.pebb
        i_abs = np.abs(i_s_pebb)
        temp_fac_afe = 1.0 + pb.alpha_afe * (T_j[:, 0] - pb.T_afe_ref)
        P_afe_loss = (
            2.0 * (pb.V_ce0_afe * i_abs + self.R_on_afe * temp_fac_afe * (i_s_pebb ** 2))
            + pb.k_sw_afe * pb.f_c * (V_PO + V_ON) * i_abs * 1e-6 * gate_mask
        ) * active_mask

        self.P_core = 0.5 * pb.P_core_nom * np.column_stack([llc1_mask, llc2_mask]) * active_mask[:, None]
        on = np.column_stack([llc1_mask, llc2_mask]) * active_mask[:, None]
        V_half = np.column_stack([V_PO, V_ON])
        I_m_pk, self.I_m_rms = (on * x for x in self.magnetizing_current(V_half, f_s_rel, duty))
        # Four switches per tank turn off once per cycle. At resonance the load current is zero then and the magnetizing current is
        # left; with current control they turn off near the peak of the load current (upper estimate)
        I_off = I_m_pk + np.reshape(soft, (-1, 1)) * 0.5 * np.pi / pb.n_llc * np.abs(np.column_stack([I_pole1, I_pole2]))
        self.P_off = on * 4.0 * pb.f_r * np.reshape(f_s_rel, (-1, 1)) * pb.e_off_llc * I_off * V_half
        self.P_mag = pb.R_1_tank * R_dcx / pb.R_out * self.I_m_rms ** 2
        P_llc1_loss = R_dcx[:, 0] * (I_pole1 ** 2) * active_mask + self.P_core[:, 0] + self.P_mag[:, 0] + self.P_off[:, 0]
        P_llc2_loss = R_dcx[:, 1] * (I_pole2 ** 2) * active_mask + self.P_core[:, 1] + self.P_mag[:, 1] + self.P_off[:, 1]
        P_link = P_afe_loss + self.P_core.sum(axis=1) + self.P_off.sum(axis=1) + (0.0 if self.switched else self.P_mag.sum(axis=1))
        # Without auxiliary supply the gate drivers are off
        self.i_link = np.where(V_PO + V_ON > pb.V_aux_min, P_link / np.maximum(V_PO + V_ON, pb.V_aux_min), 0.0)
        return np.column_stack([P_afe_loss, P_llc1_loss, P_llc2_loss])

    def magnetizing_current(self, V_half: np.ndarray, f_s_rel: Any = 1.0, duty: Any = 1.0) -> Tuple[np.ndarray, np.ndarray]:
        """Magnetizing current of each tank (A peak and rms, primary): a triangle, flat between the pulses when these are shorter."""
        pb, sat = self.P.hw.pebb, self.P.curves.mft_sat
        f_s_rel, duty = (np.broadcast_to(x, self.Np)[:, None] for x in (f_s_rel, duty))
        lam_pk = V_half * duty / (4.0 * pb.f_r * f_s_rel)
        peak = pb.im_base * np.interp(lam_pk / pb.lam_base, sat.bp1, sat.table)
        return peak, peak * np.sqrt(1.0 - 2.0 / 3.0 * duty)

    def link_current(self) -> np.ndarray:
        """Current drawn from each link by bridge and core losses in the last step (A)."""
        return self.i_link


class PLThermal:
    """
    `pl_thermal.m` (`PMS 4.6.2`):
    3-node Cauer/Foster RC thermal ladder (`T_j`, `T_c`, `T_p`) for `[AFE, LLC1, LLC2]`
    plus film capacitor hot-spot temperature `T_cap` and MFT winding hot-spot `T_mft`,
    with coolant loss-of-flow multiplier `k_th_noflow`.
    """
    def __init__(self, P: AttrDict, Np: int):
        self.P = P
        self.Np = Np
        self.h = float(P.sim.Ts_plant_avg)
        self.reset()

    def reset(self, T_0: Optional[float] = None) -> None:
        T0 = float(self.P.test.init.T_0) if T_0 is None else float(T_0)
        self.T_j = np.full((self.Np, 3), T0, dtype=np.float64)
        self.T_c = np.full((self.Np, 3), T0, dtype=np.float64)
        self.T_p = np.full((self.Np, 3), T0, dtype=np.float64)
        self.T_cap = np.full(self.Np, T0, dtype=np.float64)
        self.T_mft = np.full((self.Np, 2), T0, dtype=np.float64)     # winding hot spot of each transformer
        self.i_cap_sq = np.zeros(self.Np, dtype=np.float64)
        self.P_loss = np.zeros((self.Np, 3), dtype=np.float64)

    def step(
        self,
        P_loss: np.ndarray,
        T_cool_in_degC: float,
        coolant_flow_ok: bool,
        P_core: np.ndarray,
        i_cap: np.ndarray,
        P_off: Any = 0.0,
    ) -> Tuple[np.ndarray, np.ndarray]:
        pb = self.P.hw.pebb
        h = self.h
        self.P_loss = P_loss.copy()

        G_jc = 1.0 / pb.R_th_jc
        G_ch = 1.0 / pb.R_th_ch
        G_pa = (1.0 / pb.R_th_pa) if coolant_flow_ok else (1.0 / (pb.k_th_noflow * pb.R_th_pa))

        q_jc = (self.T_j - self.T_c) * G_jc
        q_cp = (self.T_c - self.T_p) * G_ch
        q_pa = (self.T_p - T_cool_in_degC) * G_pa

        self.T_j += (h / pb.C_th[0]) * (P_loss - q_jc)
        self.T_c += (h / pb.C_th[1]) * (q_jc - q_cp)
        self.T_p += (h / pb.C_th[2]) * (q_cp - q_pa)

        # Capacitor & MFT hot-spot first-order thermal dynamics (`PMS 4.6.2`)
        self.i_cap_sq += (h / pb.tau_i_cap) * (i_cap ** 2 - self.i_cap_sq)
        self.T_cap += (h / pb.tau_cap) * (pb.R_esr_half * pb.R_th_cap * self.i_cap_sq - (self.T_cap - T_cool_in_degC))
        P_mft = pb.w_R_mft * (P_loss[:, 1:3] - P_core - P_off) + P_core       # turn-off loss stays in the switches
        self.T_mft += (h / pb.tau_mft) * (pb.R_th_mft * P_mft - (self.T_mft - self.T_p[:, 1:3]))
        return self.T_j, np.max(self.T_j, axis=1)


class PLBypass:
    """
    `pl_bypass.m` (`PMS 4.7`):
    5-State Hardware Bypass State Machine per PEBB:
      - `0 = Normal`: Module in series with MV string (`byp_active = False`).
      - `1 = ThyristorOn`: Fast antiparallel thyristor crowbar fired (`t_thy = 10 us`, drop `V_thy + R_thy * |i|`).
      - `2 = LatchClosing`: Mechanical bypass contactor closing (`t_byp_latch = 20 ms`, thyristor still carrying current).
      - `3 = Latched`: Mechanical bypass contactor closed (`R_contactor = 0.5 mOhm`), LV output opening.
      - `4 = OutputOpen`: Module fully bypassed on AC side (`R_contactor * i`) and isolated on LV DC side (`byp_confirmed = True`).
    Supports `maint_reset` to return a bypassed PEBB to `Normal`.
    """
    STATE_NORMAL = 0
    STATE_THYRISTOR_ON = 1
    STATE_LATCH_CLOSING = 2
    STATE_LATCHED = 3
    STATE_OUTPUT_OPEN = 4

    def __init__(self, P: AttrDict, Np: int):
        self.P = P
        self.Np = Np
        self.h = float(P.sim.Ts_plant_avg)
        self.t_thy = float(P.hw.pebb.t_thy)
        self.t_latch = float(P.hw.pebb.t_byp_latch)
        self.V_thy = float(P.hw.pebb.V_thy)
        self.R_thy = float(P.hw.pebb.R_thy)
        self.R_contactor = float(P.hw.pebb.R_contactor)
        self.reset()

    def reset(self) -> None:
        self.state = np.zeros(self.Np, dtype=np.int32)
        self.timer = np.zeros(self.Np, dtype=np.float64)

    def step(
        self,
        byp_cmd: np.ndarray,
        i_s_pebb: np.ndarray,
        maint_reset: bool = False,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """
        Advances the 5-state bypass chart for all `Np` PEBBs.
        Returns `(byp_active, byp_confirmed, v_byp_drop)`:
          - `byp_active`: True whenever PEBB is in states 1..4 (crowbar or contactor conducting).
          - `byp_confirmed`: True when mechanical contactor has latched (states 3..4).
          - `v_byp_drop`: Voltage drop across bypass path when `byp_active` is True.
        """
        if maint_reset:
            rst = ~byp_cmd
            self.state = np.where(rst, self.STATE_NORMAL, self.state)
            self.timer = np.where(rst, 0.0, self.timer)

        # Advance timers for states already in 1, 2, 3
        in_seq = (self.state >= self.STATE_THYRISTOR_ON) & (self.state < self.STATE_OUTPUT_OPEN)
        self.timer = np.where(in_seq, self.timer + self.h, self.timer)

        # Evaluate transitions in reverse order (3->4, 2->3, 1->2, then 0->1)
        to_4 = (self.state == self.STATE_LATCHED) & (self.timer >= self.h - 1e-12)
        self.state = np.where(to_4, self.STATE_OUTPUT_OPEN, self.state)

        to_3 = (self.state == self.STATE_LATCH_CLOSING) & (self.timer >= self.t_latch - 0.5 * self.h)
        self.state = np.where(to_3, self.STATE_LATCHED, self.state)
        self.timer = np.where(to_3, 0.0, self.timer)

        to_2 = (self.state == self.STATE_THYRISTOR_ON) & (self.timer >= self.t_thy - 0.5 * self.h)
        self.state = np.where(to_2, self.STATE_LATCH_CLOSING, self.state)
        self.timer = np.where(to_2, 0.0, self.timer)

        trig = (self.state == self.STATE_NORMAL) & byp_cmd
        self.state = np.where(trig, self.STATE_THYRISTOR_ON, self.state)
        self.timer = np.where(trig, 0.0, self.timer)

        byp_active = self.state >= self.STATE_THYRISTOR_ON
        byp_confirmed = self.state >= self.STATE_LATCHED

        in_thy = (self.state == self.STATE_THYRISTOR_ON) | (self.state == self.STATE_LATCH_CLOSING)
        v_thy_drop = np.sign(i_s_pebb) * self.V_thy + self.R_thy * i_s_pebb
        v_cnt_drop = self.R_contactor * i_s_pebb
        v_byp_drop = np.where(in_thy, v_thy_drop, np.where(byp_confirmed, v_cnt_drop, 0.0))
        return byp_active, byp_confirmed, v_byp_drop


class PLPebbHw:
    """
    `pl_pebb_hw.m` (`PMS 4.8`):
    Generates PEBB hardware status indicators:
      - `aux_ready`: True after `V_dc = V_PO + V_ON > 300 V` continuously for `50 ms`
      - `coolant_ok`: True if `coolant_flow_ok` is True
      - `desat_flags`: `(Np, 12)` boolean array of gate-driver desaturation flags
      - `unprotected_leg_short`: True if a desat condition persists `> 3 us` without `afe_gate_en` being cleared
    """
    def __init__(self, P: AttrDict, Np: int):
        self.P = P
        self.Np = Np
        self.h = float(P.sim.Ts_plant_avg)
        self.reset()

    def reset(self, V_dc_0: float = 1360.0) -> None:
        self.aux_timer = np.full(self.Np, self.P.hw.pebb.t_aux if V_dc_0 > self.P.hw.pebb.V_aux_min else 0.0, dtype=np.float64)
        self.aux_ready = np.full(self.Np, V_dc_0 > self.P.hw.pebb.V_aux_min, dtype=bool)
        self.desat_flags = np.zeros((self.Np, 12), dtype=bool)
        self.desat_any = np.zeros(self.Np, dtype=bool)
        self.unprotected_short = np.zeros(self.Np, dtype=bool)

    def step(
        self,
        V_dc: np.ndarray,
        i_s_pebb: np.ndarray,
        afe_gate_en: np.ndarray,
        fi_pebb_id: int,
        fi_pebb_type: int,
        coolant_flow_ok: bool,
    ) -> Dict[str, Any]:
        pb = self.P.hw.pebb
        self.aux_timer = np.where(V_dc > pb.V_aux_min, np.minimum(self.aux_timer + self.h, pb.t_aux + 0.01), 0.0)
        self.aux_ready = self.aux_timer >= pb.t_aux - 0.5 * self.h

        self.desat_flags[:] = False
        i_desat_thr = float(self.P.ctl.prot.k_desat * self.P.sys.I_rated_pk)
        over_i = np.abs(i_s_pebb) > i_desat_thr
        if np.any(over_i):
            self.desat_flags[over_i, 0] = True
        if 1 <= fi_pebb_id <= self.Np and fi_pebb_type in (1, 4):
            self.desat_flags[fi_pebb_id - 1, 0] = True

        self.desat_any = np.any(self.desat_flags, axis=1)
        self.unprotected_short = self.desat_any & afe_gate_en
        return {
            "aux_ready": self.aux_ready.copy(),
            "coolant_ok": np.full(self.Np, bool(coolant_flow_ok), dtype=bool),
            "desat_flags": self.desat_flags.copy(),
            "desat_any": self.desat_any.copy(),
            "unprotected_short": self.unprotected_short.copy(),
        }


class PLPebb:
    """
    `pl_pebb.m` / `sst_pebb_plant` (`PMS 4`):
    Complete Modular PEBB Plant Subsystem encapsulating:
      - `PLAFEBlock` (`pl_afe_block`)
      - `PLHalfLink` (`pl_half_link`)
      - `PLDCXAvg` (`pl_dcx_avg`) & `PLCLLCTankSw` (`pl_cllc_tank_sw`)
      - `PLPoleCap` (`pl_pole_cap`)
      - `PLLoss` (`pl_loss`)
      - `PLThermal` (`pl_thermal`)
      - `PLBypass` (`pl_bypass`)
      - `PLPebbHw` (`pl_pebb_hw`)
    Also supports all internal PEBB fault modes (`PMS 7.4`):
      - `1 = IGBT short-circuit` (triggers desat + leg collapse if unprotected)
      - `2 = IGBT open-circuit` (half-wave clipping / rectifier asymmetry)
      - `3 = Half-link capacitor fault / ESR jump / leakage`
      - `4 = Gate-driver desaturation event`
      - `5 = MFT / insulation breakdown`
      - `6 = Single LLC stage failure` (`LLC1` disabled while `LLC2` continues -> half-link divergence!)
    """
    def __init__(
        self,
        P: AttrDict,
        Np: int,
        variant: str = "AVG",
        use_spread: bool = False,
        pinn_surrogate: Optional[Any] = None,
    ):
        self.P = P
        self.Np = Np
        self.variant = variant.upper()
        self.h = float(P.sim.Ts_plant_avg)
        self.h_sw = float(P.sim.Ts_tank_sw)

        self.afe = PLAFEBlock(P, Np, pinn_surrogate=pinn_surrogate)
        self.half_link = PLHalfLink(P, Np, use_spread=use_spread)
        self.dcx_avg = PLDCXAvg(P, Np, use_spread=use_spread)
        self.cllc_sw = PLCLLCTankSw(P, Np)
        self.pole_cap = PLPoleCap(P, Np)
        self.loss = PLLoss(P, Np, use_spread=use_spread, switched=self.variant == "SW")
        self.thermal = PLThermal(P, Np)
        self.bypass = PLBypass(P, Np)
        self.hw = PLPebbHw(P, Np)

    def reset(self, V_half_0: Optional[float] = None) -> None:
        self.afe.reset()
        self.half_link.reset(V_half_0)
        self.dcx_avg.reset()
        self.cllc_sw.reset()
        self.thermal.reset()
        self.bypass.reset()
        vh0 = float(self.P.hw.pebb.V_half_nom) if V_half_0 is None else float(V_half_0)
        self.hw.reset(2.0 * vh0)


# ==============================================================================
# 2. PHASE STRING SUB-COMPONENTS (`PMS 5`, `pl_precharge`, `pl_string_reactor`,
#    `pl_string_net`, `pl_phase`)
# ==============================================================================

class PLPrecharge:
    """
    `pl_precharge.m` (`PMS 5.1` & `6.2`):
    Per-phase pre-charge resistor $R_{pre}$ and bypass contactor with mechanical operate delay $t_{contactor} = 50\text{ ms}$.
    Note: Can operate either instantaneously (for fast inner-loop unit tests) or with realistic $t_{contactor}$ delay.
    """
    def __init__(self, P: AttrDict, use_delay: bool = False):
        self.R_pre = float(P.grid.R_pre)
        self.t_contactor = float(P.grid.t_contactor)
        self.h = float(P.sim.Ts_plant_avg)
        self.use_delay = use_delay
        self.reset()

    def reset(self, closed_0: bool = True) -> None:
        self.closed = bool(closed_0)
        self.timer = self.t_contactor if closed_0 else 0.0

    def step(self, bypass_cmd: bool) -> Tuple[np.ndarray, bool]:
        if not self.use_delay:
            self.closed = bool(bypass_cmd)
        else:
            if bypass_cmd and not self.closed:
                self.timer += self.h
                if self.timer >= self.t_contactor - 0.5 * self.h:
                    self.closed = True
            elif not bypass_cmd:
                self.closed = False
                self.timer = 0.0
        r_val = 0.0 if self.closed else self.R_pre
        return np.full(3, r_val, dtype=np.float64), self.closed


class PLStringNet:
    """
    `pl_string_net.m` (`PMS 5.1 & 5.2`):
    Solves the 3-phase isolated floating-star neutral voltage $v_{star}$ (`i_A + i_B + i_C = 0`)
    and resolves blocked-bridge antiparallel diode conduction across all 3 phase strings.
    """
    def __init__(self, Ng: int):
        self.Ng = Ng
        self.v_star = 0.0

    def reset(self) -> None:
        self.v_star = 0.0

    def solve(
        self,
        e_ac_node: np.ndarray,
        vg_str: np.ndarray,
        Vb_raw: np.ndarray,
        V_link_pebb: np.ndarray,
        v_ab_gated: np.ndarray,
        v_byp_drop: np.ndarray,
        diode_mask: np.ndarray,
        byp_active: np.ndarray,
        i_s: np.ndarray,
        i_P_gated: np.ndarray,
        i_N_gated: np.ndarray,
        Rt: np.ndarray,
        ac_circuit_closed: bool,
    ) -> Tuple[float, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        V_open_add = 0.0 if ac_circuit_closed else 1e9
        Vb_tot = Vb_raw + V_open_add
        is_diode_str = Vb_tot > 0.0
        flows = np.abs(i_s) > 1e-6
        c0 = (~is_diode_str) | flows
        n0 = int(np.sum(c0))

        v_byp_str = (v_byp_drop * byp_active).reshape(3, self.Ng).sum(axis=1)
        y_str = e_ac_node - (vg_str + v_byp_str)
        s_i = np.sign(i_s)

        if n0 >= 2:
            x_str = y_str - s_i * Vb_raw - Rt * i_s
            self.v_star = float(np.sum(x_str * c0) / max(n0, 1))
            u_str = y_str - self.v_star
            s_start = np.where(np.abs(u_str) > Vb_tot, np.sign(u_str), 0.0)
            s_con = np.where(flows, s_i, s_start)
        else:
            P_rot = np.array([1, 2, 0])
            d_pair = y_str - y_str[P_rot]
            thr_pair = Vb_tot + Vb_tot[P_rot]
            ex_pair = np.abs(d_pair) - thr_pair
            max_ex = float(np.max(ex_pair))
            if max_ex > 0.0:
                best = (ex_pair >= max_ex - 1e-9) & (ex_pair > 0.0)
                z = best.astype(np.float64) * np.sign(d_pair)
                Pt_rot = np.array([2, 0, 1])
                s_con = z - z[Pt_rot]
                onB = np.abs(s_con)
                yB = y_str - s_con * Vb_raw
                self.v_star = 0.5 * float(np.sum(yB * onB))
            else:
                s_con = np.zeros(3, dtype=np.float64)
                self.v_star = float(np.mean(y_str)) if ac_circuit_closed else 0.0

        v_open_str = y_str - self.v_star
        s_pebb = np.repeat(s_con, self.Ng)
        v_diode_pebb = s_pebb * V_link_pebb * diode_mask
        n_diode_str = diode_mask.reshape(3, self.Ng).sum(axis=1)
        v_open_per_pebb = np.repeat(v_open_str / np.maximum(n_diode_str, 1.0), self.Ng)

        v_pebb = np.where(
            byp_active,
            v_byp_drop,
            np.where(
                diode_mask > 0.5,
                np.where(s_pebb != 0.0, v_diode_pebb, v_open_per_pebb),
                v_ab_gated,
            ),
        )
        v_str_total = v_pebb.reshape(3, self.Ng).sum(axis=1)

        i_s_pebb = np.repeat(i_s, self.Ng)
        i_P_tot = np.where(diode_mask > 0.5, np.abs(i_s_pebb), i_P_gated)
        i_N_tot = np.where(diode_mask > 0.5, -np.abs(i_s_pebb), i_N_gated)
        return self.v_star, v_pebb, v_str_total, i_P_tot, i_N_tot, is_diode_str, s_con


class PLStringReactor:
    """
    `pl_string_reactor.m` (`PMS 5.1, 5.3, 5.4`):
    Integrates the 3-phase string current `i_s` across `L_str`, `R_str + R_add` with
    zero-crossing reset during blocked-bridge diode operation.
    Also models the optional `GRID_COMMONMODE` parasitic enclosure capacitance $C_{cm,pebb}$
    and common-mode ground current $i_{cm}$ (`PMS 5.4`).
    """
    def __init__(self, P: AttrDict, enable_common_mode: bool = False):
        self.P = P
        self.h = float(P.sim.Ts_plant_avg)
        self.enable_common_mode = enable_common_mode
        self.C_cm_total = 3.0 * float(P.grid.N_inst) * float(P.hw.pebb.C_cm_pebb)
        self.R_cm_damp = float(P.hw.pebb.R_cm_damp)
        self.reset()

    def reset(self, i_s_0: Optional[np.ndarray] = None) -> None:
        self.i_s = np.zeros(3, dtype=np.float64) if i_s_0 is None else np.array(i_s_0, dtype=np.float64).copy()
        self.di_dt = np.zeros(3, dtype=np.float64)
        self.v_star_prev = 0.0
        self.i_cm = 0.0

    def step(
        self,
        e_ac_node: np.ndarray,
        v_star: float,
        v_str_total: np.ndarray,
        L_str: float,
        Rt: np.ndarray,
        is_diode_str: np.ndarray,
        s_con: np.ndarray,
        ac_circuit_closed: bool,
    ) -> Tuple[np.ndarray, np.ndarray, float]:
        v_L = e_ac_node - v_star - v_str_total - Rt * self.i_s
        self.di_dt = v_L / L_str
        i_s_next = self.i_s + self.h * self.di_dt
        rst_str = is_diode_str & ((s_con == 0.0) | ((self.i_s * i_s_next) < 0.0))
        self.i_s = np.where(rst_str, 0.0, i_s_next)
        if not ac_circuit_closed:
            self.i_s[:] = 0.0
            self.di_dt[:] = 0.0

        # Common-mode ground current `i_cm = C_cm_total * dv_star/dt` (`PMS 5.4`)
        dv_star_dt = (v_star - self.v_star_prev) / self.h
        self.v_star_prev = v_star
        if self.enable_common_mode:
            self.i_cm = self.C_cm_total * dv_star_dt
        else:
            self.i_cm = 0.0
        return self.i_s, self.di_dt, self.i_cm


class PLPhase:
    """
    `pl_phase.m` / `sst_phase_plant` (`PMS 5`):
    3-Phase Cascaded String Container assembling:
      - `PLPebb` (`3 * N_inst` vectorized PEBBs across Phases A, B, C)
      - `PLPrecharge` (`pl_precharge`)
      - `PLStringNet` (`pl_string_net`)
      - `PLStringReactor` (`pl_string_reactor`)
    """
    def __init__(
        self,
        P: AttrDict,
        variant: str = "AVG",
        use_spread: bool = False,
        pinn_surrogate: Optional[Any] = None,
        enable_common_mode: bool = False,
    ):
        self.P = P
        self.Ng = int(P.grid.N_inst)
        self.Np = 3 * self.Ng
        self.pebbs = PLPebb(P, self.Np, variant=variant, use_spread=use_spread, pinn_surrogate=pinn_surrogate)
        self.precharge = PLPrecharge(P, use_delay=False)
        self.string_net = PLStringNet(self.Ng)
        self.reactor = PLStringReactor(P, enable_common_mode=enable_common_mode)

    def reset(self, V_half_0: Optional[float] = None, i_s_0: Optional[np.ndarray] = None) -> None:
        self.pebbs.reset(V_half_0)
        self.precharge.reset(closed_0=True)
        self.string_net.reset()
        self.reactor.reset(i_s_0)


# ==============================================================================
# 3. MV GRID, BREAKER, FAULT & ISLAND SUB-COMPONENTS (`PMS 6.1, 6.2, 6.6, 7.2`)
# ==============================================================================

class PLGridSource:
    """
    `pl_grid_source.m` (`PMS 6.1.1`):
    Programmable 3-phase MV utility EMF source with positive-sequence sag/swell,
    phase jump, negative-sequence unbalance, frequency deviation/RoCoF, and
    5th/7th/11th/13th/17th harmonic background distortion.
    """
    def __init__(self, P: AttrDict):
        self.P = P
        self.h = float(P.sim.Ts_plant_avg)
        self.phi_3 = np.array([0.0, -2.0 * math.pi / 3.0, 2.0 * math.pi / 3.0], dtype=np.float64)
        self.reset()

    def reset(self, theta_grid_0: float = 0.0) -> None:
        self.theta_grid = float(theta_grid_0)
        self.e_grid = self.P.grid.V_phase_pk * np.sin(self.theta_grid + self.phi_3)

    def step(
        self,
        V_pos_seq_pu: float,
        V_neg_seq_pu: float,
        delta_neg_rad: float,
        f_grid_Hz: float,
        dphi_grid_rad: float,
        V_harm_pu: np.ndarray,
    ) -> Tuple[np.ndarray, float]:
        theta_now = self.theta_grid
        e_pos = V_pos_seq_pu * np.sin(theta_now + self.phi_3 + dphi_grid_rad)
        e_neg = V_neg_seq_pu * np.sin(-theta_now + self.phi_3 + delta_neg_rad)
        e_harm = np.zeros(3, dtype=np.float64)
        if np.any(V_harm_pu != 0.0):
            for idx_h, h_ord in enumerate(self.P.grid.h_harm_bg):
                e_harm += V_harm_pu[idx_h] * np.sin(h_ord * (theta_now + self.phi_3))
        self.e_grid = self.P.grid.V_phase_pk * (e_pos + e_neg + e_harm)
        self.theta_grid = (theta_now + 2.0 * math.pi * f_grid_Hz * self.h) % (2.0 * math.pi)
        return self.e_grid, theta_now


class PLFaultGen:
    """
    `pl_fault_gen.m` (`PMS 6.1.3 & 7.2`):
    Models both:
      1. Fractional Thevenin impedance reduction (`dLg_fault`, `SCR_step_pu`)
      2. Symmetrical and asymmetrical AC fault network at PCC:
         - `0 = None`
         - `1 = 3-phase symmetrical fault` (`R_fault_Ohm`)
         - `2 = Line-to-line (B-C) fault`
         - `3 = Single-line-to-ground (Phase A) fault`
         - `4 = Double-line-to-ground (B-C-G) fault`
    """
    def __init__(self, P: AttrDict):
        self.P = P

    def apply(
        self,
        e_grid_raw: np.ndarray,
        fault_type: int,
        R_fault_Ohm: float,
        dLg_fault: float,
        SCR_step_pu: float,
    ) -> Tuple[np.ndarray, float, float]:
        e_faulted = e_grid_raw.copy()
        R_g_nom = max(float(self.P.grid.R_g), 0.1)
        Z_g_nom = math.hypot(float(self.P.grid.R_g), float(self.P.grid.w_nom * self.P.grid.L_g))
        Z_base = max(Z_g_nom, R_g_nom)

        if fault_type == 1:  # 3ph fault
            k_f = R_fault_Ohm / (R_fault_Ohm + Z_base)
            e_faulted *= min(k_f, 1.0)
        elif fault_type == 3:  # SLG phase A
            k_f = R_fault_Ohm / (R_fault_Ohm + Z_base)
            e_faulted[0] *= min(k_f, 1.0)
        elif fault_type == 2:  # LL (B-C)
            k_f = R_fault_Ohm / (R_fault_Ohm + 2.0 * Z_base)
            v_bc_avg = 0.5 * (e_faulted[1] + e_faulted[2])
            v_bc_diff = 0.5 * (e_faulted[1] - e_faulted[2]) * min(k_f, 1.0)
            e_faulted[1] = v_bc_avg + v_bc_diff
            e_faulted[2] = v_bc_avg - v_bc_diff
        elif fault_type == 4:  # LLG (B-C-G)
            k_f = R_fault_Ohm / (R_fault_Ohm + Z_base)
            v_bc_avg = 0.5 * (e_faulted[1] + e_faulted[2]) * min(k_f, 1.0)
            e_faulted[1] = v_bc_avg
            e_faulted[2] = v_bc_avg

        k_lg = max(0.02, (1.0 - dLg_fault) * (1.0 + SCR_step_pu))
        L_g_eff = float(self.P.grid.L_g) * k_lg
        R_g_eff = float(self.P.grid.R_g) * max(0.02, 1.0 - dLg_fault)
        return e_faulted, L_g_eff, R_g_eff


class PLMVBreaker:
    """
    `pl_mv_breaker.m` (`PMS 6.2`):
    3-pole MV vacuum circuit breaker with mechanical close delay $t_{cb} = 60\text{ ms}$
    and optional current zero-crossing pole opening.
    """
    def __init__(self, P: AttrDict, zero_cross_open: bool = False):
        self.t_cb = float(P.grid.t_cb)
        self.h = float(P.sim.Ts_plant_avg)
        self.zero_cross_open = zero_cross_open
        self.reset()

    def reset(self, closed_0: bool = True) -> None:
        self.closed = bool(closed_0)
        self.pole_closed = np.full(3, bool(closed_0), dtype=bool)
        self.trip_latched = False
        self.timer = 0.0
        self.i_prev = np.zeros(3, dtype=np.float64)

    def step(self, trip_cmd: bool, close_cmd: bool, ext_open: bool, i_s: Optional[np.ndarray] = None) -> bool:
        if trip_cmd or ext_open:
            if not self.zero_cross_open or i_s is None:
                self.closed = False
                self.pole_closed[:] = False
                self.timer = 0.0
            else:
                self.trip_latched = True
                zc = (np.abs(i_s) < 2.0) | ((i_s * self.i_prev) <= 0.0)
                self.pole_closed = self.pole_closed & (~zc)
                self.closed = bool(np.any(self.pole_closed))
                if not self.closed:
                    self.trip_latched = False
                self.timer = 0.0
        elif close_cmd and not self.closed:
            self.timer += self.h
            if self.timer >= self.t_cb - 0.5 * self.h:
                self.closed = True
                self.pole_closed[:] = True
                self.trip_latched = False
        if i_s is not None:
            self.i_prev = i_s.copy()
        return self.closed


class PLGridCable:
    r"""
    `pl_grid_cable.m` (`PMS 6.1 & 6.1.2` - `GRID_CABLE` & Input `LCL` Harmonic Filter):
    Models:
      1. `GRID_CABLE`: Underground MV feeder shunt capacitance $C_f$ at the PCC node (no loss of its own).
      2. Damping branch at the PCC: `C_damp` and `R_damp` in series per phase, star point not earthed. In the 35 kV and
         34.5 kV classes by default, with or without a cable (docs/DESIGN_BASIS.md). Not used together with the LCL filter.
      3. `LCL` Input Harmonic Filter (`lcl_mode=True`): Splits the string reactor into
         converter-side $L_{s,1} = k_{lcl} L_s$ and grid-side $L_{s,2} = (1 - k_{lcl}) L_s$
         with shunt filter capacitor $C_f$ and passive damping resistor $R_{d,f} = \frac{1}{3\omega_{res} C_f}$.
    """
    def __init__(self, P: AttrDict, lcl_mode: bool = False, k_lcl: float = 0.7, cable: bool = True):
        self.P = P
        self.h = float(P.sim.Ts_plant_avg)
        self.C_f = float(P.grid.C_f)
        self.lcl_mode = bool(lcl_mode)
        self.k_lcl = float(k_lcl)
        L1 = self.k_lcl * float(P.grid.L_s)
        L2 = (1.0 - self.k_lcl) * float(P.grid.L_s) + float(P.grid.L_g)
        L_eq = (L1 * L2) / max(L1 + L2, 1e-6)
        self.w_res = 1.0 / math.sqrt(max(L_eq * self.C_f, 1e-12))
        self.f_res_Hz = self.w_res / (2.0 * math.pi)
        self.R_d_f = (1.0 / (3.0 * self.w_res * self.C_f)) if self.lcl_mode else 0.0
        self.C_node = self.C_f if cable else 0.0
        self.C_damp = 0.0 if self.lcl_mode else float(P.grid.C_damp)
        self.R_damp = float(P.grid.R_damp)
        self.is_node = self.C_node > 0.0 or self.C_damp > 0.0  # the PCC voltage is a state of its own
        self._key, self._M = None, None
        self.reset()

    def reset(self, v_0: Optional[np.ndarray] = None, i_g_0: Optional[np.ndarray] = None) -> None:
        self.v_cf = np.zeros(3, dtype=np.float64) if v_0 is None else v_0.copy()
        self.v_cable = self.v_cf.copy()
        self.v_damp = self.v_cf.copy()
        self.i_g_cable = np.zeros(3, dtype=np.float64) if i_g_0 is None else i_g_0.copy()

    def get_Split_Impedance(self, enabled: bool) -> Tuple[float, float, float, float]:
        """Returns `(L_s1, R_s1, L_s2_add, R_s2_add)` for converter and grid branches."""
        L_s = float(self.P.grid.L_s)
        R_s = float(self.P.grid.R_s)
        if enabled and self.lcl_mode:
            return self.k_lcl * L_s, self.k_lcl * R_s, (1.0 - self.k_lcl) * L_s, (1.0 - self.k_lcl) * R_s
        return L_s, R_s, 0.0, 0.0

    def step(
        self,
        enabled: bool,
        e_grid: np.ndarray,
        i_in_node: np.ndarray,
        i_s: np.ndarray,
        di_dt: np.ndarray,
        L_g_eff: float,
        R_g_eff: float,
    ) -> np.ndarray:
        if enabled and self.lcl_mode:
            _, _, L_s2_add, R_s2_add = self.get_Split_Impedance(True)
            L_g_tot = max(L_g_eff + L_s2_add, 1e-5)
            R_g_tot = R_g_eff + R_s2_add

            di_g = (e_grid - R_g_tot * self.i_g_cable - self.v_cable) / L_g_tot
            self.i_g_cable = self.i_g_cable + self.h * di_g
            i_cf = self.i_g_cable + i_in_node
            self.v_cf = self.v_cf + (self.h / max(self.C_f, 1e-12)) * i_cf
            self.v_cable = self.v_cf + self.R_d_f * i_cf
            return self.v_cable.copy()
        if enabled and self.is_node:
            if self._key != (L_g_eff, R_g_eff):
                self._key, self._M = (L_g_eff, R_g_eff), self._transition(max(L_g_eff, 1e-5), R_g_eff)
            x = self._M @ np.stack([self.i_g_cable, self.v_cf, self.v_damp, e_grid, i_in_node])
            self.i_g_cable, self.v_cf, self.v_damp = x[0], x[1], x[2]
            if not self.C_node:  # without a cable the branch alone sets the voltage
                self.v_cf = self.v_damp + self.R_damp * (self.i_g_cable + i_in_node)
            self.v_cable = self.v_cf.copy()
            return self.v_cable.copy()
        v_pcc_conn = e_grid - R_g_eff * i_s - L_g_eff * di_dt
        self.v_cf = v_pcc_conn.copy()
        self.v_cable = v_pcc_conn.copy()
        self.i_g_cable = -i_in_node
        if self.C_damp:  # the branch stays on the grid side of an open breaker
            i_d = (v_pcc_conn - self.v_damp) / (self.R_damp + self.h / self.C_damp)
            self.v_damp = self.v_damp + self.h / self.C_damp * i_d
            self.i_g_cable = self.i_g_cable + i_d
        return v_pcc_conn

    def _transition(self, L_g: float, R_g: float) -> np.ndarray:
        """Exact solution over one plant step of grid inductance, cable and damping branch (source and string current held)."""
        A = np.zeros((5, 5))  # i_g, v_cable, v_damp; inputs e_grid, i_in
        A[0, 0], A[0, 3] = -R_g / L_g, 1.0 / L_g
        if self.C_node:
            A[0, 1] = -1.0 / L_g
            A[1, 0] = A[1, 4] = 1.0 / self.C_node
            if self.C_damp:
                A[1, 1], A[1, 2] = -1.0 / (self.R_damp * self.C_node), 1.0 / (self.R_damp * self.C_node)
                A[2, 1], A[2, 2] = 1.0 / (self.R_damp * self.C_damp), -1.0 / (self.R_damp * self.C_damp)
        else:
            A[0, 0] -= self.R_damp / L_g
            A[0, 2], A[0, 4] = -1.0 / L_g, -self.R_damp / L_g
            A[2, 0] = A[2, 4] = 1.0 / self.C_damp
        n = max(0, int(math.ceil(math.log2(max(np.abs(A * self.h).sum(axis=1).max(), 1e-9)))) + 4)
        X = A * self.h / 2.0 ** n
        M = np.eye(5) + X @ (np.eye(5) + X / 2.0 @ (np.eye(5) + X / 3.0 @ (np.eye(5) + X / 4.0 @ (np.eye(5) + X / 5.0))))
        for _ in range(n):
            M = M @ M
        return M


PLInputLCLFilter = PLGridCable


class PLIslandRLC:
    """
    `pl_island_rlc.m` (`PMS 6.6.1` - `ISLAND_RLC`):
    IEEE 1547.1 resonant parallel RLC island load ($Q_f = 1.0$ at $60\text{ Hz}$)
    using symplectic Euler integration.
    """
    def __init__(self, P: AttrDict):
        self.P = P
        self.h = float(P.sim.Ts_plant_avg)
        self.reset()

    def reset(self, v_0: Optional[np.ndarray] = None) -> None:
        self.v_isl = np.zeros(3, dtype=np.float64) if v_0 is None else v_0.copy()
        self.i_L_isl = np.zeros(3, dtype=np.float64)

    def step(self, active: bool, i_in: np.ndarray, v_pcc_conn: np.ndarray, dP_isl: float) -> np.ndarray:
        isl = self.P.island
        if not active:
            self.v_isl = v_pcc_conn.copy()
            self.i_L_isl = np.zeros(3, dtype=np.float64)
        else:
            self.i_L_isl = self.i_L_isl + (self.h / isl.L_island) * self.v_isl
            i_R = (1.0 + dP_isl) * self.v_isl / max(isl.R_island, 1e-6)
            i_C = i_in - i_R - self.i_L_isl
            self.v_isl = self.v_isl + (self.h / max(isl.C_island, 1e-12)) * i_C
        return self.v_isl


class PLIslandDead:
    r"""
    `pl_island_dead.m` (`PMS 6.6.2` - `ISLAND_DEAD`):
    De-energized MV feeder cable capacitance + unloaded saturable distribution transformer
    with residual core flux linkage $\lambda_0 = [0.6, -0.3, -0.3]\lambda_{base}$ + auxiliary load.
    Used for Black-Start (`M7_BlackStart`) soft-magnetization verification.
    """
    def __init__(self, P: AttrDict):
        self.P = P
        self.h = float(P.sim.Ts_plant_avg)
        self.reset()

    def reset(self) -> None:
        self.v_dead = np.zeros(3, dtype=np.float64)
        self.lam_xfmr = self.P.island.lam_0_xfmr.copy()
        self.i_mag_xfmr = np.zeros(3, dtype=np.float64)

    def step(self, active: bool, i_in: np.ndarray) -> np.ndarray:
        isl = self.P.island
        if not active:
            self.v_dead = np.zeros(3, dtype=np.float64)
            self.lam_xfmr = isl.lam_0_xfmr.copy()
            self.i_mag_xfmr = np.zeros(3, dtype=np.float64)
        else:
            self.lam_xfmr = self.lam_xfmr + self.h * self.v_dead
            lam_pu = self.lam_xfmr / isl.lam_base_xfmr
            im_pu = np.interp(lam_pu, self.P.curves.xfmr_sat.bp1, self.P.curves.xfmr_sat.table)
            self.i_mag_xfmr = im_pu * isl.I_base_xfmr
            i_R_aux = self.v_dead / max(isl.R_load_island, 1e-6)
            self.v_dead = self.v_dead + (self.h / max(isl.C_cable_island, 1e-12)) * (i_in - self.i_mag_xfmr - i_R_aux)
        return self.v_dead


class PLIslandGenset:
    """
    `pl_island_genset.m` (`PMS 6.6.3` - `ISLAND_GENSET`):
    Backup synchronous diesel/gas generator with swing equation ($2H, D$),
    droop governor ($R_{gov}, \tau_{gov}$), AVR ($K_{avr}, \tau_{avr}$), and automatic synchronizer.
    """
    def __init__(self, P: AttrDict):
        self.P = P
        self.h = float(P.sim.Ts_plant_avg)
        self.phi_3 = np.array([0.0, -2.0 * math.pi / 3.0, 2.0 * math.pi / 3.0], dtype=np.float64)
        self.reset()

    def reset(self, v_0: Optional[np.ndarray] = None, theta_0: float = 0.0) -> None:
        isl = self.P.island
        self.v_gen_pcc = np.zeros(3, dtype=np.float64) if v_0 is None else v_0.copy()
        self.w_gen_pu = 1.0
        self.th_gen = float(theta_0)
        self.Pm_gen_pu = float(isl.P_load_island / isl.S_gen)
        self.Efd_gen_pu = 1.0
        self.i_gen = np.zeros(3, dtype=np.float64)
        self.gen_sync_timer = 0.0
        self.gen_brk_closed = False

    def step(self, active: bool, i_in: np.ndarray, v_pcc_conn: np.ndarray, theta_grid: float, dP_isl: float) -> np.ndarray:
        isl = self.P.island
        h = self.h
        if not active:
            self.v_gen_pcc = v_pcc_conn.copy()
            self.w_gen_pu = 1.0
            self.th_gen = theta_grid
            self.Pm_gen_pu = float(isl.P_load_island / isl.S_gen)
            self.Efd_gen_pu = 1.0
            self.i_gen = np.zeros(3, dtype=np.float64)
            self.gen_sync_timer = 0.0
            self.gen_brk_closed = False
        else:
            e_gen = self.Efd_gen_pu * self.P.grid.V_phase_pk * np.sin(self.th_gen + self.phi_3)
            dv_pu = float(np.max(np.abs(e_gen - self.v_gen_pcc)) / self.P.grid.V_phase_pk)
            if not self.gen_brk_closed:
                if dv_pu < self.P.grid.dV_genset_sync:
                    self.gen_sync_timer += h
                    if self.gen_sync_timer >= self.P.grid.t_genset_sync:
                        self.gen_brk_closed = True
                else:
                    self.gen_sync_timer = 0.0

            G_load_isl = (1.0 + dP_isl) * isl.P_load_island / (self.P.grid.V_LL ** 2)
            C_node_gen = max(isl.C_cable_island, 2e-6)
            if self.gen_brk_closed:
                di_gen = (e_gen - isl.R_gen * self.i_gen - self.v_gen_pcc) / max(isl.L_gen, 1e-4)
                self.i_gen = self.i_gen + h * di_gen
            else:
                self.i_gen = np.zeros(3, dtype=np.float64)

            i_load_isl = G_load_isl * self.v_gen_pcc
            self.v_gen_pcc = self.v_gen_pcc + (h / C_node_gen) * (i_in + self.i_gen - i_load_isl)

            Pe_pu = float(np.sum(self.v_gen_pcc * self.i_gen)) / isl.S_gen
            Pm_cmd = np.clip(float(isl.P_load_island / isl.S_gen) + (1.0 - self.w_gen_pu) / isl.R_gov, 0.0, 1.2)
            self.Pm_gen_pu += (h / isl.tau_gov) * (Pm_cmd - self.Pm_gen_pu)
            dw_pu = (self.Pm_gen_pu - Pe_pu - isl.D_gen * (self.w_gen_pu - 1.0)) / (2.0 * isl.H_gen)
            self.w_gen_pu = float(np.clip(self.w_gen_pu + h * dw_pu, 0.85, 1.15))
            self.th_gen = (self.th_gen + h * self.P.grid.w_nom * self.w_gen_pu) % (2.0 * math.pi)

            Vt_pk = float(np.sqrt(2.0 / 3.0 * np.sum(self.v_gen_pcc ** 2)))
            Vt_pu = Vt_pk / self.P.grid.V_phase_pk
            Efd_cmd = np.clip(1.0 + isl.K_avr * (1.0 - Vt_pu), 0.0, 2.0)
            self.Efd_gen_pu += (h / isl.tau_avr) * (Efd_cmd - self.Efd_gen_pu)
        return self.v_gen_pcc


class PLIslandSST2:
    """
    `PMS 6.6.4` (`ISLAND_SST2` - Parallel Second SST Unit):
    Averaged Thevenin-equivalent second SST unit operating under $P\text{–}f$ and $Q\text{–}V$ droop
    on the shared MV island bus for parallel GFM load-sharing verification.
    """
    def __init__(self, P: AttrDict):
        self.P = P
        self.h = float(P.sim.Ts_plant_avg)
        self.phi_3 = np.array([0.0, -2.0 * math.pi / 3.0, 2.0 * math.pi / 3.0], dtype=np.float64)
        self.reset()

    def reset(self, v_0: Optional[np.ndarray] = None, theta_0: float = 0.0) -> None:
        self.v_sst2_pcc = np.zeros(3, dtype=np.float64) if v_0 is None else v_0.copy()
        self.w_sst2_pu = 1.0
        self.th_sst2 = float(theta_0)
        self.v_mag_pu = 1.0
        self.i_sst2 = np.zeros(3, dtype=np.float64)
        self.P_filt_pu = float(self.P.grid.P_sst2_ref)
        self.Q_filt_pu = 0.0

    def step(self, active: bool, i_in: np.ndarray, v_pcc_conn: np.ndarray, theta_grid: float, dP_isl: float) -> np.ndarray:
        isl = self.P.island
        gfm = self.P.ctl.gfm
        h = self.h
        if not active:
            self.v_sst2_pcc = v_pcc_conn.copy()
            self.w_sst2_pu = 1.0
            self.th_sst2 = theta_grid
            self.v_mag_pu = 1.0
            self.i_sst2 = np.zeros(3, dtype=np.float64)
            self.P_filt_pu = float(self.P.grid.P_sst2_ref)
            self.Q_filt_pu = 0.0
        else:
            e_sst2 = self.v_mag_pu * self.P.grid.V_phase_pk * np.sin(self.th_sst2 + self.phi_3)
            L_s2 = float(self.P.grid.L_s)
            R_s2 = float(self.P.grid.R_s)
            di_s2 = (e_sst2 - R_s2 * self.i_sst2 - self.v_sst2_pcc) / max(L_s2, 1e-4)
            self.i_sst2 = self.i_sst2 + h * di_s2

            G_load_isl = (1.0 + dP_isl) * isl.P_load_island / (self.P.grid.V_LL ** 2)
            C_node = max(isl.C_cable_island, 2e-6)
            i_load = G_load_isl * self.v_sst2_pcc
            self.v_sst2_pcc = self.v_sst2_pcc + (h / C_node) * (i_in + self.i_sst2 - i_load)

            P_pu = float(np.sum(self.v_sst2_pcc * self.i_sst2)) / float(self.P.sys.P_rated)
            self.P_filt_pu += (h / self.P.grid.tau_sst2) * (P_pu - self.P_filt_pu)
            self.w_sst2_pu = 1.0 + gfm.m_p * (self.P.grid.P_sst2_ref - self.P_filt_pu)
            self.th_sst2 = (self.th_sst2 + h * self.P.grid.w_nom * self.w_sst2_pu) % (2.0 * math.pi)

            Vt_pk = float(np.sqrt(2.0 / 3.0 * np.sum(self.v_sst2_pcc ** 2)))
            Vt_pu = Vt_pk / self.P.grid.V_phase_pk
            self.v_mag_pu = float(np.clip(1.0 + gfm.n_q * (1.0 - Vt_pu), 0.85, 1.15))
        return self.v_sst2_pcc


class PLPCC:
    """
    `pl_pcc.m` (`PMS 6.1`):
    Reconstructs the true 3-phase PCC terminal voltage `v_pcc` across Grid-Connected,
    Feeder-Cable, Islanded (`RLC`, `DEAD`, `GENSET`, `SST2`), or Open-Terminal modes.
    """
    @staticmethod
    def select(
        brk_closed: bool,
        island_mode: int,
        v_pcc_conn: np.ndarray,
        v_pcc_isl: np.ndarray,
        v_star: float,
        v_str_total: np.ndarray,
    ) -> np.ndarray:
        if brk_closed:
            return v_pcc_conn.copy()
        elif island_mode in (1, 2, 3, 4):
            return v_pcc_isl.copy()
        else:
            return v_star + v_str_total


class PLGrid:
    """
    `pl_grid.m` (`PMS 6.1, 6.2, 6.6, 7.2`):
    Complete MV AC Grid, Breaker, Fault & Island Subsystem Container.
    """
    def __init__(
        self,
        P: AttrDict,
        island_mode: int = 0,
        cable_present: bool = False,
        lcl_filter_present: bool = False,
        zero_cross_breaker: bool = False,
    ):
        self.P = P
        self.island_mode = int(island_mode)
        self.cable_present = bool(cable_present or lcl_filter_present)
        self.lcl_filter_present = bool(lcl_filter_present)
        self.source = PLGridSource(P)
        self.fault_gen = PLFaultGen(P)
        self.breaker = PLMVBreaker(P, zero_cross_open=zero_cross_breaker)
        self.cable = PLGridCable(P, lcl_mode=self.lcl_filter_present, cable=self.cable_present)
        self.lcl_filter = self.cable
        self.isl_rlc = PLIslandRLC(P)
        self.isl_dead = PLIslandDead(P)
        self.isl_genset = PLIslandGenset(P)
        self.isl_sst2 = PLIslandSST2(P)
        self.pcc = PLPCC()

    def reset(self, theta_grid_0: float = 0.0, brk_closed_0: bool = True, i_s_0: Optional[np.ndarray] = None) -> None:
        self.source.reset(theta_grid_0)
        self.breaker.reset(brk_closed_0)
        i0 = np.zeros(3, dtype=np.float64) if i_s_0 is None else i_s_0
        v0 = self.source.e_grid.copy() if brk_closed_0 else np.zeros(3, dtype=np.float64)
        self.cable.reset(v_0=self.source.e_grid, i_g_0=i0)
        self.isl_rlc.reset(v_0=v0)
        self.isl_dead.reset()
        self.isl_genset.reset(v_0=v0, theta_0=theta_grid_0)
        self.isl_sst2.reset(v_0=v0, theta_0=theta_grid_0)
        self.v_pcc = v0.copy()


# ==============================================================================
# 4. +-400 V LV DC BUS, BESS, GROUNDING, DC BREAKER & LOAD SUB-COMPONENTS
#    (`PMS 6.3, 6.4, 7.1, 7.3`)
# ==============================================================================

class PLDAB3LevelSw:
    """
    Detailed Sub-Cycled Switching Solver for the Interleaved 3-Level NPC Dual Active Bridge
    (3L-DAB) BESS DC/DC Converter (`N_dab = 10` interleaved 125 kW modules per pole at `f_s = 50 kHz`).

    Resolves:
      - 5-level primary AC transformer voltage `v_ab(theta) in {+V_bat, +V_bat/2, 0, -V_bat/2, -V_bat}`
        synthesized by the 3-level NPC bridge with inner duty `D1` and split-capacitor voltages `(V_PO, V_ON)`
      - 3-level secondary AC voltage `v_cd(theta - phi) in {+V_pole, 0, -V_pole}` with inner duty `D2`
        and outer phase-shift angle `phi`
      - Dead-time blanking (`t_dead_dab = 250 ns`), HF transformer leakage inductor ODE
        `L_sigma * di_L/dt + R_sigma * i_L = v_ab - n_dab * v_cd`, magnetizing current `i_m`,
        and `N_dab = 10` interleaved phase carriers (`1.0 MHz` effective DC bus ripple)
      - Commutation-instant current `i_comm` for exact ZVS soft-switching verification.
    """
    def __init__(self, P: AttrDict):
        self.P = P
        bus = P.bus
        self.n_modules = int(bus.N_dab_pole)
        self.f_s = float(bus.f_s_dab)
        self.n_dab = float(bus.n_dab)
        self.l_sigma = float(bus.L_sigma_dab)
        self.r_sigma = float(bus.R_sigma_dab)
        self.l_m = float(bus.L_m_dab)
        self.t_dead = float(bus.t_dead_dab)
        self.c_oss = float(bus.C_oss_dab)

        # Precompute 180-point switching-period phase grid with fractional edge anti-aliasing
        self.n_grid = 180
        self.theta_grid = np.linspace(0.0, 2.0 * math.pi, self.n_grid, endpoint=False)
        self.d_theta = 2.0 * math.pi / self.n_grid
        self.dt_sub = (1.0 / self.f_s) / self.n_grid

    def solve_cycle(
        self,
        v_bat_po: float,
        v_bat_on: float,
        v_pole: float,
        phi_rad: float,
        d1: float,
        d2: float,
    ) -> Dict[str, float]:
        v_po = max(float(v_bat_po), 100.0)
        v_on = max(float(v_bat_on), 100.0)
        v_bat = v_po + v_on
        vp = max(float(v_pole), 100.0)
        phi = float(np.clip(phi_rad, -0.5 * math.pi, 0.5 * math.pi))
        d1_c = float(np.clip(d1, 0.2, 1.0))
        d2_c = float(np.clip(d2, 0.2, 1.0))

        # Dead-time phase correction
        phi_dead = 2.0 * math.pi * self.f_s * self.t_dead * math.tanh(phi / 0.08)
        phi_eff = phi - 0.65 * phi_dead

        th = self.theta_grid
        # Primary 5-level NPC waveform:
        # Full rail (+V_bat) over central plateau of width D1*pi, intermediate step (+V_po or -V_on)
        # over transition shoulders of width 0.5*(1 - D1)*pi
        alpha1 = 0.5 * (1.0 - d1_c) * math.pi
        alpha1_inner = 0.5 * alpha1

        s1_full_pos = (th >= alpha1) & (th < (math.pi - alpha1))
        s1_half_pos = ((th >= alpha1_inner) & (th < alpha1)) | ((th >= (math.pi - alpha1)) & (th < (math.pi - alpha1_inner)))
        s1_full_neg = (th >= (math.pi + alpha1)) & (th < (2.0 * math.pi - alpha1))
        s1_half_neg = ((th >= (math.pi + alpha1_inner)) & (th < (math.pi + alpha1))) | (
            (th >= (2.0 * math.pi - alpha1)) & (th < (2.0 * math.pi - alpha1_inner))
        )

        v_ab = (
            v_bat * s1_full_pos.astype(np.float64)
            + v_po * s1_half_pos.astype(np.float64)
            - v_bat * s1_full_neg.astype(np.float64)
            - v_on * s1_half_neg.astype(np.float64)
        )
        g_pri = (
            1.0 * s1_full_pos.astype(np.float64)
            + 0.5 * s1_half_pos.astype(np.float64)
            - 1.0 * s1_full_neg.astype(np.float64)
            - 0.5 * s1_half_neg.astype(np.float64)
        )

        # Secondary 3-level bridge waveform shifted by phi_eff
        th2 = (th - phi_eff) % (2.0 * math.pi)
        alpha2 = 0.5 * (1.0 - d2_c) * math.pi
        s2_pos = (th2 >= alpha2) & (th2 < (math.pi - alpha2))
        s2_neg = (th2 >= (math.pi + alpha2)) & (th2 < (2.0 * math.pi - alpha2))
        g_sec = s2_pos.astype(np.float64) - s2_neg.astype(np.float64)
        v_cd_ref = self.n_dab * vp * g_sec

        # Integrate periodic steady-state HF leakage inductor current i_L(theta) over switching cycle
        # Using exact trapezoidal rule so zero phase shift produces strictly zero active power
        dv_tank = v_ab - v_cd_ref
        di_step = (self.dt_sub / self.l_sigma) * dv_tank
        i_l_end = np.cumsum(di_step)
        i_l_mid = i_l_end - 0.5 * di_step
        i_l = i_l_mid - np.mean(i_l_mid)  # Enforce zero DC bias in HF transformer tank
        # Apply resistive damping factor from R_sigma
        damp = 1.0 / (1.0 + (self.r_sigma / (2.0 * math.pi * self.f_s * self.l_sigma)) ** 2)
        i_l = damp * i_l

        # Magnetizing current waveform
        di_m_step = (self.dt_sub / self.l_m) * v_cd_ref
        i_m_end = np.cumsum(di_m_step)
        i_m_mid = i_m_end - 0.5 * di_m_step
        i_m = i_m_mid - np.mean(i_m_mid)
        i_pri = i_l + i_m

        # RMS transformer leakage current & commutation ZVS current
        i_lsigma_rms = float(np.sqrt(np.mean(i_pri**2) + 1e-4))
        idx_comm = int(round((alpha1 / (2.0 * math.pi)) * self.n_grid)) % self.n_grid
        i_comm = float(abs(i_pri[idx_comm]) + abs(i_pri[0])) * 0.5

        q_oss_req = 2.0 * self.c_oss * v_bat
        q_avail = i_comm * self.t_dead
        zvs_margin = float(math.tanh((q_avail - q_oss_req) / (q_oss_req + 1e-9)))
        zvs_deficit = max(0.0, q_oss_req - q_avail) / (q_oss_req + 1e-9)

        # Conduction + core + switching loss across N_dab interleaved modules
        p_cond_mod = self.r_sigma * (i_lsigma_rms**2)
        p_core_mod = 42.0 * (((self.n_dab * vp) / 750.0) ** 1.8)
        p_sw_mod = 28.0 + 185.0 * zvs_deficit + 0.08 * i_lsigma_rms
        p_loss_tot = self.n_modules * (p_cond_mod + p_core_mod + p_sw_mod)

        # Active power & DC port currents across N_dab interleaved modules
        p_mod = float(np.mean(v_ab * i_l))
        p_tot_raw = self.n_modules * p_mod
        sgn_p = math.tanh(p_tot_raw / 500.0)
        p_pole_out = p_tot_raw - 0.5 * p_loss_tot * sgn_p
        p_bat_in = p_tot_raw + 0.5 * p_loss_tot * sgn_p

        i_pole_dc = p_pole_out / vp
        i_bat_dc = p_bat_in / v_bat

        # Neutral-point current drawn from primary 3L-NPC midpoint during half-rail steps
        i_np_mod = float(np.mean((s1_half_pos.astype(np.float64) - s1_half_neg.astype(np.float64)) * i_pri))
        p_active = abs(vp * i_pole_dc)
        eta_pct = (100.0 * p_active / (p_active + p_loss_tot)) if p_active > 500.0 else 99.1

        return {
            "i_pole_dc": float(i_pole_dc),
            "i_bat_dc": float(i_bat_dc),
            "i_lsigma_rms": float(i_lsigma_rms),
            "p_loss_dab": float(p_loss_tot),
            "zvs_margin": float(zvs_margin),
            "zvs_ok": bool(zvs_margin >= -0.05 or abs(phi) < 0.015),
            "eta_dab_pct": float(np.clip(eta_pct, 85.0, 99.6)),
            "i_np_tot": float(self.n_modules * i_np_mod),
        }


class PLBess:
    """
    `pl_bess.m` (`PMS 6.4.1 & 6.4.2`):
    Split-pole Battery Energy Storage System with Interleaved 3-Level NPC Dual Active Bridge
    (3L-DAB) DC/DC Converter & 750 V LFP Battery Rack OCV-R-RC Electro-Thermal Model.

    Supports:
      - Outer V-I droop (`(V_nom + dV_sec - V_pole) / R_d_pole`) or constant-power export
        (`P_bess_ref / V_pole`) with `BESS_DROOP` or `BESS_LOOP` (2 kHz inner PI controller)
      - Optimal Single / Extended / Triple Phase Shift (`SPS` / `EPS` / `TPS`) minimum-RMS-current
        modulator (`phi, D1, D2`) adapting dynamically to `V_bat(SoC)` and `V_pole`
      - Dual fidelity execution:
          * `variant = 'PINN'` / `'AVG'`: Fast Physics-Informed Neural Surrogate (`DAB3LevelSurrogatePINN`)
          * `variant = 'SW'` (or `bess_mode = 'BESS_DAB_SW'`): Sub-cycled 5-level switching DAB solver (`PLDAB3LevelSw`)
    """
    def __init__(self, P: AttrDict, bess_mode: str = "BESS_DROOP", variant: str = "PINN"):
        self.P = P
        self.bess_mode = bess_mode.upper()
        self.variant = variant.upper()
        self.h = float(P.sim.Ts_plant_avg)
        bus = P.bus
        self.L_bess = float(bus.L_bess)
        self.R_bess_ind = float(bus.R_bess_ind)
        self.n_dab = float(bus.n_dab)
        self.f_s_dab = float(bus.f_s_dab)
        self.l_sigma_dab = float(bus.L_sigma_dab)
        self.r_sigma_dab = float(bus.R_sigma_dab)
        self.l_m_dab = float(bus.L_m_dab)
        self.n_modules = int(bus.N_dab_pole)
        self.c_bat_half = float(bus.C_bat_half)
        self.r_bat_0 = float(bus.R_bat_0)
        self.r_bat_1 = float(bus.R_bat_1)
        self.c_bat_1 = float(bus.C_bat_1)

        self.dab_pinn = DAB3LevelSurrogatePINN(
            n_dab=self.n_dab,
            f_s_dab=self.f_s_dab,
            l_sigma=self.l_sigma_dab,
            r_sigma=self.r_sigma_dab,
            l_m=self.l_m_dab,
            n_modules=self.n_modules,
            t_dead=float(bus.t_dead_dab),
            c_oss=float(bus.C_oss_dab),
        )
        self.dab_sw = PLDAB3LevelSw(P)
        self.reset()

    def reset(self) -> None:
        bus = self.P.bus
        self.I_bess_lag_p = 0.0
        self.I_bess_lag_n = 0.0
        self.SoC_p = float(bus.SoC_init)
        self.SoC_n = float(bus.SoC_init)
        self.I_bess = 0.0
        self.int_i_p = 0.0
        self.int_i_n = 0.0

        # 750 V LFP Battery Rack & 3L-DAB Telemetry States
        v_ocv0 = float(compute_lfp_ocv(self.SoC_p))
        self.V_ocv_p = v_ocv0
        self.V_ocv_n = v_ocv0
        self.V_rc_p = 0.0
        self.V_rc_n = 0.0
        self.V_bat_p = v_ocv0
        self.V_bat_n = v_ocv0
        self.V_bat_po_p = 0.5 * v_ocv0
        self.V_bat_on_p = 0.5 * v_ocv0
        self.V_bat_po_n = 0.5 * v_ocv0
        self.V_bat_on_n = 0.5 * v_ocv0
        self.dV_np_bat_p = 0.0
        self.dV_np_bat_n = 0.0

        self.I_bat_p = 0.0
        self.I_bat_n = 0.0
        self.phi_deg_p = 0.0
        self.phi_deg_n = 0.0
        self.D1_p = 1.0
        self.D2_p = 1.0
        self.D1_n = 1.0
        self.D2_n = 1.0
        self.I_Lsigma_rms_p = 1.5
        self.I_Lsigma_rms_n = 1.5
        self.P_loss_dab_W = 1200.0
        self.eta_dab_pct = 99.1
        self.zvs_ok = True
        self.zvs_margin = 0.65
        self.mod_mode = "TPS"
        self.M_conv_p = (self.n_dab * bus.V_pole_nom) / v_ocv0

    def step(
        self,
        V_pos: float,
        V_neg: float,
        dV_sec_V: float,
        P_bess_ref_W: float,
        bess_export: bool,
        dV_raise_V: float = 0.0,
        P_dispatch_W: float = 0.0,
    ) -> Tuple[float, float, float, float, bool]:
        bus = self.P.bus
        h = self.h
        V_nom_pole = 0.5 * bus.V_bus_nom
        R_d_pole = 0.5 * bus.R_d
        P_max_pole = 0.5 * bus.P_bess_max
        E_pole = 0.5 * bus.E_bess
        dV_sec_pole = 0.5 * (dV_sec_V + dV_raise_V)
        P_ref_pole = 0.5 * P_bess_ref_W

        Vf_p = max(V_pos, 0.5 * V_nom_pole)
        Vf_n = max(V_neg, 0.5 * V_nom_pole)
        I_cmd_p = (P_ref_pole / Vf_p) if bess_export else ((V_nom_pole + dV_sec_pole - V_pos) / R_d_pole)
        I_cmd_n = (P_ref_pole / Vf_n) if bess_export else ((V_nom_pole + dV_sec_pole - V_neg) / R_d_pole)

        if not bess_export:                   # dispatch from the controller, on top of the droop
            I_cmd_p += 0.5 * P_dispatch_W / Vf_p
            I_cmd_n += 0.5 * P_dispatch_W / Vf_n

        I_lim_p = P_max_pole / Vf_p
        I_lim_n = P_max_pole / Vf_n

        # 1. Outer Droop / Inner Current Loop reference filtering
        if self.bess_mode == "BESS_LOOP":
            I_ref_p = float(np.clip(I_cmd_p, -I_lim_p, I_lim_p))
            I_ref_n = float(np.clip(I_cmd_n, -I_lim_n, I_lim_n))
            w_bw = 2.0 * math.pi * bus.f_bw_bess
            Kp = w_bw * self.L_bess
            Ki = w_bw * self.R_bess_ind
            err_p = I_ref_p - self.I_bess_lag_p
            err_n = I_ref_n - self.I_bess_lag_n
            self.int_i_p = float(np.clip(self.int_i_p + h * Ki * err_p, -bus.V_int_bess, bus.V_int_bess))
            self.int_i_n = float(np.clip(self.int_i_n + h * Ki * err_n, -bus.V_int_bess, bus.V_int_bess))
            v_conv_p = V_pos + Kp * err_p + self.int_i_p
            v_conv_n = V_neg + Kp * err_n + self.int_i_n
            self.I_bess_lag_p += (h / self.L_bess) * (v_conv_p - V_pos - self.R_bess_ind * self.I_bess_lag_p)
            self.I_bess_lag_n += (h / self.L_bess) * (v_conv_n - V_neg - self.R_bess_ind * self.I_bess_lag_n)
            I_target_p = float(np.clip(self.I_bess_lag_p, -I_lim_p, I_lim_p))
            I_target_n = float(np.clip(self.I_bess_lag_n, -I_lim_n, I_lim_n))
        else:
            a_bess = math.exp(-h / bus.tau_bess)
            I_target_p = float(np.clip(self.I_bess_lag_p, -I_lim_p, I_lim_p))
            I_target_n = float(np.clip(self.I_bess_lag_n, -I_lim_n, I_lim_n))
            self.I_bess_lag_p = a_bess * self.I_bess_lag_p + (1.0 - a_bess) * I_cmd_p
            self.I_bess_lag_n = a_bess * self.I_bess_lag_n + (1.0 - a_bess) * I_cmd_n

        # An empty rack cannot discharge and a full one cannot charge
        lo_p, hi_p = (-I_lim_p if self.SoC_p < 1.0 else 0.0), (I_lim_p if self.SoC_p > 0.0 else 0.0)
        lo_n, hi_n = (-I_lim_n if self.SoC_n < 1.0 else 0.0), (I_lim_n if self.SoC_n > 0.0 else 0.0)
        I_target_p = float(np.clip(I_target_p, lo_p, hi_p))
        I_target_n = float(np.clip(I_target_n, lo_n, hi_n))

        # 2. Compute optimal TPS/EPS/SPS 3-Level DAB modulation (phi, D1, D2) for each pole
        P_des_p = Vf_p * I_target_p
        P_des_n = Vf_n * I_target_n
        phi_p, d1_p, d2_p, mode_p = compute_optimal_tps_modulation(
            P_des_p, self.V_bat_p, Vf_p, self.n_dab, self.f_s_dab, self.l_sigma_dab, self.n_modules
        )
        phi_n, d1_n, d2_n, mode_n = compute_optimal_tps_modulation(
            P_des_n, self.V_bat_n, Vf_n, self.n_dab, self.f_s_dab, self.l_sigma_dab, self.n_modules
        )

        # 3. Evaluate Interleaved 3L-DAB Converter (Switching Solver vs. PINN Surrogate)
        use_sw = (self.variant == "SW") or (self.bess_mode == "BESS_DAB_SW")
        if use_sw:
            res_p = self.dab_sw.solve_cycle(self.V_bat_po_p, self.V_bat_on_p, Vf_p, phi_p, d1_p, d2_p)
            res_n = self.dab_sw.solve_cycle(self.V_bat_po_n, self.V_bat_on_n, Vf_n, phi_n, d1_n, d2_n)
        else:
            res_p = self.dab_pinn.forward_np(self.V_bat_p, Vf_p, phi_p, d1_p, d2_p, self.dV_np_bat_p)
            res_n = self.dab_pinn.forward_np(self.V_bat_n, Vf_n, phi_n, d1_n, d2_n, self.dV_np_bat_n)

        # The converter's inner current loop (not modelled) holds the bus current at its reference.
        I_b_p, I_b_n = I_target_p, I_target_n

        # 4. Step 750 V LFP Battery Rack OCV-R-RC & 3L-NPC Split-Capacitor Dynamics
        # Battery power = bus power + converter loss, so no energy is created or lost between the ports
        self.I_bat_p = (V_pos * I_b_p + float(res_p["p_loss_dab"])) / self.V_bat_p
        self.I_bat_n = (V_neg * I_b_n + float(res_n["p_loss_dab"])) / self.V_bat_n

        tau_rc = max(self.r_bat_1 * self.c_bat_1, 1e-3)
        a_rc = math.exp(-h / tau_rc)
        self.V_rc_p = a_rc * self.V_rc_p + (1.0 - a_rc) * (self.r_bat_1 * self.I_bat_p)
        self.V_rc_n = a_rc * self.V_rc_n + (1.0 - a_rc) * (self.r_bat_1 * self.I_bat_n)

        self.V_ocv_p = float(compute_lfp_ocv(self.SoC_p))
        self.V_ocv_n = float(compute_lfp_ocv(self.SoC_n))
        self.V_bat_p = float(np.clip(self.V_ocv_p - self.r_bat_0 * self.I_bat_p - self.V_rc_p, *bus.V_bat_lim))
        self.V_bat_n = float(np.clip(self.V_ocv_n - self.r_bat_0 * self.I_bat_n - self.V_rc_n, *bus.V_bat_lim))

        # 3-Level NPC split capacitor neutral-point dynamics with active zero-sequence balancing
        # The midpoint carries current only during the half-voltage steps of the bridge (share 1 - D1). Equal steps cancel;
        # a timing mismatch leaves a net current, which the modulator corrects by shifting part
        # of the step time. Bleeders act when there are no half-voltage steps.
        for s, d1_x, i_l, sgn in (("p", d1_p, res_p["i_lsigma_rms"], 1.0), ("n", d1_n, res_n["i_lsigma_rms"], -1.0)):
            dv = getattr(self, "dV_np_bat_" + s)
            i_step = self.n_modules * float(i_l) * 0.5 * (1.0 - d1_x)
            i_np = i_step * (bus.k_np_mismatch * sgn - bus.k_np_bat * min(max(dv / bus.dV_np_bat, -1.0), 1.0)) - dv / bus.R_bleed_bat
            setattr(self, "dV_np_bat_" + s, dv + h / self.c_bat_half * i_np)
        self.V_bat_po_p = 0.5 * (self.V_bat_p + self.dV_np_bat_p)
        self.V_bat_on_p = 0.5 * (self.V_bat_p - self.dV_np_bat_p)
        self.V_bat_po_n = 0.5 * (self.V_bat_n + self.dV_np_bat_n)
        self.V_bat_on_n = 0.5 * (self.V_bat_n - self.dV_np_bat_n)

        # Store 3L-DAB telemetry attributes
        self.phi_deg_p = math.degrees(phi_p)
        self.phi_deg_n = math.degrees(phi_n)
        self.D1_p = d1_p
        self.D2_p = d2_p
        self.D1_n = d1_n
        self.D2_n = d2_n
        self.I_Lsigma_rms_p = float(res_p["i_lsigma_rms"])
        self.I_Lsigma_rms_n = float(res_n["i_lsigma_rms"])
        self.P_loss_dab_W = float(res_p["p_loss_dab"] + res_n["p_loss_dab"])
        self.eta_dab_pct = 0.5 * (float(res_p["eta_dab_pct"]) + float(res_n["eta_dab_pct"]))
        self.zvs_margin = 0.5 * (float(res_p["zvs_margin"]) + float(res_n["zvs_margin"]))
        self.zvs_ok = bool(res_p["zvs_ok"] and res_n["zvs_ok"])
        self.mod_mode = mode_p if abs(P_des_p) >= abs(P_des_n) else mode_n
        self.M_conv_p = (self.n_dab * Vf_p) / max(self.V_bat_p, 300.0)

        # 5. Integrate Battery SoC (includes DAB converter losses when discharging/charging)
        self.SoC_p = float(np.clip(self.SoC_p - h * self.V_ocv_p * self.I_bat_p / E_pole, 0.0, 1.0))
        self.SoC_n = float(np.clip(self.SoC_n - h * self.V_ocv_n * self.I_bat_n / E_pole, 0.0, 1.0))
        self.I_bess = 0.5 * (I_b_p + I_b_n)
        SoC_avg = 0.5 * (self.SoC_p + self.SoC_n)
        bess_avail = (self.SoC_p > bus.SoC_min_island) and (self.SoC_n > bus.SoC_min_island)
        return I_b_p, I_b_n, self.I_bess, SoC_avg, bess_avail


class PLLoadCPL:
    """
    `pl_load_cpl.m` (`PMS 6.3.2 & 6.3.3`):
    Constant-Power IT Rack Load (`P_load_W`, `dP_pole_unbal`) with PSU input filter bandwidth
    ($f_{cpl,bw} = 500\text{ Hz}$), voltage floor $V_{cpl,floor}$, and optional PSU under-voltage
    hold-up dropout ($V_{bus} < 0.85\text{ pu}$ for $>10\text{ ms}$). The supplies return `t_psu_on` after the bus is back
    above $0.92\text{ pu}$ and ramp up over `t_psu_walk`. Without the dropout, load and battery limit hold a collapsed bus at 0 V.
    """
    def __init__(self, P: AttrDict, enable_psu_holdup: bool = True):
        self.P = P
        self.h = float(P.sim.Ts_plant_avg)
        self.enable_psu_holdup = enable_psu_holdup
        self.reset()

    def reset(self) -> None:
        self.I_cpl_lag_p = 0.0
        self.I_cpl_lag_n = 0.0
        self.uv_timer = 0.0
        self.psu_tripped = False
        self.scale = 1.0

    def step(self, V_pos: float, V_neg: float, P_load_W: float, dP_pole_unbal: float) -> Tuple[float, float]:
        bus = self.P.bus
        h = self.h
        V_bus = V_pos + V_neg
        V_bus_pu = V_bus / bus.V_bus_nom

        if self.enable_psu_holdup:
            if not self.psu_tripped:
                self.scale = min(1.0, self.scale + h / bus.t_psu_walk)
                if V_bus_pu < bus.V_psu_off_pu:
                    self.uv_timer += h
                    if self.uv_timer >= bus.t_holdup - 0.5 * h:
                        self.psu_tripped = True
                        self.scale = self.uv_timer = 0.0
                else:
                    self.uv_timer = 0.0
            else:
                self.uv_timer = self.uv_timer + h if V_bus_pu > bus.V_psu_on_pu else 0.0
                if self.uv_timer >= bus.t_psu_on:
                    self.psu_tripped = False
                    self.uv_timer = 0.0

        scale = self.scale
        P_load_pos = scale * 0.5 * P_load_W * (1.0 + dP_pole_unbal)
        P_load_neg = scale * 0.5 * P_load_W * (1.0 - dP_pole_unbal)

        tau_psu = 1.0 / (2.0 * math.pi * bus.f_cpl_bw)
        a_cpl = math.exp(-h / tau_psu)
        I_cpl_p = self.I_cpl_lag_p
        I_cpl_n = self.I_cpl_lag_n
        self.I_cpl_lag_p = a_cpl * self.I_cpl_lag_p + (1.0 - a_cpl) * (P_load_pos / max(V_pos, bus.V_cpl_floor))
        self.I_cpl_lag_n = a_cpl * self.I_cpl_lag_n + (1.0 - a_cpl) * (P_load_neg / max(V_neg, bus.V_cpl_floor))
        return I_cpl_p, I_cpl_n


class PLLoadShed:
    """Rack contactors and PSU power caps: the commanded load fraction takes effect after t_shed_act."""
    def __init__(self, P: AttrDict):
        self.n = max(int(round(P.bus.t_shed_act / P.sim.Ts_plant_avg)), 1)
        self.reset()

    def reset(self) -> None:
        self.line = [1.0] * self.n
        self.k = 1.0

    def step(self, k_cmd: float) -> float:
        self.line.append(k_cmd)
        self.k = self.line.pop(0)
        return self.k


class PLLoadRes:
    """
    `pl_load_res.m` (`PMS 6.3.4`):
    Resistive cooling / auxiliary load (`G_load_S`) plus EMS non-critical load-shedding contactor
    (`shed_request` opens non-critical load within $2\text{ ms}$).
    """
    def __init__(self, P: AttrDict):
        self.h = float(P.sim.Ts_plant_avg)
        self.t_shed, self.k_keep = float(P.bus.t_ems_shed), float(P.bus.k_ems_keep)
        self.reset()

    def reset(self) -> None:
        self.shed_timer = 0.0
        self.shed_open = False

    def step(self, V_pos: float, V_neg: float, G_load_S: float, shed_request: bool = False) -> Tuple[float, float]:
        if shed_request and not self.shed_open:
            self.shed_timer += self.h
            if self.shed_timer >= self.t_shed - 0.5 * self.h:
                self.shed_open = True
        elif not shed_request:
            self.shed_open = False
            self.shed_timer = 0.0

        g_eff = (self.k_keep * G_load_S) if self.shed_open else G_load_S
        G_load_pos = 2.0 * g_eff
        G_load_neg = 2.0 * g_eff
        return V_pos * G_load_pos, V_neg * G_load_neg


class PLGroundingHRG:
    r"""
    `PMS 7.1` (Grounding Architecture & Pole-to-Earth Fault Network):
    Models the LV DC bus midpoint high-resistance ground ($R_{g,M} = 400\ \Omega$, $C_{g,pole} = 2\ \mu\text{F}$),
    pole-to-earth fault switch ($R_{fault,gnd}$), and insulation resistance monitor ($R_{iso}$).
    """
    def __init__(self, P: AttrDict):
        self.h = float(P.sim.Ts_plant_avg)
        self.R_g_M = float(P.bus.R_gnd_hrg)
        self.R_iso_nom = float(P.bus.R_iso_nom)
        self.reset()

    def reset(self) -> None:
        self.v_mid_earth = 0.0
        self.i_gnd_fault = 0.0
        self.R_iso_meas = self.R_iso_nom

    def step(
        self,
        V_pos: float,
        V_neg: float,
        gnd_fault_pole: int = 0,  # 0=none, 1=pos-to-earth, 2=neg-to-earth
        R_fault_gnd: float = 1e6,
    ) -> Tuple[float, float, float]:
        if gnd_fault_pole == 1:
            self.i_gnd_fault = V_pos / max(self.R_g_M + R_fault_gnd, 1.0)
            self.v_mid_earth = -self.i_gnd_fault * self.R_g_M
            self.R_iso_meas = R_fault_gnd
            return self.i_gnd_fault, 0.0, self.R_iso_meas
        elif gnd_fault_pole == 2:
            self.i_gnd_fault = V_neg / max(self.R_g_M + R_fault_gnd, 1.0)
            self.v_mid_earth = self.i_gnd_fault * self.R_g_M
            self.R_iso_meas = R_fault_gnd
            return 0.0, self.i_gnd_fault, self.R_iso_meas
        else:
            self.i_gnd_fault = 0.0
            self.v_mid_earth = 0.5 * (V_pos - V_neg) * (self.R_g_M / (self.R_g_M + self.R_iso_nom))
            self.R_iso_meas = self.R_iso_nom
            return 0.0, 0.0, self.R_iso_meas


class PLDCFaultBreaker:
    r"""
    `PMS 7.3` (LV DC Bus Faults & Solid-State DC Breaker):
    Models a pole-to-pole or pole-to-midpoint short-circuit branch ($R_{fault,dc}, L_{fault,dc}$)
    and the solid-state DC breaker with:
      - Over-current detection at $I_{fault} > 1.5 I_{rated,bus}$ (`t_det = 20 us`)
      - Semiconductor turn-off & MOV energy absorption (`t_clear = 60 us`, total `< 80 us`)
      - MOV clamping voltage $V_{MOV,clamp} = 650\text{ V}$ per pole ($1300\text{ V}$ bus).
    It separates the faulted section and the DC-DC stages from the bus; battery and load stay on the bus. Once open it stays
    open until the controller closes it.
    """
    STATE_CLOSED = 0
    STATE_DETECTING = 1
    STATE_MOV_CLAMP = 2
    STATE_OPEN = 3

    def __init__(self, P: AttrDict):
        self.P = P
        self.h = float(P.sim.Ts_plant_avg)
        self.I_rated_bus = float(P.sys.P_rated / P.bus.V_bus_nom)
        self.I_trip = P.bus.k_dcb_trip * self.I_rated_bus
        self.t_det = float(P.bus.t_dcb_off)
        self.t_mov = float(P.bus.t_dcb_mov)
        self.L_fault_dc = float(P.bus.L_dcb)
        self.V_mov_pole = 0.5 * float(P.bus.V_dcb_mov)
        self.reset()

    def reset(self) -> None:
        self.state = self.STATE_CLOSED
        self.timer = 0.0
        self.i_fault_dc = 0.0
        self.E_mov_J = 0.0

    def step(
        self,
        V_pos: float,
        V_neg: float,
        dc_fault_active: bool = False,
        R_fault_dc: float = 1e-3,
        close_cmd: Optional[bool] = None,
    ) -> Tuple[float, float, bool]:
        """close_cmd: True closes an open breaker, onto the fault if it is still there. None: no controller, closes when it is gone."""
        if self.state == self.STATE_OPEN and close_cmd is not None:
            if not close_cmd:
                return 0.0, 0.0, True
            self.state, self.timer = self.STATE_CLOSED, 0.0
        if not dc_fault_active and (close_cmd is None or self.state != self.STATE_MOV_CLAMP):
            self.state = self.STATE_CLOSED
            self.timer = 0.0
            self.i_fault_dc = 0.0
            return 0.0, 0.0, False

        h = self.h
        V_bus = V_pos + V_neg
        if self.state == self.STATE_CLOSED:
            di = (V_bus - R_fault_dc * self.i_fault_dc) / self.L_fault_dc
            self.i_fault_dc = max(0.0, self.i_fault_dc + h * di)
            if self.i_fault_dc > self.I_trip or dc_fault_active:
                self.state = self.STATE_DETECTING
                self.timer = h
        elif self.state == self.STATE_DETECTING:
            di = (V_bus - R_fault_dc * self.i_fault_dc) / self.L_fault_dc
            self.i_fault_dc = max(0.0, self.i_fault_dc + h * di)
            self.timer += h
            if self.timer >= self.t_det - 0.5 * h:
                self.state = self.STATE_MOV_CLAMP
                self.timer = 0.0
        elif self.state == self.STATE_MOV_CLAMP:
            v_clamp_tot = 2.0 * self.V_mov_pole
            di = (V_bus - v_clamp_tot - R_fault_dc * self.i_fault_dc) / self.L_fault_dc
            self.i_fault_dc = max(0.0, self.i_fault_dc + h * di)
            self.E_mov_J += h * v_clamp_tot * self.i_fault_dc
            self.timer += h
            if self.i_fault_dc <= 0.0 or self.timer >= self.t_mov - 0.5 * h:
                self.i_fault_dc = 0.0
                self.state = self.STATE_OPEN
        else:
            self.i_fault_dc = 0.0

        # Draw fault current only while fault branch is conducting before MOV opens
        i_draw = self.i_fault_dc if self.state in (self.STATE_CLOSED, self.STATE_DETECTING) else 0.0
        return i_draw, i_draw, (self.state == self.STATE_OPEN)


class PLBranchBreaker:
    """
    Solid-state breaker of one load feeder or of the battery on the 800 V bus. It acts by itself on current or current rise, in
    0.5 us steps, and then stays open until reset. Closing onto a fault that is still there opens it again. `k` is the part of the
    branch in service: a feeder comes back like its power supplies, after t_psu_on and over t_psu_walk.
    """
    CLOSED, TRIPPED, ARRESTER, OPEN = 0, 1, 2, 3

    def __init__(self, P: AttrDict, I_rated: float, walk_in: bool):
        self.b, self.h, self.walk_in = P.bus, float(P.sim.Ts_plant_avg), walk_in
        self.I_trip = self.b.k_sscb_trip * I_rated
        self.reset()

    def reset(self) -> None:
        self.state, self.i, self.t, self.k = self.CLOSED, 0.0, 0.0, 1.0
        self.i_pk = self.t_clear = self.E_mov_J = 0.0
        self.t_on = 1e9                                 # time since the branch was reconnected (s)
        self.close_was = False

    @property
    def open(self) -> bool:
        return self.state == self.OPEN

    def trip(self) -> None:
        """Opened by its voltage monitor."""
        self.state, self.i, self.k, self.t_on = self.OPEN, 0.0, 0.0, 0.0

    def step(self, V_bus: float, fault: bool, R_fault: float, close: bool) -> float:
        """Returns the mean fault current taken from the bus in this step (A)."""
        b, n = self.b, max(int(round(self.h / 0.5e-6)), 1)
        dt, q = self.h / n, 0.0
        if self.state == self.OPEN and close and not self.close_was:      # one attempt per reset, however long it lasts
            self.state = self.CLOSED
        self.close_was = close
        if self.state == self.CLOSED and not fault:
            self.i = 0.0
        else:
            if self.state == self.CLOSED and self.i == 0.0:
                self.i_pk = self.t_clear = 0.0
            for _ in range(n):
                if self.state == self.OPEN:
                    break
                old = self.i
                v = V_bus - (b.V_sscb_mov if self.state == self.ARRESTER else 0.0)
                self.i = max((old + dt / b.L_sscb * v) / (1.0 + dt * R_fault / b.L_sscb), 0.0)
                self.i_pk = max(self.i_pk, self.i)
                self.t_clear += dt
                q += self.i * dt
                if self.state == self.CLOSED:
                    if self.i > self.I_trip or (self.i - old) / dt > b.didt_sscb:
                        self.state, self.t = self.TRIPPED, 0.0
                elif self.state == self.TRIPPED:
                    self.t += dt
                    if self.t >= b.t_sscb_off:
                        self.state = self.ARRESTER
                else:
                    self.E_mov_J += b.V_sscb_mov * self.i * dt
                    if self.i <= 0.0:
                        self.state = self.OPEN
        if fault or self.state != self.CLOSED:
            self.k, self.t_on = 0.0, 0.0
        elif self.k < 1.0:
            self.t_on += self.h
            self.k = min(max((self.t_on - b.t_psu_on) / b.t_psu_walk, 0.0), 1.0) if self.walk_in else 1.0
        return q / self.h


class PLBusPole:
    r"""
    `pl_bus_pole.m` (`PMS 6.3.1`):
    Integrates the positive and negative LV DC bus voltages `V_pos`, `V_neg`.
    Supports:
      - `bus_mode = 'BUS_LUMPED'`: Single lumped capacitance $C_{pole} = N_{act} C_{dc} + 2 C_{bus,ext}$.
      - `bus_mode = 'BUS_SECTIONED'`: 2-section busbar (PEBB/BESS section 1 connected via
        busbar inductance $L_{bar} = 2\ \mu\text{H}, R_{bar} = 0.5\text{ m}\Omega$ to Load section 2).
    """
    def __init__(self, P: AttrDict, bus_mode: str = "BUS_LUMPED"):
        self.P = P
        self.bus_mode = bus_mode.upper()
        self.h = float(P.sim.Ts_plant_avg)
        self.L_bar = float(P.bus.L_bar)
        self.R_bar = float(P.bus.R_bar)
        self.reset()

    def reset(self, V_pole_0: Optional[float] = None) -> None:
        vp0 = float(self.P.bus.V_pole_nom) if V_pole_0 is None else float(V_pole_0)
        self.V_pos = vp0
        self.V_neg = vp0
        self.V_pos_load = vp0
        self.V_neg_load = vp0
        self.I_bar_p = 0.0
        self.I_bar_n = 0.0

    def discharge(self, k: float) -> None:
        self.V_pos, self.V_neg, self.V_pos_load, self.V_neg_load = [k * v for v in (self.V_pos, self.V_neg, self.V_pos_load, self.V_neg_load)]

    def step(
        self,
        I_pebb_pos: float,
        I_pebb_neg: float,
        I_bess_pos: float,
        I_bess_neg: float,
        I_load_pos: float,
        I_load_neg: float,
        C_pebb_total: float,
    ) -> Tuple[float, float]:
        bus = self.P.bus
        h = self.h
        # With no module left, the battery converter and the load still have input capacitors (taken as four modules' worth)
        C_pole = max(C_pebb_total + 2.0 * bus.C_bus_ext, 4.0 * float(self.P.hw.pebb.C_dc))

        if self.bus_mode == "BUS_SECTIONED":
            C_sec1 = max(C_pebb_total + bus.C_bus_ext, 1e-6)
            C_sec2 = max(bus.C_bus_ext, 1e-6)
            # Coupled implicit backward-Euler solve for (V_sec1, V_sec2, I_bar)
            v1_tilde_p = self.V_pos + (h / C_sec1) * (I_pebb_pos + I_bess_pos)
            v2_tilde_p = self.V_pos_load - (h / C_sec2) * I_load_pos
            v1_tilde_n = self.V_neg + (h / C_sec1) * (I_pebb_neg + I_bess_neg)
            v2_tilde_n = self.V_neg_load - (h / C_sec2) * I_load_neg

            denom = self.L_bar + h * self.R_bar + (h ** 2) * (1.0 / C_sec1 + 1.0 / C_sec2)
            self.I_bar_p = (self.L_bar * self.I_bar_p + h * (v1_tilde_p - v2_tilde_p)) / denom
            self.I_bar_n = (self.L_bar * self.I_bar_n + h * (v1_tilde_n - v2_tilde_n)) / denom

            self.V_pos = max(0.0, v1_tilde_p - (h / C_sec1) * self.I_bar_p)
            self.V_neg = max(0.0, v1_tilde_n - (h / C_sec1) * self.I_bar_n)
            self.V_pos_load = max(0.0, v2_tilde_p + (h / C_sec2) * self.I_bar_p)
            self.V_neg_load = max(0.0, v2_tilde_n + (h / C_sec2) * self.I_bar_n)
        else:
            I_ext_p = I_bess_pos - I_load_pos
            I_ext_n = I_bess_neg - I_load_neg
            self.V_pos = max(0.0, self.V_pos + (h / C_pole) * (I_pebb_pos + I_ext_p))
            self.V_neg = max(0.0, self.V_neg + (h / C_pole) * (I_pebb_neg + I_ext_n))
            self.V_pos_load = self.V_pos
            self.V_neg_load = self.V_neg
        return self.V_pos, self.V_neg


class PLBus:
    r"""
    `pl_bus.m` (`PMS 6.3, 6.4, 7.1, 7.3`):
    Complete $\pm 400\text{ V}$ LV DC Bus Subsystem Container assembling:
      - `PLBusPole` (`BUS_LUMPED` or `BUS_SECTIONED`)
      - `PLBess` (`BESS_DROOP` or `BESS_LOOP`)
      - `PLLoadCPL` (IT rack CPL + PSU hold-up)
      - `PLLoadRes` (Resistive load + EMS load-shedding)
      - `PLGroundingHRG` (Midpoint HRG + pole-to-earth fault + insulation monitor)
      - `PLDCFaultBreaker` (Short-circuit fault + solid-state DC breaker + MOV clamp)
      - `PLBranchBreaker` (one per load feeder and one for the battery)
    """
    def __init__(
        self,
        P: AttrDict,
        bus_mode: str = "BUS_LUMPED",
        bess_mode: str = "BESS_DROOP",
        enable_psu_holdup: bool = True,
        variant: str = "PINN",
    ):
        self.P = P
        self.pole = PLBusPole(P, bus_mode=bus_mode)
        self.bess = PLBess(P, bess_mode=bess_mode, variant=variant)
        self.load_shed = PLLoadShed(P)
        self.load_cpl = PLLoadCPL(P, enable_psu_holdup=enable_psu_holdup)
        self.load_res = PLLoadRes(P)
        self.grounding = PLGroundingHRG(P)
        self.dc_breaker = PLDCFaultBreaker(P)
        n_f = int(P.bus.N_feeders)
        self.feeders = [PLBranchBreaker(P, P.sys.P_rated / P.bus.V_bus_nom / n_f, True) for _ in range(n_f)]
        self.bess_breaker = PLBranchBreaker(P, P.bus.P_bess_max / P.bus.V_bus_nom, False)

    def reset(self, V_pole_0: Optional[float] = None) -> None:
        self.pole.reset(V_pole_0)
        self.bess.reset()
        self.load_shed.reset()
        self.load_cpl.reset()
        self.load_res.reset()
        self.grounding.reset()
        self.dc_breaker.reset()
        for brk in (*self.feeders, self.bess_breaker):
            brk.reset()


# ==============================================================================
# 5. MEASUREMENT SENSORS & OPTICAL FIBER SUB-COMPONENTS (`PMS 6.5 & 6.7`)
# ==============================================================================

class PLSensor:
    r"""
    `pl_sensor.m` (`PMS 6.5`):
    Models `IDEAL` (pass-through) or `REAL` measurement conditioning chains for:
      - `GridMeas` (`v_pcc`, `v_utility`, `i_ac`)
      - `BusMeas` (`V_pos`, `V_neg`, `V_bus`, `I_total_pos`, `I_total_neg`, `I_bess`)
      - `PebbMeas` (`V_PO`, `V_ON`, `V_dc`, `I_dc1`, `I_dc2`, `I_dc`, `i_ac`, `T_j_max`)
    In `REAL` mode, applies static gain error, DC offset, thermal drift ramp, ADC quantization,
    1-step conversion delay, uniform white noise, per-PEBB AC synthesis gain error `g_ac`, and
    sensor fault injection `fi_sensor = [channel, type, value]` (`1=stuck, 2=open, 3=offset`).
    """
    def __init__(self, P: AttrDict, Np: int, mode: str = "IDEAL"):
        self.P = P
        self.Np = Np
        self.mode = mode.upper()
        self.h = float(P.sim.Ts_plant_avg)
        seed = int(P.sim.seed_spread)
        self.rng = np.random.default_rng(seed + 101)
        sn = P.hw.sens
        self.g_v_mv = sn.e_gain_v_mv * (2.0 * self.rng.random(3) - 1.0)
        self.b_v_mv = sn.e_ofs_v_mv * (2.0 * self.rng.random(3) - 1.0)
        self.g_i_mv = sn.e_gain_i_mv * (2.0 * self.rng.random(3) - 1.0)
        self.b_i_mv = sn.e_ofs_i_mv * (2.0 * self.rng.random(3) - 1.0)
        self.g_v_bus = sn.e_gain_v_bus * (2.0 * self.rng.random(2) - 1.0)
        self.b_v_bus = sn.e_ofs_v_bus * (2.0 * self.rng.random(2) - 1.0)
        self.g_pebb_v = sn.e_gain_v_half * (2.0 * self.rng.random((Np, 2)) - 1.0)
        self.b_pebb_v = sn.e_ofs_v_half * (2.0 * self.rng.random((Np, 2)) - 1.0)
        self.aa_v_mv = BiquadFilter(shape=(3,), s0=0.0)
        self.aa_i_mv = BiquadFilter(shape=(3,), s0=0.0)
        self.aa_i_mod = BiquadFilter(shape=(Np,), s0=0.0)
        self.aa_v_po = BiquadFilter(shape=(Np,), s0=float(P.hw.pebb.V_half_nom))
        self.aa_v_on = BiquadFilter(shape=(Np,), s0=float(P.hw.pebb.V_half_nom))
        self.reset()

    def reset(self) -> None:
        self.prev_grid: Optional[Dict[str, Any]] = None
        self.prev_bus: Optional[Dict[str, Any]] = None
        self.prev_pebb: Optional[Dict[str, Any]] = None
        self.stuck_val: Optional[float] = None
        self.aa_v_mv.reset(0.0)
        self.aa_i_mv.reset(0.0)
        self.aa_i_mod.reset(0.0)
        self.first_sample = True
        vh0 = float(self.P.hw.pebb.V_half_nom)
        # Steady state of the transposed biquad for a constant input vh0
        b0, _, b2, _, a2 = self.P.hw.sens.bq_aa_pebb_avg
        for flt in (self.aa_v_po, self.aa_v_on):
            flt.s1.fill((1.0 - b0) * vh0)
            flt.s2.fill((b2 - a2) * vh0)

    @staticmethod
    def _quantize_step(u: np.ndarray, q: float, fs: float) -> np.ndarray:
        return np.clip(q * np.round(u / q), -fs, fs)

    def process(
        self,
        t: float,
        grid_meas: Dict[str, Any],
        bus_meas: Dict[str, Any],
        pebb_out: Dict[str, Any],
        fi_sensor: np.ndarray,
    ) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        if self.mode == "IDEAL" and (fi_sensor is None or int(fi_sensor[1]) == 0):
            return grid_meas, bus_meas, pebb_out

        gm = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in grid_meas.items()}
        bm = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in bus_meas.items()}
        pm = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in pebb_out.items()}

        if self.mode == "REAL":
            sn = self.P.hw.sens
            fs_v_mv = 1.5 * float(self.P.grid.V_phase_pk)
            fs_i_mv = 2.0 * float(self.P.sys.I_rated_pk)
            fs_v_lv = 1.5 * float(self.P.bus.V_bus_nom)
            fs_v_half = 1.5 * float(self.P.hw.pebb.V_half_nom)

            if self.first_sample:  # start the filters at the present value, not at a dead grid
                self.first_sample = False
                b0, _, b2, _, a2 = sn.bq_aa_mv_avg
                for flt, x in ((self.aa_v_mv, gm["v_pcc"]), (self.aa_i_mv, gm["i_ac"])):
                    flt.s1, flt.s2 = (1.0 - b0) * np.asarray(x, dtype=np.float64), (b2 - a2) * np.asarray(x, dtype=np.float64)
                b0, _, b2, _, a2 = sn.bq_aa_pebb_avg
                self.aa_i_mod.s1, self.aa_i_mod.s2 = (1.0 - b0) * pm["i_ac"], (b2 - a2) * pm["i_ac"]
            v_pcc_aa = self.aa_v_mv.step((1.0 + self.g_v_mv) * gm["v_pcc"] + self.b_v_mv, sn.bq_aa_mv_avg)
            i_ac_aa = self.aa_i_mv.step((1.0 + self.g_i_mv) * gm["i_ac"] + self.b_i_mv, sn.bq_aa_mv_avg)

            gm["v_pcc"] = self._quantize_step(v_pcc_aa, sn.q_v_mv, fs_v_mv)
            gm["i_ac"] = self._quantize_step(i_ac_aa, sn.q_i_mv, fs_i_mv)
            bm["V_pos"] = float(self._quantize_step(np.array([(1.0 + self.g_v_bus[0]) * bm["V_pos"] + self.b_v_bus[0]]), sn.q_v_bus, fs_v_lv)[0])
            bm["V_neg"] = float(self._quantize_step(np.array([(1.0 + self.g_v_bus[1]) * bm["V_neg"] + self.b_v_bus[1]]), sn.q_v_bus, fs_v_lv)[0])
            bm["V_bus"] = bm["V_pos"] + bm["V_neg"]

            v_po_aa = self.aa_v_po.step((1.0 + self.g_pebb_v[:, 0]) * pm["V_PO"] + self.b_pebb_v[:, 0], sn.bq_aa_pebb_avg)
            v_on_aa = self.aa_v_on.step((1.0 + self.g_pebb_v[:, 1]) * pm["V_ON"] + self.b_pebb_v[:, 1], sn.bq_aa_pebb_avg)
            pm["V_PO"] = self._quantize_step(v_po_aa, sn.q_v_half, fs_v_half)
            pm["V_ON"] = self._quantize_step(v_on_aa, sn.q_v_half, fs_v_half)
            pm["V_dc"] = pm["V_PO"] + pm["V_ON"]
            i_mod = self.aa_i_mod.step(pm["i_ac"], sn.bq_aa_pebb_avg)      # module current sensor, feeds the 1.5 pu clamp
            pm["i_ac"] = self._quantize_step(i_mod, sn.q_i_mod, fs_i_mv)

        # Sensor fault injection: `fi_sensor = [channel, type, value]` (`1=stuck, 2=open, 3=offset`)
        if fi_sensor is not None and len(fi_sensor) >= 3 and int(fi_sensor[1]) > 0:
            ch = int(fi_sensor[0])
            ftype = int(fi_sensor[1])
            fval = float(fi_sensor[2])
            if 1 <= ch <= 3:
                idx = ch - 1
                if ftype == 1:
                    if self.stuck_val is None:
                        self.stuck_val = float(gm["v_pcc"][idx])
                    gm["v_pcc"][idx] = self.stuck_val
                elif ftype == 2:
                    gm["v_pcc"][idx] = 0.0
                elif ftype == 3:
                    gm["v_pcc"][idx] += fval
            elif 4 <= ch <= 6:
                idx = ch - 4
                if ftype == 1:
                    if self.stuck_val is None:
                        self.stuck_val = float(gm["i_ac"][idx])
                    gm["i_ac"][idx] = self.stuck_val
                elif ftype == 2:
                    gm["i_ac"][idx] = 0.0
                elif ftype == 3:
                    gm["i_ac"][idx] += fval
        else:
            self.stuck_val = None

        return gm, bm, pm


class PLFiber:
    r"""
    `pl_fiber.m` (`PMS 6.7`):
    Models the optical ring communication channel between `sst_ctrl_system` and the $3 N_{inst}$ PEBBs:
      - `IDEAL`: Zero-delay pass-through.
      - `REAL`:
        1. Frame-rate holding ($T_{frame} = 50\ \mu\text{s}$),
        2. Transport delay of the modulation command (`ctl01.n_delay_loop` steps: computation, frame, PWM),
        3. Bernoulli frame drop ($p_{loss} = 10^{-3}$) + scenario `fi_frame_loss` injection:
           holds last valid command on lost frames and asserts `link_lost[k] = True` after 3 consecutive drops,
        4. Per-PEBB carrier timebase sync offset + linear drift $\Delta\phi_{sync,k}(t) = 2\pi f_c (\Delta t_{sync,k} + \text{drift}_k \cdot t)$,
        5. Independent $2\ \mu\text{s}$ hard-wired optical fault trip loop (`trip_in = OR(trip_out)`).
    """
    def __init__(self, P: AttrDict, Np: int, mode: str = "IDEAL"):
        self.P = P
        self.Np = Np
        self.mode = mode.upper()
        self.h = float(P.sim.Ts_plant_avg)
        self.f_c = float(P.hw.pebb.f_c)
        self.p_loss = float(P.hw.comm.p_frame_loss)
        self.N_loss_trip = int(P.hw.comm.n_loss_trip)
        self.dt_sync = P.spread.dt_sync[:, 0].copy()
        seed = int(P.sim.seed_spread)
        self.rng = np.random.default_rng(seed + 202)
        self.reset()

    def reset(self) -> None:
        self.loss_cnt = np.zeros(self.Np, dtype=np.int32)
        self.link_lost = np.zeros(self.Np, dtype=bool)
        self.last_cmd: Optional[Dict[str, Any]] = None
        self.trip_loop_active = False
        self.delay_line: List[Tuple[np.ndarray, np.ndarray]] = []

    def step_downlink(
        self,
        t: float,
        pebb_cmd: Dict[str, Any],
        fi_frame_loss: Optional[np.ndarray] = None,
        pebb_trip_out: Optional[np.ndarray] = None,
    ) -> Dict[str, Any]:
        # Hard-wired optical trip loop (`PMS 6.7.2`: independent of data frames)
        if pebb_trip_out is not None and np.any(pebb_trip_out):
            self.trip_loop_active = True

        if self.mode == "IDEAL" and (fi_frame_loss is None or not np.any(fi_frame_loss)):
            self.loss_cnt.fill(0)
            self.link_lost.fill(False)
            self.last_cmd = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in pebb_cmd.items()}
            return pebb_cmd

        cmd_out = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in pebb_cmd.items()}
        if self.last_cmd is None:
            self.last_cmd = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in pebb_cmd.items()}

        # The modulation command crosses the link; damping and neutral-point terms are computed in the PEBB.
        if self.mode == "REAL" and "m_a" in cmd_out:
            self.delay_line.append((cmd_out["m_a"], cmd_out["m_b"]))
            if len(self.delay_line) > int(self.P.ctl.ctl01.n_delay_loop):
                cmd_out["m_a"], cmd_out["m_b"] = self.delay_line.pop(0)
            else:
                cmd_out["m_a"], cmd_out["m_b"] = (v.copy() for v in self.delay_line[0])

        # Determine per-PEBB frame drop
        bern_drop = (self.rng.random(self.Np) < self.p_loss) if self.mode == "REAL" else np.zeros(self.Np, dtype=bool)
        forced_drop = np.asarray(fi_frame_loss, dtype=bool) if fi_frame_loss is not None else np.zeros(self.Np, dtype=bool)
        dropped = bern_drop | forced_drop

        self.loss_cnt = np.where(dropped, self.loss_cnt + 1, 0)
        self.link_lost = self.loss_cnt >= self.N_loss_trip

        if np.any(dropped):
            for key in ("m_a", "m_b", "v_z", "dm_damp", "f_s_rel", "afe_gate_en", "llc_gate_en", "llc_reverse", "llc_soft", "llc_duty", "contactor_bypass"):
                if key in cmd_out and key in self.last_cmd:
                    cmd_out[key] = np.where(dropped, self.last_cmd[key], cmd_out[key])

        # If a PEBB has lost 3 consecutive frames (`link_lost`), local PEBB watchdog blocks gates & bypasses
        if np.any(self.link_lost):
            cmd_out["afe_gate_en"] = np.where(self.link_lost, False, cmd_out["afe_gate_en"])
            cmd_out["llc_gate_en"] = np.where(self.link_lost, False, cmd_out["llc_gate_en"])
            cmd_out["contactor_bypass"] = np.where(self.link_lost, True, cmd_out["contactor_bypass"])

        # Apply carrier timebase sync offset in REAL mode
        if self.mode == "REAL" and "carrier_offset" in cmd_out:
            dphi_sync = 2.0 * math.pi * self.f_c * self.dt_sync
            cmd_out["carrier_offset"] = cmd_out["carrier_offset"] + dphi_sync

        self.last_cmd = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in cmd_out.items()}
        return cmd_out
