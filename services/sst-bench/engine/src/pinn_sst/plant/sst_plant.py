"""
Complete Modular Vectorized SST Plant Model (`sst_system_plant`) ported from MATLAB/Simulink:
  - `/home/pj/Documents/SST/docs/03_Plant_Model_Spec.md` (Rev 100)
  - `/home/pj/Documents/SST/build/sst_build_models.m`
  - `/home/pj/Documents/SST/lib_src/plant/pl_*.m`

Composed of the standalone modular plant components in `pinn_sst.plant.components`:
  - `PLPhase` (`sst_phase_plant`): `PLPebb` (`PLAFEBlock`, `PLHalfLink`, `PLDCXAvg`, `PLCLLCTankSw`,
    `PLPoleCap`, `PLLoss`, `PLThermal`, `PLBypass`, `PLPebbHw`), `PLPrecharge`, `PLStringNet`, `PLStringReactor`
  - `PLGrid`: `PLGridSource`, `PLFaultGen`, `PLMVBreaker`, `PLGridCable`,
    `PLIslandRLC`, `PLIslandDead`, `PLIslandGenset`, `PLIslandSST2`, `PLPCC`
  - `PLBus`: `PLBusPole` (`BUS_LUMPED` / `BUS_SECTIONED`), `PLBess` (`BESS_DROOP` / `BESS_LOOP`),
    `PLLoadCPL` (with PSU hold-up dropout/re-enable), `PLLoadRes` (with EMS load-shedding),
    `PLGroundingHRG` (midpoint HRG + pole-to-earth fault + insulation monitor),
    `PLDCFaultBreaker` (DC short-circuit + solid-state DC breaker + MOV clamp)
  - `PLSensor` (`IDEAL` / `REAL` + channel fault injection)
  - `PLFiber` (`IDEAL` / `REAL` + frame drop, link-loss watchdog, sync offset, hard-wired optical trip loop)
"""

from __future__ import annotations
import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple
import numpy as np
import torch
import torch.nn as nn

from pinn_sst.sst_params import AttrDict, sst_build_params
from pinn_sst.plant.components import (
    PLGateDecode,
    PLAFELegAvg,
    PLAFELegSw,
    PLAFEBlock,
    PLHalfLink,
    PLDCXAvg,
    PLCLLCTankSw,
    PLPoleCap,
    PLLoss,
    PLThermal,
    PLBypass,
    PLPebbHw,
    PLPebb,
    PLPrecharge,
    PLStringNet,
    PLStringReactor,
    PLPhase,
    PLGridSource,
    PLFaultGen,
    PLMVBreaker,
    PLGridCable,
    PLIslandRLC,
    PLIslandDead,
    PLIslandGenset,
    PLIslandSST2,
    PLPCC,
    PLGrid,
    PLBess,
    PLLoadCPL,
    PLLoadRes,
    PLGroundingHRG,
    PLDCFaultBreaker,
    PLBusPole,
    PLBus,
    PLSensor,
    PLFiber,
)


@dataclass
class ScenarioInput:
    """Matches the 30-element Simulink Scenario bus (`sst_build_buses.m`) plus extended fault hooks."""
    V_pos_seq_pu: float = 1.0
    V_neg_seq_pu: float = 0.0
    delta_neg_rad: float = 0.0
    f_grid_Hz: float = 60.0
    dphi_grid_rad: float = 0.0
    V_harm_pu: np.ndarray = field(default_factory=lambda: np.zeros(5, dtype=np.float64))
    P_load_W: float = 0.0
    G_load_S: float = 0.0
    dP_pole_unbal: float = 0.0
    P_bess_ref_W: float = 0.0
    bess_export: bool = False
    dV_sec_V: float = 0.0
    fault_type: int = 0       # 0=none, 1=3ph, 2=LL(BC), 3=SLG(A), 4=LLG(BC)
    R_fault_Ohm: float = 1e6
    dLg_fault: float = 0.0    # pl_fault_gen.m fractional Thevenin reduction (0..1)
    SCR_step_pu: float = 0.0
    breaker_open_ext: bool = False
    T_cool_in_degC: float = 40.0
    coolant_flow_ok: bool = True
    fi_pebb_id: int = 0
    fi_pebb_type: int = 0     # 0=none, 1=IGBT short, 2=IGBT open, 3=cap leak, 4=desat, 5=insulation, 6=LLC1 fail
    fi_sensor: np.ndarray = field(default_factory=lambda: np.zeros(3, dtype=np.float64))
    fi_frame_loss: Optional[np.ndarray] = None
    P_ref_pu: float = 0.0
    Q_ref_pu: float = 0.0
    Q_mode: int = 1
    PF_ref: float = 1.0
    start_cmd: bool = True
    stop_cmd: bool = False
    op_reset: bool = False
    blackstart_cmd: bool = False
    serve_mv_island: bool = False
    permit_close: bool = False
    dP_island_load_pu: float = 0.0
    # Extended fault & operating hooks (`PMS 6.3, 6.4, 7.1, 7.3`)
    dc_fault_active: bool = False
    R_fault_dc: float = 1e-3
    dc_feeder_fault: int = 0  # short circuit on load feeder 1..N_feeders, behind its breaker (0 = none)
    dc_bus_fault: bool = False  # short circuit on the 800 V bus itself, between the breakers
    bess_fault: bool = False  # short circuit between the battery converter and its breaker
    gnd_fault_pole: int = 0   # 0=none, 1=pos-to-earth, 2=neg-to-earth
    R_fault_gnd: float = 1e6
    shed_request: bool = False
    maint_reset: bool = False
    dV_raise_V: float = 0.0
    bess_offline: bool = False


class SWSurrogatePINN(nn.Module):
    """
    Surrogate of the sub-cycled 'SW' PEBB stage. Plant variant 'PINN' uses `forward_afe_np`, the averaged bridge equations
    with dead time: NO network output enters that simulation. The networks below exist for the training script only.
    Replaces the 100-substep (100 ns) switching AFE + 4-state trapezoidal CLLC tank per 10 us step.
    """
    def __init__(self, P: AttrDict):
        super().__init__()
        pb = P.hw.pebb
        self.n_llc = float(pb.n_llc)
        self.L_eq = float(pb.L_eq)
        self.R_out = float(pb.R_out)
        self.eta_llc = float(pb.eta_llc_nom)
        self.f_c = float(pb.f_c)
        self.t_dead = float(pb.t_dead_afe)
        self.h = float(P.sim.Ts_plant_avg)

        self.afe_net = nn.Sequential(
            nn.Linear(5, 32),
            nn.Tanh(),
            nn.Linear(32, 32),
            nn.Tanh(),
            nn.Linear(32, 3),
        )
        self.cllc_net = nn.Sequential(
            nn.Linear(5, 32),
            nn.SiLU(),
            nn.Linear(32, 32),
            nn.SiLU(),
            nn.Linear(32, 2),
        )
        with torch.no_grad():
            for m in self.modules():
                if isinstance(m, nn.Linear):
                    nn.init.xavier_uniform_(m.weight, gain=0.05)
                    nn.init.zeros_(m.bias)

    def forward_afe_np(
        self, m_a: np.ndarray, m_b: np.ndarray, V_PO: np.ndarray, V_ON: np.ndarray, i_s: np.ndarray, gate_en: np.ndarray
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        ma_c = np.clip(m_a, -1.0, 1.0) * gate_en
        mb_c = np.clip(m_b, -1.0, 1.0) * gate_en
        ma_p = np.maximum(ma_c, 0.0)
        ma_n = np.maximum(-ma_c, 0.0)
        mb_p = np.maximum(mb_c, 0.0)
        mb_n = np.maximum(-mb_c, 0.0)

        d_blank = 2.0 * self.f_c * self.t_dead * gate_en
        sgn_i = np.tanh(i_s / 1.5)
        # i_s enters leg A, so dead time raises v_ab for i_s > 0
        dp = (ma_p - mb_p) + 0.5 * d_blank * sgn_i * (np.abs(ma_c) > 1e-4)
        dn = (ma_n - mb_n) - 0.5 * d_blank * sgn_i * (np.abs(mb_c) > 1e-4)

        v_ab = dp * V_PO - dn * V_ON
        i_P = i_s * dp
        i_N = i_s * dn
        return v_ab, i_P, i_N


class SSTPlantModel:
    """
    Complete Modular Python Plant Model (`sst_system_plant`) for the Cascaded SST.

    Hierarchical Subsystems (`pinn_sst.plant.components`):
      - `self.phase` (`PLPhase`):
          - `self.phase.pebbs` (`PLPebb`: `afe`, `half_link`, `dcx_avg`, `cllc_sw`, `pole_cap`, `loss`, `thermal`, `bypass`, `hw`)
          - `self.phase.precharge` (`PLPrecharge`)
          - `self.phase.string_net` (`PLStringNet`)
          - `self.phase.reactor` (`PLStringReactor`)
      - `self.grid` (`PLGrid`):
          - `self.grid.source` (`PLGridSource`)
          - `self.grid.fault_gen` (`PLFaultGen`)
          - `self.grid.breaker` (`PLMVBreaker`)
          - `self.grid.cable` (`PLGridCable`)
          - `self.grid.isl_rlc` (`PLIslandRLC`)
          - `self.grid.isl_dead` (`PLIslandDead`)
          - `self.grid.isl_genset` (`PLIslandGenset`)
          - `self.grid.isl_sst2` (`PLIslandSST2`)
          - `self.grid.pcc` (`PLPCC`)
      - `self.bus` (`PLBus`):
          - `self.bus.pole` (`PLBusPole`: `BUS_LUMPED` or `BUS_SECTIONED`)
          - `self.bus.bess` (`PLBess`: `BESS_DROOP` or `BESS_LOOP`)
          - `self.bus.load_cpl` (`PLLoadCPL`)
          - `self.bus.load_res` (`PLLoadRes`)
          - `self.bus.grounding` (`PLGroundingHRG`)
          - `self.bus.dc_breaker` (`PLDCFaultBreaker`)
      - `self.sensor` (`PLSensor`: `IDEAL` or `REAL`)
      - `self.fiber` (`PLFiber`: `IDEAL` or `REAL`)
    """
    def __init__(
        self,
        P: Optional[AttrDict] = None,
        grid_class: str = "cfg_13p8kV",
        variant: str = "AVG",
        use_spread: bool = False,
        sensor_mode: str = "IDEAL",
        fiber_mode: str = "IDEAL",
        island_mode: int = 0,
        cable_present: bool = False,
        lcl_filter_present: bool = False,
        bus_mode: str = "BUS_LUMPED",
        bess_mode: str = "BESS_DROOP",
        enable_common_mode: bool = False,
        enable_psu_holdup: bool = True,
        zero_cross_breaker: bool = False,
    ):
        self.P = P if P is not None else sst_build_params(grid_class, tune=True)
        self.variant = variant.upper()
        if self.variant not in ("AVG", "SW", "PINN"):
            raise ValueError(f"variant must be 'AVG', 'SW', or 'PINN', got {variant}")

        self.use_spread = use_spread
        self.sensor_mode = sensor_mode.upper()
        self.fiber_mode = fiber_mode.upper()
        self.island_mode = int(island_mode)
        self.lcl_filter_present = bool(lcl_filter_present)
        self.cable_present = bool(cable_present or lcl_filter_present)
        self.bus_mode = bus_mode.upper()
        self.bess_mode = bess_mode.upper()

        self.Ng = int(self.P.grid.N_inst)
        self.Np = 3 * self.Ng
        self.h = float(self.P.sim.Ts_plant_avg)
        self.h_sw = float(self.P.sim.Ts_tank_sw)

        self.pinn_surrogate = SWSurrogatePINN(self.P)

        # Instantiate modular plant hierarchy
        self.phase = PLPhase(
            self.P,
            variant=self.variant,
            use_spread=self.use_spread,
            pinn_surrogate=self.pinn_surrogate,
            enable_common_mode=enable_common_mode,
        )
        self.grid = PLGrid(
            self.P,
            island_mode=self.island_mode,
            cable_present=self.cable_present,
            lcl_filter_present=self.lcl_filter_present,
            zero_cross_breaker=zero_cross_breaker,
        )
        self.bus = PLBus(
            self.P,
            bus_mode=self.bus_mode,
            bess_mode=self.bess_mode,
            enable_psu_holdup=enable_psu_holdup,
            variant=self.variant,
        )
        self.sensor = PLSensor(self.P, self.Np, mode=self.sensor_mode)
        self.fiber = PLFiber(self.P, self.Np, mode=self.fiber_mode)

        k_mod = np.tile(np.arange(self.Ng, dtype=np.float64), 3)
        self.carrier_offset_nom = math.pi * k_mod / self.Ng

        self.reset()

    @property
    def V_PO(self) -> np.ndarray:
        return self.phase.pebbs.half_link.V_PO

    @V_PO.setter
    def V_PO(self, val: np.ndarray) -> None:
        self.phase.pebbs.half_link.V_PO = np.asarray(val, dtype=np.float64)

    @property
    def V_ON(self) -> np.ndarray:
        return self.phase.pebbs.half_link.V_ON

    @V_ON.setter
    def V_ON(self, val: np.ndarray) -> None:
        self.phase.pebbs.half_link.V_ON = np.asarray(val, dtype=np.float64)

    @property
    def I_pole1(self) -> np.ndarray:
        return self.phase.pebbs.dcx_avg.I_pole1

    @property
    def I_pole2(self) -> np.ndarray:
        return self.phase.pebbs.dcx_avg.I_pole2

    @property
    def i_LLC1(self) -> np.ndarray:
        return self.phase.pebbs.dcx_avg.i_LLC1

    @property
    def i_LLC2(self) -> np.ndarray:
        return self.phase.pebbs.dcx_avg.i_LLC2

    @property
    def T_j(self) -> np.ndarray:
        return self.phase.pebbs.thermal.T_j

    @property
    def T_c(self) -> np.ndarray:
        return self.phase.pebbs.thermal.T_c

    @property
    def T_p(self) -> np.ndarray:
        return self.phase.pebbs.thermal.T_p

    @property
    def P_loss(self) -> np.ndarray:
        return self.phase.pebbs.thermal.P_loss

    @property
    def i_s(self) -> np.ndarray:
        return self.phase.reactor.i_s

    @i_s.setter
    def i_s(self, val: np.ndarray) -> None:
        self.phase.reactor.i_s = np.asarray(val, dtype=np.float64)

    @property
    def di_dt(self) -> np.ndarray:
        return self.phase.reactor.di_dt

    @property
    def v_star(self) -> float:
        return self.phase.string_net.v_star

    @property
    def theta_grid(self) -> float:
        return self.grid.source.theta_grid

    @theta_grid.setter
    def theta_grid(self, val: float) -> None:
        self.grid.source.theta_grid = float(val)

    @property
    def e_grid(self) -> np.ndarray:
        return self.grid.source.e_grid

    def _breaker_contact(self) -> bool:
        """Breaker status as the controller sees it: the contact follows the breaker after t_brk_aux."""
        n = int(round(float(self.P.bus.t_brk_aux) / float(self.P.sim.Ts_plant_avg)))
        if n <= 0:
            return self.brk_closed
        self._brk_line = (getattr(self, "_brk_line", None) or [self.brk_closed] * n) + [self.brk_closed]
        return self._brk_line.pop(0)

    @property
    def brk_closed(self) -> bool:
        return self.grid.breaker.closed

    @brk_closed.setter
    def brk_closed(self, val: bool) -> None:
        self.grid.breaker.closed = bool(val)

    @property
    def v_pcc(self) -> np.ndarray:
        return self.grid.v_pcc

    @property
    def v_isl(self) -> np.ndarray:
        return self.grid.isl_rlc.v_isl

    @property
    def v_dead(self) -> np.ndarray:
        return self.grid.isl_dead.v_dead

    @property
    def lam_xfmr(self) -> np.ndarray:
        return self.grid.isl_dead.lam_xfmr

    @property
    def i_mag_xfmr(self) -> np.ndarray:
        return self.grid.isl_dead.i_mag_xfmr

    @property
    def v_gen_pcc(self) -> np.ndarray:
        return self.grid.isl_genset.v_gen_pcc

    @property
    def w_gen_pu(self) -> float:
        return self.grid.isl_genset.w_gen_pu

    @property
    def V_pos(self) -> float:
        return self.bus.pole.V_pos

    @V_pos.setter
    def V_pos(self, val: float) -> None:
        self.bus.pole.V_pos = float(val)
        self.bus.pole.V_pos_load = float(val)

    @property
    def V_neg(self) -> float:
        return self.bus.pole.V_neg

    @V_neg.setter
    def V_neg(self, val: float) -> None:
        self.bus.pole.V_neg = float(val)
        self.bus.pole.V_neg_load = float(val)

    @property
    def SoC_p(self) -> float:
        return self.bus.bess.SoC_p

    @property
    def SoC_n(self) -> float:
        return self.bus.bess.SoC_n

    @property
    def I_bess(self) -> float:
        return self.bus.bess.I_bess

    def _sync_Convenience_Views(self) -> None:
        pass

    def reset(
        self,
        V_half_0: Optional[float] = None,
        V_pole_0: Optional[float] = None,
        theta_grid_0: float = 0.0,
        i_s_0: Optional[np.ndarray] = None,
        brk_closed_0: bool = True,
    ) -> None:
        self.I_conv_brk = self.I_conv_brk_pk = 0.0       # through the converter breaker, and its highest value (A)
        self.t = 0.0
        self._i_dc_cycle = deque(maxlen=max(1, round(1.0 / (self.P.hw.pebb.f_r * self.h))))
        self.phase.reset(V_half_0=V_half_0, i_s_0=i_s_0)
        self.grid.island_mode = int(self.island_mode)
        self.grid.cable_present = bool(self.cable_present)
        self.grid.reset(theta_grid_0=theta_grid_0, brk_closed_0=brk_closed_0, i_s_0=i_s_0)
        self.bus.reset(V_pole_0=V_pole_0)
        self.sensor.reset()
        self.fiber.reset()

    def step(
        self,
        scenario: ScenarioInput,
        pebb_cmd: Optional[Dict[str, Any]] = None,
        sys_act: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        pb = self.P.hw.pebb
        h = self.h
        pebbs = self.phase.pebbs

        if sys_act is None:
            sys_act = {"precharge_bypass": True, "mv_breaker_trip": False, "mv_breaker_close": True}
        if pebb_cmd is None:
            pebb_cmd = {
                "m_a": np.zeros(self.Np, dtype=np.float64),
                "m_b": np.zeros(self.Np, dtype=np.float64),
                "v_z": np.zeros(self.Np, dtype=np.float64),
                "dm_damp": np.zeros(self.Np, dtype=np.float64),
                "f_s_rel": np.ones(self.Np, dtype=np.float64),
                "afe_gate_en": np.ones(self.Np, dtype=bool),
                "llc_gate_en": np.ones(self.Np, dtype=bool),
                "llc_reverse": np.zeros(self.Np, dtype=bool),
                "contactor_bypass": np.zeros(self.Np, dtype=bool),
                "carrier_offset": self.carrier_offset_nom,
            }

        # ---- 0. Optical Fiber Downlink (`PLFiber`: latency, frame-loss, sync offset, trip loop)
        cmd_rx = self.fiber.step_downlink(
            self.t,
            pebb_cmd,
            fi_frame_loss=scenario.fi_frame_loss,
            pebb_trip_out=pebbs.hw.desat_any,
        )

        m_a_cmd = np.asarray(cmd_rx["m_a"], dtype=np.float64)
        m_b_cmd = np.asarray(cmd_rx["m_b"], dtype=np.float64)
        v_z_cmd = np.asarray(cmd_rx.get("v_z", np.zeros(self.Np)), dtype=np.float64)
        dm_damp = np.asarray(cmd_rx.get("dm_damp", np.zeros(self.Np)), dtype=np.float64)
        f_s_rel = np.asarray(cmd_rx.get("f_s_rel", np.ones(self.Np)), dtype=np.float64)
        afe_en = np.asarray(cmd_rx.get("afe_gate_en", np.ones(self.Np, dtype=bool)), dtype=bool).copy()
        llc_en = np.asarray(cmd_rx.get("llc_gate_en", np.ones(self.Np, dtype=bool)), dtype=bool).copy()
        llc_rev = np.asarray(cmd_rx.get("llc_reverse", np.zeros(self.Np, dtype=bool)), dtype=bool)
        llc_soft = np.broadcast_to(np.asarray(cmd_rx.get("llc_soft", False), dtype=bool), (self.Np,))
        duty = np.asarray(cmd_rx.get("llc_duty", np.ones(self.Np)), dtype=np.float64)
        byp_cmd = np.asarray(cmd_rx.get("contactor_bypass", np.zeros(self.Np, dtype=bool)), dtype=bool).copy()
        phi_c = np.asarray(cmd_rx.get("carrier_offset", self.carrier_offset_nom), dtype=np.float64)

        # ---- 1. Apply PEBB Fault Injection (`PMS 7.4`) & Step 5-State Hardware Bypass (`PLBypass`)
        fi_id = int(scenario.fi_pebb_id)
        fi_type = int(scenario.fi_pebb_type)
        G_leak_po = np.zeros(self.Np, dtype=np.float64)
        G_leak_on = np.zeros(self.Np, dtype=np.float64)
        llc1_fault_disable = np.zeros(self.Np, dtype=bool)

        if 1 <= fi_id <= self.Np and fi_type > 0:
            idx = fi_id - 1
            if fi_type in (1, 2):  # IGBT short / open -> block & trigger bypass sequence
                afe_en[idx] = False
                llc_en[idx] = False
                byp_cmd[idx] = True
            elif fi_type == 3:     # Half-link capacitor fault -> leakage conductance on upper half-link
                G_leak_po[idx] = 0.5
            elif fi_type == 6:     # Single LLC stage failure (`LLC1` fails while `LLC2` continues)
                llc1_fault_disable[idx] = True
            elif fi_type == 7:     # PRT-01: DC-link fast overvoltage surge (>1750 V)
                if not pebbs.bypass.state[idx] >= 1:
                    pebbs.half_link.V_PO[idx] = 950.0
                    pebbs.half_link.V_ON[idx] = 950.0
            elif fi_type == 8:     # PRT-02: Neutral-point voltage imbalance
                if not pebbs.bypass.state[idx] >= 1:
                    pebbs.half_link.V_PO[idx] = 950.0
                    pebbs.half_link.V_ON[idx] = 550.0

        # Each module fires its own bypass thyristor at this voltage, whatever the controller does
        byp_cmd |= (pebbs.half_link.V_PO + pebbs.half_link.V_ON) >= self.P.hw.pebb.V_link_hw_bypass
        i_s_pebb = np.repeat(self.phase.reactor.i_s, self.Ng)
        was_bypassed = pebbs.bypass.state >= 1
        byp_active, byp_confirmed, v_byp_drop = pebbs.bypass.step(
            byp_cmd, i_s_pebb, maint_reset=scenario.maint_reset
        )

        # Safely discharge capacitors of bypassed modules down to zero (tau ~ 5 ms)
        if np.any(byp_active):
            pebbs.half_link.V_PO[byp_active] *= self.P.hw.pebb.k_byp_discharge
            pebbs.half_link.V_ON[byp_active] *= self.P.hw.pebb.k_byp_discharge

        # Restore nominal split-cap voltages upon maintenance reset if not bypassed
        if scenario.maint_reset and not np.any(byp_cmd):
            for i in range(self.Np):
                if was_bypassed[i]:  # replaced by a pre-charged spare; links in service keep their charge
                    pebbs.half_link.V_PO[i] = self.P.hw.pebb.V_half_nom
                    pebbs.half_link.V_ON[i] = self.P.hw.pebb.V_half_nom

        active_mask = (~byp_active).astype(np.float64)
        gate_mask = (afe_en & (~byp_active)).astype(np.float64)
        diode_mask = ((~afe_en) & (~byp_active)).astype(np.float64)
        llc1_mask = (llc_en & (~byp_active) & (~llc1_fault_disable)).astype(np.float64)
        llc2_mask = (llc_en & (~byp_active)).astype(np.float64)

        m_a_tot = np.clip(m_a_cmd + dm_damp + v_z_cmd, -1.0, 1.0)
        m_b_tot = np.clip(m_b_cmd - dm_damp + v_z_cmd, -1.0, 1.0)

        V_PO = pebbs.half_link.V_PO
        V_ON = pebbs.half_link.V_ON
        V_pos = self.bus.pole.V_pos
        V_neg = self.bus.pole.V_neg

        if self.variant != "SW":
            pebbs.dcx_avg.set_temperature(pebbs.thermal.T_mft, pebbs.thermal.T_j[:, 1:3])
        else:                     # the resistance of a switched tank does not follow the temperature
            pebbs.dcx_avg.R_now = np.column_stack([pebbs.dcx_avg.R_out_1, pebbs.dcx_avg.R_out_2]) * pebbs.cllc_sw.r_scale

        def step_dcx() -> None:
            # Module by module: one that misses the frame ending the soft operation stays in it for a step, the others do not
            dcx, soft = pebbs.dcx_avg, None
            if llc_soft.any():
                dcx_I = dcx.I_pole1, dcx.I_pole2
                dcx.step_soft(V_PO, V_ON, V_pos, V_neg, f_s_rel, duty, llc1_mask * llc_soft, llc2_mask * llc_soft,
                              self.Np * self.P.hw.pebb.C_dc + 2.0 * self.P.bus.C_bus_ext, llc_rev)
                if llc_soft.all():
                    return
                soft = dcx.I_pole1, dcx.I_pole2, dcx.i_LLC1, dcx.i_LLC2
                dcx.I_pole1, dcx.I_pole2 = dcx_I
            dcx.step(V_PO, V_ON, V_pos, V_neg, f_s_rel, llc_rev, llc1_mask * ~llc_soft, llc2_mask * ~llc_soft)
            if soft:
                dcx.I_pole1, dcx.I_pole2, dcx.i_LLC1, dcx.i_LLC2 = (
                    a + b for a, b in zip(soft, (dcx.I_pole1, dcx.I_pole2, dcx.i_LLC1, dcx.i_LLC2)))
                dcx.phi_tank[llc_soft] = 0.0

        # ---- 2. Step PEBB AFE (`PLAFEBlock`) & CLLC (`PLDCXAvg` / `PLCLLCTankSw`)
        if self.variant == "AVG":
            v_ab_gated, i_P_gated, i_N_gated = pebbs.afe.step_avg(
                m_a_tot, m_b_tot, V_PO, V_ON, i_s_pebb, gate_mask
            )
            step_dcx()

        elif self.variant == "PINN":
            v_ab_gated, i_P_gated, i_N_gated = pebbs.afe.step_pinn(
                m_a_tot, m_b_tot, V_PO, V_ON, i_s_pebb, gate_mask
            )
            step_dcx()

        else:  # self.variant == "SW"
            n_sub = round(h / self.h_sw)
            v_ab_acc = np.zeros(self.Np, dtype=np.float64)
            i_P_acc = np.zeros(self.Np, dtype=np.float64)
            i_N_acc = np.zeros(self.Np, dtype=np.float64)
            i_llc1_acc = np.zeros(self.Np, dtype=np.float64)
            i_llc2_acc = np.zeros(self.Np, dtype=np.float64)
            i_p1_acc = np.zeros(self.Np, dtype=np.float64)
            i_p2_acc = np.zeros(self.Np, dtype=np.float64)

            V_pos_vec = np.full(self.Np, V_pos, dtype=np.float64)
            V_neg_vec = np.full(self.Np, V_neg, dtype=np.float64)

            for sub in range(n_sub):
                t_sub = self.t + sub * self.h_sw
                v_ab_sub, i_P_sub, i_N_sub, sq_llc = pebbs.afe.step_sw_substep(
                    t_sub, m_a_tot, m_b_tot, phi_c, f_s_rel, V_PO, V_ON, i_s_pebb, gate_mask, llc2_mask, duty
                )
                v_ab_acc += v_ab_sub
                i_P_acc += i_P_sub
                i_N_acc += i_N_sub

                i_l1, i_l2, i_dc1, i_dc2 = pebbs.cllc_sw.step_substep(
                    sq_llc, V_PO, V_ON, V_pos_vec, V_neg_vec, llc_rev, llc1_mask, llc2_mask, pebbs.afe.gate_decode.llc_phase
                )
                i_llc1_acc += i_l1
                i_llc2_acc += i_l2
                i_p1_acc += i_dc1
                i_p2_acc += i_dc2

            v_ab_gated = (v_ab_acc / n_sub) * gate_mask
            i_P_gated = (i_P_acc / n_sub) * gate_mask
            i_N_gated = (i_N_acc / n_sub) * gate_mask
            pebbs.dcx_avg.i_LLC1 = i_llc1_acc / n_sub
            pebbs.dcx_avg.i_LLC2 = i_llc2_acc / n_sub
            pebbs.dcx_avg.I_pole1 = i_p1_acc / n_sub
            pebbs.dcx_avg.I_pole2 = i_p2_acc / n_sub
            pebbs.cllc_sw.end_step()
            pebbs.dcx_avg.phi_tank, pebbs.dcx_avg.psi_sec = pebbs.cllc_sw.phi_tank, pebbs.cllc_sw.psi_sec

        if self.bus.dc_breaker.state == self.bus.dc_breaker.STATE_OPEN:
            pebbs.dcx_avg.I_pole1.fill(0.0)
            pebbs.dcx_avg.I_pole2.fill(0.0)
            pebbs.dcx_avg.i_LLC1.fill(0.0)
            pebbs.dcx_avg.i_LLC2.fill(0.0)

        # ---- 3. Step MV Grid Source (`PLGridSource`), Breaker (`PLMVBreaker`), Fault Gen (`PLFaultGen`)
        brk_closed = self.grid.breaker.step(
            bool(sys_act.get("mv_breaker_trip", False)),
            bool(sys_act.get("mv_breaker_close", True)),
            bool(scenario.breaker_open_ext),
            i_s=self.phase.reactor.i_s,
        )
        e_grid_raw, theta_now = self.grid.source.step(
            scenario.V_pos_seq_pu,
            scenario.V_neg_seq_pu,
            scenario.delta_neg_rad,
            scenario.f_grid_Hz,
            scenario.dphi_grid_rad,
            scenario.V_harm_pu,
        )
        e_grid_faulted, L_g_eff, R_g_eff = self.grid.fault_gen.apply(
            e_grid_raw,
            scenario.fault_type,
            scenario.R_fault_Ohm,
            scenario.dLg_fault,
            scenario.SCR_step_pu,
        )
        self.grid.source.e_grid = e_grid_faulted

        R_add, precharge_closed = self.phase.precharge.step(bool(sys_act.get("precharge_bypass", True)))

        # Determine AC source node voltage & effective string inductance/resistance
        self.grid.island_mode = int(self.island_mode)
        self.grid.cable_present = bool(self.cable_present)
        island_connected = (not brk_closed) and (self.island_mode in (1, 2, 3, 4))
        if brk_closed:
            if self.grid.cable.is_node:
                e_ac_node = self.grid.cable.v_cable
                L_str, R_str, _, _ = self.grid.cable.get_Split_Impedance(True)
            else:
                e_ac_node = e_grid_faulted
                L_str = float(self.P.grid.L_s) + L_g_eff
                R_str = float(self.P.grid.R_s) + R_g_eff
        elif island_connected:
            if self.island_mode == 1:
                e_ac_node = self.grid.isl_rlc.v_isl
            elif self.island_mode == 2:
                e_ac_node = self.grid.isl_dead.v_dead
            elif self.island_mode == 3:
                e_ac_node = self.grid.isl_genset.v_gen_pcc
            else:
                e_ac_node = self.grid.isl_sst2.v_sst2_pcc
            L_str = float(self.P.grid.L_s)
            R_str = float(self.P.grid.R_s)
        else:
            e_ac_node = e_grid_faulted
            L_str = float(self.P.grid.L_s) + L_g_eff
            R_str = float(self.P.grid.R_s) + R_g_eff

        # ---- 4. Solve Isolated-Star Neutral & Diode Conduction (`PLStringNet`) + Reactor (`PLStringReactor`)
        vg_str = v_ab_gated.reshape(3, self.Ng).sum(axis=1)
        V_link_pebb = V_PO + V_ON
        Vb_raw = (V_link_pebb * diode_mask).reshape(3, self.Ng).sum(axis=1)
        Rt = R_str + R_add
        ac_circuit_closed = brk_closed or island_connected

        v_star, v_pebb, v_str_total, i_P_tot, i_N_tot, is_diode_str, s_con = self.phase.string_net.solve(
            e_ac_node,
            vg_str,
            Vb_raw,
            V_link_pebb,
            v_ab_gated,
            v_byp_drop,
            diode_mask,
            byp_active,
            self.phase.reactor.i_s,
            i_P_gated,
            i_N_gated,
            Rt,
            ac_circuit_closed,
        )
        i_s, di_dt, i_cm = self.phase.reactor.step(
            e_ac_node, v_star, v_str_total, L_str, Rt, is_diode_str, s_con, ac_circuit_closed
        )

        # ---- 5. Update Feeder Cable (`PLGridCable`), Island Networks (`PLIsland*`), and PCC (`PLPCC`)
        i_in_node = -i_s
        v_pcc_conn = self.grid.cable.step(
            self.grid.cable.is_node and brk_closed,
            e_grid_faulted,
            i_in_node,
            i_s,
            di_dt,
            L_g_eff,
            R_g_eff,
        )

        on_isl = not brk_closed
        v_isl_rlc = self.grid.isl_rlc.step(on_isl and self.island_mode == 1, i_in_node, v_pcc_conn, scenario.dP_island_load_pu)
        v_isl_dead = self.grid.isl_dead.step(on_isl and self.island_mode == 2, i_in_node)
        v_isl_gen = self.grid.isl_genset.step(on_isl and self.island_mode == 3, i_in_node, v_pcc_conn, self.grid.source.theta_grid, scenario.dP_island_load_pu)
        v_isl_sst2 = self.grid.isl_sst2.step(on_isl and self.island_mode == 4, i_in_node, v_pcc_conn, self.grid.source.theta_grid, scenario.dP_island_load_pu)

        if self.island_mode == 1:
            v_pcc_isl = v_isl_rlc
        elif self.island_mode == 2:
            v_pcc_isl = v_isl_dead
        elif self.island_mode == 3:
            v_pcc_isl = v_isl_gen
        elif self.island_mode == 4:
            v_pcc_isl = v_isl_sst2
        else:
            v_pcc_isl = v_pcc_conn

        self.grid.v_pcc = self.grid.pcc.select(brk_closed, self.island_mode, v_pcc_conn, v_pcc_isl, v_star, v_str_total)

        # ---- 6. Step Half-Link Capacitors (`PLHalfLink`), Losses (`PLLoss`), Thermal (`PLThermal`), HW (`PLPebbHw`)
        i_s_pebb_new = np.repeat(i_s, self.Ng)
        i_loss = pebbs.loss.link_current()
        V_PO_new, V_ON_new = pebbs.half_link.step(
            i_P_tot, i_N_tot, pebbs.dcx_avg.i_LLC1 + i_loss, pebbs.dcx_avg.i_LLC2 + i_loss, active_mask, G_leak_po, G_leak_on
        )
        P_loss = pebbs.loss.compute(
            i_s_pebb_new,
            V_PO_new,
            V_ON_new,
            pebbs.dcx_avg.I_pole1,
            pebbs.dcx_avg.I_pole2,
            pebbs.thermal.T_j,
            gate_mask,
            llc1_mask,
            llc2_mask,
            active_mask,
            pebbs.dcx_avg.R_now,
            f_s_rel,
            duty,
            llc_soft,
        )
        T_j, T_j_max = pebbs.thermal.step(
            P_loss, scenario.T_cool_in_degC, scenario.coolant_flow_ok, pebbs.loss.P_core, i_P_tot - pebbs.dcx_avg.i_LLC1, pebbs.loss.P_off
        )
        hw_status = pebbs.hw.step(
            V_PO_new + V_ON_new,
            i_s_pebb_new,
            afe_en,
            fi_id,
            fi_type,
            scenario.coolant_flow_ok,
        )

        # ---- 7. Step +-400 V LV DC Bus (`PLBus`: `PLBess`, `PLLoadCPL`, `PLLoadRes`, `PLGroundingHRG`, `PLDCFaultBreaker`, `PLBusPole`)
        i_dc1_out, i_dc2_out, C_pebb_total = pebbs.pole_cap.compute(
            pebbs.dcx_avg.I_pole1, pebbs.dcx_avg.I_pole2, active_mask
        )
        I_pebb_pos = float(np.sum(i_dc1_out))
        I_pebb_neg = float(np.sum(i_dc2_out))

        # Breakers of the load feeders and of the battery: each acts by itself and stays open until the operator resets it
        brk_reset, V_now = bool(sys_act.get("brk_reset", False)), V_pos + V_neg
        # A short circuit on the bus itself is fed from both sides. The battery stage limits its own current, so its breaker opens on
        # the collapsed voltage; the converter breaker opens on current
        bus_fault = scenario.dc_bus_fault
        if bus_fault and V_now < 0.5 * self.P.bus.V_bus_nom:
            self.bus.bess_breaker.trip()
        I_brk = self.bus.bess_breaker.step(V_now, scenario.bess_fault, scenario.R_fault_dc, brk_reset)
        for j, brk in enumerate(self.bus.feeders):
            I_brk += brk.step(V_now, scenario.dc_feeder_fault == j + 1, scenario.R_fault_dc, brk_reset)
        k_feed = sum(brk.k for brk in self.bus.feeders) / len(self.bus.feeders)

        if getattr(scenario, "bess_offline", False) or self.bus.bess_breaker.k < 1.0:
            I_b_p, I_b_n, I_bess, SoC_avg, bess_avail = 0.0, 0.0, 0.0, float(self.bus.bess.SoC_p), False
            self.bus.bess.I_bess = 0.0
            self.bus.bess.I_bess_lag_p = 0.0
            self.bus.bess.I_bess_lag_n = 0.0
        else:
            I_b_p, I_b_n, I_bess, SoC_avg, bess_avail = self.bus.bess.step(
                V_pos, V_neg, scenario.dV_sec_V, scenario.P_bess_ref_W, scenario.bess_export, dV_raise_V=scenario.dV_raise_V,
                P_dispatch_W=float(sys_act.get("bess_dispatch_W", 0.0)),
            )
        k_shed = self.bus.load_shed.step(float(sys_act.get("load_shed_k", 1.0)))
        I_cpl_p, I_cpl_n = self.bus.load_cpl.step(
            self.bus.pole.V_pos_load, self.bus.pole.V_neg_load, k_feed * k_shed * scenario.P_load_W, scenario.dP_pole_unbal
        )
        I_res_p, I_res_n = self.bus.load_res.step(
            self.bus.pole.V_pos_load, self.bus.pole.V_neg_load, k_feed * k_shed * scenario.G_load_S, shed_request=scenario.shed_request
        )
        I_gnd_p, I_gnd_n, R_iso_meas = self.bus.grounding.step(
            V_pos, V_neg, gnd_fault_pole=scenario.gnd_fault_pole, R_fault_gnd=scenario.R_fault_gnd
        )
        I_flt_p, I_flt_n, dc_brk_open = self.bus.dc_breaker.step(
            V_pos, V_neg, dc_fault_active=scenario.dc_fault_active or bus_fault, R_fault_dc=scenario.R_fault_dc,
            close_cmd=sys_act.get("dc_breaker_close"),
        )

        I_load_tot_p = I_cpl_p + I_res_p + I_gnd_p + I_flt_p + I_brk
        I_load_tot_n = I_cpl_n + I_res_n + I_gnd_n + I_flt_n + I_brk
        # The bus capacitors sit in the DC-DC modules: what they give to a feeder or battery fault flows through the converter breaker
        self.I_conv_brk = 0.0 if dc_brk_open else 0.5 * (I_load_tot_p + I_load_tot_n - I_b_p - I_b_n) - I_flt_p
        self.I_conv_brk_pk = max(self.I_conv_brk_pk, self.I_conv_brk)
        I_pebb_bus_p = 0.0 if dc_brk_open else I_pebb_pos
        I_pebb_bus_n = 0.0 if dc_brk_open else I_pebb_neg
        if bus_fault and dc_brk_open:                   # what is left on the bus goes into the fault
            k = math.exp(-h / max(scenario.R_fault_dc * C_pebb_total, 2.0 * h))
            self.bus.pole.discharge(k)
        self.bus.pole.step(I_pebb_bus_p, I_pebb_bus_n, I_b_p, I_b_n, I_load_tot_p, I_load_tot_n, C_pebb_total)

        self.t += h
        self._sync_Convenience_Views()

        raw_grid_meas = {
            "v_pcc": self.v_pcc.copy(),
            "v_utility": self.e_grid.copy(),
            "i_ac": self.i_s.copy(),
            "breaker_closed": self._breaker_contact(),
            "precharge_closed": precharge_closed,
            "theta_grid": float(self.grid.source.theta_grid),
        }
        raw_bus_meas = {
            "V_pos": self.V_pos,
            "V_neg": self.V_neg,
            "V_bus": self.V_pos + self.V_neg,
            "I_total_pos": I_load_tot_p - I_b_p,
            "I_total_neg": I_load_tot_n - I_b_n,
            "I_load_pos": I_load_tot_p,
            "I_load_neg": I_load_tot_n,
            "P_load_W": float(self.bus.pole.V_pos_load * I_load_tot_p + self.bus.pole.V_neg_load * I_load_tot_n),
            "I_bess": self.I_bess,
            "load_shed_k": k_shed,
            "load_cut_out": bool(self.bus.load_cpl.scale < 1.0),       # power supplies off or ramping up
            "SoC": SoC_avg,
            "bess_available": bess_avail,
            "R_iso_Ohm": R_iso_meas,
            "dc_breaker_open": dc_brk_open,
            "feeder_open": np.array([brk.open for brk in self.bus.feeders]),
            "bess_breaker_open": self.bus.bess_breaker.open,
            # Interleaved 3-Level NPC Dual Active Bridge (3L-DAB) & 750 V LFP Rack Telemetry
            "V_bat_p": float(self.bus.bess.V_bat_p),
            "V_bat_n": float(self.bus.bess.V_bat_n),
            "V_ocv_p": float(self.bus.bess.V_ocv_p),
            "I_bat_p": float(self.bus.bess.I_bat_p),
            "I_bat_n": float(self.bus.bess.I_bat_n),
            "dab_phi_deg": float(self.bus.bess.phi_deg_p),
            "dab_D1": float(self.bus.bess.D1_p),
            "dab_D2": float(self.bus.bess.D2_p),
            "dab_I_Lsigma_rms": float(0.5 * (self.bus.bess.I_Lsigma_rms_p + self.bus.bess.I_Lsigma_rms_n)),
            "dab_P_loss_W": float(self.bus.bess.P_loss_dab_W),
            "dab_eta_pct": float(self.bus.bess.eta_dab_pct),
            "dab_zvs_ok": bool(self.bus.bess.zvs_ok),
            "dab_zvs_margin": float(self.bus.bess.zvs_margin),
            "dab_mod_mode": str(self.bus.bess.mod_mode),
            "dab_M_conv": float(self.bus.bess.M_conv_p),
            "dab_dV_np_bat": float(self.bus.bess.dV_np_bat_p),
        }
        # Module electronics report the mean output current of a switching cycle. In the switched plant the current pulses at
        # 20 kHz; one instant per cycle shows unequal currents that are not there, and module balancing then creates them.
        I_dc_meas = np.stack([self.I_pole1, self.I_pole2])
        if self.variant == "SW":
            self._i_dc_cycle.append(I_dc_meas)
            I_dc_meas = np.mean(self._i_dc_cycle, axis=0)

        raw_pebb_out = {
            "V_PO": self.V_PO.copy(),
            "V_ON": self.V_ON.copy(),
            "V_dc": (self.V_PO + self.V_ON),
            "I_dc1": I_dc_meas[0],
            "I_dc2": I_dc_meas[1],
            "I_dc": I_dc_meas[0] + I_dc_meas[1],
            "i_LLC1": self.i_LLC1.copy(),
            "i_LLC2": self.i_LLC2.copy(),
            "i_ac": i_s_pebb_new.copy(),
            "T_j": T_j.copy(),
            "T_j_max": T_j_max.copy(),
            "T_cap": pebbs.thermal.T_cap.copy(),
            "T_mft": pebbs.thermal.T_mft.max(axis=1),
            "T_plate": pebbs.thermal.T_p.copy(),
            "phi_tank": pebbs.dcx_avg.phi_tank.copy(),
            "psi_sec": pebbs.dcx_avg.psi_sec.copy(),
            "v_pebb": v_pebb.copy(),
            "bypass_state": pebbs.bypass.state.copy(),
            "byp_confirmed": byp_confirmed.copy(),
            "aux_ready": hw_status["aux_ready"],
            "desat_any": hw_status["desat_any"],
            "link_lost": self.fiber.link_lost.copy(),
        }

        # ---- 8. Measurement Sensor Conditioning (`PLSensor`: `IDEAL` vs `REAL` + fault injection)
        grid_meas, bus_meas, pebb_out = self.sensor.process(
            self.t, raw_grid_meas, raw_bus_meas, raw_pebb_out, scenario.fi_sensor
        )

        return {
            "t": self.t,
            "GridMeas": grid_meas,
            "BusMeas": bus_meas,
            "PebbPlantOut": pebb_out,
            "PlantTruth": {
                "theta_grid": theta_now,
                "v_star": self.v_star,
                "v_str": v_str_total.copy(),
                "i_cm": i_cm,
                "P_loss_total": float(np.sum(self.P_loss)),
                "E_links_J": float(0.5 * pb.C_half * np.sum((self.V_PO ** 2 + self.V_ON ** 2) * active_mask)),
                "v_isl": self.v_isl.copy(),
                "v_dead": self.v_dead.copy(),
                "i_mag_xfmr": self.i_mag_xfmr.copy(),
                "w_gen_pu": self.w_gen_pu,
                "w_sst2_pu": self.grid.isl_sst2.w_sst2_pu,
                "v_mid_earth": self.bus.grounding.v_mid_earth,
                "i_fault_dc": self.bus.dc_breaker.i_fault_dc,
                "E_mov_J": self.bus.dc_breaker.E_mov_J,
            },
        }
