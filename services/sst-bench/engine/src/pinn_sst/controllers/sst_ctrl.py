"""
Complete Multi-Rate Control Model (`sst_ctrl_system` + `pebb_controller`) ported from MATLAB/Simulink:
  - /home/pj/Documents/SST/docs/04_Controls_Model_Spec.md (Rev 71)
  - /home/pj/Documents/SST/docs/05_Control_Design_Doc.md
  - /home/pj/Documents/SST/build/sst_build_ctrl_models.m
  - /home/pj/Documents/SST/lib_src/ctrl/ct_*.m

Control, protection, islanding, grid-forming, black-start and grid-support laws (gaps: docs/REVIEW.md):
  - CTL-01 : Stationary-frame PR current controller (h=1,5,7, Tustin pre-warped + phase lead + anti-windup)
  - CTL-02 : Total link energy PI + 2w notch + conditional integration + M2 ride-through gain switch
  - CTL-03 : Inter-phase active power balance via zero-sequence voltage v0
  - CTL-04 : Intra-phase active voltage balance dv_i & CTL-04b quadrature modulation equalization dv_q
  - CTL-05 : PEBB DSP neutral-point balance v_z (pole droop, 2w notch, cycle-peak headroom clamp, load FF)
  - CTL-06 : +-400 V LV DC bus V-I droop & integral bus trim
  - CTL-07 : Secondary LV bus voltage restoration (100 Hz interface partition)
  - CTL-08 : Phase-shifted PWM carrier phase-offset re-indexing on PEBB bypass
  - CTL-10 : DDSRF-PLL (grid-referenced v_g + utility protection PLL, 6w/12w notches, freeze & reseed)
  - CTL-11/12/13 : Sequence decomposition & LVRT/HVRT positive/negative-sequence reactive current injection
  - CTL-14 : Priority current reference limiter (q+ -> q- -> d -> h, Tj derating, I2t) + FPGA 1.5 pu clamp
  - CTL-15/16 : Grid-support (Volt-Var normal/weak, Volt-Watt, Frequency-Watt droop, Constant PF, Enter-Service ramp)
  - CTL-18 : PEBB FPGA active damping (HP-LP filter with 20 us loop delay, GFL/GFM parameter switch)
  - CTL-24 : Grid-Forming (M6_GFM) Virtual Synchronous Machine (VSM) / droop + virtual impedance + 5th/7th
             voltage harmonic resonators + current-limiting transfer + M5_Resync active synchronizer
  - CTL-25 : Dead-Feeder Black-Start (M7_BlackStart) soft voltage ramp with transformer inrush limiting
  - CTL-26 : Per-PEBB reference split, 0.98 magnitude limiter & same-sample redistribution
  - CTL-26b: 4-step saturation headroom sequencer (k_q -> dV_raise -> k_3 -> shed_p)
  - CTL-27 : Grid impedance measured with a reactive-current pattern + weak-grid gain & rate-limit schedules
  - Estimation of reactor, storage, DC-DC tanks and link capacitors with bounded gain retuning (`param_est.py`)
  - PRT-01..06: PEBB local protection (desat, link OV, NP unbalance, Tj OT, PRT-03 LLC freq shift,
                PRT-04 2nd PEBB bypass headroom check, PRT-05 insulation monitor, CommLoss frame-loss guard)
  - PRT-11 : System AC protection (27/59 UV/OV, 81O/U UF/OF, 81R ROCOF, 47 V-, 50/51 OC, 25 synchro-check,
             island divergence detector)
  - PRT-12 : Active Anti-Islanding (Sandia Frequency Shift SFS + 2 Hz Q perturbation)
  - ModeMachine: Full 13-state operational state machine (Off, Precharge, Boost, M1_GFL, M2_RT, M3_DCisland,
                 M4_SelfStart, M5_Resync, M6_GFM, M7_BlackStart, RampDown, ControlledShutdown, Blocked)
"""

from __future__ import annotations
import math
from typing import Any, Dict, Optional, Tuple
import numpy as np

from pinn_sst.controllers import param_est
from pinn_sst.controllers.param_est import (
    GridImpedanceEstimator, PrechargeCapEstimator, ReactorEstimator, StorageEstimator, TankEstimator,
)
from pinn_sst.sst_params import AttrDict, sst_build_params
from pinn_sst.elem_blocks import (
    clarke, iclarke, park, ipark, prwarp_coefs, notch_coefs,
    BiquadFilter, LagZOH, DDSRFDecoupler, PIAntiWindup, MovingAverage, OnDelayTimer
)
from pinn_sst.controllers.components import (
    CTL01PRCurrentBlock, CTL10DDSRFPLLBlock, CTL14FastClampBlock, CTL18ActiveDampingBlock,
    CTL26SplitLimiterBlock, RefComposeBlock, EnableFeedForwardBlock,
    CTL02LinkEnergyBlock, CTL03InterPhaseBalanceBlock, CTL04IntraPhaseBalanceBlock,
    CTL05NeutralPointBalanceBlock, CTL08CarrierSyncBlock, CTL09LLCFreqModBlock,
    CTL11RideThroughBlock, CTL14CurrentLimiterBlock, CTL15_16GridSupportBlock,
    CTL17SandiaFrequencyShiftBlock, CTL26bHeadroomSequencerBlock, ModeMachineBlock,
    CTL07SecondaryRestorationBlock,
)

# ModeMachine state constants (CMS 7.1)
MODE_OFF = 0
MODE_M1_GFL = 1
MODE_M2_RT = 2
MODE_M3_DC_ISLAND = 3
MODE_M4_SELF_START = 4
MODE_M5_RESYNC = 5
MODE_M6_GFM = 6
MODE_M7_BLACK_START = 7
MODE_PRECHARGE = 10
MODE_BOOST = 11
MODE_RAMPDOWN = 12
MODE_CONTROLLED_SHUTDOWN = 13
MODE_BLOCKED = 14

MODE_NAMES = {
    0: "Off",
    1: "M1_GFL",
    2: "M2_RT",
    3: "M3_DCisland",
    4: "M4_SelfStart",
    5: "M5_Resync",
    6: "M6_GFM",
    7: "M7_BlackStart",
    10: "Precharge",
    11: "Boost",
    12: "RampDown",
    13: "ControlledShutdown",
    14: "Blocked",
}


DDSRFPLLBlock = CTL10DDSRFPLLBlock


class RideThroughBlock:
    """
    Exact Python realization of `ct_ride_through.m` (CMS 7.2, PRT-11 UV/OV/UF/OF & Cease-to-Energize).
    Slow partition (1 kHz).
    """
    def __init__(self, P: AttrDict):
        self.P = P
        self.h = float(P.ctl.rates.Ts_slow)
        rt = P.ctl.rt
        t_cb = float(P.grid.t_cb)
        # Measuring time is part of the clearing time, like the breaker opening
        t_lat_v, t_lat_f = float(P.prot.t_meas_trip_V), float(P.prot.t_meas_trip_f)

        self.tmr_uv1 = OnDelayTimer(max(rt.t_UV1 - t_cb - t_lat_v, self.h), self.h)
        self.tmr_uv2 = OnDelayTimer(max(rt.t_UV2 - t_cb - t_lat_v, self.h), self.h)
        self.tmr_ov1 = OnDelayTimer(max(rt.t_OV1 - t_cb - t_lat_v, self.h), self.h)
        self.tmr_ov2 = OnDelayTimer(max(rt.t_OV2 - t_cb - t_lat_v, self.h), self.h)
        self.tmr_uf1 = OnDelayTimer(max(rt.t_UF1 - t_cb - t_lat_f, self.h), self.h)
        self.tmr_uf2 = OnDelayTimer(max(rt.t_UF2 - t_cb - t_lat_f, self.h), self.h)
        self.tmr_of1 = OnDelayTimer(max(rt.t_OF1 - t_cb - t_lat_f, self.h), self.h)
        self.tmr_of2 = OnDelayTimer(max(rt.t_OF2 - t_cb - t_lat_f, self.h), self.h)

        self.sag = False
        self.swell = False
        self.cease_latched = False
        self.t_v_exc = 0.0
        self.t_f_exc = 0.0

    def step(
        self, Vp: float, Vrms: np.ndarray, f_prot: float, op_reset: bool = False, enabled: bool = True
    ) -> Dict[str, Any]:
        rt = self.P.ctl.rt
        if not enabled:
            self.sag = False
            self.swell = False
            if op_reset:
                self.cease_latched = False
            return {
                "v_band": 0, "f_band": 0, "rt_req": False,
                "cease": self.cease_latched, "rt_trip": False, "trip_mask": 0,
            }

        # Sag / swell hysteresis on Vp (`ct_ride_through.m` lines 55-68)
        self.sag = (Vp < rt.V_sag_exit) if self.sag else (Vp < rt.V_sag_entry)
        self.swell = (Vp > rt.V_swell_exit) if self.swell else (Vp > rt.V_swell_entry)
        rt_req = self.sag or self.swell

        Vmin = float(np.min(Vrms))
        Vmax = float(np.max(Vrms))

        # 8 definite-time trip timers (`ct_ride_through.m` lines 82-112)
        t_uv2 = bool(self.tmr_uv2.step(Vmin < rt.V_UV2))
        t_uv1 = bool(self.tmr_uv1.step(Vmin < rt.V_UV1))
        t_ov1 = bool(self.tmr_ov1.step(Vmax > rt.V_OV1))
        t_ov2 = bool(self.tmr_ov2.step(Vmax > rt.V_OV2))
        t_uf2 = bool(self.tmr_uf2.step(f_prot < rt.f_UF2))
        t_uf1 = bool(self.tmr_uf1.step(f_prot < rt.f_UF1))
        t_of1 = bool(self.tmr_of1.step(f_prot > rt.f_OF1))
        t_of2 = bool(self.tmr_of2.step(f_prot > rt.f_OF2))

        trips = [t_uv1, t_uv2, t_ov1, t_ov2, t_uf1, t_uf2, t_of1, t_of2]
        trip_mask = sum((1 << idx) for idx, tr in enumerate(trips) if tr)
        rt_trip = trip_mask > 0

        # Cease-to-energize only after a trip timer expires: the SST keeps injecting during a ridden-through sag
        if rt_trip:
            self.cease_latched = True
        elif op_reset and (Vmin >= rt.V_sag_exit) and (Vmax <= rt.V_swell_exit):
            self.cease_latched = False

        # Band classification (`v_band`: 0=normal, 1=LV1, 2=LV2, 3=cease, 4=HV1, 5=HV2)
        if Vmin < rt.V_cease:
            v_band = 3
        elif Vmin < rt.V_UV2:
            v_band = 2
        elif Vmin < rt.V_UV1 or self.sag:
            v_band = 1
        elif Vmax > rt.V_OV2:
            v_band = 5
        elif Vmax > rt.V_OV1 or self.swell:
            v_band = 4
        else:
            v_band = 0

        if f_prot < rt.f_UF2:
            f_band = 2
        elif f_prot < rt.f_UF1:
            f_band = 1
        elif f_prot > rt.f_OF2:
            f_band = 4
        elif f_prot > rt.f_OF1:
            f_band = 3
        else:
            f_band = 0

        if v_band != 0:
            self.t_v_exc += self.h
        if f_band != 0:
            self.t_f_exc += self.h

        return {
            "v_band": v_band,
            "f_band": f_band,
            "rt_req": rt_req,
            "cease": self.cease_latched,
            "rt_trip": rt_trip,
            "trip_mask": trip_mask,
        }


class GridSupportBlock:
    """
    Exact Python realization of `ct_ctl15_gs.m` (CMS 5.6, 5.11):
      - Reactive modes (`Q_mode`): 0 = Constant Q, 1 = Volt-Var (Category B or weak-grid curve when SCR < 3),
        2 = Constant PF.
      - Active modes: Volt-Watt limit on 10 Hz V+_f, Frequency-Watt droop relative to latched pre-disturbance
        export `p_pre`, Under-frequency load-shed request `shed_W`, and CTL-16 Enter-Service linear ramp.
    """
    def __init__(self, P: AttrDict):
        self.P = P
        self.h = float(P.ctl.rates.Ts_slow)
        gs = P.ctl.gs
        self.P_r = float(P.sys.P_rated)
        self.f_nom = float(P.grid.f_nom)
        self.vv_lag = LagZOH(self.h, max(gs.t_vv_resp / math.log(9.0), 4.0 * self.h), y0=0.0)
        self.dp_lag = LagZOH(self.h, max(gs.t_fw_resp / math.log(9.0), 4.0 * self.h), y0=0.0)
        self.shed_lag = LagZOH(self.h, max(gs.t_fw_resp / math.log(9.0), 4.0 * self.h), y0=0.0)
        self.vw_c = 1.0
        self.f_f, self.t_dev = self.f_nom, 0.0
        self.p_pre = 0.0
        self.es_rl_state = 0.0
        self.es_active = False

    def step(
        self,
        Vp: float,
        Vpf: float,
        f_hz: float,
        P_ref_W: float,
        Q_ref_var: float,
        PF_ref: float,
        q_mode: int,
        P_meas_W: float,
        es_start: bool,
        svc: bool,
        P_load_W: float,
        scr_est: float,
    ) -> Dict[str, Any]:
        gs = self.P.ctl.gs
        crv = self.P.curves

        # 1. Reactive Power Reference Q_eff (`ct_ctl15_gs.m` lines 59-85)
        if scr_est < 3.0:
            q_vv_pu = float(np.interp(Vp, crv.volt_var_weak.bp1, crv.volt_var_weak.table))
        else:
            q_vv_pu = float(np.interp(Vp, crv.volt_var.bp1, crv.volt_var.table))
        Q_vv = float(self.vv_lag.step(q_vv_pu * self.P_r))

        pf_abs_val = abs(PF_ref) if (0.0 < abs(PF_ref) <= 1.0) else float(gs.PF_const)
        pf_clamped = min(max(pf_abs_val, 0.05), 1.0)
        sgn_pf = -1.0 if gs.PF_absorbing else 1.0
        Q_pf = sgn_pf * abs(P_meas_W) * math.tan(math.acos(pf_clamped))

        if q_mode == 0:
            Q_eff = Q_ref_var
        elif q_mode == 1:
            Q_eff = Q_vv
        else:
            Q_eff = Q_pf

        # 2. Export pu quantities (export corresponds to P < 0 in SST sign convention)
        e_meas = max(0.0, -P_meas_W / self.P_r)
        a_req = max(0.0, -P_ref_W / self.P_r)

        # 3. Volt-Watt (`ct_ctl15_gs.m` lines 92-111)
        vw_curve = float(np.interp(Vpf, crv.volt_watt.bp1, crv.volt_watt.table))
        tau_vw = max(gs.t_vw_resp / math.log(9.0), 4.0 * self.h)
        b_vw = 1.0 - math.exp(-self.h / tau_vw)
        vw_lag_next = self.vw_c + b_vw * (vw_curve - self.vw_c)
        if vw_curve >= a_req:
            self.vw_c = a_req
        else:
            self.vw_c = vw_lag_next
        vw_cap = self.vw_c

        # 4. Frequency-Watt (`ct_ctl15_gs.m` lines 120-164)
        # A power step swings the PLL frequency by some 0.1 Hz for tens of milliseconds. Only a filtered deviation that lasts
        # t_fw_qual is a grid event; without this a dispatch step would latch the export at its old value for seconds.
        self.f_f += self.h / gs.tau_f_meas * (f_hz - self.f_f)
        self.t_dev = self.t_dev + self.h if abs(self.f_f - self.f_nom) > gs.db_fw else 0.0
        event = self.t_dev >= gs.t_fw_qual
        dfo = max(0.0, self.f_f - (self.f_nom + gs.db_fw)) if event else 0.0
        dfu = max(0.0, (self.f_nom - gs.db_fw) - self.f_f) if event else 0.0
        dp_target = (dfu - dfo) / (self.f_nom * gs.droop_fw)
        if not svc:
            self.dp_lag.x = 0.0
            dp_val = 0.0
        else:
            dp_val = float(self.dp_lag.step(dp_target))

        oob_f = (dfo + dfu) > 0.0
        fw_hold = svc and (oob_f or (abs(dp_val) > 1e-4))
        if not fw_hold:
            self.p_pre = e_meas

        e_avail = max(0.0, (self.P.bus.P_bess_max - P_load_W) / self.P_r)
        p_fw = min(max(self.p_pre + dp_val, 0.0), e_avail)
        of_on = fw_hold and (dp_val < 0.0)
        fw_cap = p_fw if of_on else 1.0
        uf_on = fw_hold and (dp_val > 0.0) and (self.p_pre > 1e-3)
        uf_P = -self.P_r * p_fw

        # Under-frequency load-shed request (`shed_W`)
        shed_raw = self.P_r * dfu / (gs.droop_fw * self.f_nom)
        shed_W = float(self.shed_lag.step(shed_raw))

        # 5. Export bound & CTL-16 Enter-Service Ramp (`ct_ctl15_gs.m` lines 157-194)
        nxl = -self.P_r * min(vw_cap, fw_cap)
        if es_start:
            self.es_rl_state = min(P_meas_W, 0.0)
            self.es_active = True
        if self.es_active:
            step_es = gs.P_ramp_enter_service * self.P_r * self.h
            err_es = nxl - self.es_rl_state
            if abs(err_es) <= max(step_es, 1e-6 * self.P_r):
                self.es_rl_state = nxl
                self.es_active = False
            else:
                self.es_rl_state += math.copysign(step_es, err_es)
            fl = self.es_rl_state
        else:
            fl = nxl

        P_o0 = max(P_ref_W, fl)
        P_o1 = min(P_o0, uf_P) if uf_on else P_o0
        P_eff = P_o1 if svc else self.P_r
        P_xb = fl if svc else (-1e3 * self.P_r)

        return {
            "P_eff": P_eff,
            "Q_eff": Q_eff,
            "shed_W": shed_W,
            "es_act": self.es_active,
            "P_xb": P_xb,
        }


class LoadShedBlock:
    """
    Keeps the 800 V load within what the grid converter and the battery can supply together.

    Two independent paths lower the permitted load fraction k (1 = all load):
      - supply limit: demand above (converter limit at the present grid voltage + battery limit);
      - under-voltage backstop: k_shed_1 below V_shed_1, k_shed_2 below V_shed_2.
    Load returns in steps once the supply has covered the next step for t_shed_restore.
    """
    def __init__(self, P: AttrDict, h: float):
        self.b, self.h = P.bus, float(h)
        self.reset()

    def reset(self) -> None:
        self.k = 1.0
        self.t_uv1 = self.t_uv2 = self.t_ok = 0.0
        self.k_seen, self.t_hold = 1.0, 0.0
        self.P_demand = self.P_supply = 0.0

    def step(self, V_bus: float, P_load_W: float, k_applied: float, P_grid_max_W: float, P_bess_max_W: float,
             enabled: bool, cut_out: bool = False) -> float:
        b, h = self.b, self.h
        if not enabled:
            self.reset()
            return 1.0
        # Measured power lags the load switch; dividing the old power by the new fraction would overstate the demand
        self.t_hold = b.t_shed_settle if k_applied != self.k_seen else max(self.t_hold - h, 0.0)
        self.k_seen = k_applied
        if self.t_hold <= 0.0 and not cut_out:       # supplies that switched off come back with the old demand
            self.P_demand = max(P_load_W, 0.0) / max(k_applied, b.k_shed_min)
        self.P_supply = b.k_shed_margin * max(P_grid_max_W + P_bess_max_W, 0.0)
        # A low bus gets part of the supply to recover, instead of settling just above the level where loads switch off
        self.P_supply *= 1.0 - (1.0 - b.k_shed_low) * min(max((b.V_shed_1 - V_bus) / (b.V_shed_1 - b.V_shed_low), 0.0), 1.0)
        k_supply = min(1.0, self.P_supply / max(self.P_demand, 1.0))

        self.t_uv1 = self.t_uv1 + h if V_bus < b.V_shed_1 else 0.0
        self.t_uv2 = self.t_uv2 + h if V_bus < b.V_shed_2 else 0.0
        k_uv = b.k_shed_2 if self.t_uv2 >= b.t_shed_uv2 else (b.k_shed_1 if self.t_uv1 >= b.t_shed_uv1 else 1.0)

        k_new = min(k_uv, math.floor(k_supply / b.dk_shed + 1e-9) * b.dk_shed)
        k_new = max(k_new, b.k_shed_min)
        if k_new < self.k - 1e-9:
            self.k, self.t_ok = k_new, 0.0
        elif self.k < 1.0:
            ready = V_bus > b.V_shed_restore and k_supply >= min(1.0, self.k + b.dk_shed)
            self.t_ok = self.t_ok + h if ready else 0.0
            if self.t_ok >= b.t_shed_restore:
                self.k = min(1.0, self.k + b.dk_shed)
                self.t_ok -= b.t_shed_step
        return self.k


class DcRestartBlock:
    """
    Reconnects the converter to the 800 V bus after its DC breaker has cleared a short circuit, and charges an empty bus.

    WAIT  : breaker open, DC-DC stages off. The battery holds or recharges the bus, the load is held to what it can supply. Closing
            needs the minimum open time and links that can supply the charge for t_dcr_settle. Without current control in the DC-DC
            stages (dc_soft_en) it needs matching voltages: closing onto an empty bus drove it to 1,170 V.
    CLOSE : closing command. If the breaker opens again within 2 ms the fault is still there; after n_dcr_max attempts, or when
            the bus does not come back in time, LOCKOUT until op_reset.
    SOFT  : breaker closed, the DC-DC stages charge the bus with controlled current until it reaches the links. Also entered
            when the converter starts with an empty bus.
    """
    IDLE, WAIT, CLOSE, LOCKOUT, SOFT = 0, 1, 2, 3, 4

    def __init__(self, P: AttrDict, h: float):
        self.P, self.b, self.pb, self.h = P, P.bus, P.hw.pebb, float(h)
        self.n, self.Np = P.hw.pebb.n_llc, 3 * int(P.grid.N_inst)
        self.C_bus = 0.5 * (self.Np * self.pb.C_dc + 2.0 * P.bus.C_bus_ext)       # two poles in series
        self.i_top = self.b.I_soft_pu * P.sys.P_rated / self.b.V_bus_nom / self.Np   # per module (A)
        self.reset()

    def reset(self) -> None:
        self.state, self.tries, self.t, self.t_match, self.t_ok = self.IDLE, 0, 0.0, 0.0, 0.0
        self.running = False                    # DC-DC stages were allowed in the last step
        self._clear()

    def _clear(self) -> None:
        self.i_ref = self.q = self.i_sum = 0.0  # reference per module (A), charge (As) and current (A) into the bus
        self.i_f = np.zeros(self.Np)
        self.corr = np.ones(self.Np)

    @property
    def hold(self) -> bool:
        """DC-DC stages off or current controlled, converter counted as no normal supply."""
        return self.state != self.IDLE

    @property
    def soft(self) -> bool:
        return self.state == self.SOFT

    def step(self, is_open: bool, V_bus: float, V_link: float, two_way: bool, op_reset: bool,
             running: bool = True, V_link_max: Optional[float] = None, recharge: bool = False) -> bool:
        """
        Returns the closing command. V_link: mean link voltage; two_way: DC-DC stages carry power towards the grid;
        running: the operating mode uses the DC-DC stages; recharge: LinkChargeBlock follows, so links below the bus are no obstacle.
        """
        b, h = self.b, self.h
        dV = V_link / self.n - V_bus                    # a bus above the links is harmless while the stages only rectify
        starts, self.running = running and not self.running, running
        self.t += h
        if op_reset and self.state == self.LOCKOUT:
            self.state, self.tries, self.t, self.t_match = self.WAIT, 0, 0.0, 0.0
        if self.state == self.IDLE:
            self.t_ok += h
            if self.t_ok > b.t_dcr_ok:
                self.tries = 0
            if is_open:
                self.state, self.t, self.t_match = self.WAIT, 0.0, 0.0
            elif b.dc_soft_en and starts and not two_way and dV > b.dV_dcr:
                self.state, self.t, self.t_match = self.SOFT, 0.0, 0.0
        elif self.state == self.WAIT:
            if b.dc_soft_en and not two_way:
                match = b.V_dcr_link_min * self.pb.V_link_nom < V_link < b.V_dcr_link      # high links are drained by charging the bus
            else:
                match = dV < b.dV_dcr and (dV > -b.dV_dcr or not two_way or (recharge and V_bus > b.V_dcr_link_min * b.V_bus_nom))
            self.t_match = self.t_match + h if match and V_bus < b.V_bus_ov_release else 0.0
            if self.t >= (b.t_dcr_retry if self.tries else b.t_dcr_wait) and self.t_match >= b.t_dcr_settle:
                self.state, self.t = self.CLOSE, 0.0
                self.tries += 1
            elif self.t >= b.t_dcr_max:
                self.state = self.LOCKOUT
        elif self.state == self.CLOSE:
            if self.t >= b.t_dcr_close:
                if is_open:
                    self._try_again()
                else:
                    self.state = self.SOFT if b.dc_soft_en and not two_way else self.IDLE
                    self.t, self.t_match, self.t_ok = 0.0, 0.0, 0.0
        elif self.state == self.SOFT:
            # Through the diode bridges the bus rises to the highest link and no further
            near = (V_link if V_link_max is None else V_link_max) / self.n - V_bus < b.dV_soft
            self.t_match = self.t_match + h if near else 0.0
            if is_open:
                self._try_again()
            elif not running or self.t_match >= b.t_soft_match:
                self.state, self.t_ok = self.IDLE, 0.0
            elif self.t >= b.t_soft_max:
                self.state = self.LOCKOUT
            elif self.q > b.V_soft_chk * self.C_bus and V_bus < b.V_soft_chk / 3.0:
                # The controlled current cannot trip the breaker. A healthy bus would have risen with the charge delivered
                self._try_again()
        if self.state != self.SOFT:
            self._clear()
        return self.state == self.CLOSE and self.t < 1.5 * h

    def _try_again(self) -> None:
        self.state = self.LOCKOUT if self.tries >= self.b.n_dcr_max else self.WAIT
        self.t, self.t_match = 0.0, 0.0

    def modulate(self, V_dc: np.ndarray, V_bus: float, I_dc: np.ndarray, active: np.ndarray, f_res: Any) -> Tuple[np.ndarray, np.ndarray]:
        """
        Relative frequency and pulse width of the primary bridges in SOFT. I_dc: output current of each module (A, mean of both
        poles). While the bus is low: highest frequency, where the tank reactance limits the current, and a narrow pulse. At full
        width the frequency falls towards resonance, which is the normal operation that follows.
        """
        b, pb, h = self.b, self.pb, self.h
        V_mean = float(np.sum(V_dc * active) / max(float(np.sum(active)), 1.0))
        # Less when the links sag: the grid side may be limited
        goal = self.i_top * min(max((V_mean / pb.V_link_nom - b.V_soft_link) / b.dV_soft_link, 0.0), 1.0)
        self.i_ref = min(self.i_ref + self.i_top * h / b.t_soft_ramp, goal)
        self.i_f += h / b.tau_soft * (I_dc - self.i_f)
        # High links give more, low ones less: all are close together when normal operation starts
        i_mod = self.i_ref * (1.0 + np.clip(b.k_soft_bal * (V_dc / max(V_mean, 1.0) - 1.0), -b.k_soft_bal_max, b.k_soft_bal_max))
        free = V_dc - self.n * V_bus > b.dV_soft_free * V_dc       # nearly up: the current ends by itself, do not wind up against it
        self.corr = np.where(free, np.clip(self.corr + h * b.k_soft * (i_mod - self.i_f) / self.i_top, *b.k_soft_corr), self.corr)
        self.i_sum = float(np.sum(self.i_f * active))
        self.q += self.i_sum * h
        i_pk = np.maximum(i_mod * self.corr, 0.1) * 0.5 * math.pi / self.n
        v1, v2 = 2.0 / math.pi * np.maximum(V_dc, 1.0), 2.0 / math.pi * self.n * V_bus
        x_max = pb.Z_r * (b.f_soft_max - 1.0 / b.f_soft_max)
        need = np.sqrt(v2 ** 2 + (x_max * i_pk) ** 2) / v1
        x = 0.5 * np.sqrt(np.maximum(v1 ** 2 - v2 ** 2, 0.0)) / (i_pk * pb.Z_r)
        duty = np.where(need < 1.0, 2.0 / math.pi * np.arcsin(np.minimum(need, 1.0)), 1.0)
        f_rel = np.where(need < 1.0, b.f_soft_max, np.minimum(x + np.sqrt(x ** 2 + 1.0), b.f_soft_max))
        return np.clip(f_rel * f_res, pb.f_s_rel[0], b.f_soft_max), duty


class LinkChargeBlock:
    """
    Recharges drained links from the 800 V bus with controlled current, before the DC-DC stages couple them to it directly.

    Off the grid the links lose some 50 V per second. Coupled at once, they pulled the bus down to 600 V or less after a few
    seconds and the load supplies switched off. The DC-DC stages run backwards as in DcRestartBlock: above resonance with a
    narrow pulse. Power: what the load leaves of the battery, less when the bus sags.
    """
    def __init__(self, P: AttrDict, h: float):
        self.P, self.b, self.pb, self.h = P, P.bus, P.hw.pebb, float(h)
        self.n, self.Np = P.hw.pebb.n_llc, 3 * int(P.grid.N_inst)
        self.i_top = self.b.I_soft_pu * P.sys.P_rated / self.b.V_bus_nom / self.Np / self.n     # largest current into a link (A)
        self.reset()

    def reset(self) -> None:
        self.active, self.was_on = False, False
        self._clear()

    def _clear(self) -> None:
        self.p_ref = self.t_match = 0.0
        self.i_f = np.zeros(self.Np)
        self.corr = np.ones(self.Np)

    def step(self, on: bool, V_bus: float, V_link: float) -> bool:
        """on: the stages carry power towards the links and the bus is connected. V_link: mean link voltage."""
        dV = V_bus - V_link / self.n
        starts, self.was_on = on and not self.was_on, on
        if starts and self.b.dc_soft_en and dV > self.b.dV_soft:
            self.active = True
            self._clear()
        elif self.active:
            self.t_match = self.t_match + self.h if dV < self.b.dV_soft else 0.0
            self.active = on and self.t_match < self.b.t_soft_match
        return self.active

    def modulate(self, V_dc: np.ndarray, V_bus: float, I_dc: np.ndarray, active: np.ndarray, f_res: Any, P_spare: float) -> Tuple[np.ndarray, np.ndarray]:
        """Relative frequency and pulse width of the bridges on the bus side. I_dc: current of each module out of the bus (A, mean of both poles)."""
        b, pb, h = self.b, self.pb, self.h
        N = max(float(np.sum(active)), 1.0)
        V = np.maximum(V_dc, 50.0)
        V_mean = max(float(np.sum(V * active)) / N, 50.0)
        p_max = b.P_link_chg_pu * self.P.sys.P_rated
        v0, v1 = b.V_link_chg
        goal = min(max(P_spare, 0.0), p_max) * min(max((V_bus - v0) / (v1 - v0), 0.0), 1.0)
        self.p_ref = min(self.p_ref + p_max * h / b.t_soft_ramp, goal)
        i_link = min(self.p_ref / N / V_mean, self.i_top) * (1.0 + np.clip(b.k_soft_bal * (1.0 - V / V_mean), -b.k_soft_bal_max, b.k_soft_bal_max))
        i_bus = i_link * V / max(V_bus, 100.0)
        self.i_f += h / b.tau_soft * (I_dc - self.i_f)
        free = self.n * V_bus - V > b.dV_soft_free * self.n * V_bus     # nearly up: the current ends by itself
        self.corr = np.where(free, np.clip(self.corr + h * b.k_soft * np.clip(1.0 - self.i_f / np.maximum(i_bus, 0.1), -1.0, 1.0), *b.k_chg_corr), self.corr)
        i_pk = np.maximum(i_link * self.corr, 0.02) * 0.5 * math.pi
        v_in, v_out = 2.0 / math.pi * self.n * max(V_bus, 1.0), 2.0 / math.pi * V
        x_max = pb.Z_r * (b.f_soft_max - 1.0 / b.f_soft_max)
        need = np.sqrt(v_out ** 2 + (x_max * i_pk) ** 2) / v_in
        duty = np.where(need < 1.0, 2.0 / math.pi * np.arcsin(np.minimum(need, 1.0)), 1.0)
        x = 0.5 * np.sqrt(np.maximum(v_in ** 2 - v_out ** 2, 0.0)) / (i_pk * pb.Z_r)
        f_rel = np.where(need < 1.0, b.f_soft_max, np.minimum(x + np.sqrt(x ** 2 + 1.0), b.f_soft_max))
        # Small currents come in separate triangular pulses, for which the sine approximation gives much too wide a pulse
        vi, i = 0.5 * self.n * max(V_bus, 1.0), i_link * self.corr
        vo = np.minimum(0.5 * V, 0.999 * vi)
        pulses = i < 0.5 * math.pi * (vi - vo) * vo / vi / x_max
        duty = np.where(pulses, np.sqrt(2.0 * np.maximum(i, 0.0) * vo * x_max / (math.pi * (vi - vo) * vi)), duty)
        f_rel = np.where(pulses, b.f_soft_max, f_rel)
        return np.clip(f_rel * f_res, pb.f_s_rel[0], b.f_soft_max), duty


class HeadroomSequencerBlock:
    """
    Exact Python realization of `ct_ctl26b_seq.m` (CMS 5.3.2):
    4-step saturation mitigation cascade at 1 kHz:
      - Step 1 (T1 = 5 ms) : Reduce reactive priority `k_q` toward 0 (rate 20 /s)
      - Step 2 (T2 = 10 ms): Raise LV bus reference `dV_raise` up to +20 V (rate 200 V/s)
      - Step 3 (T3 = 20 ms): Shrink intra/inter-phase balance offsets `k_3` down to 0.25 (rate 10 /s)
      - Step 4 (T4 = 50 ms): Curtail active power `shed_p` up to 0.50 pu (rate 5 /s)
    Recovers after 50 ms with max(m) < 0.93.
    """
    def __init__(self, P: AttrDict):
        self.P = P
        self.h = float(P.ctl.rates.Ts_slow)
        c26 = P.ctl.ctl26
        self.tmr_s1 = OnDelayTimer(c26.t_hr_step1, self.h)
        self.tmr_s2 = OnDelayTimer(c26.t_hr_step2, self.h)
        self.tmr_s3 = OnDelayTimer(c26.t_hr_step3, self.h)
        self.tmr_s4 = OnDelayTimer(c26.t_hr_step4, self.h)
        self.tmr_rec = OnDelayTimer(c26.t_hr_recover, self.h)

        self.k_q = 1.0
        self.dV_raise = 0.0
        self.k_3 = np.ones(3, dtype=np.float64)
        self.shed_p = 0.0
        self.step_num = 0

    def step(self, m_max_phase: np.ndarray, m2_rt: bool) -> Dict[str, Any]:
        c26 = self.P.ctl.ctl26
        m_max = float(np.max(m_max_phase))
        sat_any = m_max >= c26.m_clip - 1e-3
        sat_p = m_max_phase >= c26.m_clip - 1e-3
        rec_ok = bool(self.tmr_rec.step(m_max < c26.m_hr_recover))

        s1 = bool(self.tmr_s1.step(sat_any and (not m2_rt)))
        s2 = bool(self.tmr_s2.step(sat_any))
        s3 = bool(self.tmr_s3.step(sat_any))
        s4 = bool(self.tmr_s4.step(sat_any))

        # Step 1: k_q
        if m2_rt:
            self.k_q = 1.0
        elif s1:
            self.k_q = max(0.0, self.k_q - c26.rate_kq[0] * self.h)
        elif rec_ok:
            self.k_q = min(1.0, self.k_q + c26.rate_kq[1] * self.h)

        # Step 2: dV_raise
        if s2:
            self.dV_raise = min(c26.dV_bus_raise_max, self.dV_raise + c26.rate_dV[0] * self.h)
        elif rec_ok and self.k_q >= 1.0 - 1e-4:
            self.dV_raise = max(0.0, self.dV_raise - c26.rate_dV[1] * self.h)

        # Step 3: k_3 per phase
        for p in range(3):
            if s3 and sat_p[p]:
                self.k_3[p] = max(c26.k3_min, self.k_3[p] - c26.rate_k3[0] * self.h)
            elif rec_ok:
                self.k_3[p] = min(1.0, self.k_3[p] + c26.rate_k3[1] * self.h)

        # Step 4: shed_p
        if s4:
            self.shed_p = min(c26.shed_max, self.shed_p + c26.rate_shed[0] * self.h)
        elif rec_ok:
            self.shed_p = max(0.0, self.shed_p - c26.rate_shed[1] * self.h)

        if s4 or self.shed_p > 1e-4:
            self.step_num = 4
        elif s3 or float(np.min(self.k_3)) < 1.0 - 1e-4:
            self.step_num = 3
        elif s2 or self.dV_raise > 1e-3:
            self.step_num = 2
        elif s1 or self.k_q < 1.0 - 1e-4:
            self.step_num = 1
        else:
            self.step_num = 0

        return {
            "k_q": self.k_q,
            "dV_raise": self.dV_raise,
            "k_3": self.k_3.copy(),
            "shed_p": self.shed_p,
            "step_num": self.step_num,
        }


class SCREstimatorBlock:
    """
    CTL-27: measured grid strength (`param_est.GridImpedanceEstimator`) and the gains that follow it: PLL bandwidth `k_bw`,
    active-current ramp `di_d_max`, energy-loop factor `k_wg_e`. The `*_real` values are the simulated grid's own, passed in
    for display beside the estimate; nothing is computed from them.
    """
    def __init__(self, P: AttrDict):
        self.P = P
        self.h = float(P.ctl.rates.Ts_slow)
        self.est = GridImpedanceEstimator(P, float(P.ctl.rates.Ts_fast))
        self.probe_enable = True
        self.gfm_rec = False
        self.scr_est = self.est.scr
        self.scr_alarm = False
        self.probe_step_pulse = 0
        self.probe_prev = 0.0
        self.k_bw, self.di_d_max, self.k_wg_e = self._schedule(self.scr_gain)
        self.Rg_real, self.Xg_real = self.est.z.real, self.est.z.imag

    @property
    def scr_gain(self) -> float:
        """Strength the gains are set for. Not measured yet, or not since the last ride-through (a line may have been switched
        off): a cautious value, as gains for a strong grid swing on a weak one."""
        return self.est.scr if self.est.fresh else min(self.est.scr, float(self.P.ctl.ctl27.SCR_unmeasured))

    def _schedule(self, scr: float) -> Tuple[float, float, float]:
        crv = self.P.curves
        return tuple(float(np.interp(scr, c.bp1, c.table)) for c in (crv.scr_pll_bw, crv.scr_id_rate, crv.scr_energy))

    def step_fast(self, t: float, v_ab: np.ndarray, i_ab: np.ndarray, w_pll: float, allowed: bool) -> float:
        """Reactive current of the measuring pattern (A)."""
        return self.est.step(t, v_ab, i_ab, w_pll, allowed and self.probe_enable)

    def step(self, Zg_true: Optional[complex] = None) -> Dict[str, Any]:
        c27 = self.P.ctl.ctl27
        self.scr_est = self.est.scr
        if Zg_true is not None:
            self.Rg_real, self.Xg_real = Zg_true.real, Zg_true.imag
        d = self.est.iq_probe - self.probe_prev
        self.probe_step_pulse = int(np.sign(d)) if abs(d) > 1e-3 else 0
        self.probe_prev = self.est.iq_probe
        scr_nom = float(self.P.grid.SCR_declared)
        self.scr_alarm = abs(self.scr_est - scr_nom) / max(scr_nom, 1.0) > c27.mismatch_alarm
        if self.scr_est < c27.SCR_gfm_on:
            self.gfm_rec = True
        elif self.scr_est > c27.SCR_gfm_off:
            self.gfm_rec = False
        # Gains move gradually to the values for the new strength
        goal = self._schedule(self.scr_gain)
        now = (self.k_bw, self.di_d_max, self.k_wg_e)
        span = (1.0, float(c27.di_ref_max), 1.0)
        r = float(c27.sched_rate) * self.h
        self.k_bw, self.di_d_max, self.k_wg_e = (n + min(max(g - n, -r * w), r * w) for n, g, w in zip(now, goal, span))
        return self.values()

    def values(self) -> Dict[str, Any]:
        e, w = self.est, float(self.P.grid.w_nom)
        z_real = math.hypot(self.Rg_real, self.Xg_real)
        return {
            "scr_est": self.scr_est, "scr_real": e.Z_base / max(z_real, 1e-3),
            "xr_est": e.z.imag / max(e.z.real, 0.01 * abs(e.z), 1e-6), "xr_real": self.Xg_real / max(self.Rg_real, 1e-6),
            "Zg_real": z_real, "Zg_est": abs(e.z), "Rg_real": self.Rg_real, "Rg_est": e.z.real,
            "Xg_real": self.Xg_real, "Xg_est": e.z.imag,
            "Lg_real_mH": self.Xg_real / w * 1e3, "Lg_est_mH": e.z.imag / w * 1e3,
            "z_err_pct": 100.0 * abs(abs(e.z) - z_real) / max(z_real, 1e-3),
            "probe_iq_pu": e.iq_probe / float(self.P.sys.I_rated_pk), "probe_iq_A": e.iq_probe,
            "diq_meas_A": abs(e.di), "dvpcc_probe_V": abs(e.dv), "dvpcc_probe_pu": abs(e.dv) / float(self.P.grid.V_phase_pk),
            "probe_step_pulse": self.probe_step_pulse, "doublet_count": e.count, "scr_valid": e.count > 0,
            "scr_alarm": self.scr_alarm, "gfm_rec": self.gfm_rec, "probe_en": self.probe_enable,
            "k_bw": self.k_bw, "di_d_max": self.di_d_max, "k_wg_e": self.k_wg_e,
        }


class WeakGridBlock:
    """
    Recognises a grid too weak for the present gains by its swinging, before the strength has been measured: the PLL frequency
    swings, or ride-through is entered again and again. Then the PLL is slowed down, reactive current holds the grid voltage
    and active current follows the voltage. Ends when the measured strength is high enough. A deep sag is left to ride-through.
    """
    def __init__(self, P: AttrDict, h: float):
        self.w, self.h, self.f_nom = P.ctl.weak, float(h), float(P.grid.f_nom)
        self.reset()

    def reset(self) -> None:
        self.on, self.t, self.f_lp, self.iq, self.t_on = False, 0.0, None, 0.0, 0.0
        self.sag, self.t_sag = False, 0.0
        self.p_lp = 0.0
        self.sign, self.t_f, self.t_m = 0, [], []
        self.rt = False

    def step(self, f: float, rt: bool, scr: float, fresh: bool, active: bool, p_in: float) -> bool:
        """active: connected to the grid. p_in: power from the grid (pu)."""
        w = self.w
        self.t += self.h
        self.t_on = self.t_on + self.h if self.on else 0.0
        self.t_sag = w.t_sag if self.sag else max(self.t_sag - self.h, 0.0)
        self.p_lp += self.h / w.tau_p * (p_in - self.p_lp)
        if not active or self.t_sag > 0.0:
            keep = self.on, self.t, self.iq, self.sag, self.t_sag, self.t_on, self.p_lp
            self.reset()
            self.on, self.t, self.iq, self.sag, self.t_sag, self.t_on, self.p_lp = keep
            return self.on
        self.f_lp = f if self.f_lp is None else self.f_lp + self.h / w.tau_f * (f - self.f_lp)
        if abs(self.f_lp - self.f_nom) > w.df_isl:
            # Holding the voltage would keep an island alive that the frequency shift is there to find
            self.on, self.t_f, self.t_m = False, [], []
            return False
        df = f - self.f_lp
        s = 1 if df > w.df else (-1 if df < -w.df else 0)
        if s and s != self.sign:
            self.sign = s
            self.t_f = [x for x in self.t_f if self.t - x < w.t_df] + [self.t]
        if rt and not self.rt:
            self.t_m = [x for x in self.t_m if self.t - x < w.t_rt] + [self.t]
        self.rt = rt
        if fresh:
            self.on = scr < (w.SCR_off if self.on else w.SCR_on)
        elif self.p_lp > w.P_min and (len(self.t_f) >= w.n_df or len(self.t_m) >= w.n_rt):
            self.on = True
        return self.on

    @property
    def acts(self) -> bool:
        return self.on and not self.sag

    def i_q(self, Vp: float, h: float, probing: bool = False) -> float:
        """Reactive current that holds the grid voltage (pu). During a probe it would cancel the probe current."""
        self.sag = Vp < self.w.V_min
        goal = min(max(self.w.k_q * (self.w.V_ref - Vp), 0.0), self.w.Iq_max) if self.acts else 0.0
        if not (probing and self.acts and self.t_on > self.w.t_probe and abs(goal - self.iq) < self.w.dI_probe):
            self.iq += h / self.w.tau_q * (goal - self.iq)
        return self.iq


class GridFormingVSMBlock:
    """
    Complete Python realization of `CTL-24` Grid-Forming (VSM / Droop + Virtual Impedance +
    5th/7th PCC Voltage Harmonic Suppression + Overcurrent Switchover + `M5_Resync` Synchronizer)
    and `CTL-25` Black-Start Soft Voltage Ramp (CMS 5.7, 5.8; CDD 3.10, 3.11).
    """
    def __init__(self, P: AttrDict, th0: float = 0.0):
        self.P = P
        self.h_slow = float(P.ctl.rates.Ts_slow)
        self.h_fast = float(P.ctl.rates.Ts_fast)
        self.w_nom = float(P.grid.w_nom)
        self.V_pk = float(P.grid.V_phase_pk)
        self.S_rated = float(P.sys.S_rated)

        self.w_pu = 1.0
        self.w_wo_pu = 1.0
        self.th_gfm = float(th0) % (2.0 * math.pi)
        self.E_pu = 1.0
        self.E_bs_pu = 0.0
        self.dE_trim_pu = 0.0
        self.dw_sync_int = 0.0
        self.overcurrent_mode = False
        self.oc_clear_timer = 0.0
        self.i_zv = 0j  # filtered current of the virtual impedance, in the frame of th_gfm

        # 5th and 7th PCC voltage harmonic resonators for M6_GFM (`CTL-24`, CMS 5.7.1)
        gfm = P.ctl.gfm
        wc_v = 2.0 * math.pi * gfm.wc_pr_v
        w5 = 5.0 * self.w_nom
        w7 = 7.0 * self.w_nom
        self.c_v5 = prwarp_coefs(w5, 0.0, 2.0 * gfm.Kr_v_5 * wc_v, 0.0, 2.0 * wc_v, w5 * w5, self.h_fast)
        self.c_v7 = prwarp_coefs(w7, 0.0, 2.0 * gfm.Kr_v_7 * wc_v, 0.0, 2.0 * wc_v, w7 * w7, self.h_fast)
        self.res_v5 = BiquadFilter(shape=(2,), s0=0.0)
        self.res_v7 = BiquadFilter(shape=(2,), s0=0.0)

    def reset_angle(self, th_init: float, E_init_pu: float = 1.0) -> None:
        self.th_gfm = float(th_init) % (2.0 * math.pi)
        self.w_pu = 1.0
        self.w_wo_pu = 1.0
        self.E_pu = float(E_init_pu)
        self.dE_trim_pu = 0.0
        self.i_zv = 0j

    def step_slow(
        self,
        mode: int,
        P_pcc_W: float,
        Q_pcc_var: float,
        P_ref_W: float,
        Q_ref_var: float,
        Vp_pcc_pu: float,
        I_peak_pu: float,
        v_util_pu: float,
        f_util_hz: float,
        dtheta_sync_rad: float,
    ) -> None:
        """Advances VSM swing equation, Q-V droop, CTL-25 black-start ramp, and M5_Resync trim at 1 kHz."""
        gfm = self.P.ctl.gfm
        h = self.h_slow

        # CTL-25 Black-Start linear voltage ramp (`M7_BlackStart`, mode == 7)
        if mode == MODE_M7_BLACK_START:
            # Hold ramp if transformer magnetizing inrush exceeds I_inrush_limit (1.2 pu)
            if I_peak_pu <= gfm.I_inrush_limit:
                self.E_bs_pu = min(1.0, self.E_bs_pu + h / max(gfm.t_blackstart_ramp, 0.05))
            self.E_pu = self.E_bs_pu
            self.w_pu = 1.0
            return
        else:
            self.E_bs_pu = 1.0

        if mode not in (MODE_M6_GFM, MODE_M5_RESYNC):
            return

        # Active power in pu (positive into island load = -P_pcc_W / S_rated)
        P_isl_pu = -P_pcc_W / self.S_rated
        P_ref_isl_pu = -P_ref_W / self.S_rated
        Q_isl_pu = -Q_pcc_var / self.S_rated
        Q_ref_isl_pu = Q_ref_var / self.S_rated  # Q references are + when supplying vars

        # Washout filter on omega (`f_washout = 0.2 Hz`)
        w_wo = 2.0 * math.pi * gfm.f_washout
        self.w_wo_pu += h * w_wo * (self.w_pu - self.w_wo_pu)

        # VSM swing equation: 2 H d(w)/dt = P* - P - D (w - w_wo) - (w - 1)/m_p
        dw_dt = (
            P_ref_isl_pu - P_isl_pu
            - gfm.D_vsm * (self.w_pu - self.w_wo_pu)
            - (self.w_pu - 1.0) / max(gfm.m_p, 1e-4)
        ) / (2.0 * max(gfm.H_vsm, 0.05))

        # M5_Resync active frequency/phase slip trim toward utility voltage
        dw_sync = 0.0
        dE_sync = 0.0
        if mode != MODE_M5_RESYNC:
            self.dw_sync_int = 0.0
        else:
            df_pu = (f_util_hz - self.P.grid.f_nom) / self.P.grid.f_nom
            # Integral term: droop alone leaves a load-dependent angle error above the 10 deg window
            self.dw_sync_int = float(np.clip(self.dw_sync_int + h * gfm.k_sync_i * math.sin(dtheta_sync_rad), -gfm.dw_sync_max, gfm.dw_sync_max))
            dw_sync = gfm.k_sync_f * df_pu + gfm.k_sync_th * math.sin(dtheta_sync_rad) + self.dw_sync_int
            dE_sync = gfm.k_sync_v * (v_util_pu - Vp_pcc_pu)

        self.w_pu = float(np.clip(self.w_pu + h * (dw_dt + dw_sync), *gfm.w_lim))

        # Reactive Power-Voltage Droop + integral trim (`E* = 1.0 - n_q (Q - Q*) + dE_trim`)
        e_v = 1.0 - Vp_pcc_pu + dE_sync
        # Resync must bring the terminal voltage inside the 3 % window, so it gets a faster and wider trim
        k_e, dE_max = (gfm.k_E_sync, gfm.dE_max_sync) if mode == MODE_M5_RESYNC else (gfm.k_E, gfm.dE_max)
        self.dE_trim_pu = float(np.clip(self.dE_trim_pu + h * k_e * e_v, -dE_max, dE_max))
        E_cmd = 1.0 - gfm.n_q * (Q_isl_pu - Q_ref_isl_pu) + self.dE_trim_pu
        self.E_pu = float(np.clip(E_cmd, gfm.E_lim[0], gfm.E_max_sync if mode == MODE_M5_RESYNC else gfm.E_lim[1]))

    def step_fast(
        self,
        mode: int,
        v_pcc_abc: np.ndarray,
        i_s_abc: np.ndarray,
        I_max_A: float,
    ) -> Tuple[np.ndarray, float, bool]:
        """
        Synthesizes the 20 kHz stationary-frame string voltage reference `v_str_ab` for M6_GFM,
        M7_BlackStart, and M5_Resync:
          v_str* = E e^{j th_gfm} - (R_virt + j X_v1) i_s + v_h,trim
        Note: In plant convention, `i_s` is positive INTO the SST, so load current out of SST is `i_out = -i_s`.
        """
        gfm = self.P.ctl.gfm
        h = self.h_fast

        # Advance internal GFM angle
        w_rad = self.w_pu * self.w_nom
        th_now = self.th_gfm
        self.th_gfm = (th_now + h * w_rad) % (2.0 * math.pi)

        # Fundamental internal EMF in alpha-beta (sine convention on phase A: alpha = E sin(th), beta = -E cos(th))
        E_V = self.E_pu * self.V_pk
        e_ab = np.array([E_V * math.sin(th_now), -E_V * math.cos(th_now)], dtype=np.float64)

        i_ab = clarke(i_s_abc)[:2]
        i_out_ab = -i_ab  # Current flowing out of SST into island load
        I_mag = float(np.hypot(i_out_ab[0], i_out_ab[1]))

        # Overcurrent check (`|i_s| > I_max_A`): engages virtual fault resistance R_virt,fault
        if I_mag > I_max_A:
            self.overcurrent_mode = True
            self.oc_clear_timer = 0.0
        elif self.overcurrent_mode:
            if I_mag < gfm.k_oc_clear * I_max_A:
                self.oc_clear_timer += h
                if self.oc_clear_timer >= gfm.t_oc_clear:
                    self.overcurrent_mode = False
            else:
                self.oc_clear_timer = 0.0

        # Virtual impedance Z_v = (R_v + R_virt_fault) + j X_v1 (`CTL-24`, CMS 5.7)
        Z_base = (self.P.grid.V_LL ** 2) / self.S_rated
        X_v1 = gfm.x_v_gfm * Z_base
        R_virt = (gfm.R_v_gfm + (gfm.R_virt_fault if self.overcurrent_mode else 0.0)) * Z_base

        # Fast 20 kHz transformer inrush limiter during M7_BlackStart (`CTL-25`, CMS 5.8)
        I_inrush_A = gfm.I_inrush_limit * self.P.sys.I_rated_pk
        if mode == MODE_M7_BLACK_START and I_mag > gfm.k_inrush * I_inrush_A:
            R_virt += gfm.R_v_inrush * Z_base

        # (R + jX) i, current filtered in the rotating frame. Unfiltered, the sensor and link delay turned the virtual
        # impedance into a source of negative damping: at 35 kV it oscillated at 1.1 kHz near rated current
        rot = complex(math.cos(th_now), math.sin(th_now))
        self.i_zv += min(2.0 * math.pi * gfm.f_zv * h, 1.0) * (complex(i_out_ab[0], i_out_ab[1]) * rot.conjugate() - self.i_zv)
        drop = complex(R_virt, X_v1) * self.i_zv * rot
        v_drop_ab = np.array([drop.real, drop.imag], dtype=np.float64)

        # 5th and 7th PCC voltage harmonic suppression resonators
        v_pcc_ab = clarke(v_pcc_abc)[:2]
        v_err_ab = e_ab - v_pcc_ab
        Active_gfm = mode in (MODE_M6_GFM, MODE_M5_RESYNC)
        # Held at zero in overcurrent: left running, they kicked the current over the limit again at every release
        trim_on = Active_gfm and not self.overcurrent_mode
        vh_trim = self.res_v5.step(v_err_ab, self.c_v5, rst=not trim_on) + self.res_v7.step(v_err_ab, self.c_v7, rst=not trim_on)

        v_str_ab = e_ab - v_drop_ab + vh_trim
        return v_str_ab, th_now, self.overcurrent_mode


class SystemProtectionBlock:
    """
    Complete Python realization of `PRT-11` (System AC Protection: 81R ROCOF, 47 Negative-Sequence OV,
    25 Synchro-Check, Island Divergence Detector) and `PRT-12` (Sandia Frequency Shift SFS Active
    Anti-Islanding + 2 Hz Reactive Perturbation) (CMS 5.12, 5.13, 6.2).
    """
    def __init__(self, P: AttrDict):
        self.P = P
        self.h = float(P.ctl.rates.Ts_slow)
        self.f_nom = float(P.grid.f_nom)
        prt = P.ctl.prot

        # ROCOF 81R sliding 100 ms window (100 samples at 1 kHz)
        self.N_rocof = max(1, round(prt.t_rocof_window / self.h))
        self.f_hist = np.full(self.N_rocof, self.f_nom, dtype=np.float64)
        self.f_ptr = 0
        self.tmr_rocof = OnDelayTimer(prt.t_rocof_trip, self.h)

        # 47 Negative-sequence overvoltage timer (V- > 0.10 pu for 2.0 s)
        self.tmr_vneg = OnDelayTimer(prt.t_Vneg_trip, self.h)

        # 25 Synchro-check timer (|dV| < 3%, |df| < 0.1 Hz, |dtheta| < 10 deg for 100 ms)
        self.tmr_sync = OnDelayTimer(P.ctl.gfm.t_sync_hold, self.h)

        # Island divergence detector (|v_util - v_pcc| > 0.10 pu for 20 ms)
        self.tmr_div = OnDelayTimer(prt.t_div, self.h)

        # PRT-12 SFS Anti-Islanding frequency-drift timer (|f - f_nom| > 0.5 Hz for 0.25 s)
        self.tmr_sfs = OnDelayTimer(prt.t_sfs_trip, self.h)
        self.f_err_prev = 0.0
        self.df_f = 0.0
        self.dV_f = 0.0

    def step(
        self,
        t_now: float,
        f_pll: float,
        Vp_pcc: float,
        Vn_pcc: float,
        th_pcc: float,
        Vp_util: float,
        f_util: float,
        th_util: float,
        brk_closed: bool,
        sfs_enabled: bool = True,
    ) -> Dict[str, Any]:
        prt = self.P.ctl.prot
        gfm = self.P.ctl.gfm

        # 1. ROCOF 81R (`df/dt` over 100 ms window, armed after 20 ms)
        f_old = float(self.f_hist[self.f_ptr])
        self.f_hist[self.f_ptr] = f_pll
        self.f_ptr = (self.f_ptr + 1) % self.N_rocof
        self.f_count = getattr(self, "f_count", 0) + 1
        n_win = min(self.f_count, self.N_rocof)
        if n_win >= prt.n_rocof_min:
            rocof_hz_s = (f_pll - f_old) / (n_win * self.h)
        else:
            rocof_hz_s = 0.0
        trip_81r = bool(self.tmr_rocof.step(abs(rocof_hz_s) > prt.ROCOF_trip))

        # 2. Negative-Sequence Overvoltage 47 (`Vn > 0.10 pu` for 2.0 s)
        trip_47 = bool(self.tmr_vneg.step(Vn_pcc > prt.V_neg_trip))

        # 3. Synchro-Check 25 (`|dV| < 3%`, `|df| < 0.1 Hz`, `|dtheta| < 10 deg` for 100 ms)
        # Voltage and frequency difference over about 50 ms, as a relay measures them: on an island in current limit the
        # PLL signals carry millisecond spikes of 0.06 pu and 0.5 Hz that would keep restarting the qualification timer
        self.dV_f += self.h / gfm.tau_sync_meas * (Vp_util - Vp_pcc - self.dV_f)
        dV_sync = abs(self.dV_f)
        self.df_f += self.h / gfm.tau_sync_meas * (f_util - f_pll - self.df_f)
        df_sync = abs(self.df_f)
        dth_raw = (th_util - th_pcc + math.pi) % (2.0 * math.pi) - math.pi
        sync_cond = (
            (dV_sync <= gfm.dV_sync_max)
            and (df_sync <= gfm.df_sync_max)
            and (abs(dth_raw) <= math.radians(gfm.dtheta_sync_max))
        )
        sync_perm = bool(self.tmr_sync.step(sync_cond))
        sync_25_ok = True if brk_closed else sync_perm

        # 4. Utility vs PCC divergence detector (`|Vp_util - Vp_pcc| > 0.10 pu` or open breaker for 20 ms)
        div_cond = not brk_closed  # with the breaker closed, a sag, phase jump or load angle is not an island
        island_div_detected = bool(self.tmr_div.step(div_cond))

        # 5. PRT-12 Sandia Frequency Shift (SFS) Active Anti-Islanding (CMS 5.13)
        df_sfs = f_pll - self.f_nom
        if sfs_enabled:
            dtheta_sfs = float(np.clip((prt.c_f0_sfs + prt.k_sfs * df_sfs) * 0.5 * math.pi, -prt.dth_sfs_max, prt.dth_sfs_max))
            q_sfs_pu = prt.dQ_sfs * (1.0 if ((t_now * prt.f_sfs_mod) % 1.0) < 0.5 else -1.0)
        else:
            dtheta_sfs = 0.0
            q_sfs_pu = 0.0

        sfs_drift = sfs_enabled and (abs(df_sfs) > prt.df_sfs_trip)
        sfs_island_detected = bool(self.tmr_sfs.step(sfs_drift))
        self.f_err_prev = abs(df_sfs)

        return {
            "rocof_hz_s": rocof_hz_s,
            "trip_81r": trip_81r,
            "trip_47": trip_47,
            "sync_25_ok": sync_25_ok,
            "dtheta_sync_rad": dth_raw,
            "island_detected": island_div_detected or sfs_island_detected,
            "sfs_island_detected": sfs_island_detected,
            "dtheta_sfs": dtheta_sfs,
            "q_sfs_pu": q_sfs_pu,
        }


class SSTControllerSystem:
    """
    Complete Multi-Rate SST Controller (`sst_ctrl_system` + `pebb_controller`).
    Executes in synchrony with the 10 us plant step across all 5 partitions.
    """
    def __init__(
        self,
        P: Optional[AttrDict] = None,
        grid_class: str = "cfg_13p8kV",
        init_mode: int = MODE_M1_GFL,
        enable_sfs: bool = False,
    ):
        self.P = P if P is not None else sst_build_params(grid_class, tune=True)
        self.Ng = int(self.P.grid.N_inst)
        self.Np = 3 * self.Ng
        self.h_plant = float(self.P.sim.Ts_plant_avg)  # 10 us
        self.h_fast = float(self.P.ctl.rates.Ts_fast)  # 50 us
        self.h_mid = float(self.P.ctl.rates.Ts_mid)    # 200 us
        self.h_slow = float(self.P.ctl.rates.Ts_slow)  # 1 ms
        self.h_dsp = float(self.P.ctl.rates.Ts_dsp)    # 25 us
        self.init_mode = int(init_mode)
        self.enable_sfs = bool(enable_sfs)

        self.reset(init_mode=self.init_mode)

    def reset(self, th_pll_0: Optional[float] = None, init_mode: Optional[int] = None) -> None:
        P = self.P
        pb = P.hw.pebb
        th0 = float(P.test.init.theta_pll_ref) if th_pll_0 is None else float(th_pll_0)
        if init_mode is not None:
            self.init_mode = int(init_mode)

        self.step_count = 0
        self.t_ctrl = 0.0

        # 1. PLL & Utility Protection PLL (Fast 20 kHz)
        self.pll = DDSRFPLLBlock(P, th0=th0, fp0=(1.0, 0.0))
        self.pll_prot = DDSRFPLLBlock(P, th0=th0, fp0=(1.0, 0.0))
        self.vp_10hz_lp = LagZOH(self.h_fast, 1.0 / (2.0 * math.pi * 10.0), y0=1.0)
        self.pq_fast_lp = LagZOH(self.h_fast, 1.0 / (2.0 * math.pi * P.ctl.gs.f_pq_filter), y0=np.zeros(2))

        # 2. CTL-01 Stationary-Frame PR Current Controller (Fast 20 kHz)
        c1 = P.ctl.ctl01
        self.ctl01_iref_prev = np.zeros(2, dtype=np.float64)
        self.ctl01_res1 = BiquadFilter(shape=(2,), s0=0.0)
        self.ctl01_res5 = BiquadFilter(shape=(2,), s0=0.0)
        self.ctl01_res7 = BiquadFilter(shape=(2,), s0=0.0)
        self.v_aw = np.zeros(2, dtype=np.float64)
        self.v_aw_pcc = np.zeros(2, dtype=np.float64)
        self.t_rt_fast = 0.0
        self.k_ff_v = 0.0                        # grid-voltage feedforward in ride-through
        self.v_mag_fast = 1.0                    # PCC voltage magnitude, t_v_fast filter (pu)
        self.v_src = [1.0, 1.0]                  # voltage behind the grid impedance, 0.2 and 2 ms filters (pu)
        self.i_ab_last = None
        self._update_ctl01_coefs(P.grid.w_nom)

        v_ab_0 = clarke(P.grid.V_phase_pk * np.array([
            math.sin(0.0), math.sin(-2.0 * math.pi / 3.0), math.sin(2.0 * math.pi / 3.0)
        ]))[:2]
        v_ab_prev = clarke(P.grid.V_phase_pk * np.array([
            math.sin(-P.grid.w_nom * self.h_fast),
            math.sin(-P.grid.w_nom * self.h_fast - 2.0 * math.pi / 3.0),
            math.sin(-P.grid.w_nom * self.h_fast + 2.0 * math.pi / 3.0),
        ]))[:2]
        u0 = -v_ab_0
        u_prev = -v_ab_prev
        a1_1, a2_1 = self.c_pr1[3], self.c_pr1[4]
        self.ctl01_res1.s2 = -a2_1 * u_prev
        self.ctl01_res1.s1 = u0

        # Reference shaper & load feed-forward (Fast 20 kHz)
        self.lag_iff = LagZOH(self.h_fast, 1.0 / (2.0 * math.pi * P.ctl.ctl02.f_ff_load), y0=0.0)
        self.a_ff_n = math.exp(-self.h_fast * 2.0 * math.pi * P.ctl.ctl02.f_ff_normal)      # follows the grid strength
        self.a_ff = [math.exp(-self.h_fast * 2.0 * math.pi * f) for f in (P.ctl.ctl02.f_ff_load, P.ctl.ctl02.f_ff_normal)]
        self.lag_ref_shape = LagZOH(self.h_fast, 1.0 / (2.0 * math.pi * c1.f_ref_shape), y0=0.0)
        self.id_rl_state = 0.0
        self.lim_hi = False
        self.lim_lo = False
        self.i_s_filt_zg = LagZOH(self.h_fast, 1.0 / (2.0 * math.pi * P.ctl.pll.f_i_zg), y0=np.zeros(3))

        # CTL-14 I2t overload integrator & FPGA clamp latches
        self.ctl14_i2t = PIAntiWindup(self.h_fast, x0=0.0)
        self.fpga_clamp_cnt = np.zeros(self.Np, dtype=np.int32)
        self.fpga_clamp_events = np.zeros(self.Np, dtype=np.int32)
        self.i_mod_prev: Optional[np.ndarray] = None
        self.k_clamp_lead = math.sqrt(2.0) / (2.0 * math.pi * P.hw.sens.f_aa_pebb) / float(P.sim.Ts_plant_avg)

        # Demodulated per-PEBB voltage averages for CTL-04b (Fast 20 kHz)
        N_cyc_f = max(1, round(1.0 / (P.grid.f_nom * self.h_fast)))
        self.vd_pebb_avg = MovingAverage(N_cyc_f, shape=(self.Np,), y0=pb.V_link_nom * P.ctl.ctl26.m_nom)
        self.vq_pebb_avg = MovingAverage(N_cyc_f, shape=(self.Np,), y0=0.0)
        self.i_amp_avg = MovingAverage(N_cyc_f, shape=(), y0=0.0)

        # 3. CTL-02 / CTL-06 Energy + Bus Droop + Bus Trim (Mid 5 kHz)
        c2 = P.ctl.ctl02
        self.ctl02_vb_lp = LagZOH(self.h_mid, 1.0 / (2.0 * math.pi * c2.f_vbus_lp), y0=P.bus.V_bus_nom)
        self.ctl02_trim_pi = PIAntiWindup(self.h_mid, x0=0.0)
        self.ctl02_notch = BiquadFilter(shape=(), s0=0.0)
        self.c_notch_2w = notch_coefs(2.0 * P.grid.w_nom, c2.bw_notch_2w, c2.depth_notch_2w, self.h_mid)
        self.ctl02_pi = PIAntiWindup(self.h_mid, x0=0.0)
        self.I_e = 0.0
        self.E_meas = P.bus.E_Sys_nom
        self.E_ref = P.bus.E_Sys_nom
        self.dV_trim = 0.0
        self.V_bus_ref = P.bus.V_bus_nom

        # 4. CTL-03 Inter-Phase & CTL-04 / 04b Intra-Phase Balance (Mid 5 kHz)
        self.ctl03_pi = PIAntiWindup(self.h_mid, x0=np.zeros(3, dtype=np.float64))
        self.dP_03 = np.zeros(3, dtype=np.float64)
        self.E_str_f: Optional[np.ndarray] = None
        self.ctl04_pi = PIAntiWindup(self.h_mid, x0=np.zeros(self.Np, dtype=np.float64))
        self.ctl04b_pi = PIAntiWindup(self.h_mid, x0=np.zeros(self.Np, dtype=np.float64))
        self.ctl04b_en = np.zeros(self.Np, dtype=bool)
        self.dv_i = np.zeros(self.Np, dtype=np.float64)
        self.dv_q = np.zeros(self.Np, dtype=np.float64)
        self.m_pebb = np.full(self.Np, P.ctl.ctl26.m_nom, dtype=np.float64)
        self.m_max_phase = np.full(3, P.ctl.ctl26.m_nom, dtype=np.float64)

        # 5. PEBB DSP CTL-05 Neutral-Point Balance & Local Protections PRT-01..06 (40 kHz, 25 us)
        N_cyc_dsp = max(1, round(1.0 / (P.grid.f_nom * self.h_dsp)))
        self.ctl05_P_avg = MovingAverage(N_cyc_dsp, shape=(self.Np,), y0=0.0)
        self.ctl05_V2_avg = MovingAverage(N_cyc_dsp, shape=(self.Np,), y0=0.5 * (pb.V_link_nom * P.ctl.ctl26.m_nom) ** 2)
        self.ctl05_notch = BiquadFilter(shape=(self.Np,), s0=0.0)
        self.c_notch_05 = notch_coefs(2.0 * P.grid.w_nom, P.ctl.ctl05.bw_notch_2w, P.ctl.ctl05.depth_notch_2w, self.h_dsp)
        self.ctl05_pi = PIAntiWindup(self.h_dsp, x0=np.zeros(self.Np, dtype=np.float64))
        self.v_z = np.zeros(self.Np, dtype=np.float64)
        self.mh_pebb = np.full(self.Np, P.ctl.ctl26.m_nom, dtype=np.float64)
        self.f_s_rel = np.ones(self.Np, dtype=np.float64)
        self.pebb_byp_latched = np.zeros(self.Np, dtype=bool)
        self.prt01_tripped = self.prt02_tripped = False
        self.pebb_fault_word = np.zeros(self.Np, dtype=np.int32)
        self.frame_loss_cnt = np.zeros(self.Np, dtype=np.int32)

        # 6. PEBB FPGA CTL-18 Active Damping (10 us plant step with 20 us transport delay)
        self.ctl18_x_prev = np.zeros(self.Np, dtype=np.float64)
        self.ctl18_y1 = np.zeros(self.Np, dtype=np.float64)
        self.ctl18_y2 = np.zeros(self.Np, dtype=np.float64)
        self.ctl18_delay_buf = np.zeros((2, self.Np), dtype=np.float64)
        self.ctl18_ptr = 0
        self.dm_damp = np.zeros(self.Np, dtype=np.float64)

        # 7. Slow Partition Subsystems (1 kHz)
        self.rt_block = RideThroughBlock(P)
        self.gs_block = GridSupportBlock(P)
        self.hr_block = HeadroomSequencerBlock(P)
        self.dc_restart = DcRestartBlock(P, float(P.sim.Ts_plant_avg))
        self.link_charge = LinkChargeBlock(P, float(P.sim.Ts_plant_avg))
        self.dc_close = False
        self.llc_skip = False
        self.dcr_block = False                          # bridge stopped because the DC breaker opened
        self.t_i_low = 0.0                              # time without grid current (s)
        self.shed_block = LoadShedBlock(P, self.h_fast)
        self.Id_lim_max = P.sys.I_max_60s * P.sys.I_rated_pk
        self.scr_block = SCREstimatorBlock(P)
        self.weak = WeakGridBlock(P, float(P.ctl.rates.Ts_slow))
        self.gfm_block = GridFormingVSMBlock(P, th0=0.0)
        self.prot_block = SystemProtectionBlock(P)

        # ModeMachine state & timers
        self.exporting = False
        self.gfm_return = False                 # grid-forming: links above the bus hand their surplus back
        self.k_l_used = self.k_c_used = 1.0     # gain factors in the loops, after the limits for weak or unmeasured grids
        self.mode_machine = ModeMachineBlock(h=self.h_slow, init_mode=self.init_mode)
        self.mode = self.init_mode
        self.mode_timer = 0.0
        self.boost_E_ref = P.bus.E_Sys_nom
        self.rampdown_scale = 1.0
        self.v0_max_eff = float(P.ctl.ctl03.v0_max)
        self.ctl07 = CTL07SecondaryRestorationBlock(
            V_nom=float(P.bus.V_bus_nom),
            Ki_sec=float(P.ctl.ctl07.Ki_sec),
            dV_max=float(P.bus.dV_sec_max),
            h=self.h_slow,
        )
        self.ctl07_dV_sec = 0.0

        # No-Battery Resilient Mode & Active Power Ripple Compensation (APRC) states
        self.no_bess_mode = False
        self.bess_prev_avail = True
        self.aprc_en = True
        self.virt_damp_en = True
        self.k_virt_damp = float(P.ctl.ctl02.k_virt_damp)
        self.v_bus_hpf_state = float(P.bus.V_bus_nom)
        self.vd_lp_state = float(P.grid.V_phase_pk)
        self.vq_lp_state = 0.0
        self.i_comp_d = 0.0
        self.i_comp_ab = np.zeros(2, dtype=np.float64)
        self.i_damp_d = 0.0

        self.prot_out: Dict[str, Any] = {
            "rocof_hz_s": 0.0, "trip_81r": False, "trip_47": False,
            "sync_25_ok": True, "dtheta_sync_rad": 0.0,
            "island_detected": False, "sfs_island_detected": False,
            "dtheta_sfs": 0.0, "q_sfs_pu": 0.0,
        }
        self.rt_out: Dict[str, Any] = {
            "v_band": 0, "f_band": 0, "rt_req": False,
            "cease": False, "rt_trip": False, "trip_mask": 0,
        }
        self._update_mode_flags()

        # Parameter estimation, bus and overload protection, battery dispatch
        self.est_l = ReactorEstimator(P, self.h_fast)
        self.est_c = StorageEstimator(P, self.h_fast)
        self.est_tank = TankEstimator(P, self.Np)
        self.est_pre = PrechargeCapEstimator(P, self.Np)
        self.bus_ov_block = self.bus_ov_trip = False
        self.t_resume = self.t_back = 0.0
        self.v_bus_ov_f = float(P.bus.V_bus_nom)                  # filtered bus voltage for its rate of rise (V)
        self.t_iso, self.iso_alarm = 0.0, False
        self.ovl, self.ovl_full, self.I_lim_60s = 0.0, False, float(P.sys.I_max_60s)
        self.tj_env, self.I_tj_pu = 0.0, float(P.curves.tj_derate.table[0])
        self.P_disp, self.P_disp_trim = 0.0, 0.0
        self.z_harm = np.zeros(2, dtype=complex)

        # Held Fast outputs
        self.m_a = np.zeros(self.Np, dtype=np.float64)
        self.m_b = np.zeros(self.Np, dtype=np.float64)
        self.v_ref_ab = np.zeros(2, dtype=np.float64)
        self.i_ref_ab = np.zeros(2, dtype=np.float64)
        self.i_err_ab = np.zeros(2, dtype=np.float64)
        self.Idq_lim = np.zeros(2, dtype=np.float64)
        self.Iq_neg_ref = 0.0
        self.P_pcc_W = 0.0
        self.Q_pcc_var = 0.0
        self.P_eff_W = 0.0
        self.Q_eff_var = 0.0
        self.P_xb_W = -1e3 * P.sys.P_rated
        self.k_bw_pll = 1.0
        self.e_pll = 0.0
        self.di_d_max_pu = 50.0
        self.shed_k = 1.0
        self.ov_block = False
        self.t_dead = 0.0
        self.grid_dead = False
        self.k_wg_e = 1.0
        self.dtheta_sfs = 0.0
        self.q_sfs_pu = 0.0

        self.carrier_offset = math.pi * np.tile(np.arange(self.Ng, dtype=np.float64), 3) / self.Ng

    def _update_mode_flags(self) -> None:
        m = self.mode
        self.afe_en = m in (
            MODE_BOOST, MODE_M1_GFL, MODE_M2_RT, MODE_M5_RESYNC, MODE_M6_GFM, MODE_M7_BLACK_START, MODE_RAMPDOWN
        ) and (not self.rt_out.get("cease", False))
        self.llc_en = m in (
            MODE_M1_GFL, MODE_M2_RT, MODE_M3_DC_ISLAND, MODE_M4_SELF_START, MODE_M5_RESYNC, MODE_M6_GFM, MODE_M7_BLACK_START,
            MODE_RAMPDOWN
        )  # M3 keeps the DC-DC stage on (specification 9.2): the link capacitors support the bus while load is shed
        self.llc_rev = m in (MODE_M4_SELF_START, MODE_M7_BLACK_START) or (m in (MODE_M6_GFM, MODE_M5_RESYNC) and not self.gfm_return)
        self.llc_rev = self.llc_rev or (m in (MODE_M1_GFL, MODE_M2_RT) and self.exporting)
        self.m2_flag = (m == MODE_M2_RT)
        self.gfm_flag = m in (MODE_M6_GFM, MODE_M7_BLACK_START, MODE_M5_RESYNC)
        self.hold_bal = self.m2_flag or (m in (MODE_OFF, MODE_PRECHARGE, MODE_M3_DC_ISLAND, MODE_M4_SELF_START, MODE_BLOCKED))

        self.precharge_bypass = m not in (MODE_OFF, MODE_PRECHARGE, MODE_BLOCKED)
        self.mv_breaker_trip = m in (
            MODE_OFF, MODE_M3_DC_ISLAND, MODE_M4_SELF_START, MODE_M6_GFM, MODE_M7_BLACK_START,
            MODE_CONTROLLED_SHUTDOWN, MODE_BLOCKED
        )
        self.mv_breaker_close = m in (MODE_PRECHARGE, MODE_BOOST, MODE_M1_GFL, MODE_M2_RT, MODE_RAMPDOWN) or (
            m == MODE_M5_RESYNC and bool(self.prot_out["sync_25_ok"])  # synchro-check (25)
        )

    def _step_mode_machine(
        self,
        scenario: Any,
        grid_meas: Dict[str, Any],
        bus_meas: Dict[str, Any],
        V_dc_min: float,
        V_dc_mean: float,
        prt04_shutdown: bool,
    ) -> bool:
        P = self.P
        pb = P.hw.pebb
        h = self.h_slow
        self.mode_timer += h
        prev_mode = self.mode

        # Equipment trips block the converter; grid trips open the breaker and leave the battery feeding the DC load
        if (prt04_shutdown or self.bus_ov_trip) and self.mode not in (MODE_OFF, MODE_CONTROLLED_SHUTDOWN, MODE_BLOCKED) and (
                self.bus_ov_trip or self.mode not in (MODE_M3_DC_ISLAND, MODE_M4_SELF_START)):
            self.mode = MODE_CONTROLLED_SHUTDOWN
            self.mode_timer = 0.0
        hard_trip = (
            self.rt_out["rt_trip"]
            or (self.prot_out["trip_81r"] and P.ctl.prot.rocof_trip_en)
            or self.prot_out["trip_47"]
        )
        if hard_trip and self.mode not in (MODE_CONTROLLED_SHUTDOWN, MODE_BLOCKED, MODE_M3_DC_ISLAND, MODE_M6_GFM,
                                           MODE_M4_SELF_START, MODE_M7_BLACK_START):
            if scenario.serve_mv_island and bus_meas["bess_available"]:
                self.mode = MODE_M6_GFM
                self.gfm_block.reset_angle(self.pll.th + math.pi / 2.0, E_init_pu=max(self.pll.Vp, 0.8))
            elif bus_meas["bess_available"]:
                self.mode = MODE_M3_DC_ISLAND
            else:
                self.mode = MODE_CONTROLLED_SHUTDOWN
            self.mode_timer = 0.0

        # No way back to the DC bus: leave the grid, the battery keeps feeding what it can
        if self.dc_restart.state == DcRestartBlock.LOCKOUT and self.mode in (MODE_M1_GFL, MODE_M2_RT, MODE_M4_SELF_START, MODE_M5_RESYNC, MODE_M6_GFM):
            self.mode = MODE_M3_DC_ISLAND if bus_meas["bess_available"] else MODE_CONTROLLED_SHUTDOWN
            self.mode_timer = 0.0

        m = self.mode
        if m == MODE_OFF:
            if scenario.blackstart_cmd and bus_meas["bess_available"]:
                self.mode = MODE_M4_SELF_START
                self.mode_timer = 0.0
            elif scenario.start_cmd and (not scenario.stop_cmd):
                self.mode = MODE_PRECHARGE
                self.mode_timer = 0.0

        elif m == MODE_PRECHARGE:
            # Diode plateau: the line-to-line peak charges two star strings in series
            v_rect = math.sqrt(3.0) * P.grid.V_phase_pk / (2.0 * self.Ng)
            if grid_meas["breaker_closed"] and V_dc_min >= P.ctl.modes.v_precharge_done * v_rect and (not self.pll.lockloss) and (not self.pll.frozen):
                self.mode = MODE_BOOST
                self.mode_timer = 0.0
                self.boost_E_ref = self.E_meas
            elif self.mode_timer >= P.ctl.modes.t_precharge_to:  # charging through R_pre takes about 0.25 s
                self.mode = MODE_BLOCKED  # links did not charge or no grid: do not start
                self.mode_timer = 0.0

        elif m == MODE_BOOST:
            self.boost_E_ref = min(P.bus.E_Sys_nom, self.boost_E_ref + (P.bus.E_Sys_nom / P.ctl.modes.t_boost) * h)
            if V_dc_mean >= P.ctl.modes.v_boost_done * pb.V_link_nom:
                self.mode = MODE_M1_GFL
                self.mode_timer = 0.0
            elif self.mode_timer >= P.ctl.modes.t_boost_to:
                self.mode = MODE_BLOCKED
                self.mode_timer = 0.0

        elif m == MODE_M1_GFL:
            if scenario.stop_cmd:
                self.mode = MODE_RAMPDOWN
                self.mode_timer = 0.0
                self.rampdown_scale = 1.0
            elif (not grid_meas["breaker_closed"]) or self.prot_out["island_detected"]:
                if scenario.serve_mv_island and bus_meas["bess_available"]:
                    self.mode = MODE_M6_GFM
                    self.gfm_block.reset_angle(self.pll.th + math.pi / 2.0, E_init_pu=max(self.pll.Vp, 0.9))
                else:
                    self.mode = MODE_M3_DC_ISLAND
                self.mode_timer = 0.0
            elif self.rt_out["rt_req"]:
                self.mode = MODE_M2_RT
                self.mode_timer = 0.0

        elif m == MODE_M2_RT:
            if (not grid_meas["breaker_closed"]) or self.prot_out["island_detected"]:
                if scenario.serve_mv_island and bus_meas["bess_available"]:
                    self.mode = MODE_M6_GFM
                    self.gfm_block.reset_angle(self.pll.th + math.pi / 2.0, E_init_pu=max(self.pll.Vp, 0.9))
                else:
                    self.mode = MODE_M3_DC_ISLAND
                self.mode_timer = 0.0
            elif not self.rt_out["rt_req"]:
                self.mode = MODE_M1_GFL
                self.mode_timer = 0.0

        elif m == MODE_M3_DC_ISLAND:
            if not bus_meas["bess_available"]:
                self.mode = MODE_CONTROLLED_SHUTDOWN
                self.mode_timer = 0.0
            elif self.dc_restart.hold:
                pass                                # the converter cannot reach the battery
            elif scenario.blackstart_cmd or scenario.serve_mv_island:
                self.mode = MODE_M4_SELF_START
                self.mode_timer = 0.0
            elif scenario.permit_close and (not scenario.breaker_open_ext) and (not self.pll_prot.lockloss) and (self.pll_prot.Vp > P.ctl.modes.Vp_grid_back):
                self.mode = MODE_M4_SELF_START
                self.mode_timer = 0.0

        elif m == MODE_M4_SELF_START:
            if not bus_meas["bess_available"]:
                self.mode = MODE_CONTROLLED_SHUTDOWN
                self.mode_timer = 0.0
            elif self.dc_restart.hold or bus_meas.get("dc_breaker_open", False):
                pass                                # the links cannot be charged now
            elif not self.link_charge.active and ((V_dc_mean >= P.ctl.modes.v_selfstart_done * pb.V_link_nom) or (self.mode_timer >= P.ctl.modes.t_selfstart)):
                if scenario.blackstart_cmd:
                    self.mode = MODE_M7_BLACK_START
                    self.gfm_block.E_bs_pu = 0.0
                    self.gfm_block.reset_angle(0.0, E_init_pu=0.0)
                elif scenario.serve_mv_island:
                    self.mode = MODE_M6_GFM
                    self.gfm_block.reset_angle(self.pll.th + math.pi / 2.0, E_init_pu=1.0)
                else:
                    self.mode = MODE_M5_RESYNC
                    self.gfm_block.reset_angle(self.pll_prot.th + math.pi / 2.0, E_init_pu=self.pll_prot.Vp)
                self.mode_timer = 0.0

        elif m == MODE_M7_BLACK_START:
            if self.gfm_block.E_bs_pu >= P.ctl.modes.E_bs_done:
                self.mode = MODE_M6_GFM
                self.mode_timer = 0.0
            elif not bus_meas["bess_available"]:
                self.mode = MODE_CONTROLLED_SHUTDOWN
                self.mode_timer = 0.0
            elif self.mode_timer >= P.ctl.modes.t_bs_to:
                self.mode = MODE_BLOCKED  # ramp held by inrush limiting for too long
                self.mode_timer = 0.0

        elif m == MODE_M6_GFM:
            if not bus_meas["bess_available"]:
                self.mode = MODE_CONTROLLED_SHUTDOWN
                self.mode_timer = 0.0
            elif scenario.permit_close and (not scenario.serve_mv_island) and (self.pll_prot.Vp > P.ctl.modes.Vp_grid_back):
                self.mode = MODE_M5_RESYNC
                self.mode_timer = 0.0

        elif m == MODE_M5_RESYNC:
            if grid_meas["breaker_closed"]:
                self.mode = MODE_M1_GFL
                self.mode_timer = 0.0
            elif self.mode_timer >= P.ctl.modes.t_resync_to:
                self.mode = MODE_M3_DC_ISLAND
                self.mode_timer = 0.0

        elif m == MODE_RAMPDOWN:
            self.rampdown_scale = max(0.0, self.rampdown_scale - h / P.ctl.modes.t_rampdown)
            if self.rampdown_scale <= P.ctl.modes.k_rampdown_done:
                self.mode = MODE_OFF
                self.mode_timer = 0.0

        elif m == MODE_CONTROLLED_SHUTDOWN:
            if self.mode_timer >= P.ctl.modes.t_cshutdown:
                self.mode = MODE_BLOCKED
                self.mode_timer = 0.0

        elif m == MODE_BLOCKED:
            if scenario.op_reset:
                self.bus_ov_trip = False
                self.mode = MODE_OFF
                self.mode_timer = 0.0

        self._update_mode_flags()
        es_start = (self.mode == MODE_M1_GFL) and (prev_mode != MODE_M1_GFL)
        return es_start

    def _preset_current_loop(self, v_str_ab: np.ndarray, i_ab: np.ndarray, sin_th: float, cos_th: float) -> None:
        """Hold the current loop at converter voltage v_str_ab, for a bumpless enable or return from grid-forming."""
        u = -np.asarray(v_str_ab, dtype=np.float64)
        dth = self.pll.w * self.h_fast
        c, s = math.cos(dth), math.sin(dth)
        self.ctl01_res1.s1 = np.array([c * u[0] - s * u[1], s * u[0] + c * u[1]], dtype=np.float64)
        self.ctl01_res1.s2 = -self.c_pr1[4] * u
        self.ctl01_res5.reset(0.0)
        self.ctl01_res7.reset(0.0)
        self.ctl01_iref_prev = np.asarray(i_ab, dtype=np.float64).copy()
        self.id_rl_state = float(park(i_ab, sin_th, cos_th)[0])
        self.lag_ref_shape.x = self.id_rl_state

    def _ahead(self, th: float, t: float) -> Tuple[float, float]:
        """Sine and cosine of PLL angle th, time t later."""
        return math.sin(th + self.pll.w * t), math.cos(th + self.pll.w * t)

    def _update_ctl01_coefs(self, w1: float) -> None:
        c1 = self.P.ctl.ctl01
        wc = 2.0 * math.pi * c1.wc_pr
        self.c_pr1 = prwarp_coefs(w1, 0.0, 2.0 * c1.Ki_i, 0.0, 0.0, w1 * w1, self.h_fast)
        w5 = 5.0 * w1
        self.c_pr5 = prwarp_coefs(
            w5, 0.0, 2.0 * c1.Kr_5 * wc * math.cos(c1.phi_5),
            -2.0 * c1.Kr_5 * wc * w5 * math.sin(c1.phi_5), 2.0 * wc, w5 * w5, self.h_fast
        )
        w7 = 7.0 * w1
        self.c_pr7 = prwarp_coefs(
            w7, 0.0, 2.0 * c1.Kr_7 * wc * math.cos(c1.phi_7),
            -2.0 * c1.Kr_7 * wc * w7 * math.sin(c1.phi_7), 2.0 * wc, w7 * w7, self.h_fast
        )

    def _update_carrier_offsets(self, active_mask: np.ndarray) -> None:
        mk_3 = active_mask.reshape(3, self.Ng)
        phi_3 = np.zeros((3, self.Ng), dtype=np.float64)
        for p in range(3):
            n_act = max(int(np.sum(mk_3[p])), 1)
            idx_act = 0
            for i in range(self.Ng):
                if mk_3[p, i]:
                    phi_3[p, i] = math.pi * idx_act / n_act
                    idx_act += 1
        self.carrier_offset = phi_3.reshape(self.Np)

    def step(
        self,
        grid_meas: Dict[str, Any],
        bus_meas: Dict[str, Any],
        pebb_meas: Dict[str, Any],
        scenario: Any,
        byp_mask: Optional[np.ndarray] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        P = self.P
        pb = P.hw.pebb
        V_PO = pebb_meas["V_PO"]
        V_ON = pebb_meas["V_ON"]
        V_dc = V_PO + V_ON
        I_dc1 = pebb_meas["I_dc1"]
        I_dc2 = pebb_meas["I_dc2"]
        I_dc = I_dc1 + I_dc2
        i_ac_3 = grid_meas["i_ac"]
        i_s_pebb = np.repeat(i_ac_3, self.Ng)

        # ---- 0. Local PEBB Protections PRT-01..06 & Bypass Management
        if getattr(scenario, "maint_reset", False):
            self.pebb_byp_latched.fill(False)
            self.prt01_tripped = False
            self.prt02_tripped = False
            byp_mask = np.zeros(self.Np, dtype=bool)
        elif byp_mask is None:
            byp_mask = self.pebb_byp_latched.copy()
        else:
            byp_mask = byp_mask | self.pebb_byp_latched

        # Module status from the fibre link: a gate-driver fault, or a module that has already bypassed itself. Many driver
        # faults at once come from a common overcurrent, not from failed modules
        if not getattr(scenario, "maint_reset", False):
            desat = np.asarray(pebb_meas.get("desat_any", self.pebb_byp_latched), dtype=bool)
            own = np.asarray(pebb_meas.get("bypass_state", self.pebb_byp_latched), dtype=np.int32) >= 1
            self.prt01_tripped |= bool(np.any(own & (V_dc > P.ctl.prot.V_link_ov_trip)))
            failed = own | (desat if desat.sum() <= 3 else np.zeros(self.Np, dtype=bool))
            self.pebb_byp_latched |= failed
            byp_mask = byp_mask | failed

        # A module over its limit and well above the rest of its string has failed and is bypassed. If the whole string
        # is high, it holds surplus energy: bypassing would short the string across the grid, so the bridge blocks
        # until the links have drained.
        ov_cell = (V_dc > P.ctl.prot.V_link_ov_trip) & (~byp_mask)
        V_string = np.repeat(np.median(V_dc.reshape(3, self.Ng), axis=1), self.Ng)
        ov_own = ov_cell
        if np.any(ov_cell):
            ov_own = ov_cell & (V_dc - V_string > P.ctl.prot.dV_link_ov_own)
        # The DC breaker opens at load: the bridge stops at once, so that the grid does not charge the links further. While its current
        # runs down, the diodes set the voltage at the connection point (1.6 pu at SCR 3). Starting from that voltage drove 0.85 pu
        # the wrong way and the strings apart. Wait until the current has been zero for a while: then the grid itself is measured.
        # Links that are too high wait for the bus: charging it takes about the energy that the opening left in them
        i_low = float(np.max(np.abs(i_ac_3))) < P.bus.i_quiet_pu * P.sys.I_rated_pk
        self.t_i_low = self.t_i_low + self.h_plant if i_low else 0.0
        hold = self.dc_restart.hold and not self.gfm_flag
        opens = bool(bus_meas.get("dc_breaker_open", False)) and not self.dc_restart.hold and not self.gfm_flag
        if opens and not i_low:
            self.ov_block = self.dcr_block = True
        elif hold and self.dcr_block:
            if self.t_i_low >= P.bus.t_dcr_quiet and (float(np.max(V_string)) < P.ctl.prot.V_link_ov_release or float(np.mean(V_string)) < pb.V_link_nom):
                self.ov_block = self.dcr_block = False
        elif hold:
            self.ov_block = False                       # the bridge exports what is left
        elif np.any(ov_cell & ~ov_own) or float(np.max(V_string)) > P.ctl.prot.V_link_ov_block:
            self.ov_block = True
        elif self.ov_block and np.all(V_dc[~byp_mask] < P.ctl.prot.V_link_ov_release):
            self.ov_block = self.dcr_block = False
        V_bus_now = float(bus_meas["V_bus"])
        # Command and current need about 1 ms to stop: look that far ahead while power comes in from the grid
        dv_bus = (V_bus_now - self.v_bus_ov_f) / P.bus.t_ov_filt
        self.v_bus_ov_f += dv_bus * self.h_plant
        V_bus_next = V_bus_now + (P.bus.t_ov_ahead * max(dv_bus, 0.0) if V_bus_now > P.bus.V_ov_ahead and self.P_pcc_W > 0.05 * P.sys.P_rated else 0.0)
        if V_bus_next > P.bus.V_bus_ov_block:
            self.bus_ov_block = True
        elif V_bus_now < P.bus.V_bus_ov_release:
            self.bus_ov_block = False
        # The grid carried the current until the block: after it the load needs that current back at once, not on the slow ramp
        self.t_resume = P.ctl.ctl02.t_resume if (self.ov_block or self.bus_ov_block) else max(self.t_resume - self.h_plant, 0.0)
        running = self.mode not in (MODE_OFF, MODE_PRECHARGE, MODE_CONTROLLED_SHUTDOWN, MODE_BLOCKED)
        self.bus_ov_trip = self.bus_ov_trip or (running and V_bus_now > P.bus.V_bus_ov_trip)
        ov_trip = ov_own
        np_trip = np.abs(V_PO - V_ON) > (P.ctl.prot.dV_np_trip_pu * np.maximum(V_dc, 400.0))
        ot_trip = pebb_meas["T_j_max"] > pb.T_j_trip
        if np.count_nonzero(ot_trip & ~byp_mask) > P.ctl.prot.n_ot_max:
            # Many at once: cooling or load is the cause, not the modules. Bypassing them loads the others more; the current
            # limit is zero at this temperature
            ot_trip = np.zeros(self.Np, dtype=bool)
        if np.any(ov_trip):
            self.prt01_tripped = True
        if np.any(np_trip):
            self.prt02_tripped = True
        local_trip = (ov_trip | np_trip | ot_trip) & (~byp_mask)
        if np.any(local_trip):
            self.pebb_byp_latched |= local_trip
            byp_mask |= local_trip

        active_mask = ~byp_mask
        mk_f = active_mask.astype(np.float64)
        N_act_total = max(float(np.sum(mk_f)), 1.0)
        n_byp_phase = self.Ng - mk_f.reshape(3, self.Ng).sum(axis=1)

        # Forming the grid, the DC-DC stage feeds the links from the bus and nothing takes a surplus back: it creeps up to the
        # hardware bypass and is dumped into the bus on reconnection. Turn the stage round while the links are well above the bus
        if self.mode in (MODE_M5_RESYNC, MODE_M6_GFM):
            over = float(np.sum(V_dc * mk_f)) / (N_act_total * pb.n_llc * max(V_bus_now, 400.0))
            self.gfm_return = over > (P.bus.k_link_back[0] if self.gfm_return else P.bus.k_link_back[1])
            self.llc_rev = not self.gfm_return
        else:
            self.gfm_return = False

        self.dc_close = self.dc_restart.step(
            bool(bus_meas.get("dc_breaker_open", False)), V_bus_now, float(np.sum(V_dc * mk_f) / N_act_total), self.llc_rev,
            bool(scenario.op_reset), running=self.llc_en, V_link_max=float(np.max(V_dc[active_mask])) if np.any(active_mask) else 0.0,
            recharge=P.bus.dc_soft_en and self.mode == MODE_M4_SELF_START)
        # The mode may have changed since: the first step of the DC-DC stages waits until the bus has been compared with the links
        llc_ready = self.dc_restart.running and (not self.dc_restart.hold or self.dc_restart.soft)
        # At no load a resonant stage with a diode output charges the bus beyond the links (switched plant: 950 V, trip). Above the
        # links it cannot deliver anything useful: pause it until the bus has come back
        above = V_bus_now - (float(np.max(V_dc[active_mask])) if np.any(active_mask) else 0.0) / pb.n_llc
        self.llc_skip = P.bus.dc_soft_en and not self.llc_rev and not self.dc_restart.hold and above > P.bus.dV_skip[0 if self.llc_skip else 1]
        llc_ready = llc_ready and not self.llc_skip
        f_soft, duty = None, np.ones(self.Np)
        if self.dc_restart.soft:
            f_soft, duty = self.dc_restart.modulate(V_dc, V_bus_now, 0.5 * I_dc, mk_f, self.est_tank.f_rel)

        V_link_mean = float(np.sum(V_dc * mk_f) / N_act_total)
        dc_open = bool(bus_meas.get("dc_breaker_open", False))
        if self.link_charge.step(self.mode == MODE_M4_SELF_START and not self.dc_restart.hold and not dc_open, V_bus_now, V_link_mean):
            f_soft, duty = self.link_charge.modulate(V_dc, V_bus_now, -0.5 * I_dc, mk_f, self.est_tank.f_rel,
                                                     P.bus.P_bess_max - float(bus_meas["P_load_W"]))

        prt04_shutdown = False
        if np.any(n_byp_phase >= 2):
            if float(np.max(self.m_max_phase)) <= P.ctl.ctl03.m_max_byp:
                self.v0_max_eff = float(P.ctl.ctl03.v0_max_byp)
            else:
                prt04_shutdown = True
        else:
            self.v0_max_eff = float(P.ctl.ctl03.v0_max)

        self._update_carrier_offsets(active_mask)

        # BESS status & No-Battery Resilient Mode tracking
        bess_avail = bool(bus_meas.get("bess_available", True)) and not getattr(scenario, "bess_offline", False)
        if (not bess_avail) and self.bess_prev_avail:
            # Transition to No-Battery Mode: pre-seed feedforward to immediately supply DC load
            self.no_bess_mode = True
            P_dc_load = float(bus_meas["V_pos"] * bus_meas.get("I_load_pos", bus_meas["I_total_pos"]) + bus_meas["V_neg"] * bus_meas.get("I_load_neg", bus_meas["I_total_neg"]))
            I_ff_seed = P_dc_load / (1.5 * P.grid.V_phase_pk * max(self.pll.Vp, 0.5))
            self.id_rl_state = float(I_ff_seed)
            self.lag_iff.x = float(I_ff_seed)
        elif bess_avail and (not self.bess_prev_avail):
            self.no_bess_mode = False
        self.bess_prev_avail = bess_avail

        # ---- 1. Slow Partition (1 kHz, every 100 steps of 10 us)
        if self.step_count % 100 == 0:
            self.pll.update_slow_coefs()
            self.pll_prot.update_slow_coefs()
            self._update_ctl01_coefs(self.pll.w)
            self.c_notch_2w = notch_coefs(2.0 * self.pll.w, P.ctl.ctl02.bw_notch_2w, P.ctl.ctl02.depth_notch_2w, self.h_mid)

            self.prot_out = self.prot_block.step(
                t_now=self.t_ctrl,
                f_pll=float(self.pll.f_lp.x),
                Vp_pcc=self.pll.Vp,
                Vn_pcc=self.pll.Vn,
                th_pcc=self.pll.th,
                Vp_util=self.pll_prot.Vp,
                f_util=self.pll_prot.f,
                th_util=self.pll_prot.th,
                brk_closed=bool(grid_meas["breaker_closed"]),
                # Also in a shallow dip: an island hovering at the edge of ride-through would restart the timer on every entry
                sfs_enabled=self.enable_sfs and (self.mode == MODE_M1_GFL
                                                 or (self.mode == MODE_M2_RT and self.pll.Vp > P.ctl.rt.V_sfs_hold)),
            )
            self.dtheta_sfs = self.prot_out["dtheta_sfs"]
            self.q_sfs_pu = self.prot_out["q_sfs_pu"]

            rt_en = self.mode in (MODE_M1_GFL, MODE_M2_RT)
            self.rt_out = self.rt_block.step(
                Vp=self.pll.Vp,
                Vrms=self.pll.Vrms,
                f_prot=self.pll_prot.f,
                op_reset=bool(scenario.op_reset),
                enabled=rt_en,
            )

            V_dc_act = V_dc[active_mask] if np.any(active_mask) else V_dc
            es_start = self._step_mode_machine(
                scenario=scenario,
                grid_meas=grid_meas,
                bus_meas=bus_meas,
                V_dc_min=float(np.min(V_dc_act)),
                V_dc_mean=float(np.mean(V_dc_act)),
                prt04_shutdown=prt04_shutdown,
            )

            hr_out = self.hr_block.step(self.m_max_phase, self.m2_flag)
            self.dV_raise = hr_out["dV_raise"]
            self.k3_26b = hr_out["k_3"]

            scr_out = self.scr_block.step(
                Zg_true=complex(P.grid.R_g, P.grid.w_nom * P.grid.L_g) * max(1.0 + float(scenario.SCR_step_pu), 1e-3)
                * (1.0 - float(scenario.dLg_fault)))
            self.weak.step(self.pll.f, self.mode == MODE_M2_RT, self.scr_block.est.scr, self.scr_block.est.fresh,
                           self.mode in (MODE_M1_GFL, MODE_M2_RT), self.P_pcc_W / P.sys.P_rated)
            self.k_bw_pll = scr_out["k_bw"]
            self.di_d_max_pu = scr_out["di_d_max"]
            self.k_wg_e = scr_out["k_wg_e"]
            f_ff = float(np.interp(self.scr_block.scr_gain, P.ctl.ctl02.scr_ff, (P.ctl.ctl02.f_ff_weak, P.ctl.ctl02.f_ff_normal)))
            self.a_ff_n = math.exp(-self.h_fast * 2.0 * math.pi * f_ff)

            svc_flag = self.mode in (MODE_M1_GFL, MODE_M2_RT)
            P_load_est = float(bus_meas["V_pos"] * bus_meas["I_total_pos"] + bus_meas["V_neg"] * bus_meas["I_total_neg"])
            gs_out = self.gs_block.step(
                Vp=self.pll.Vp,
                Vpf=float(self.vp_10hz_lp.x),
                f_hz=self.pll.f,
                P_ref_W=float(scenario.P_ref_pu) * P.sys.P_rated,
                Q_ref_var=float(scenario.Q_ref_pu) * P.sys.S_rated,
                PF_ref=float(scenario.PF_ref),
                q_mode=int(scenario.Q_mode),
                P_meas_W=self.P_pcc_W,
                es_start=es_start,
                svc=svc_flag,
                P_load_W=P_load_est,
                scr_est=scr_out["scr_est"],
            )
            self.P_eff_W = gs_out["P_eff"]
            self.Q_eff_var = gs_out["Q_eff"]
            self.P_xb_W = gs_out["P_xb"]

            # Power dispatch (P_ref): the converter holds the bus, so the battery makes up the difference to the load
            disp = (abs(float(scenario.P_ref_pu)) > 1e-6 and bess_avail
                    and not bool(scenario.bess_export) and self.shed_k > 0.999 and not self.dc_restart.hold)
            hold = disp and self.mode == MODE_M2_RT and self.pll.Vp > P.ctl.rt.V_disp_hold
            disp = disp and (self.mode == MODE_M1_GFL or hold)
            goal = 0.0
            if hold:
                goal = self.P_disp      # a shallow dip: turning the DC-DC stages round would run the links down into the grid
            elif disp:
                e_p = self.P_pcc_W - self.P_eff_W
                self.P_disp_trim = float(np.clip(self.P_disp_trim + P.bus.Ki_disp * self.h_slow * e_p, -P.sys.P_rated, P.sys.P_rated))
                goal = float(np.clip(float(bus_meas["P_load_W"]) - self.P_eff_W + self.P_disp_trim,
                                     -2.0 * P.bus.P_bess_max, 2.0 * P.bus.P_bess_max))  # the droop takes part of it back
                self.P_disp_trim -= float(bus_meas["P_load_W"]) - self.P_eff_W + self.P_disp_trim - goal   # no wind-up at the limit
            else:
                self.P_disp_trim = 0.0
            dP = P.sys.P_rated * self.h_slow / P.bus.t_disp_ramp
            self.P_disp = 0.0 if self.dc_restart.hold else self.P_disp + float(np.clip(goal - self.P_disp, -dP, dP))
            # The DC-DC stages rectify on one side: turn them round once the battery delivers more than the load takes
            surplus = self.P_disp - float(bus_meas["P_load_W"]) if disp else -1.0
            self.exporting = surplus > (0.0 if self.exporting else P.bus.P_exp_on * P.sys.P_rated)

            # Insulation monitor of the 800 V poles: alarm only, the high-resistance ground allows running with one fault
            self.t_iso = self.t_iso + self.h_slow if float(bus_meas.get("R_iso_Ohm", 1e6)) < P.ctl.prot.R_iso_alarm else 0.0
            self.iso_alarm = self.t_iso >= P.ctl.prot.t_iso_alarm

            # 60 s overload: 1.2 pu may last t_overload, then the limit returns to the continuous current until half is recovered
            I_pu = float(self.i_amp_avg.sum / self.i_amp_avg.N) / P.sys.I_rated_pk
            c2_i = P.sys.I_max_cont ** 2
            self.ovl = min(max(self.ovl + self.h_slow / P.sys.t_overload * (I_pu ** 2 - c2_i) / (P.sys.I_max_60s ** 2 - c2_i), 0.0), 1.0)
            self.ovl_full = self.ovl >= 1.0 or (self.ovl_full and self.ovl > 0.5)
            lim = P.sys.I_max_cont if self.ovl_full else P.sys.I_max_60s
            self.I_lim_60s += min(max(lim - self.I_lim_60s, -self.h_slow), self.h_slow)

            I_peak_pu = float(np.max(np.abs(i_ac_3))) / P.sys.I_rated_pk
            self.gfm_block.step_slow(
                mode=self.mode,
                P_pcc_W=self.P_pcc_W,
                Q_pcc_var=self.Q_pcc_var,
                P_ref_W=float(scenario.P_ref_pu) * P.sys.P_rated,
                Q_ref_var=float(scenario.Q_ref_pu) * P.sys.S_rated,
                Vp_pcc_pu=self.pll.Vp,
                I_peak_pu=I_peak_pu,
                v_util_pu=self.pll_prot.Vp,
                f_util_hz=self.pll_prot.f,
                dtheta_sync_rad=self.prot_out["dtheta_sync_rad"],
            )

            # CTL-07 Secondary LV DC Bus Voltage Restoration (ct_ctl07_sec.m, CMS 5.7)
            sec_en = self.mode in (MODE_M1_GFL, MODE_M3_DC_ISLAND, MODE_M6_GFM)
            self.ctl07_dV_sec = self.ctl07.step(float(bus_meas["V_bus"]), enabled=sec_en)

        # ---- 2. Mid Partition (5 kHz, every 20 steps of 10 us)
        if self.step_count % 20 == 0:
            c2 = P.ctl.ctl02
            V_bus = float(bus_meas["V_bus"])
            I_tot = 0.5 * float(bus_meas["I_total_pos"] + bus_meas["I_total_neg"])
            dV_sec_eff = float(scenario.dV_sec_V) if abs(float(scenario.dV_sec_V)) > 1e-3 else self.ctl07_dV_sec
            R_d_eff = 0.0 if (self.no_bess_mode or not bess_avail) else P.bus.R_d
            V_bus_ref0 = P.bus.V_bus_nom + dV_sec_eff + self.dV_raise - R_d_eff * I_tot
            V_bus_f = float(self.ctl02_vb_lp.step(V_bus))
            e_tr = V_bus_ref0 - V_bus_f
            hold_tr = (abs(self.dV_raise) > 1e-6) or (self.lim_hi and e_tr > 0.0) or (self.lim_lo and e_tr < 0.0)
            Ki_tr_eff = 0.0 if hold_tr else c2.Ki_bus_trim
            dv_max_tr = c2.dv_bus_trim_max * P.bus.V_bus_nom
            self.dV_trim = float(self.ctl02_trim_pi.step(e_tr, 0.0, Ki_tr_eff, -dv_max_tr, dv_max_tr, rst=not self.afe_en or self.gfm_flag or self.dc_restart.hold))
            self.V_bus_ref = V_bus_ref0 + self.dV_trim

            Vh_ref = 0.5 * pb.n_llc * self.V_bus_ref
            E_ref_nom = N_act_total * pb.C_half * (Vh_ref ** 2)
            self.E_ref = self.boost_E_ref if (self.mode == MODE_BOOST) else E_ref_nom
            self.E_meas = float(0.5 * pb.C_half * np.sum((V_PO ** 2 + V_ON ** 2) * mk_f))
            e_E = self.E_ref - self.E_meas
            e_E_notch = float(self.ctl02_notch.step(e_E, self.c_notch_2w))

            # Less storage makes the loop faster and the gain follows it down; on a weak or unmeasured grid it only goes up
            goal = self.est_c.k if (self.scr_block.est.fresh and self.scr_block.scr_est >= 3.0) else max(self.est_c.k, 1.0)
            dk = P.ctl.est.k_slew * self.h_mid
            k_c = self.k_c_used = self.k_c_used + min(max(goal - self.k_c_used, -dk), dk)     # no step when the grid is first measured
            Kp_e = c2.Kp_e_M2 if self.m2_flag else (c2.Kp_e * self.k_wg_e * k_c)
            Ki_e0 = c2.Ki_e_M2 if self.m2_flag else (c2.Ki_e * (self.k_wg_e ** 2) * k_c)
            if bess_avail and not self.no_bess_mode and not self.m2_flag:
                # The battery holds the bus and so the links: current then sets a voltage, not its rate of change, and the
                # integral has to do the work that the storage does without a battery
                Kp_e, Ki_e0 = c2.k_Kp_bess * Kp_e, c2.k_Ki_bess * Ki_e0
            hold_ci = (self.lim_hi and e_E_notch > 0.0) or (self.lim_lo and e_E_notch < 0.0)
            # A blocked bridge cannot act on the error: integrating it would hold the current back when the load returns
            Ki_e = 0.0 if hold_ci or self.ov_block or self.bus_ov_block else Ki_e0
            I_lim_d = P.sys.I_max_60s * P.sys.I_rated_pk
            self.I_e = float(self.ctl02_pi.step(e_E_notch, Kp_e, Ki_e, -I_lim_d, I_lim_d, rst=not self.afe_en or self.gfm_flag or self.dc_restart.hold))
            # In a sag the battery carries part of the load. Without a floor the integral hands it that share, and the grid
            # current is short by as much when the voltage returns and the battery has stopped
            if self.m2_flag:
                self.ctl02_pi.x = max(self.ctl02_pi.x, -c2.I_e_min_M2 * P.sys.I_rated_pk)
            if self.t_resume > 0.0 and V_bus < c2.V_ramp_low:
                self.ctl02_pi.x = max(self.ctl02_pi.x, 0.0)

            I_amp = float(self.i_amp_avg.sum / self.i_amp_avg.N)
            S_phase = (I_dc * mk_f).reshape(3, self.Ng).sum(axis=1)
            e_03 = (np.mean(S_phase) - S_phase) * (0.0 if self.hold_bal else 1.0)
            I_fl_03 = P.ctl.ctl03.I_03_floor * P.sys.I_rated_pk
            P_lim_03 = 0.75 * self.v0_max_eff * P.grid.V_phase_pk * max(I_amp, I_fl_03)
            x_03 = self.ctl03_pi.step(e_03, 0.0, P.ctl.ctl03.Ki_03, -P_lim_03, P_lim_03, rst=not self.afe_en or self.m2_flag)
            self.dP_03 = x_03 - np.mean(x_03)
            # Ride-through: the DC-DC stage may not conduct, so current sharing says nothing and offsets frozen from
            # before the sag would pump energy between links. Balance the link voltages directly instead.
            w_rt = 2.0 * math.pi * P.ctl.ctl03.f_bw_rt
            E_str = (0.5 * pb.C_link_eq * V_dc ** 2 * mk_f).reshape(3, self.Ng).sum(axis=1)
            if self.m2_flag and self.E_str_f is not None:
                self.E_str_f = self.E_str_f + (1.0 - math.exp(-2.0 * math.pi * P.ctl.ctl03.f_lp_rt * self.h_mid)) * (E_str - self.E_str_f)
                x_03 = np.clip(w_rt * (np.mean(self.E_str_f) - self.E_str_f), -P_lim_03, P_lim_03)
                self.dP_03 = x_03 - np.mean(x_03)
            else:
                self.E_str_f = E_str

            self.est_tank.step(
                np.column_stack([V_PO, V_ON]), np.array([float(bus_meas["V_pos"]), float(bus_meas["V_neg"])]),
                np.column_stack([I_dc1, I_dc2]), np.asarray(pebb_meas.get("phi_tank", np.zeros((self.Np, 2)))),
                np.asarray(pebb_meas.get("psi_sec", np.zeros((self.Np, 2)))),
                np.asarray(pebb_meas["T_j"])[:, 1:3], float(np.mean(pebb_meas.get("T_plate", P.sys.T_cool_in_nom))),
                active_mask & self.llc_en & (not self.llc_rev) & (not self.dc_restart.hold) & (not self.llc_skip), self.f_s_rel, self.h_mid)

            c4 = P.ctl.ctl04
            I_dc_3 = (I_dc * mk_f).reshape(3, self.Ng)
            mk_3 = mk_f.reshape(3, self.Ng)
            n_act_p = np.maximum(mk_3.sum(axis=1), 1.0)
            I_mean_p = np.repeat(I_dc_3.sum(axis=1) / n_act_p, self.Ng)
            e_04 = (I_mean_p - I_dc) * mk_f * (0.0 if self.hold_bal else 1.0)
            ks_04 = P.sys.I_rated_pk / max(I_amp, P.ctl.ctl04.I_min_04 * P.sys.I_rated_pk)
            dvl = c4.dv_04_max * V_dc
            dv_raw = self.ctl04_pi.step(e_04, c4.Kp_04 * ks_04, c4.Ki_04 * ks_04, -dvl, dvl, rst=not self.afe_en or self.m2_flag)
            if self.m2_flag:
                V_str_mean = np.repeat((V_dc * mk_f).reshape(3, self.Ng).sum(axis=1) / n_act_p, self.Ng)
                k_v = 2.0 * w_rt * pb.C_link_eq * V_str_mean / max(I_amp, P.ctl.ctl04.I_min_04 * P.sys.I_rated_pk)
                dv_raw = np.clip(k_v * (V_str_mean - V_dc), -dvl, dvl)
            dv_masked = dv_raw * mk_f
            dv_mean_p = np.repeat(dv_masked.reshape(3, self.Ng).sum(axis=1) / n_act_p, self.Ng)
            self.dv_i = (dv_masked - dv_mean_p) * mk_f

            vd_m = self.vd_pebb_avg.sum / self.vd_pebb_avg.N
            vq_m = self.vq_pebb_avg.sum / self.vq_pebb_avg.N
            va_m = np.hypot(vd_m, vq_m)
            self.m_pebb = va_m / np.maximum(V_dc, 150.0)
            m_3 = (self.m_pebb * mk_f).reshape(3, self.Ng)
            self.m_max_phase = np.max(m_3, axis=1)
            m_mean_p = np.repeat(m_3.sum(axis=1) / n_act_p, self.Ng)
            eb = m_mean_p - self.m_pebb
            vqr = vq_m / np.maximum(va_m, 1.0)
            avqr = np.abs(vqr)
            self.ctl04b_en = np.where(avqr > c4.v_q_on_04b, True, np.where(avqr < c4.v_q_min_04b, False, self.ctl04b_en))
            fI = I_amp / max(I_amp, P.ctl.ctl04.I_min_04 * P.sys.I_rated_pk)
            sgn_vq = np.where(vqr >= 0.0, 1.0, -1.0)
            ebm = (V_dc * eb * sgn_vq / np.maximum(avqr, c4.v_q_min_04b)) * self.ctl04b_en.astype(np.float64) * mk_f * (0.0 if self.hold_bal else 1.0) * fI
            dql = np.minimum(c4.dvq_04b_max * V_dc, c4.k_vq_cap_04b * np.abs(vq_m))
            dq_raw = self.ctl04b_pi.step(ebm, 0.0, 1.0 / c4.lambda_4b, -dql, dql, rst=not self.afe_en)
            dq_masked = dq_raw * mk_f
            dq_mean_p = np.repeat(dq_masked.reshape(3, self.Ng).sum(axis=1) / n_act_p, self.Ng)
            self.dv_q = (dq_masked - dq_mean_p) * mk_f

        # ---- 3. Fast Partition (20 kHz, every 5 steps of 10 us)
        if self.step_count % 5 == 0:
            v_pcc = grid_meas["v_pcc"]
            v_util = grid_meas["v_utility"]
            v_pcc_pu = v_pcc / P.grid.V_phase_pk
            v_util_pu = v_util / P.grid.V_phase_pk

            i_f = self.i_s_filt_zg.step(i_ac_3)
            v_g_pu = (v_pcc + P.ctl.pll.k_pll_zg * P.grid.R_g * i_f) / P.grid.V_phase_pk
            k_bw = self.k_bw_pll
            if self.weak.acts:
                k_bw *= float(np.interp(self.e_pll, P.ctl.weak.e_pll, (P.ctl.weak.k_pll, 1.0)))
            pll_out = self.pll.step(v_pcc_pu, v_g_pu, rt=self.m2_flag, rst=False, k_bw=k_bw)
            self.e_pll = abs(math.atan2(float(pll_out["vdq_pf"][1]), max(float(pll_out["vdq_pf"][0]), 1e-3)))
            self.pll_prot.step(v_util_pu, v_util_pu, rt=False, rst=False, k_bw=1.0)
            self.vp_10hz_lp.step(pll_out["Vp"])

            v_ab_pcc = clarke(v_pcc)[:2]
            i_ab = clarke(i_ac_3)[:2]
            a_v = self.h_fast / (P.bus.t_v_fast + self.h_fast)
            self.v_mag_fast += a_v * (float(np.hypot(v_ab_pcc[0], v_ab_pcc[1])) / P.grid.V_phase_pk - self.v_mag_fast)
            # Own current through the grid inductance holds up the connection point even when nothing is left behind it
            di_ab = np.zeros(2) if self.i_ab_last is None else (i_ab - self.i_ab_last) / self.h_fast
            self.i_ab_last = np.array(i_ab, dtype=float)
            L_g = P.grid.Z_base / (max(self.scr_block.est.scr, 1.0) * P.grid.w_nom)
            self.v_src[0] += self.h_fast / P.ctl.rt.tau_v_src[0] * (float(np.hypot(*(v_ab_pcc + L_g * di_ab))) / P.grid.V_phase_pk - self.v_src[0])
            # A strong grid that has not been measured: the assumed inductance is too large, but then the connection point is at zero
            self.v_src[1] += self.h_fast / P.ctl.rt.tau_v_src[1] * (min(self.v_src[0], 3.0 * self.v_mag_fast) - self.v_src[1])
            probing = self.mode == MODE_M1_GFL and self.afe_en and not (self.ov_block or self.bus_ov_block) and self.t_rt_fast <= 0.0
            iq_probe = self.scr_block.step_fast(self.t_ctrl, v_ab_pcc, i_ab, self.pll.w, probing)
            self.est_pre.step(i_ac_3, V_dc, self.mode == MODE_PRECHARGE, self.h_fast)
            p_inst = 1.5 * float(v_ab_pcc[0] * i_ab[0] + v_ab_pcc[1] * i_ab[1])
            q_inst = 1.5 * float(v_ab_pcc[1] * i_ab[0] - v_ab_pcc[0] * i_ab[1])
            pq_f = self.pq_fast_lp.step(np.array([p_inst, q_inst]))
            self.P_pcc_W = float(pq_f[0])
            self.Q_pcc_var = float(pq_f[1])

            th = pll_out["th"] + self.dtheta_sfs
            sin_th, cos_th = math.sin(th), math.cos(th)
            I_amp_inst = float(np.hypot(i_ab[0], i_ab[1]))
            I_amp_cyc = float(self.i_amp_avg.step(I_amp_inst))

            Tj_max = float(np.max(pebb_meas["T_j_max"]))
            # Junctions ripple by some 10 K at twice the grid frequency. Following that, the limit fell and returned within
            # milliseconds and load was shed again and again: use the peak, and come back slowly
            pb_t = P.hw.pebb
            self.tj_env = max(Tj_max, self.tj_env + (Tj_max - self.tj_env) * self.h_fast / pb_t.tau_tj_env)
            I_goal = float(np.interp(self.tj_env, P.curves.tj_derate.bp1, P.curves.tj_derate.table))
            self.I_tj_pu += min(max(I_goal - self.I_tj_pu, -pb_t.dI_tj[0] * self.h_fast), pb_t.dI_tj[1] * self.h_fast)
            I_tj_pu = self.I_tj_pu
            I_max_A = min(I_tj_pu, self.I_lim_60s) * P.sys.I_rated_pk
            if self.m2_flag:
                v0, v1 = P.ctl.rt.V_no_grid
                I_max_A *= min(max((self.v_src[1] - v0) / (v1 - v0), 0.0), 1.0)

            if self.gfm_flag:
                v_str_ab, th_gfm, _ = self.gfm_block.step_fast(self.mode, v_pcc, i_ac_3, I_max_A)
                self.v_ref_ab = v_str_ab
                # Fundamental current as reference, so that CTL-18 damps the rest; the measured one would switch it off
                i_f = -self.gfm_block.i_zv * complex(math.cos(th_gfm), math.sin(th_gfm))
                self.i_ref_ab = np.array([i_f.real, i_f.imag])
                self.i_err_ab = np.zeros(2, dtype=np.float64)
                self._preset_current_loop(v_str_ab, i_ab, sin_th, cos_th)
                v0 = 0.0
                dv_pebb = np.zeros(self.Np, dtype=np.float64)
            else:
                if self.m2_flag:
                    if pll_out["Vp"] < P.ctl.rt.V_sag_entry:
                        # Current is + into the SST, so I_q > 0 supplies reactive power
                        Iq_ref = P.ctl.rt.k_lvrt_pos * (P.ctl.rt.V_sag_entry - pll_out["Vp"]) * P.sys.I_rated_pk
                    elif pll_out["Vp"] > P.ctl.rt.V_swell_entry:
                        Iq_ref = -P.ctl.rt.k_hvrt_pos * (pll_out["Vp"] - P.ctl.rt.V_swell_entry) * P.sys.I_rated_pk
                    else:
                        Iq_ref = 0.0
                    # Volt-var support goes on: on a weak grid it is what lifts the voltage out of the sag band again
                    Iq_ref += (self.Q_eff_var / P.sys.P_rated) * P.sys.I_rated_pk
                    if pll_out["Vn"] > P.ctl.rt.V_neg_rt_db:
                        iq_neg_raw = P.ctl.rt.k_rt_neg * (pll_out["Vn"] - P.ctl.rt.V_neg_rt_db) * P.sys.I_rated_pk
                        self.Iq_neg_ref = min(iq_neg_raw, P.ctl.rt.I_q_neg_max * P.sys.I_rated_pk)
                    else:
                        self.Iq_neg_ref = 0.0
                else:
                    q_tot_var = self.Q_eff_var + self.q_sfs_pu * P.sys.S_rated
                    Iq_ref = ((q_tot_var / P.sys.P_rated) * P.sys.I_rated_pk) * self.hr_block.k_q + iq_probe
                    self.Iq_neg_ref = 0.0

                Iq_ref += self.weak.i_q(pll_out["Vp"], self.h_fast, self.scr_block.est.win >= 0) * P.sys.I_rated_pk
                dc_open = self.dc_restart.hold
                if dc_open:
                    P_dc_tot = 0.0
                    I_ff = 0.0
                    # Keep the links at the voltage of the bus, ready to close without a current surge
                    V_lk = float(np.sum(V_dc * mk_f) / N_act_total)
                    V_goal = min(max(pb.n_llc * V_bus_now, P.bus.V_dcr_goal[0] * pb.V_link_nom), P.bus.V_dcr_goal[1] * pb.V_link_nom)
                    P_soft = V_bus_now * self.dc_restart.i_sum                    # what the DC-DC stages take from the links
                    if P.bus.dc_soft_en and not self.llc_rev and (self.dc_restart.soft or V_bus_now < P.bus.V_dcr_goal[0] * P.bus.V_bus_nom):
                        V_goal = pb.V_link_nom                                     # the bus comes up to the links
                    P_lk = P_soft + P.bus.k_dcr * 0.5 * N_act_total * pb.C_half * V_lk * (V_goal - V_lk)
                    I_dcr = P.bus.I_dcr_pu * P.sys.I_rated_pk
                    Id_req = min(max(P_lk / (1.5 * P.grid.V_phase_pk * max(pll_out["Vp"], 0.5)), -I_dcr),
                                 I_dcr + P_soft / (1.5 * P.grid.V_phase_pk * max(pll_out["Vp"], 0.5)))
                    self.id_rl_state = Id_rl = self.lag_ref_shape.x = Id_shaped = Id_req
                    self.lag_iff.x = 0.0
                    self.lim_hi = False
                    self.lim_lo = False
                else:
                    P_dc_tot = float(bus_meas["V_pos"] * bus_meas["I_total_pos"] + bus_meas["V_neg"] * bus_meas["I_total_neg"])
                    # Stays on in M2: during a sag the converter needs more current for the same load, not less
                    # and it must drop at once when the voltage returns, before the PLL's filtered magnitude does.
                    v_ff = max(pll_out["Vp"], 0.5)
                    if self.m2_flag:
                        v_ff = max(v_ff, float(np.hypot(v_ab_pcc[0], v_ab_pcc[1])) / P.grid.V_phase_pk - P.ctl.ctl02.dv_ff_rt)
                    P_ff = P_dc_tot
                    in_rt = self.m2_flag or self.t_rt_fast > 0.0
                    if P.ctl.ctl02.ff_load_rt:
                        # The converter's own DC power falls when the links sag, and rises with what the battery takes: positive
                        # feedback. Load less battery dispatch sets the need instead; the energy loop finds the rest
                        P_ff = float(bus_meas["P_load_W"]) - min(max(self.P_disp, -P.bus.P_bess_max), P.bus.P_bess_max)
                        if in_rt:
                            v_ff = max(self.v_mag_fast, 0.5)
                    I_ff_raw = P_ff / (1.5 * P.grid.V_phase_pk * v_ff)
                    fast_ff = self.m2_flag or self.t_rt_fast > 0.0 or self.no_bess_mode or not bess_avail
                    self.lag_iff.a = self.a_ff[0] if fast_ff else self.a_ff_n
                    self.lag_iff.b = 1.0 - self.lag_iff.a
                    I_ff = float(self.lag_iff.step(I_ff_raw)) * (0.0 if self.mode == MODE_BOOST else 1.0)

                    # Virtual Positive Damping for Constant Power Load (CPL) DC bus stabilization
                    v_bus_meas = float(bus_meas["V_bus"])
                    a_damp = math.exp(-self.h_fast / P.ctl.ctl02.tau_virt_damp)
                    self.v_bus_hpf_state = a_damp * self.v_bus_hpf_state + (1.0 - a_damp) * v_bus_meas
                    dv_bus_dyn = v_bus_meas - self.v_bus_hpf_state

                    if self.virt_damp_en and (self.no_bess_mode or not bess_avail):
                        self.i_damp_d = - self.k_virt_damp * dv_bus_dyn
                    else:
                        self.i_damp_d = 0.0

                    Id_req = (I_ff + self.I_e + self.i_damp_d) * (1.0 - self.hr_block.shed_p) * self.rampdown_scale
                    Id_xb_min = (self.P_xb_W / P.sys.P_rated) * P.sys.I_rated_pk / max(pll_out["Vp"], 0.5)
                    Id_req = max(Id_req, Id_xb_min)

                    di_max = self.di_d_max_pu * P.sys.I_rated_pk * self.h_fast
                    # With a low bus the ramp for weak grids would cost the load: current may rise faster
                    k_up = (P.ctl.ctl02.k_ramp_resume if self.t_resume > 0.0 else P.ctl.ctl02.k_ramp_low) if v_bus_meas < P.ctl.ctl02.V_ramp_low else 1.0
                    Id_rl = np.clip(Id_req, self.id_rl_state - di_max, self.id_rl_state + k_up * di_max)
                    self.id_rl_state = float(Id_rl)
                    self.lim_hi = Id_req > Id_rl + 1e-3
                    self.lim_lo = Id_req < Id_rl - 1e-3
                    Id_shaped = float(self.lag_ref_shape.step(Id_rl))

                # In normal steady-state (M1_GFL), active current has full 1.20 pu (I_max_A) headroom.
                # I_q_priority_thr (1.08 pu) is reserved exclusively for grid fault ride-through (M2_RT).
                # Weak grid in a deep sag: less active current, as the grid inductance hands its energy to the links on return
                r = P.ctl.rt
                I_deep = float(np.interp(self.scr_block.scr_gain, r.scr_deep, r.I_deep))
                if self.weak.on:
                    I_deep = min(I_deep, P.ctl.weak.I_deep)
                self.I_rt_pu = min(P.sys.I_q_priority_thr, float(np.interp(pll_out["Vp"], r.V_deep, (I_deep, P.sys.I_q_priority_thr))))
                I_thr_A = min(I_max_A, self.I_rt_pu * P.sys.I_rated_pk) if self.m2_flag else I_max_A
                if self.weak.acts:
                    I_thr_A = min(I_thr_A, float(np.interp(pll_out["Vp"], P.ctl.weak.V_id, P.ctl.weak.I_id)) * P.sys.I_rated_pk)
                # In a deep sag reactive current would take the whole limit and the links would run down on converter losses:
                # 0.2 pu stays reserved for active current
                Id_res = P.ctl.rt.I_d_reserve * P.sys.I_rated_pk if self.m2_flag else 0.0
                Iq_room = math.sqrt(max(I_max_A ** 2 - Id_res ** 2, 0.0))
                Iq_p_lim = float(np.clip(Iq_ref, -Iq_room, Iq_room))
                Iq_n_room = min(max(0.0, Iq_room - abs(Iq_p_lim)), P.ctl.rt.I_q_neg_max * P.sys.I_rated_pk)
                Iq_n_lim = float(np.clip(self.Iq_neg_ref, -Iq_n_room, Iq_n_room))
                self.Iq_neg_ref = Iq_n_lim
                Id_lim_max = max(math.sqrt(max(0.0, I_thr_A ** 2 - (abs(Iq_p_lim) + abs(Iq_n_lim)) ** 2)), min(Id_res, I_max_A))
                self.Id_lim_max = Id_lim_max
                Id_lim = float(np.clip(Id_shaped, -Id_lim_max, Id_lim_max))
                # Anti-windup must see the magnitude limit as well as the rate limit
                self.lim_hi = self.lim_hi or Id_shaped > Id_lim_max + 1e-3
                self.lim_lo = self.lim_lo or Id_shaped < -Id_lim_max - 1e-3
                # Voltage back after a deep sag: what flows in the grid inductance ends up in the links and at the higher voltage
                # the same current brings several times the power. Drop both references at once, not on the slow PLL magnitude
                if self.m2_flag and pll_out["Vp"] < r.V_back_deep and self.v_mag_fast > pll_out["Vp"] + r.dV_back:
                    self.t_back = r.t_back
                self.t_back = max(self.t_back - self.h_fast, 0.0) if self.m2_flag else 0.0
                if self.t_back > 0.0:
                    Id_lim, Iq_p_lim, Iq_n_lim = min(Id_lim, r.I_d_back * P.sys.I_rated_pk), r.k_q_back * Iq_p_lim, 0.0
                    self.id_rl_state = min(self.id_rl_state, max(Id_lim, 0.0))
                self.Idq_lim = np.array([Id_lim, Iq_p_lim], dtype=np.float64)

                # Reference composition (`ct_ref_compose.m`): positive + negative sequence
                s_i, c_i = sin_th, cos_th
                if (self.m2_flag or (self.weak.acts and self.e_pll > P.ctl.weak.e_seq)) and P.ctl.rt.seq_angle and pll_out["Vp"] > P.ctl.pll.v_pll_freeze:
                    # The PLL is slow in ride-through. Where the current shifts the angle of a weak grid it is tens of degrees
                    # off, and reactive current turns into active: use the angle of the positive sequence itself
                    th_p = th + math.atan2(float(pll_out["vdq_pf"][1]), float(pll_out["vdq_pf"][0]))
                    s_i, c_i = math.sin(th_p), math.cos(th_p)
                i_pos_ab = ipark(self.Idq_lim, s_i, c_i)
                vdq_nf = pll_out["vdq_nf"]
                phi_n = -math.atan2(float(vdq_nf[1]), float(vdq_nf[0]))
                psi_n = th + phi_n
                i_neg_ab = np.array([Iq_n_lim * math.sin(psi_n), Iq_n_lim * math.cos(psi_n)], dtype=np.float64)

                # Active Power Ripple Compensation (APRC) - counter-harmonic current injection
                vdq_meas = park(clarke(v_pcc)[:2], sin_th, cos_th)
                vd_meas = float(vdq_meas[0])
                vq_meas = float(vdq_meas[1])
                a_vd = math.exp(-self.h_fast / P.ctl.ctl01.tau_ff_rt)  # ~30 Hz LP filter to extract DC vd, vq
                self.vd_lp_state = a_vd * self.vd_lp_state + (1.0 - a_vd) * vd_meas
                self.vq_lp_state = a_vd * self.vq_lp_state + (1.0 - a_vd) * vq_meas
                vd_tilde = vd_meas - self.vd_lp_state  # 360 Hz harmonic pulsation
                vq_tilde = vq_meas - self.vq_lp_state

                if self.aprc_en:
                    # Constant power needs v_d * i_d constant: for a small harmonic v~ in v_d the current must carry
                    # -I_d v~ / V. The 5th and 7th appear in v_d at six times, the 11th and 13th at twelve times the grid
                    # frequency; both are measured by demodulating v_d and put back one delay ahead.
                    a_h = self.h_fast / P.ctl.ctl01.tau_harm
                    w_lead = self.pll.w * (float(P.ctl.ctl01.n_delay_loop) * self.h_plant + 0.5 * self.h_fast)
                    v_t = 0.0
                    for n, h_n in enumerate((6, 12)):
                        rot = complex(math.cos(h_n * th), math.sin(h_n * th))
                        self.z_harm[n] += a_h * (2.0 * vd_tilde * rot.conjugate() - self.z_harm[n])
                        lead = complex(math.cos(h_n * w_lead), math.sin(h_n * w_lead))
                        v_t += float((self.z_harm[n] * rot * lead).real)
                    lim_c = P.ctl.ctl01.I_harm_max * P.sys.I_rated_pk
                    id_tilde = float(np.clip(-Id_lim * v_t / max(self.vd_lp_state, 0.5 * P.grid.V_phase_pk), -lim_c, lim_c))
                    self.i_comp_d = float(id_tilde)
                    self.i_comp_ab = ipark(np.array([id_tilde, 0.0], dtype=np.float64), sin_th, cos_th)
                    self.i_ref_ab = i_pos_ab + i_neg_ab + self.i_comp_ab
                else:
                    self.i_comp_d = 0.0
                    self.i_comp_ab = np.zeros(2, dtype=np.float64)
                    self.i_ref_ab = i_pos_ab + i_neg_ab

                # CTL-01 Stationary-Frame PR Current Controller (`ct_ctl01_pr.m`)
                c1 = P.ctl.ctl01
                i_x = self.i_ref_ab + c1.k_ref_extrap * (self.i_ref_ab - self.ctl01_iref_prev)
                self.ctl01_iref_prev = self.i_ref_ab.copy()
                # Loop gain follows the measured reactor inductance. On a weak grid the estimate reads up to 40 % high, so
                # there, and until the grid is measured, it may only lower the gain
                strong = self.scr_block.est.count > 0 and self.scr_block.scr_est >= 3.0
                goal = self.est_l.k if strong else min(self.est_l.k, P.ctl.est.k_l_weak)
                dk = P.ctl.est.k_slew * self.h_fast
                k_l = self.k_l_used = self.k_l_used + min(max(goal - self.k_l_used, -dk), dk)
                e_p = k_l * (i_x - i_ab)
                e_r = k_l * (self.i_ref_ab - i_ab) - (self.v_aw / c1.Kp_i)
                self.i_err_ab = i_x - i_ab

                u_p = c1.Kp_i * e_p
                u_r1 = self.ctl01_res1.step(e_r, self.c_pr1, rst=not self.afe_en, hold=False)
                u_r5 = self.ctl01_res5.step(e_r, self.c_pr5, rst=not self.afe_en, hold=False)
                u_r7 = self.ctl01_res7.step(e_r, self.c_pr7, rst=not self.afe_en, hold=False)
                u_pr = u_p + u_r1 + u_r5 + u_r7
                self.v_ref_ab = -u_pr
                rt_now = self.m2_flag or self.t_rt_fast > 0.0
                self.k_ff_v += min(max((c1.k_ff_rt if rt_now else 0.0) - self.k_ff_v, -self.h_fast / c1.t_ff_out), 1.0)
                if self.k_ff_v > 0.0:
                    # Fast part of the grid voltage. The resonator needs 1/(2 pi f_res_i) = 8 ms to follow a voltage step;
                    # meanwhile the current would be far off
                    self.v_ref_ab = self.v_ref_ab + self.k_ff_v * ipark(
                        np.array([vd_tilde, vq_tilde]), *self._ahead(th, c1.t_lead))
                # Ride-through: keep the converter voltage near the measured PCC voltage (Control Design Doc 5, voltage
                # limit around the PCC). Without it a voltage step drives the current into the 1.5 pu gate clamp and the
                # regulator winds up while the bridge is blocked.
                v_mag = float(np.hypot(v_ab_pcc[0], v_ab_pcc[1])) / P.grid.V_phase_pk
                outside = v_mag < c1.V_rt_fast[0] or v_mag > c1.V_rt_fast[1]
                self.t_rt_fast = c1.t_rt_fast if outside else max(0.0, self.t_rt_fast - self.h_fast)
                self.v_aw_pcc = np.zeros(2)
                if self.m2_flag or self.t_rt_fast > 0.0:
                    # The grid voltage as it will be when this command reaches the bridge: 0.3 ms are 5 degrees, 0.1 pu
                    v_g = ipark(park(v_ab_pcc, sin_th, cos_th), *self._ahead(th, c1.t_lead))
                    dv = self.v_ref_ab - v_g
                    dv_mag, dv_lim = float(np.hypot(dv[0], dv[1])), c1.dv_pcc_lim * P.grid.V_phase_pk
                    if dv_mag > dv_lim:
                        self.v_aw_pcc = dv * (dv_lim / dv_mag - 1.0)
                        self.v_ref_ab = self.v_ref_ab + self.v_aw_pcc
                gates_on = self.afe_en and not (self.ov_block or self.bus_ov_block)
                clean = gates_on and not self.m2_flag and self.t_rt_fast <= 0.0 and float(np.hypot(*self.v_aw)) < 1.0
                P_dc_net = float(bus_meas["V_pos"] * bus_meas["I_total_pos"] + bus_meas["V_neg"] * bus_meas["I_total_neg"])
                v_was = self.est_l.v_prev if self.est_l.v_prev is not None else complex(*v_ab_pcc)
                P_conv = 1.5 * (v_was.real * i_ab[0] + v_was.imag * i_ab[1])
                P_loss = P.ctl.est.k_loss_afe * abs(P_conv) + float(np.sum(self.est_tank.R[:, 0] * I_dc1 ** 2 + self.est_tank.R[:, 1] * I_dc2 ** 2))
                self.est_c.step(P_conv - P_loss - P_dc_net,
                                0.5 * float(np.sum((V_PO ** 2 + V_ON ** 2) * mk_f)), float(bus_meas["V_bus"]), clean and not dc_open)
                self.est_l.step(v_ab_pcc, i_ab, self.v_ref_ab, pll_out["th"], self.pll.w, clean)
                if not gates_on:
                    # Follow the grid voltage while the bridge is off, so that enabling it applies no voltage step
                    # A chopped current lifts the voltage of a weak grid for a moment: do not start from that peak
                    self._preset_current_loop(v_ab_pcc * min(1.0, c1.v_preset_max / max(v_mag, 1e-3)), i_ab, sin_th, cos_th)

                # Current unit vectors per phase for CTL-03 v0 and CTL-04 / 04b (`ct_sys_fast.m`)
                i_ref_abc = iclarke(np.array([self.i_ref_ab[0], self.i_ref_ab[1], 0.0]))
                I_ref_amp = max(float(np.hypot(self.i_ref_ab[0], self.i_ref_ab[1])), 1.0)
                u_p_cos = i_ref_abc / I_ref_amp
                i_ref_q_ab = np.array([-self.i_ref_ab[1], self.i_ref_ab[0], 0.0], dtype=np.float64)
                u_p_sin = iclarke(i_ref_q_ab) / I_ref_amp

                I_fl_03 = P.ctl.ctl03.I_03_floor * P.sys.I_rated_pk
                v0_raw = (4.0 / (3.0 * max(I_amp_cyc, I_fl_03))) * float(np.sum(self.dP_03 * u_p_cos))
                v0_lim = self.v0_max_eff * P.grid.V_phase_pk
                v0 = float(np.clip(v0_raw, -v0_lim, v0_lim))

                k3_exp = np.repeat(self.k3_26b, self.Ng)
                u_cos_pebb = np.repeat(u_p_cos, self.Ng)
                u_sin_pebb = np.repeat(u_p_sin, self.Ng)
                dv_pebb = k3_exp * (self.dv_i * u_cos_pebb + self.dv_q * u_sin_pebb)

            # CTL-26 String Reference Split & 0.98 Magnitude Limiter (`ct_ctl26_split.m`)
            v_abc_ref = iclarke(np.array([self.v_ref_ab[0], self.v_ref_ab[1], v0], dtype=np.float64))
            n_act_p = np.maximum(mk_f.reshape(3, self.Ng).sum(axis=1), 1.0)
            v_share = np.repeat(v_abc_ref / n_act_p, self.Ng)
            v_i = (v_share + dv_pebb) * mk_f
            Vdc_f = np.maximum(V_dc, 150.0)
            m_raw = v_i / Vdc_f
            m_clip = P.ctl.ctl26.m_clip
            s1 = np.clip(m_raw, -m_clip, m_clip)
            xv = (m_raw - s1) * Vdc_f
            Xp = xv.reshape(3, self.Ng).sum(axis=1)
            unc = ((np.abs(m_raw) <= m_clip) & active_mask).astype(np.float64)
            nu_p = np.maximum(unc.reshape(3, self.Ng).sum(axis=1), 1.0)
            X_exp = np.repeat(Xp / nu_p, self.Ng)
            m2 = s1 + (X_exp * unc) / Vdc_f
            sat2 = np.clip(m2, -m_clip, m_clip)

            v_out = sat2 * Vdc_f
            miss_phase = (v_out - v_i).reshape(3, self.Ng).sum(axis=1)
            self.v_aw = clarke(miss_phase)[:2] + (0.0 if self.gfm_flag else self.v_aw_pcc)

            # CommLoss guard (`CMS 6.1`: 3 consecutive lost frames zeros modulation)
            if scenario.fi_frame_loss is not None:
                fl_mask = np.asarray(scenario.fi_frame_loss, dtype=bool)
                self.frame_loss_cnt = np.where(fl_mask, self.frame_loss_cnt + 1, 0)
                zero_mod = self.frame_loss_cnt >= 3
                hold_mod = (self.frame_loss_cnt > 0) & (~zero_mod)
                sat2 = np.where(zero_mod, 0.0, np.where(hold_mod, self.m_a, sat2))

            self.m_a = sat2
            self.m_b = -sat2

            if not self.gfm_flag:
                self.vd_pebb_avg.step(2.0 * v_out * u_cos_pebb)
                self.vq_pebb_avg.step(2.0 * v_out * u_sin_pebb)

            # Load shedding: what the converter can take from the grid now, plus the battery
            # No current on any phase although it is requested: the path is open, whatever the breaker contact says
            i_dead = (float(np.max(np.abs(i_ac_3))) < P.bus.i_dead_pu * P.sys.I_rated_pk
                      and float(np.hypot(*self.i_ref_ab)) > P.bus.i_dead_ref_pu * P.sys.I_rated_pk
                      and self.mode in (MODE_M1_GFL, MODE_M2_RT)
                      and self.afe_en and not (self.ov_block or self.bus_ov_block))  # a blocked bridge also carries no current
            self.t_dead = self.t_dead + self.h_fast if i_dead else 0.0
            self.grid_dead = self.t_dead >= P.bus.t_dead
            if self.grid_dead or self.dc_restart.hold:
                P_grid_max = 0.0 if self.grid_dead else V_bus_now * self.dc_restart.i_ref * N_act_total   # zero unless charging the bus
            elif self.mode in (MODE_M1_GFL, MODE_M2_RT, MODE_RAMPDOWN):
                V_shed, Id_shed = self.pll.Vp, self.Id_lim_max
                if self.v_mag_fast < min(V_shed, P.ctl.ctl01.V_rt_fast[0]):
                    # The PLL magnitude needs some 10 ms to follow a sag, far longer than the links last. Plan with the voltage
                    # now and with the active current left once reactive support has followed it
                    V_shed = self.v_mag_fast
                    I_q = min(P.ctl.rt.k_lvrt_pos * max(P.ctl.rt.V_sag_entry - V_shed, 0.0), P.sys.I_q_priority_thr)
                    Id_f = math.sqrt(P.sys.I_q_priority_thr ** 2 - I_q ** 2)
                    Id_shed = min(Id_shed, max(Id_f, P.ctl.rt.I_d_reserve) * P.sys.I_rated_pk)
                P_grid_max = 1.5 * P.grid.V_phase_pk * V_shed * Id_shed * self.rampdown_scale
            else:
                P_grid_max = min(self.P_pcc_W, 0.0) if self.gfm_flag else 0.0  # forming: the MV load is served first
            self.shed_k = self.shed_block.step(
                V_bus=float(bus_meas["V_bus"]),
                P_load_W=float(bus_meas["P_load_W"]),
                k_applied=float(bus_meas.get("load_shed_k", 1.0)),
                P_grid_max_W=P_grid_max,
                P_bess_max_W=P.bus.P_bess_max if bess_avail else 0.0,
                enabled=self.mode not in (MODE_OFF, MODE_PRECHARGE, MODE_BOOST, MODE_M7_BLACK_START),
                cut_out=bool(bus_meas.get("load_cut_out", False)),
            )

        # ---- 4. PEBB DSP Partition (40 kHz, every 2 steps)
        if self.step_count % 2 == 0:
            c5 = P.ctl.ctl05
            v_i_dsp = self.m_a * V_PO - self.m_b * V_ON
            P_cyc = self.ctl05_P_avg.step(v_i_dsp * i_s_pebb)
            V2_cyc = self.ctl05_V2_avg.step(v_i_dsp ** 2)
            V_pk_i = np.maximum(np.sqrt(np.maximum(2.0 * V2_cyc, 0.0)), 1.0)
            Id_pebb = 2.0 * P_cyc / V_pk_i
            aId = np.abs(Id_pebb)
            Ids = np.where(Id_pebb < 0.0, -np.maximum(aId, P.ctl.ctl04.I_min_04 * P.sys.I_rated_pk), np.maximum(aId, P.ctl.ctl04.I_min_04 * P.sys.I_rated_pk))

            R_pd = N_act_total * (0.5 * P.bus.R_d) - pb.R_out
            dV_star = -(pb.n_llc / 1.0) * R_pd * (I_dc1 - I_dc2)
            e_np_pu = (dV_star - (V_PO - V_ON)) / pb.V_half_nom
            e_np_notch = self.ctl05_notch.step(e_np_pu, self.c_notch_05)

            w_05 = np.clip((aId / P.sys.I_rated_pk - c5.Id_off_05) / c5.Id_off_05, 0.0, 1.0)
            full_w = (w_05 >= 1.0).astype(np.float64)
            self.mh_pebb = np.maximum(c5.k_mh * self.mh_pebb, np.abs(self.m_a))
            # An offset beyond half the modulation moves no more charge, it only disturbs the loop
            hi_05 = np.minimum(np.maximum(1.0 - self.mh_pebb, 0.0), 0.5 * self.mh_pebb)
            np_on = self.pll.Vp >= c5.Vp_min_05  # below this the bridge voltage is too small to steer the neutral point

            ks_05 = P.sys.I_rated_pk / Ids
            v_pi_05 = self.ctl05_pi.step(
                e_np_notch, c5.Kp_05 * ks_05, c5.Ki_05 * ks_05 * full_w, -hi_05, hi_05, rst=(~active_mask) | (not np_on)
            )
            v_ff_05 = (I_dc1 - I_dc2) / (pb.n_llc * c5.k_z * Ids)
            v_z_unclamped = v_pi_05 + v_ff_05
            self.v_z = np.clip(v_z_unclamped, -hi_05, hi_05) * w_05 * mk_f * float(np_on)

            # PRT-03 LLC Tank Current Limiting via Upward Frequency Shift (`f_s in [f_r, 1.3 f_r]`, CMS 6.2)
            I_llc_nom = 0.5 * P.sys.P_rated / (self.Np * P.bus.V_pole_nom)
            I_llc_pk = np.maximum(np.abs(I_dc1), np.abs(I_dc2))
            over_llc = np.maximum(0.0, I_llc_pk / max(I_llc_nom, 1.0) - P.ctl.prot.I_llc_limit_pu)
            trim = 1.0 if self.llc_rev else self.est_tank.f_rel    # switch at the measured resonance
            self.f_s_rel = np.clip(trim * (1.0 + P.ctl.prot.k_llc_f * over_llc), *pb.f_s_rel)

        # ---- 5. PEBB FPGA Partition (Every 10 us plant step: CTL-18 active damping + CTL-14 clamp)
        c18 = P.ctl.ctl18
        h_p = self.h_plant
        f_hp = c18.f_hp_gfm if self.gfm_flag else c18.f_hp_damp
        R_d_18 = c18.R_d_gfm if self.gfm_flag else c18.R_d_damp
        a_hp = 1.0 / (1.0 + 2.0 * math.pi * f_hp * h_p)
        b_lp = 2.0 * math.pi * c18.f_lp_damp * h_p
        c_lp = 1.0 / (1.0 + b_lp)

        i_ref_abc_now = iclarke(np.array([self.i_ref_ab[0], self.i_ref_ab[1], 0.0]))
        # The module's own sensor (8 kHz filter). Behind the 3 kHz filter of the string current, 75 us late, the damping
        # drives the resonance of a short cable instead of damping it (docs/DESIGN_BASIS.md).
        i_mod = np.array(pebb_meas.get("i_ac", i_s_pebb), dtype=np.float64)
        i_err_damp = i_mod - np.repeat(i_ref_abc_now, self.Ng)
        self.ctl18_y1 = a_hp * (self.ctl18_y1 + i_err_damp - self.ctl18_x_prev)
        self.ctl18_x_prev = i_err_damp.copy()
        self.ctl18_y2 = c_lp * (self.ctl18_y2 + b_lp * self.ctl18_y1)

        N_act_phase = np.repeat(np.maximum(mk_f.reshape(3, self.Ng).sum(axis=1), 1.0), self.Ng)
        vd_raw = (R_d_18 / N_act_phase) * self.ctl18_y2
        vd_lim = c18.v_damp_clip * V_dc
        vd_sat = np.clip(vd_raw, -vd_lim, vd_lim)
        dm_now = vd_sat / np.maximum(V_dc, 1.0)

        self.dm_damp = self.ctl18_delay_buf[self.ctl18_ptr].copy()
        self.ctl18_delay_buf[self.ctl18_ptr] = dm_now
        self.ctl18_ptr = (self.ctl18_ptr + 1) % 2

        # CTL-14 FPGA 1.5 pu instantaneous current clamp (`ct_ctl14_clamp.m`: latched 1 PWM period = 10 steps)
        # It reads the same module sensor and looks ahead by that sensor's filter delay (28 us). The string current
        # behind the 3 kHz control filter is 75 us late, in which a returning stiff grid adds 0.4 pu.
        di_mod = 0.0 if self.i_mod_prev is None else i_mod - self.i_mod_prev
        self.i_mod_prev = i_mod
        over_inst = np.abs(i_mod + self.k_clamp_lead * di_mod) > (P.sys.I_clamp_inst * P.sys.I_rated_pk)
        clamp_prev = self.fpga_clamp_cnt > 0
        self.fpga_clamp_cnt = np.where(over_inst, 10, np.maximum(self.fpga_clamp_cnt - 1, 0))
        clamp_active = over_inst | clamp_prev
        self.fpga_clamp_events += (clamp_active & (~clamp_prev)).astype(np.int32)
        afe_gate_en = active_mask & self.afe_en & (~clamp_active) & (not (self.ov_block or self.bus_ov_block))

        self.step_count += 1
        self.t_ctrl += h_p

        pebb_cmd = {
            "m_a": self.m_a.copy(),
            "m_b": self.m_b.copy(),
            "v_z": self.v_z.copy(),
            "dm_damp": self.dm_damp.copy(),
            "f_s_rel": self.f_s_rel.copy() if f_soft is None else f_soft,
            "afe_gate_en": afe_gate_en,
            "llc_gate_en": active_mask & self.llc_en & llc_ready,
            "llc_soft": np.full(self.Np, self.dc_restart.soft or self.link_charge.active, dtype=bool),
            "llc_duty": duty,
            "llc_reverse": np.full(self.Np, self.llc_rev, dtype=bool),
            "contactor_bypass": byp_mask.copy(),
            "carrier_offset": self.carrier_offset.copy(),
        }
        sys_act = {
            "precharge_bypass": self.precharge_bypass,
            "mv_breaker_trip": self.mv_breaker_trip,
            "mv_breaker_close": self.mv_breaker_close,
            "load_shed_k": self.shed_k,
            "bess_dispatch_W": self.P_disp,
            "dc_breaker_close": self.dc_close,
            "brk_reset": bool(scenario.op_reset),                  # feeder and battery breakers close on the operator's reset only
        }
        th_grid_raw = float(grid_meas.get("theta_grid", self.pll.th))
        th_grid = (th_grid_raw - math.pi / 2.0) % (2.0 * math.pi)
        dth_deg = float(np.degrees((self.pll.th - th_grid + np.pi) % (2.0 * np.pi) - np.pi))
        ctrl_diag = {
            "mode": self.mode,
            "mode_name": MODE_NAMES.get(self.mode, str(self.mode)),
            "theta_pll": self.pll.th,
            "theta_grid": th_grid,
            "dtheta_deg": dth_deg,
            "f_pll": self.pll.f,
            "Vp_pu": self.pll.Vp,
            "Vn_pu": self.pll.Vn,
            "pll_lock": not self.pll.lockloss,
            "pll_freeze": self.pll.frozen,
            "pll_vd_p": float(self.pll.vdq_p[0]),
            "pll_vq_p": float(self.pll.vdq_p[1]),
            "pll_vd_n": float(self.pll.vdq_n[0]),
            "pll_vq_n": float(self.pll.vdq_n[1]),
            "pll_vuf_pct": float((self.pll.Vn / max(self.pll.Vp, 0.01)) * 100.0),
            "I_e": self.I_e,
            "E_meas": self.E_meas,
            "E_ref": self.E_ref,
            "V_bus_ref": self.V_bus_ref,
            "dV_trim": self.dV_trim,
            "Idq_lim": self.Idq_lim.copy(),
            "Iq_neg_ref": self.Iq_neg_ref,
            "i_ref_ab": self.i_ref_ab.copy(),
            "i_err_ab": self.i_err_ab.copy(),
            "v_ref_ab": self.v_ref_ab.copy(),
            "dP_03": self.dP_03.copy(),
            "dv_i": self.dv_i.copy(),
            "dv_q": self.dv_q.copy(),
            "v_z": self.v_z.copy(),
            "f_s_rel": self.f_s_rel.copy(),
            "headroom_step": self.hr_block.step_num,
            "load_shed_k": self.shed_k,
            "ov_block": self.ov_block,
            "grid_dead": self.grid_dead,
            **self.scr_block.values(),
            **param_est.status(self.scr_block.est, self.est_l, self.est_c, self.est_tank, self.est_pre),
            "k_l_used": self.k_l_used, "k_c_used": self.k_c_used,
            "k_bw_pll": self.k_bw_pll,
            "di_d_max": self.di_d_max_pu,
            "k_wg_e": self.k_wg_e,
            "bus_ov_block": self.bus_ov_block,
            "bus_ov_trip": self.bus_ov_trip,
            "dc_restart": self.dc_restart.state,
            "link_charge_W": self.link_charge.p_ref if self.link_charge.active else 0.0,
            "dc_soft_I_ref": self.dc_restart.i_ref * N_act_total, "dc_soft_f_rel": 1.0 if f_soft is None else float(np.mean(f_soft)),
            "dc_soft_duty": float(np.mean(duty)),
            "dc_restart_tries": self.dc_restart.tries,
            "iso_alarm": self.iso_alarm,
            "i_limit_pu": min(self.I_lim_60s, self.I_tj_pu),
            "overload_used": self.ovl,
            "bess_dispatch_W": self.P_disp,
            "gfm_w_pu": self.gfm_block.w_pu,
            "gfm_E_pu": self.gfm_block.E_pu,
            "gfm_overcurrent": self.gfm_block.overcurrent_mode,
            "rt_v_band": self.rt_out["v_band"],
            "rt_trip_mask": self.rt_out["trip_mask"],
            "cease_to_energize": self.rt_out["cease"],
            "island_detected": self.prot_out["island_detected"],
            "sync_25_ok": self.prot_out["sync_25_ok"],
            "n_byp_phase": n_byp_phase.copy(),
            "P_eff_W": self.P_eff_W,
            "Q_eff_var": self.Q_eff_var,
            "P_pcc_W": self.P_pcc_W,
            "Q_pcc_var": self.Q_pcc_var,
            "no_bess_mode": self.no_bess_mode,
            "aprc_en": self.aprc_en,
            "virt_damp_en": self.virt_damp_en,
            "i_comp_amp": float(np.hypot(self.i_comp_ab[0], self.i_comp_ab[1])),
            "i_damp_d": float(self.i_damp_d),
        }
        return pebb_cmd, sys_act, ctrl_diag
