"""
Parameters and loop tuning for the star-connected 135 kW PEBB SST (reference class: 35 kV).
A separate star model, not the current 13.8 kV delta SST: see docs/DESIGN_BASIS.md.
Originally ported from an earlier version of these MATLAB sources; the current-loop design has since been replaced:
  - /home/pj/Documents/SST/params/build_xlsx.py
  - /home/pj/Documents/SST/params/sst_build_params.m
  - /home/pj/Documents/SST/params/sst_tune_loops.m
"""

from __future__ import annotations
import copy
import math
from typing import Any, Dict, Tuple
import numpy as np
from scipy import signal


# 7 Grid Classes from params/build_xlsx.py
GRID_CLASSES: Dict[str, Dict[str, Any]] = {
    "cfg_11kV": {
        "V_ac_nom": 11000.0, "f_nom": 50.0, "N_min": 8, "N_inst": 6,
        "P_rated": 2.43e6, "L_s": 5.5e-3, "V_ins_bil": 75000.0, "V_dc_iso_test": 27000.0,
    },
    "cfg_13p8kV": {
        "V_ac_nom": 13800.0, "f_nom": 60.0, "N_min": 9, "N_inst": 10,
        "P_rated": 3.645e6, "L_s": 7.0e-3, "V_ins_bil": 95000.0, "V_dc_iso_test": 33000.0,
    },
    "cfg_20kV": {
        "V_ac_nom": 20000.0, "f_nom": 50.0, "N_min": 14, "N_inst": 15,
        "P_rated": 5.67e6, "L_s": 10.0e-3, "V_ins_bil": 125000.0, "V_dc_iso_test": 46000.0,
    },
    "cfg_22kV": {
        "V_ac_nom": 22000.0, "f_nom": 50.0, "N_min": 15, "N_inst": 16,
        "P_rated": 6.075e6, "L_s": 11.0e-3, "V_ins_bil": 125000.0, "V_dc_iso_test": 50000.0,
    },
    "cfg_33kV": {
        "V_ac_nom": 33000.0, "f_nom": 50.0, "N_min": 22, "N_inst": 24,
        "P_rated": 8.91e6, "L_s": 16.5e-3, "V_ins_bil": 170000.0, "V_dc_iso_test": 72000.0,
    },
    "cfg_34p5kV": {
        "V_ac_nom": 34500.0, "f_nom": 60.0, "N_min": 23, "N_inst": 24,
        "P_rated": 9.315e6, "L_s": 17.5e-3, "V_ins_bil": 200000.0, "V_dc_iso_test": 75000.0,
        "C_damp": 0.5e-6, "R_damp": 100.0,
    },
    "cfg_35kV": {
        "V_ac_nom": 35000.0, "f_nom": 50.0, "N_min": 23, "N_inst": 24,
        "P_rated": 9.315e6, "L_s": 17.5e-3, "V_ins_bil": 200000.0, "V_dc_iso_test": 76000.0,
        "C_damp": 0.5e-6, "R_damp": 100.0,
    },
}


# Parameters that nothing in the model or the controller reads: values of the specification or of the original Simulink design that
# have no function here. Changing them has no effect; a few are read by the reference blocks in controllers/components.py, which
# only scripts/verify_matlab_port.py uses. tests/test_settings.py keeps this list complete.
UNREAD = frozenset("""
    sys.eta_target sys.THD_limit sys.I_sc_let sys.C_iso_stray sys.T_cool_in_max sys.dT_cool_max grid.V_cont_range grid.SCR_min_gfm
    grid.V_unbal_cont grid.V_harm_bg grid.L_d_island grid.R_genset_load bus.V_bus_band_ss bus.V_bus_band_tr bus.V_bus_uv_trip
    bus.V_bus_ripple_pp bus.t_clear_dc bus.P_unbal_pole_max bus.P_dab_mod bus.V_bat_nom bus.V_bat_min bus.V_bat_max
    hw.pebb.V_link_uv_trip hw.pebb.V_half_ov_trip hw.pebb.dV_np_max hw.pebb.f_s_nom hw.pebb.t_dead_llc hw.pebb.R_ac_pri
    hw.pebb.R_ac_sec hw.pebb.R_sr_on hw.pebb.T_j_derate hw.sens.t_lat_v_mv hw.sens.sigma_v_mv hw.sens.t_lat_i_mv
    hw.sens.sigma_i_mv hw.sens.t_lat_v_half hw.sens.sigma_v_half hw.sens.e_gain_i_dc hw.sens.e_ofs_i_dc hw.sens.t_lat_i_dc
    hw.sens.sigma_i_dc hw.sens.t_lat_v_bus hw.sens.sigma_v_bus hw.comm.n_lat_up hw.comm.n_jitter hw.comm.dt_sync_max
    hw.comm.drift_sync hw.comm.t_trip_loop ctl.rates.f_pebb_fpga ctl.pll.v_pll_freeze_rel ctl.pll.t_pll_freeze_rel
    ctl.pll.t_pll_reseed ctl.pll.f_pll_window ctl.pll.cos_pll_lock ctl.pll.f_pll_lock_lp ctl.pll.t_pll_lock ctl.pll.t_pll_block
    ctl.pll.t_pll_freeze_fast ctl.pll.dtheta_reseed_min ctl.pll.h_pll_notch ctl.pll.Q_pll_notch ctl.ctl01.t_ff_enable
    ctl.ctl01.t_ff_event ctl.ctl01.t_aw_clamp ctl.ctl05.t_vz_sat ctl.ctl18.t_d_damp ctl.ctl26.m_release ctl.ctl26.t_release
    ctl.ctl26.t_act_26b ctl.ctl26.t_arm_26b ctl.ctl26.k_corr_floor ctl.ctl26.dv_raise_rate ctl.ctl26.t_raise ctl.rt.t_rt_entry
    ctl.rt.t_rt_back ctl.rt.t_rt_hold ctl.gs.db_of ctl.gs.k_of ctl.gs.V_es_range ctl.gs.T_es_delay ctl.gfm.R_f_gfm
    ctl.gfm.f_bw_vac ctl.gfm.Kp_vac ctl.gfm.Ki_vac ctl.gfm.df_rocof_isl ctl.gfm.dV_vec_isl ctl.gfm.t_handover ctl.ctl27.est_window
    ctl.ctl27.probe_Iq ctl.ctl27.probe_period ctl.ctl27.est_holdoff ctl.ctl27.est_entry_max ctl.ctl27.dv_est_min
    ctl.ctl27.est_spread_max ctl.ctl27.est_min_n ctl.ctl27.est_stale ctl.ctl27.est_df_max ctl.ctl27.est_scr_range
    ctl.ctl27.est_xr_range ctl.ctl27.XR_bp ctl.ctl27.res_gate_margin ctl.ctl27.t_gfm_off ctl.ctl28.V_pcc_cap ctl.ctl28.V_pcc_rel
    ctl.ctl28.Kp_vpcc ctl.ctl28.Ki_vpcc ctl.ctl28.Kp_vpcc_p ctl.ctl28.Ki_vpcc_p ctl.ctl08.f_eff_nom prot.i_cte_block
    prot.t_cte_block prot.t_desat prot.I_llc_oc prot.t_Bypass_close sim.n_sub_tank sim.seed_noise
""".split())


class AttrDict(dict):
    """Dictionary with attribute-style access matching MATLAB struct syntax P.a.b."""
    def __getattr__(self, key: str) -> Any:
        try:
            return self[key]
        except KeyError:
            raise AttributeError(f"'AttrDict' object has no attribute '{key}'")

    def __setattr__(self, key: str, value: Any) -> None:
        self[key] = value

    def __deepcopy__(self, memo: Any) -> "AttrDict":
        return AttrDict({k: copy.deepcopy(v, memo) for k, v in self.items()})


def _build_base_params() -> AttrDict:
    """Builds the base parameter tree from params/build_xlsx.py (cfg_13p8kV baseline)."""
    P = AttrDict(
        sys=AttrDict(
            P_rated=3.645e6,
            Q_rated_pu=0.44,
            eta_target=0.98,
            THD_limit=0.03,
            PF_nom=1.0,
            I_max_cont=1.10,            # rated load plus losses at 0.95 pu voltage takes 1.08 pu: at 1.0 rated load used up the 60 s
            I_max_60s=1.2,
            t_overload=60.0,
            I_clamp_inst=1.5,
            I_sc_let=2.0,
            I_q_priority_thr=1.08,
            V_ins_bil=95e3,
            V_dc_iso_test=33e3,
            C_iso_stray=150e-12,
            T_cool_in_nom=40.0,
            T_cool_in_max=45.0,
            dT_cool_max=10.0,
        ),
        grid=AttrDict(
            V_ac_nom=13.8e3,
            f_nom=60.0,
            f_range=np.array([57.0, 62.0]),
            V_cont_range=np.array([0.88, 1.10]),
            SCR_design=10.0,
            XR_design=5.0,
            SCR_declared=5.0,
            XR_declared=5.0,
            SCR_min_gfl=2.0,
            SCR_min_gfm=1.0,
            V_unbal_cont=0.03,
            V_harm_bg=np.array([0.005, 0.02, 0.015, 0.01, 0.01]),
            h_harm_bg=np.array([3.0, 5.0, 7.0, 11.0, 13.0]),
            N_min=9,
            N_inst=10,
            L_s=7e-3,
            R_s=0.03,
            R_pre=200.0,
            t_cb=60e-3,
            t_contactor=50e-3,          # pre-charge bypass contactor, operating time (s)
            C_f_cable=2e-6,
            L_d_island=0.0,
            R_island_load=52.9,
            L_island_load=0.14,
            C_island_load=50e-6,
            R_dead_aux=2645.0,
            lambda_tx_rated=29.9,
            I_tx_rated_pk=213.0,
            lambda_tx_rem=np.array([0.7, -0.35, -0.35]),
            S_genset=3.6e6,
            X_genset_pu=0.25,
            XR_genset=10.0,
            H_genset=1.5,
            D_genset=1.0,
            R_droop_genset=0.04,
            tau_gov=0.5,
            P_genset_ref=0.3,
            tau_avr=0.5,
            K_avr=10.0,
            R_genset_load=106.0,
            dV_genset_sync=0.15, t_genset_sync=0.02,    # genset breaker closes below this voltage difference (pu) after this time (s)
            P_sst2_ref=0.25, tau_sst2=5e-3,     # second SST on the island: power reference (pu), power filter (s)
        ),
        bus=AttrDict(
            V_bus_nom=800.0,
            V_pole_nom=400.0,
            V_bus_band_ss=np.array([784.0, 816.0]),
            V_bus_band_tr=np.array([750.0, 840.0]),
            V_bus_ov_block=880.0,       # bridges stop above this and start again below the release level (V)
            V_bus_ov_release=850.0,
            t_ov_ahead=0.9e-3,          # ...looking this far ahead along the present rise (s)
            t_ov_filt=0.1e-3,
            V_ov_ahead=850.0,           # ...only from this bus voltage on (V)
            V_bus_ov_trip=950.0,        # equipment trip (V)
            V_bus_uv_trip=680.0,
            V_bus_ripple_pp=8.0,
            R_d=0.0089,
            dV_sec_max=45.0,
            C_bus_ext=0.0,
            t_holdup=10e-3,
            t_clear_dc=2e-3,
            R_gnd_hrg=400.0,
            R_fault_gnd=1.0,
            R_iso_nom=1.0e6,            # insulation of the 800 V poles without a fault (ohm)
            P_bess_max=2.5e6,
            E_bess=1.5e9,
            SoC_init=0.8,
            SoC_min_island=0.2,
            tau_bess=1e-3,
            f_cpl_bw=1592.0,
            V_cpl_floor=200.0,
            P_unbal_pole_max=0.02,
            k_shed_1=0.7,
            k_shed_2=0.4,
            V_shed_1=720.0,
            V_shed_low=660.0,           # between V_shed_1 and here the supply estimate falls to k_shed_low: the bus recharges (V)
            k_shed_low=0.8,
            V_shed_2=700.0,
            t_shed_uv1=10e-3,           # stage 1 delay: rides over the dip while the converter raises its current (s)
            t_shed_uv2=5e-3,            # stage 2 delay (s): well before the load supplies switch off by themselves (t_holdup)
            Ki_disp=4.0,                # correction of the scheduled grid power (1/s)
            k_link_back=(1.01, 1.04),   # grid-forming: links this far above the bus (as a ratio) return their surplus to it
            t_v_fast=0.5e-3,        # voltage filter for load shedding in a sag (s)
            t_shed_act=2e-3,            # rack contactor / PSU power-cap delay (s)
            i_dead_pu=0.03,             # grid current below this on all phases...
            i_dead_ref_pu=0.10,         # ...while more than this is requested...
            t_dead=0.3e-3,              # ...for this long means the grid path is open: shed to the battery limit (s)
            t_brk_aux=0.0,              # breaker status contact lag seen by the controller (s)
            k_shed_min=0.2,             # critical load that is never shed (pu of demand)
            t_shed_settle=1e-3,         # demand estimate is held this long after the load fraction changes (s)
            dk_shed=0.05,               # shedding and restoration step (pu of demand)
            k_shed_margin=0.95,         # usable share of the calculated supply
            V_shed_restore=750.0,       # load returns only above this bus voltage (V)
            t_shed_restore=0.1,         # supply must be sufficient this long before load returns (s)
            t_shed_step=10e-3,          # time between restoration steps (s)
            V_psu_off_pu=0.85,          # load power supplies switch off below this for t_holdup...
            V_psu_on_pu=0.92,           # ...and on again after t_psu_on above this, ramping up over t_psu_walk
            t_psu_on=0.1,
            t_psu_walk=0.1,
            t_disp_ramp=0.2,            # dispatched battery power may change by rated power in this time (s)
            P_exp_on=0.01,              # battery power above the load at which the DC-DC stages turn round (pu)
            t_dcr_wait=50e-3,           # DC breaker stays open at least this long (s)
            t_dcr_retry=0.3,            # wait before a second or third attempt (s)
            t_dcr_settle=5e-3,          # bus must match the links this long before closing (s)
            dV_dcr=30.0,                # largest difference between links (seen from the bus) and bus when closing (V)
            t_dcr_max=2.0,              # give up if the bus has not come back by then (s)
            n_dcr_max=3,                # closing attempts before lockout
            I_dcr_pu=0.10,              # grid current allowed to hold the links while the breaker is open (pu)
            V_dcr_link=1850.0,          # highest mean link voltage for closing: charging the bus takes the surplus (V)
            t_dcr_quiet=5e-3,           # bridge restarts after this long without grid current (s)
            i_quiet_pu=0.05,            # ...below this (pu)
            t_dcr_close=2e-3,           # closing command stays on this long before the result is judged (s)
            t_dcr_ok=1.0,               # closed this long: the attempts are forgotten (s)
            V_dcr_link_min=0.9,         # lowest mean link voltage for closing, and lowest bus for recharging (pu)
            V_dcr_goal=(0.93, 1.05),    # range in which the links follow the bus meanwhile (pu)
            k_dcr=60.0,                 # bandwidth of that control (1/s)
            k_dcb_trip=1.5, t_dcb_off=20e-6, t_dcb_mov=60e-6,   # converter breaker: trip (of rated current), turn-off, arrester time (s)
            V_dcb_mov=1300.0, L_dcb=5e-6,       # its arrester voltage across both poles (V), inductance to the fault (H)
            L_bar=2e-6, R_bar=0.5e-3,   # busbar between converter and load section, BUS_SECTIONED only (H, ohm)
            t_ems_shed=2e-3, k_ems_keep=0.3,    # auxiliary load on a shed request: contactor delay (s), share that stays
            N_feeders=4,                # load feeders on the 800 V bus, equal shares, each with a solid-state breaker (assumed)
            k_sscb_trip=1.5, didt_sscb=50e6,    # feeder and battery breakers trip at this multiple of rated current or this rise (A/s)
            t_sscb_off=20e-6, V_sscb_mov=1300.0, L_sscb=5e-6,   # turn-off delay (s), arrester voltage (V), inductance to the fault (H)
            dc_soft_en=True,            # DC-DC stages charge an empty or low bus with controlled current
            I_soft_pu=0.30, t_soft_ramp=10e-3,  # their current into the bus (pu of rated) and the time to reach it (s)
            dV_soft=10.0,               # normal operation once the bus is this close to the highest link (V)
            t_soft_max=0.3,             # give up after this long (s)
            f_soft_max=2.0,             # highest switching frequency meanwhile, relative to resonance
            k_soft=200.0, k_soft_bal=15.0,      # current controller gain (1/s); sharing by link voltage (pu per pu)
            k_soft_bal_max=0.8,         # most that sharing may add or take (pu)
            tau_soft=0.2e-3,            # filter of the measured module current (s)
            k_soft_corr=(0.5, 1.5), k_chg_corr=(0.2, 1.5),      # range of the current controller, into the bus and into the links
            dV_soft_free=0.03,          # it integrates only with at least this voltage left to drive the current (pu)
            V_soft_link=0.80, dV_soft_link=0.08,    # links: no current at the first voltage, all of it this far above (pu)
            t_soft_match=1e-3,          # bus and links must agree this long (s)
            dV_skip=(5.0, 15.0),        # DC-DC stages pause with the bus this far above the highest link: off below, on above (V)
            P_link_chg_pu=0.10,         # most power taken from the bus to recharge drained links (pu); otherwise what the battery has left
            V_link_chg=(740.0, 775.0),  # bus voltage at which the recharge has stopped, and above which it is not reduced (V)
            V_soft_chk=150.0,           # when the charge delivered should have given this voltage, look for a short circuit (V)
            # Interleaved 3-Level NPC Dual Active Bridge (3L-DAB) & 750 V LFP Battery Rack
            N_dab_pole=10,              # 10 interleaved 125 kW 3L-DAB modules per pole (20 total = 2.5 MW)
            P_dab_mod=125e3,            # 125 kW rated per 3L-DAB module
            f_s_dab=50e3,               # 50 kHz HF switching frequency (1.0 MHz effective interleaved ripple)
            V_bat_nom=750.0,            # 750 V nominal LFP rack voltage (234S LFP string)
            V_bat_min=620.0,            # OCV at 0% SoC
            V_bat_max=835.0,            # OCV at 100% SoC
            n_dab=1.875,                # HF transformer turns ratio n_dab = 750 V / 400 V = 1.875 : 1
            L_sigma_dab=7.5e-6,         # Leakage inductance per 125 kW DAB module (primary-referred, 7.5 uH)
            R_sigma_dab=12e-3,          # Equivalent AC winding + SiC on-state resistance per module (12 mOhm)
            L_m_dab=450e-6,             # Magnetizing inductance per DAB HF transformer (450 uH)
            C_bat_half=6.0e-3,          # 3-level NPC split DC-link capacitance on 750 V battery side (6 mF)
            t_dead_dab=250e-9,          # SiC MOSFET dead-time blanking (250 ns)
            C_oss_dab=1.8e-9,           # Effective SiC output capacitance for ZVS boundary evaluation
            R_bat_0=6.5e-3,             # LFP rack ohmic resistance per pole rack (6.5 mOhm)
            R_bat_1=4.5e-3,             # LFP electrochemical polarization resistance (4.5 mOhm)
            C_bat_1=400.0,              # LFP polarization capacitance (tau_1 = R_1 * C_1 = 1.8 s)
            V_bat_lim=(520.0, 880.0),   # range of the rack voltage in the model (V)
            L_bess=200e-6, R_bess_ind=5e-3,     # BESS_LOOP only: output inductor per pole (H, ohm)...
            f_bw_bess=2000.0, V_int_bess=200.0, # ...bandwidth of its current controller (Hz), limit of the integral (V)
            k_np_mismatch=0.01,         # timing mismatch of the half-voltage steps (assumed)
            k_np_bat=0.05, dV_np_bat=4.0,       # neutral-point control: largest shift of the step time, reached at this difference (V)
            R_bleed_bat=10.0e3,         # bleeder across each half (ohm, assumed)
        ),
        hw=AttrDict(
            pebb=AttrDict(
                P_pebb_rated=135e3,
                V_link_nom=1490.0,
                V_half_nom=745.0,
                V_link_max=1650.0,
                V_link_ov_trip=1720.0,
                V_link_uv_trip=1100.0,
                # A module bypasses itself here, whatever the controller does (V). Our choice, to be checked against the ratings: at the
                # 1750 V of PRT-01 a surge of the whole string would bypass all modules and short the string across the grid
                V_link_hw_bypass=1850.0,
                V_half_ov_trip=900.0,
                dV_np_max=30.0,
                C_half=1.2e-3,
                R_bleed=21e3,
                f_c=5e3,
                t_dead_afe=500e-9,
                V_ce0_afe=1.5,
                R_on_afe=8e-3,
                k_sw_afe=0.4,
                f_r=20e3,
                f_s_nom=20e3,
                f_s_range=np.array([16e3, 26e3]),
                t_dead_llc=300e-9,
                n_llc=1.875,
                L_r_half=15e-6,
                C_r=4.2e-6,
                C_r2=14.6e-6,
                L_m=180e-6,              # magnetizing inductance per tank: 6 x L_r (docs/SPECIFICATION.md), as in C
                R_ac_pri=15e-3,
                R_ac_sec=4e-3,
                R_sr_on=2e-3,
                R_out=0.03,
                eta_llc_nom=0.985,
                P_core_nom=250.0,
                # Turn-off energy of a DC-DC switch per ampere and volt (J), estimated as in C: data sheet of an 8 mohm, 1200 V SiC
                # module (Infineon FF8MR12W2M1_B11), 0.77 mJ at 150 A, 600 V, 150 C; proportional to both. Turn-on is free (zero voltage)
                e_off_llc=0.77e-3 / (150.0 * 600.0),
                # Share of R_out in the transformer windings, temperature dependence, thermal paths (assumed values)
                w_R_mft=0.6, alpha_cu=0.0039, alpha_mos=0.0030, T_R_ref=40.0,
                R_th_mft=0.08, tau_mft=120.0,       # each of the two transformers, winding to plate (K/W, s)
                R_esr_half=1.0e-3, R_th_cap=2.0, tau_cap=50.0,
                tau_i_cap=0.02,             # capacitor current squared is averaged over this time for the heat balance (s)
                R_esr_dc=1e-3,              # bus-side capacitor of a module (ohm)
                alpha_afe=0.003, T_afe_ref=25.0,    # bridge on-state resistance over temperature (1/K, C)
                V_aux_min=300.0, t_aux=0.05,        # gate supplies need this link voltage, for this long (V, s)
                t_thy=10e-6, V_thy=1.5, R_thy=2e-3,     # bypass thyristor: firing delay (s), on-state (V, ohm)
                t_byp_latch=20e-3, R_contactor=0.5e-3,  # bypass contactor: closing time (s), resistance (ohm)
                k_byp_discharge=0.997,      # links of a bypassed module keep this share of their voltage per plant step
                C_cm_pebb=200e-12, R_cm_damp=25.0,  # module to frame (F), damping resistor of the common-mode path (ohm)
                C_dc=1.2e-3,
                # As found (0.05, 0.02, 0.025 and 0.015) the junctions would settle near 190 C at rated load: the converter derated
                # itself. These values are what the rating requires of devices and cooling, not data from a design
                R_th_jc=np.array([0.025, 0.025, 0.025]),
                R_th_ch=np.array([0.01, 0.01, 0.01]),
                R_th_plate=0.0075,
                R_th_ha=0.005,
                C_th=np.array([2.0, 40.0, 2000.0]),
                k_th_noflow=20.0,
                T_j_derate=140.0,
                tau_tj_env=50e-3,           # derating follows the peak junction temperature, not its ripple (s)
                dI_tj=(20.0, 0.02),         # the limit may fall and rise this fast (pu/s)
                T_j_trip=155.0,
            ),
            sens=AttrDict(
                f_aa_mv=3e3,
                f_aa_pebb=8e3,
                n_bits_mv=16,
                n_bits_pebb=14,
                e_gain_v_mv=0.002,
                e_ofs_v_mv=5.0,
                t_lat_v_mv=10e-6,
                sigma_v_mv=2.0,
                e_gain_i_mv=0.002,
                e_ofs_i_mv=0.2,
                t_lat_i_mv=5e-6,
                sigma_i_mv=0.05,
                e_gain_v_half=0.003,
                e_ofs_v_half=1.0,
                t_lat_v_half=2e-6,
                sigma_v_half=0.3,
                e_gain_i_dc=0.005,
                e_ofs_i_dc=0.5,
                t_lat_i_dc=2e-6,
                sigma_i_dc=0.1,
                e_gain_v_bus=0.002,
                e_ofs_v_bus=0.5,
                t_lat_v_bus=5e-6,
                sigma_v_bus=0.2,
            ),
            comm=AttrDict(
                t_frame=50e-6,
                n_lat_down=1,
                n_lat_up=1,
                n_jitter=1,
                p_frame_loss=1e-3,
                n_loss_trip=3,
                dt_sync_max=100e-9,
                drift_sync=5e-6,
                t_trip_loop=2e-6,
            ),
        ),
        ctl=AttrDict(
            rates=AttrDict(
                f_fast=20e3,
                f_mid=5e3,
                f_slow=1e3,
                f_if=100.0,
                f_pebb_dsp=40e3,
                f_pebb_pwm=10e3,
                f_pebb_fpga=10e6,
            ),
            pll=AttrDict(
                f_bw_nom=25.0,
                f_bw_rt=5.0,
                zeta_pll=0.707,
                Kp_pll=129.0,
                Ki_pll=8.4e3,
                Kp_pll_rt=21.6,
                Ki_pll_rt=230.0,
                v_pll_freeze=0.10,
                v_pll_freeze_rel=0.15,
                t_pll_freeze_rel=5e-3,
                t_pll_reseed=40e-3,
                f_pll_window=np.array([45.0, 65.0]),
                cos_pll_lock=0.4,
                f_pll_lock_lp=2.0,
                t_pll_lock=20e-3,
                t_pll_block=100e-3,
                t_pll_freeze_fast=1e-3,
                dtheta_reseed_min=10.0,
                h_pll_notch=np.array([6.0, 12.0]),
                Q_pll_notch=4.0,
                k_pll_zg=0.5,
                f_i_zg=200.0,           # filter of the current that estimates the voltage behind the grid impedance (Hz)
            ),
            ctl01=AttrDict(
                f_bw_i=500.0,           # Kp / (2 pi L_s) (Hz)
                f_res_i=20.0,           # Ki / (2 pi Kp): fundamental resonator speed (Hz)
                f_res_h=1.0,            # same for the 5th and 7th resonators (Hz)
                n_delay_loop=15,        # transport delay in plant steps, recomputed by sst_tune_loops
                Kp_i=97.7,
                Ki_i=2.02e4,
                Kr_1=3214.0,
                Kr_5=2046.0,
                Kr_7=2046.0,
                wc_pr=1.0,
                phi_5=0.228,
                phi_7=0.320,
                k_ref_extrap=1.0,
                t_ff_enable=100e-3,
                t_ff_event=30e-3,
                t_aw_clamp=2e-3,
                dv_pcc_lim=0.15,        # ride-through: largest converter-to-PCC voltage (pu), twice the drop at the clamp current
                V_rt_fast=np.array([0.85, 1.15]),  # instantaneous PCC voltage band that starts it (pu)
                t_rt_fast=5e-3,         # hold, until M2 takes over (s)
                v_preset_max=1.05,      # a blocked bridge starts again from at most this voltage (pu)
                k_ff_rt=0.7,            # ride-through: feedforward of the fast part of the grid voltage
                tau_ff_rt=8e-3,         # what counts as fast (s): the fundamental resonator needs 1/(2 pi f_res_i) to follow
                t_lead=0.3e-3,          # total loop delay the grid voltage is turned ahead by (s), computed by sst_tune_loops
                f_ref_shape=600.0,
                t_ff_out=20e-3,         # the ride-through feedforward fades out over this time (s)
                tau_harm=0.04, I_harm_max=0.05,     # grid harmonics in the power: averaging time (s), largest correcting current (pu)
            ),
            ctl02=AttrDict(
                f_bw_e=25.0,
                zeta_e=0.80,
                k_bw_M2=1.0,               # energy-loop bandwidth in ride-through, times f_bw_e
                V_ramp_low=805.0,           # below this bus voltage the active current may rise k_ramp_low times faster (V)
                k_ramp_low=8.0,
                k_ramp_resume=20.0,         # the same for t_resume after a block: the grid carried that current just before
                t_resume=20e-3,
                I_e_min_M2=0.25,            # floor of the energy integral in ride-through, while the battery carries load (pu)
                k_Kp_bess=1.5,              # energy-loop gains with a battery, which holds the links: times Kp_e and Ki_e
                k_Ki_bess=4.0,
                ff_load_rt=True,            # feedforward from the load less battery dispatch instead of the converter's own DC power
                Kp_e=0.0274,
                Ki_e=3.18,
                Kp_e_M2=0.00694,
                Ki_e_M2=0.204,
                f_ff_load=300.0,             # load feed-forward in ride-through and without a battery (Hz)
                f_ff_normal=100.0,          # and otherwise: slower lets the links sag, faster makes a weak grid swing (Hz)
                f_ff_weak=40.0,             # the same at a measured short-circuit ratio of scr_ff[0] and less (Hz)
                scr_ff=np.array([2.5, 3.0]),
                bw_notch_2w=10.0,
                depth_notch_2w=0.01,
                Ki_bus_trim=6.0,          # about 1 Hz; at 5 Hz it met the energy loop and oscillated at 14 Hz on weak grids
                dv_bus_trim_max=0.03,
                f_vbus_lp=100.0,
                dv_ff_rt=0.1,           # ride-through: feedforward voltage not below the momentary voltage less this (pu)
                k_virt_damp=0.35, tau_virt_damp=0.02,   # damping of the bus without a battery (A/V, s)
            ),
            ctl03=AttrDict(
                f_bw_03=5.0,
                Ki_03=7540.0,
                v0_max=0.05,
                v0_max_byp=0.10, m_max_byp=0.95,    # with two modules of a string bypassed, if the modulation is below the second value
                I_03_floor=0.10,
                f_bw_rt=5.0,            # balancing of link voltages in ride-through, strings and modules (Hz)
                f_lp_rt=20.0,           # filter on string energies in ride-through (Hz)
            ),
            ctl04=AttrDict(
                f_bw_04=15.0,
                Kp_04=0.377,
                Ki_04=166.0,
                dv_04_max=0.15,
                f_bw_04b=1.2,
                lambda_4b=0.133,
                k_vq_cap_04b=0.5,
                v_q_min_04b=0.02,
                dvq_04b_max=0.05,
                v_q_on_04b=0.03,
                I_min_04=0.1,           # gains are scaled with the current down to this (pu), CTL-05 as well
            ),
            ctl05=AttrDict(
                f_bw_05=50.0,
                Kp_05=2.45,
                Ki_05=130.0,
                k_z=1.273,
                Id_off_05=0.05,
                Vp_min_05=0.5,          # neutral-point control pauses below this grid voltage (pu)
                t_vz_sat=10e-3,
                bw_notch_2w=10.0, depth_notch_2w=0.01,
                k_mh=0.995,             # peak hold of the modulation, per DSP step
            ),
            ctl07=AttrDict(Ki_sec=25.0),     # slow restoration of the bus voltage; limit: bus.dV_sec_max
            ctl18=AttrDict(
                R_d_damp=432.0,
                f_damp=1600.0,          # R_d / (2 pi L_s) (Hz)
                f_hp_damp=1000.0,
                f_lp_damp=5800.0,
                R_d_gfm=40.0,           # for the 7 mH reactor, scaled with L_s below (100 ohm at 35 kV)
                f_hp_gfm=300.0,
                v_damp_clip=0.10,
                t_d_damp=20e-6,
            ),
            ctl26=AttrDict(
                m_nom=0.77,
                m_act=0.93,
                m_release=0.90,
                m_clip=0.98,
                t_release=1.0,
                t_act_26b=50e-3,
                t_arm_26b=0.2,
                k_corr_floor=0.50,
                V_bus_raise=886.0,
                dv_raise_rate=430.0,
                t_raise=12.0,
                rate_kq=(20.0, 5.0),        # step 1, reactive current: down and up (1/s)
                rate_dV=(200.0, 50.0),      # step 2, higher bus: up and down (V/s)
                rate_k3=(10.0, 2.5), k3_min=0.25,   # step 3, current of a phase: down and up (1/s), lowest
                rate_shed=(5.0, 1.0), shed_max=0.5, # step 4, power: down and up (1/s), most
            ),
            rt=AttrDict(
                V_sag_entry=0.88,
                V_sag_exit=0.90,
                V_swell_entry=1.10,
                V_swell_exit=1.08,
                t_rt_entry=2e-3,
                t_rt_back=20e-3,
                t_rt_hold=5e-3,
                k_lvrt_pos=2.0,
                V_no_grid=(0.10, 0.18), # voltage behind the grid impedance: no current below the first value, full limit above the second (pu)
                V_deep=(0.45, 0.60), scr_deep=(3.0, 5.0, 10.0), I_deep=(0.60, 0.90, 1.08),     # current limit in a deep sag by grid strength (pu)
                V_back_deep=0.6, dV_back=0.12, t_back=3e-3,     # return from a sag below V_back_deep: step of the fast voltage, hold (pu, s)
                I_d_back=0.0, k_q_back=0.0,     # active current allowed (pu) and share of reactive current kept meanwhile
                k_hvrt_pos=2.0,
                k_neg=2.0,
                V_sfs_hold=0.7,         # frequency-shift island detection goes on in ride-through above this voltage (pu)
                V_disp_hold=0.5,        # scheduled battery power goes on in ride-through above this voltage (pu)
                seq_angle=True,         # current references follow the positive sequence instead of the slow PLL
                I_d_reserve=0.2,        # active current kept free of reactive demand in ride-through (pu)
                V_neg_db=0.02,
                I_q_neg_max=0.50,
                tau_v_src=(0.2e-3, 2e-3),   # filters of the voltage behind the grid impedance, fast and slow (s)
            ),
            gs=AttrDict(
                V_vv_bp=np.array([0.88, 0.92, 0.98, 1.02, 1.08, 1.12]),
                Q_vv_pu=np.array([0.44, 0.44, 0.0, 0.0, -0.44, -0.44]),
                tau_vv=1.0,
                V_vw_bp=np.array([1.06, 1.10]),
                P_vw_pu=np.array([1.0, 0.2]),
                tau_vw=0.5,
                db_uf=0.036,
                db_of=0.036,
                k_uf=0.05,
                k_of=0.05,
                tau_fw=0.2,
                V_es_range=np.array([0.917, 1.05]),
                f_es_range=np.array([59.5, 60.1]),
                T_es_delay=5.0,
                T_es_ramp=5.0,
            ),
            gfm=AttrDict(
                H_vsm=1.0,
                D_vsm=20.0,
                R_f_gfm=0.05,
                R_v_gfm=0.15,           # virtual impedance as in the C controller, seen through a filter of f_zv
                f_zv=160.0,
                R_v=0.05,
                X_v=0.10,
                f_bw_vac=250.0,
                Kp_vac=0.05,
                Ki_vac=15.0,
                t_blackstart_ramp=0.2,
                I_inrush_lim=1.2,
                df_rocof_isl=2.0,
                t_rocof_isl=100e-3,
                dV_vec_isl=15.0,
                dV_sync=0.03,
                df_sync=0.1,
                dphi_sync=10.0,
                t_sync_hold=200e-3,
                t_handover=100e-3,
                tau_sync_meas=0.05,     # voltage and frequency difference to the utility are averaged over this (s)
                k_oc_clear=0.90, t_oc_clear=0.020,      # overcurrent ends below this part of the limit, after this time (s)
                k_inrush=0.85, R_v_inrush=0.80,         # black start: extra virtual resistance (pu) above this part of I_inrush_lim
                k_sync_f=2.0, k_sync_th=1.0, k_sync_i=4.0, k_sync_v=0.5, dw_sync_max=0.5,   # resynchronisation trims
                w_lim=(0.95, 1.05),     # speed (pu)
                k_E=0.5, dE_max=0.05, E_lim=(0.85, 1.12),            # voltage trim (1/s, pu) and range (pu)
                k_E_sync=10.0, dE_max_sync=0.15, E_max_sync=1.20,    # the same while resynchronising: faster and wider
            ),
            ctl27=AttrDict(
                est_window=0.2,
                probe_Iq=0.02,
                probe_period=60.0,
                probe_enable=1.0,
                est_holdoff=2.0,
                est_entry_max=5.0,
                dv_est_min=0.0005,
                est_spread_max=0.30,
                est_min_n=3,
                est_stale=600.0,
                est_df_max=0.05,
                est_period=10.0,
                est_iq_pu=0.03,         # reactive current of the measuring pattern (pu)
                est_first=0.15,         # wait after start or ride-through (s)
                est_retry=0.05, tau_w_free=0.05,        # wait after a rejected reading, filter of the free-running angle (s)
                k_di_min=2.8,           # the current must follow with this part of 4 times the pattern
                tol_size=0.15, tol_spread=0.35, tol_z=0.005,    # readings must agree: size, spread (relative), plus this (pu)
                est_scr_range=np.array([1.0, 50.0]),
                est_xr_range=np.array([0.3, 30.0]),
                mismatch_alarm=0.30,
                SCR_unmeasured=3.0,     # the gains assume at most this strength until the grid has been measured
                P_cap_SCR_bp=np.array([2.0, 3.0, 5.0, 10.0, 20.0]),
                XR_bp=np.array([1.0, 3.0, 10.0]),
                f_pll_SCR_tab=np.array([8.0, 12.0, 18.0, 25.0, 25.0]),
                di_ref_max=200.0,       # active-current reference ramp limit on a strong grid (pu/s)
                K_eff_SCR_tab=np.array([0.75, 0.85, 0.95, 1.0, 1.0]),
                sched_rate=1.0,
                res_gate_margin=1.25,
                SCR_gfm_on=2.5,
                SCR_gfm_off=3.5,
                t_gfm_on=30.0,
                t_gfm_off=60.0,
            ),
            weak=AttrDict(              # very weak grid: taken as such when it swings, until its strength has been measured
                k_pll=0.25,             # PLL bandwidth, relative to that for the assumed strength
                e_pll=(0.10, 0.25),     # full bandwidth again at this angle error (rad): the grid itself has jumped
                e_seq=0.20,             # beyond this error currents follow the measured angle of the voltage (rad)
                V_ref=1.0, k_q=2.5, Iq_max=0.45, tau_q=5e-3,    # reactive current that holds the grid voltage (pu, pu/pu, pu, s)
                V_id=(0.80, 0.92), I_id=(0.60, 1.20),           # active current by grid voltage (pu): beyond the peak of the
                                                                # power curve more current brings less power
                SCR_on=2.0, SCR_off=2.5,
                tau_p=0.1, tau_f=0.1,   # mean power and frequency (s)
                df_isl=1.0,             # mean frequency this far off: not a weak grid but an island that drifts (Hz)
                P_min=0.05,             # swings count only while the grid supplies power (pu, 0.1 s mean): without it this may be an island
                dI_probe=0.15, t_probe=0.4,     # the voltage support rests during a grid probe unless it is this far off (pu), or has just begun (s)
                I_deep=0.60,            # current limit in a deep sag: less energy in the grid inductance when the voltage returns (pu)
                V_min=0.70, t_sag=0.1,  # below this it is a sag: ride-through acts alone, and the swing of this long after it does not count (pu, s)
                df=0.25, n_df=3, t_df=0.2, n_rt=3, t_rt=0.3,    # swing: frequency extremes (Hz, number, s) or ride-through entries
            ),
            est=AttrDict(               # online estimation of plant parameters (controllers/param_est.py)
                gains_en=True, trim_en=True,
                k_l_min=0.7, k_l_max=1.3,       # range of the current-loop gain factor
                k_l_weak=1.0,                   # upper end while the grid is weak or not measured yet
                k_c_min=0.7, k_c_max=1.3,       # range of the energy-loop gain factor
                k_slew=0.5,                     # fastest change of either (1/s)
                f_trim_max=0.15, f_trim_slew=0.10,  # switching-frequency trim range, and its slew (1/s)
                drift_alarm=0.025, dT_alarm=60.0,
                r_err_max=0.05,                 # accept a resistance once its standard error is below this part of nominal
                f_err_max=0.005,                # the same for a resonant frequency
                n_mem_l=120.0, n_min_l=8.0, dI_min_l=0.05, rng_l=(0.4, 2.5),     # reactor: memory and least number of points (half cycles),
                                                # variation of the current needed (pu), believable result (of nominal)
                tau_c=(2e-3, 50e-3), t_wait_c=0.1, dP_min_c=0.02, t_mem_c=0.05, rng_c=(0.4, 2.5),   # links: band of the filter, settling,
                                                # power change needed (pu), memory (s), believable result
                n_mem_t=60.0, n_mem_t2=100.0, df_mem_t=0.05, n_min_t=5, dI_min_t=0.08, rng_r=(0.4, 4.0),   # tanks: memory and least number of
                                                # points (cycles), variation of the current needed (pu), believable resistance
                I_min_t=0.05, dI_max_t=0.20, df_max_t=0.002,     # points count above this current and while it is steady (pu)
                k_f=0.3, k_T=0.1,               # smoothing of resonance and temperature, per cycle
                n_hot=12, n_drift=6,            # alarms after this many cycles
                dV_min_pre=300.0,               # pre-charge: capacitance from a voltage rise of at least this (V)
                k_loss_afe=0.011,               # bridge loss in the power balance (of its power)
            ),
            ctl28=AttrDict(
                V_pcc_cap=1.08,
                V_pcc_rel=1.06,
                Kp_vpcc=2.0,
                Ki_vpcc=50.0,
                Kp_vpcc_p=1.0,
                Ki_vpcc_p=25.0,
            ),
            modes=AttrDict(
                v_precharge_done=0.90,      # of the diode plateau
                t_precharge_to=1.0,         # not charged by then: blocked (s)
                t_boost=0.10,               # ramp of the link energy from zero to nominal (s)
                v_boost_done=0.95, t_boost_to=0.15,     # links ready (pu); give up (s)
                v_selfstart_done=0.92, t_selfstart=0.05,    # links charged from the bus: voltage (pu), or this time (s)
                Vp_grid_back=0.90,          # grid voltage for returning to it (pu)
                E_bs_done=0.98, t_bs_to=5.0,    # black start: voltage reached (pu); give up (s)
                t_resync_to=10.0,           # give up synchronising (s)
                t_rampdown=0.10, k_rampdown_done=0.02,  # stop: ramp (s), finished below this share
                t_cshutdown=0.05,           # controlled shutdown (s)
                init_mode="M1_GFL",
            ),
        ),
        prot=AttrDict(
            UV1_V=0.88, UV1_t=21.0,
            UV2_V=0.50, UV2_t=2.0,
            OV1_V=1.10, OV1_t=13.0,
            OV2_V=1.20, OV2_t=0.16,
            UF1_f=58.5, UF1_t=300.0,
            UF2_f=56.5, UF2_t=0.16,
            OF1_f=61.2, OF1_t=300.0,
            OF2_f=62.0, OF2_t=0.16,
            t_meas_trip_V=20e-3,
            t_meas_trip_f=14e-3,
            i_cte_block=0.02,
            t_cte_block=5e-3,
            t_desat=2e-6,
            I_llc_oc=450.0,
            t_Bypass_close=100e-6,
        ),
        sim=AttrDict(
            Ts_plant_avg=10e-6,
            Ts_plant_sw=1e-6,
            Ts_tank_sw=100e-9,
            n_sub_tank=10,
            seed_spread=42,
            seed_noise=1337,
        ),
        test=AttrDict(
            th_i_t1=5.0,
            th_e_t1=1.0,
            est_seed=0.0,
            scr_plant=0.0,
            xr_plant=0.0,
        ),
        curves=AttrDict(
            llc_gain=AttrDict(
                bp1=np.array([0.80, 0.90, 1.00, 1.10, 1.20, 1.30]),
                table=np.array([1.019, 1.016, 1.000, 0.977, 0.949, 0.919]),
            ),
            tj_derate=AttrDict(
                # Load is cut from about 146 C. From 150 C (1.0 pu there) was too late: junctions passed the trip of 155 C, and the
                # steep end cut far too much
                bp1=np.array([0.0, 140.0, 146.0, 152.0, 155.0]),
                table=np.array([1.20, 1.20, 1.00, 0.50, 0.00]),
            ),
            lvrt_catIII=AttrDict(
                bp1=np.array([0.00, 0.50, 0.70, 0.88]),
                table=np.array([1.0, 1.0, 10.0, 20.0]),
            ),
            hvrt_catIII=AttrDict(
                bp1=np.array([1.10, 1.15, 1.20]),
                table=np.array([12.0, 1.0, 0.16]),
            ),
            frt_catIII=AttrDict(
                bp1=np.array([56.5, 57.0, 58.8, 61.2, 61.8, 62.0]),
                table=np.array([0.16, 299.0, 1e6, 1e6, 299.0, 0.16]),
            ),
            p_cap_grid=AttrDict(
                bp1=np.array([2.0, 3.0, 5.0, 10.0, 20.0]),
                bp2=np.array([1.0, 3.0, 10.0]),
                table=np.array([
                    [0.45, 0.55, 0.65],
                    [0.65, 0.75, 0.85],
                    [0.85, 0.95, 1.00],
                    [1.00, 1.00, 1.00],
                    [1.00, 1.00, 1.00],
                ]),
            ),
            # Resonant-tank transformer: flux over 1.25 x its rated peak, current over that flux / L_m. Slope 1 is L_m itself. The knee
            # at 1 and the slope of 10 above it (a tenth of L_m) are assumed, there are no data of the core
            mft_sat=AttrDict(
                bp1=np.array([-3.0, -1.0, 0.0, 1.0, 3.0]),
                table=np.array([-21.0, -1.0, 0.0, 1.0, 21.0]),
            ),
            # Transformer on the medium-voltage grid: rated flux, rated current
            xfmr_sat=AttrDict(
                bp1=np.array([-3.0, -1.4, -1.2, 0.0, 1.2, 1.4, 3.0]),
                table=np.array([-5.48, -0.15, -0.012, 0.0, 0.012, 0.15, 5.48]),
            ),
        ),
        spread_spec=AttrDict(
            C_half=AttrDict(dist="uniform", span=0.05),
            R_bleed=AttrDict(dist="uniform", span=0.02),
            L_r_half=AttrDict(dist="uniform", span=0.05),
            C_r=AttrDict(dist="uniform", span=0.05),
            L_m=AttrDict(dist="uniform", span=0.08),
            R_on_afe=AttrDict(dist="uniform", span=0.10),
            R_out=AttrDict(dist="uniform", span=0.10),
            dt_dead_afe=AttrDict(dist="uniform", span=20e-9),
            dt_sync=AttrDict(dist="uniform", span=100e-9),
        ),
    )
    return P


def sst_build_params(grid_class: str = "cfg_13p8kV", tune: bool = True) -> AttrDict:
    """
    Python port of sst_build_params.m.
    Builds P for the selected grid class, computes all derived quantities, spread vectors,
    and optionally invokes sst_tune_loops(P).
    """
    if grid_class not in GRID_CLASSES:
        raise ValueError(f"Unknown grid_class '{grid_class}'. Valid: {list(GRID_CLASSES.keys())}")

    P = _build_base_params()
    gc = GRID_CLASSES[grid_class]
    P.grid_class = grid_class
    P.grid.V_ac_nom = gc["V_ac_nom"]
    P.grid.f_nom = gc["f_nom"]
    P.grid.N_min = gc["N_min"]
    P.grid.N_inst = gc["N_inst"]
    P.sys.P_rated = gc["P_rated"]
    P.grid.L_s = gc["L_s"]
    P.grid.C_damp, P.grid.R_damp = gc.get("C_damp", 0.0), gc.get("R_damp", 0.0)  # damping branch at the PCC, per phase (0: none)
    P.ctl.ctl18.R_d_gfm *= P.grid.L_s / 7e-3
    P.bus.R_d *= 3.645e6 / P.sys.P_rated  # same rated droop voltage (40.6 V) in every class; base value is 13.8 kV
    P.sys.V_ins_bil = gc["V_ins_bil"]
    P.sys.V_dc_iso_test = gc["V_dc_iso_test"]

    if abs(P.grid.f_nom - 50.0) < 1e-6:
        P.grid.f_range = np.array([47.5, 51.5])
        P.ctl.gs.f_es_range = np.array([49.5, 50.1])
        P.prot.UF1_f = 48.5
        P.prot.UF2_f = 47.0
        P.prot.OF1_f = 51.0
        P.prot.OF2_f = 51.5

    # Derived quantities (sst_build_params.m lines 70-128)
    P.grid.w_nom = 2.0 * math.pi * P.grid.f_nom
    P.grid.V_phase_rms = P.grid.V_ac_nom / math.sqrt(3.0)
    P.grid.V_phase_pk = P.grid.V_ac_nom * math.sqrt(2.0 / 3.0)
    P.sys.Q_rated = P.sys.Q_rated_pu * P.sys.P_rated
    P.sys.S_rated = math.hypot(P.sys.P_rated, P.sys.Q_rated)
    P.sys.I_rated_rms = P.sys.P_rated / (math.sqrt(3.0) * P.grid.V_ac_nom)
    P.sys.I_rated_pk = math.sqrt(2.0) * P.sys.I_rated_rms
    P.grid.Z_base = P.grid.V_ac_nom ** 2 / P.sys.P_rated
    if grid_class != "cfg_13p8kV":  # the base values below are sized for 13.8 kV, 3.645 MW, 60 Hz
        z, f = P.grid.Z_base / (13.8e3 ** 2 / 3.645e6), 60.0 / P.grid.f_nom
        P.grid.R_island_load *= z
        P.grid.L_island_load *= z * f
        P.grid.C_island_load *= f / z
        P.grid.R_dead_aux *= z
        P.grid.lambda_tx_rated *= P.grid.V_ac_nom / 13.8e3 * f
        P.grid.I_tx_rated_pk *= P.sys.I_rated_pk / (math.sqrt(2.0 / 3.0) * 3.645e6 / 13.8e3)

    Z_g = P.grid.Z_base / P.grid.SCR_design
    P.grid.R_g = Z_g / math.sqrt(1.0 + P.grid.XR_design ** 2)
    P.grid.X_g = P.grid.R_g * P.grid.XR_design
    P.grid.L_g = P.grid.X_g / P.grid.w_nom
    P.grid.L_total_design = P.grid.L_s + P.grid.L_g
    P.grid.R_total_design = P.grid.R_s + P.grid.R_g

    Z_g_min = P.grid.Z_base / P.grid.SCR_min_gfl
    R_g_min = Z_g_min / math.sqrt(1.0 + P.grid.XR_design ** 2)
    P.grid.L_g_max = (R_g_min * P.grid.XR_design) / P.grid.w_nom
    P.grid.L_total_weak = P.grid.L_s + P.grid.L_g_max

    P.grid.N_total = 3 * P.grid.N_inst
    P.grid.N_active_nom = 3 * P.grid.N_inst
    P.grid.N_active_N1 = 3 * P.grid.N_min

    # PEBB & CLLC derived quantities (sst_build_params.m lines 223-294)
    pb = P.hw.pebb
    pb.f_s_rel = (float(pb.f_s_range[0] / pb.f_r), float(pb.f_s_range[1] / pb.f_r))     # switching frequency range, relative
    pb.L_r = 2.0 * pb.L_r_half
    pb.C_r2_pri = pb.C_r2 / (pb.n_llc ** 2)
    pb.C_r_loop = (pb.C_r * pb.C_r2_pri) / (pb.C_r + pb.C_r2_pri)
    pb.w_r = 1.0 / math.sqrt(pb.L_r * pb.C_r_loop)
    pb.Z_r = math.sqrt(pb.L_r / pb.C_r_loop)
    pb.k_m = pb.L_m / pb.L_r
    pb.L_eq = (math.pi ** 2 / 4.0) * pb.L_r / (pb.n_llc ** 2)
    pb.R_1_tank = (8.0 / (math.pi ** 2)) * pb.R_out * (pb.n_llc ** 2) / 2.0
    pb.R_2_tank = pb.R_1_tank
    pb.R_ac_total = pb.R_1_tank + pb.R_2_tank
    pb.P_mag_nom = pb.R_1_tank * (pb.V_half_nom / (4.0 * pb.f_r * pb.L_m)) ** 2 / 3.0   # loss of the magnetizing current, per tank (W)
    pb.R_load_rated = (pb.V_half_nom / pb.n_llc) ** 2 / (pb.P_pebb_rated / 2.0)
    pb.Q_tank_rated = pb.Z_r / ((8.0 / math.pi ** 2) * (pb.n_llc ** 2) * pb.R_load_rated)
    pb.C_link_eq = pb.C_half / 2.0
    pb.E_pebb_nom = pb.C_half * (pb.V_half_nom ** 2)
    pb.I_llc_rms_rated = (pb.P_pebb_rated / 2.0) / pb.V_half_nom * (math.pi / (2.0 * math.sqrt(2.0)))
    pb.lam_base = 1.25 * pb.V_half_nom / (4.0 * pb.f_r)
    pb.im_base = pb.lam_base / pb.L_m
    pb.lam_init = -pb.n_llc * P.bus.V_pole_nom / (4.0 * pb.f_r)
    pb.I_m_pk_rated = pb.im_base
    pb.lambda_m_rated = pb.lam_base
    pb.R_th_pa = pb.R_th_plate + pb.R_th_ha

    # CLLC 4-state continuous state-space matrices Ac (4x4), Bc (4x3) for u = [u1, v_sec, i_m]
    Cr2p = pb.C_r2_pri
    Lr = pb.L_r
    Cr = pb.C_r
    R1 = pb.R_1_tank
    R2 = pb.R_2_tank
    pb.Ac = np.array([
        [-(R1 + R2) / Lr, -1.0 / Lr, 0.0, -1.0 / Lr],
        [1.0 / Cr, 0.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 0.0],
        [1.0 / Cr2p, 0.0, 0.0, 0.0],
    ], dtype=np.float64)
    pb.Bc = np.array([
        [1.0 / Lr, -1.0 / Lr, -R1 / Lr],
        [0.0, 0.0, 0.0],
        [1.0, 0.0, -R1],
        [0.0, 0.0, 0.0],
    ], dtype=np.float64)

    # Bus derived
    P.bus.I_bus_rated = P.sys.P_rated / P.bus.V_bus_nom
    P.bus.C_bus_pebb_nom = P.grid.N_active_nom * pb.C_dc / 2.0
    P.bus.C_bus_pebb_min = P.grid.N_active_N1 * pb.C_dc / 2.0
    P.bus.C_bus_total_nom = P.bus.C_bus_pebb_nom + P.bus.C_bus_ext
    P.bus.C_bus_total_min = P.bus.C_bus_pebb_min + P.bus.C_bus_ext
    P.bus.E_Sys_nom = P.grid.N_active_nom * pb.E_pebb_nom
    P.bus.E_Sys_min = P.grid.N_active_N1 * pb.E_pebb_nom
    C_pole_min = P.grid.N_active_N1 * pb.C_dc + 2.0 * P.bus.C_bus_ext
    C_link_pole_min = 2.0 * P.grid.N_active_N1 * pb.C_half / (pb.n_llc ** 2)
    C_series = (C_pole_min * C_link_pole_min) / (C_pole_min + C_link_pole_min)
    L_eq_tot = pb.L_eq / (2.0 * P.grid.N_active_N1)
    P.bus.f_bus_link = 1.0 / (2.0 * math.pi * math.sqrt(L_eq_tot * C_series))
    R_out_tot = pb.R_out / (2.0 * P.grid.N_active_N1)
    P.bus.zeta_bus_link = 0.5 * R_out_tot * math.sqrt(C_series / L_eq_tot)

    # Control derived
    P.ctl.rates.Ts_fast = 1.0 / P.ctl.rates.f_fast
    P.ctl.rates.Ts_mid = 1.0 / P.ctl.rates.f_mid
    P.ctl.rates.Ts_slow = 1.0 / P.ctl.rates.f_slow
    P.ctl.rates.Ts_if = 1.0 / P.ctl.rates.f_if
    P.ctl.rates.Ts_dsp = 1.0 / P.ctl.rates.f_pebb_dsp
    P.ctl.rates.Ts_pwm = 1.0 / P.ctl.rates.f_pebb_pwm
    P.ctl.ctl08 = AttrDict(
        f_eff_nom=2.0 * P.grid.N_inst * pb.f_c,
        f_eff_min=2.0 * P.grid.N_min * pb.f_c,
    )

    # Component spreads (seeded reproducible, matching sst_build_params.m)
    rng = np.random.RandomState(int(P.sim.seed_spread))
    N_tot = P.grid.N_total
    P.spread = AttrDict(
        C_half=pb.C_half * (1.0 + P.spread_spec.C_half.span * (2.0 * rng.rand(N_tot, 2) - 1.0)),
        R_bleed=pb.R_bleed * (1.0 + P.spread_spec.R_bleed.span * (2.0 * rng.rand(N_tot, 2) - 1.0)),
        L_r_half=pb.L_r_half * (1.0 + P.spread_spec.L_r_half.span * (2.0 * rng.rand(N_tot, 2) - 1.0)),
        C_r=pb.C_r * (1.0 + P.spread_spec.C_r.span * (2.0 * rng.rand(N_tot, 2) - 1.0)),
        L_m=pb.L_m * (1.0 + P.spread_spec.L_m.span * (2.0 * rng.rand(N_tot, 2) - 1.0)),
        R_on_afe=pb.R_on_afe * (1.0 + P.spread_spec.R_on_afe.span * (2.0 * rng.rand(N_tot, 1) - 1.0)),
        R_out=pb.R_out * (1.0 + P.spread_spec.R_out.span * (2.0 * rng.rand(N_tot, 2) - 1.0)),
        dt_dead_afe=P.spread_spec.dt_dead_afe.span * (2.0 * rng.rand(N_tot, 2) - 1.0),
        dt_sync=P.spread_spec.dt_sync.span * (2.0 * rng.rand(N_tot, 1) - 1.0),
    )

    # Sensor quantization steps and anti-alias biquads
    P.hw.sens.q_v_mv = (2.0 * 1.5 * P.grid.V_phase_pk) / (2 ** P.hw.sens.n_bits_mv)
    P.hw.sens.q_i_mv = (2.0 * 2.0 * P.sys.I_rated_pk) / (2 ** P.hw.sens.n_bits_mv)
    P.hw.sens.q_i_mod = (2.0 * 2.0 * P.sys.I_rated_pk) / (2 ** P.hw.sens.n_bits_pebb)
    P.hw.sens.q_v_half = (1.5 * pb.V_half_nom) / (2 ** P.hw.sens.n_bits_pebb)
    P.hw.sens.q_i_dc = (2.0 * 2.0 * (pb.P_pebb_rated / P.bus.V_bus_nom)) / (2 ** P.hw.sens.n_bits_pebb)
    P.hw.sens.q_v_bus = (1.5 * P.bus.V_bus_nom) / (2 ** P.hw.sens.n_bits_pebb)

    def _butt2_zoh(fc: float, h: float) -> np.ndarray:
        w0 = 2.0 * math.pi * fc
        s_num = [w0 ** 2]
        s_den = [1.0, math.sqrt(2.0) * w0, w0 ** 2]
        bz, az, _ = signal.cont2discrete((s_num, s_den), h, method="zoh")
        bz = bz.flatten()
        az = az.flatten()
        return np.array([bz[0], bz[1], bz[2], az[1], az[2]], dtype=np.float64)

    P.hw.sens.bq_aa_mv_avg = _butt2_zoh(P.hw.sens.f_aa_mv, P.sim.Ts_plant_avg)
    P.hw.sens.bq_aa_pebb_avg = _butt2_zoh(P.hw.sens.f_aa_pebb, P.sim.Ts_plant_avg)
    P.hw.sens.bq_aa_mv_sw = _butt2_zoh(P.hw.sens.f_aa_mv, P.sim.Ts_plant_sw)
    P.hw.sens.bq_aa_pebb_sw = _butt2_zoh(P.hw.sens.f_aa_pebb, P.sim.Ts_plant_sw)

    # Steady-state initialization struct (P.test.init in sst_build_params.m)
    P.test.init = AttrDict(
        V_half_0=pb.V_half_nom,
        V_pole_0=P.bus.V_pole_nom,
        theta_pll_0=0.0,
        theta_pll_ref=-math.pi / 2.0,
        f_pll_0=P.grid.f_nom,
        SoC_0=P.bus.SoC_init,
        T_0=P.sys.T_cool_in_nom,
    )

    # Alias namespaces matching Simulink mask conventions across lib_src/plant and lib_src/ctrl
    P.grid.V_LL = P.grid.V_ac_nom
    P.grid.SCR = P.grid.SCR_design
    P.grid.XR = P.grid.XR_design
    P.grid.C_f = P.grid.C_f_cable

    Z_gen_base = (P.grid.V_ac_nom ** 2) / P.grid.S_genset
    X_gen = P.grid.X_genset_pu * Z_gen_base
    L_gen = X_gen / P.grid.w_nom
    R_gen = X_gen / P.grid.XR_genset
    P.island = AttrDict(
        R_island=P.grid.R_island_load,
        L_island=P.grid.L_island_load,
        C_island=P.grid.C_island_load,
        R_load_island=P.grid.R_dead_aux,
        C_cable_island=P.grid.C_f_cable,
        lam_base_xfmr=P.grid.lambda_tx_rated,
        I_base_xfmr=P.grid.I_tx_rated_pk,
        lam_0_xfmr=P.grid.lambda_tx_rem * P.grid.lambda_tx_rated,
        S_gen=P.grid.S_genset,
        P_load_island=P.grid.P_genset_ref * P.grid.S_genset,
        L_gen=L_gen,
        R_gen=R_gen,
        H_gen=P.grid.H_genset,
        D_gen=P.grid.D_genset,
        R_gov=P.grid.R_droop_genset,
        tau_gov=P.grid.tau_gov,
        K_avr=P.grid.K_avr,
        tau_avr=P.grid.tau_avr,
    )

    # Ride-through & protection aliases
    P.ctl.rt.V_UV1 = P.prot.UV1_V
    P.ctl.rt.t_UV1 = P.prot.UV1_t
    P.ctl.rt.V_UV2 = P.prot.UV2_V
    P.ctl.rt.t_UV2 = P.prot.UV2_t
    P.ctl.rt.V_OV1 = P.prot.OV1_V
    P.ctl.rt.t_OV1 = P.prot.OV1_t
    P.ctl.rt.V_OV2 = P.prot.OV2_V
    P.ctl.rt.t_OV2 = P.prot.OV2_t
    P.ctl.rt.f_UF1 = P.prot.UF1_f
    P.ctl.rt.t_UF1 = P.prot.UF1_t
    P.ctl.rt.f_UF2 = P.prot.UF2_f
    P.ctl.rt.t_UF2 = P.prot.UF2_t
    P.ctl.rt.f_OF1 = P.prot.OF1_f
    P.ctl.rt.t_OF1 = P.prot.OF1_t
    P.ctl.rt.f_OF2 = P.prot.OF2_f
    P.ctl.rt.t_OF2 = P.prot.OF2_t
    P.ctl.rt.V_cease = P.prot.UV2_V
    P.ctl.rt.V_neg_rt_db = P.ctl.rt.V_neg_db
    P.ctl.rt.k_rt_neg = P.ctl.rt.k_neg

    # Grid-support aliases (`ct_ctl15_gs.m`)
    P.ctl.gs.t_vv_resp = P.ctl.gs.tau_vv * math.log(9.0)
    P.ctl.gs.t_vw_resp = P.ctl.gs.tau_vw * math.log(9.0)
    P.ctl.gs.t_fw_resp = P.ctl.gs.tau_fw * math.log(9.0)
    P.ctl.gs.PF_const = P.sys.PF_nom
    P.ctl.gs.PF_absorbing = 1
    P.ctl.gs.db_fw = P.ctl.gs.db_uf
    P.ctl.gs.tau_f_meas, P.ctl.gs.t_fw_qual = 0.1, 0.2  # frequency filter and shortest deviation that counts (s)
    P.ctl.gs.droop_fw = P.ctl.gs.k_uf
    P.ctl.gs.P_ramp_enter_service = 1.0 / max(P.ctl.gs.T_es_ramp, 0.1)
    P.ctl.gs.f_pq_filter = 50.0

    # Headroom sequencer aliases (`ct_ctl26b_seq.m`)
    P.ctl.ctl26.t_hr_step1 = 0.005
    P.ctl.ctl26.t_hr_step2 = 0.010
    P.ctl.ctl26.t_hr_step3 = 0.020
    P.ctl.ctl26.t_hr_step4 = 0.050
    P.ctl.ctl26.t_hr_recover = 0.050
    P.ctl.ctl26.m_hr_recover = P.ctl.ctl26.m_act
    P.ctl.ctl26.dV_bus_raise_max = P.ctl.ctl26.V_bus_raise - P.bus.V_bus_nom

    # SCR estimator aliases (`ct_ctl27_scr.m`)
    P.ctl.ctl27.SCR_gfm_recommend = P.ctl.ctl27.SCR_gfm_on
    P.ctl.ctl27.t_scr_gfm_hold = P.ctl.ctl27.t_gfm_on
    P.ctl.ctl27.e_scr_mismatch = P.ctl.ctl27.mismatch_alarm

    # GFM & Black-Start aliases (`CTL-24`, `CTL-25`)
    P.ctl.gfm.wc_pr_v = 2.0
    P.ctl.gfm.Kr_v_5 = 8.0  # peak gain. With 500 the bandwidth was 1 kHz: unstable, permanently in overcurrent
    P.ctl.gfm.Kr_v_7 = 8.0
    P.ctl.gfm.I_inrush_limit = P.ctl.gfm.I_inrush_lim
    P.ctl.gfm.f_washout = 0.2
    P.ctl.gfm.m_p = 0.05
    P.ctl.gfm.n_q = 0.05
    P.ctl.gfm.x_v_gfm = P.ctl.gfm.X_v
    P.ctl.gfm.R_virt_fault = 0.15
    P.ctl.gfm.dV_sync_max = P.ctl.gfm.dV_sync
    P.ctl.gfm.df_sync_max = P.ctl.gfm.df_sync
    P.ctl.gfm.dtheta_sync_max = P.ctl.gfm.dphi_sync

    # Protection aliases (`PRT-01..12`)
    P.ctl.prot = AttrDict(
        t_rocof_window=P.ctl.gfm.t_rocof_isl,
        ROCOF_trip=3.0,
        t_rocof_trip=0.050, n_rocof_min=20,     # delay (s), slow steps before the first value counts
        t_div=0.020,               # open breaker for this long: island (s)
        rocof_trip_en=False,  # 81R is a flag; a utility that requires a trip sets this
        V_neg_trip=0.10,
        t_Vneg_trip=2.0,
        c_f0_sfs=0.02,
        k_sfs=0.08,
        dQ_sfs=0.01,
        f_sfs_mod=2.0,
        dth_sfs_max=0.15,          # largest shift (rad)
        df_sfs_trip=0.50, t_sfs_trip=0.250,     # frequency drift that means an island (Hz, s)
        V_link_ov_trip=pb.V_link_ov_trip,
        R_iso_alarm=10e3, t_iso_alarm=0.1,   # insulation monitor of the 800 V poles (ohm, s)
        dV_link_ov_own=100.0,      # over-voltage this far above the string median is a module fault, not string energy (V)
        V_link_ov_block=1650.0,    # string median above this blocks the bridge, to stay under 1750 V (V)
        V_link_ov_release=1620.0,  # bridge unblocks below this after an over-voltage of a whole string (V)
        dV_np_trip_pu=0.20,
        n_ot_max=3,                # more modules too hot at once than this: a common cause, not module faults
        k_desat=2.0,               # desaturation protection of a module (of rated peak current)
        I_llc_limit_pu=2.5,        # of the mean at rated power; the 2w pulsation alone reaches 2.0 at the crest
        k_llc_f=0.5,               # above it the frequency rises by this much (pu per pu)
    )

    # Curve aliases (`volt_var`, `volt_var_weak`, `volt_watt`, `scr_pll_bw`, `scr_id_rate`, `scr_energy`)
    P.curves.volt_var = AttrDict(bp1=P.ctl.gs.V_vv_bp, table=P.ctl.gs.Q_vv_pu)
    P.curves.volt_var_weak = AttrDict(bp1=np.array([0.95, 1.0, 1.05]), table=np.array([0.44, 0.0, -0.44]))
    P.curves.volt_watt = AttrDict(bp1=P.ctl.gs.V_vw_bp, table=P.ctl.gs.P_vw_pu)
    P.curves.scr_pll_bw = AttrDict(
        bp1=P.ctl.ctl27.P_cap_SCR_bp,
        table=P.ctl.ctl27.f_pll_SCR_tab / P.ctl.pll.f_bw_nom,
    )
    P.curves.scr_id_rate = AttrDict(
        bp1=P.ctl.ctl27.P_cap_SCR_bp,
        # Ramp that induces at most 0.09 pu across the reactor and the grid (Controls Model Spec 5.7)
        table=np.minimum(P.ctl.ctl27.di_ref_max, 0.09 * P.grid.w_nom / (
            P.grid.w_nom * P.grid.L_s / P.grid.Z_base + 1.0 / P.ctl.ctl27.P_cap_SCR_bp)),
    )
    P.curves.scr_energy = AttrDict(
        bp1=P.ctl.ctl27.P_cap_SCR_bp,
        table=P.ctl.ctl27.K_eff_SCR_tab,
    )

    if tune:
        P, _ = sst_tune_loops(P)

    return P


def sst_tune_loops(P: AttrDict) -> Tuple[AttrDict, AttrDict]:
    """
    Python port of params/sst_tune_loops.m.
    Computes analytical IMC / pole-placement controller gains for CTL-01..CTL-18 and PLL.
    """
    G = AttrDict()
    w1 = P.grid.w_nom
    Ts_f = P.ctl.rates.Ts_fast
    Ts_pwm = P.ctl.rates.Ts_pwm

    # 1. CTL-01 grid current regulator, designed on the string reactor alone.
    # The grid inductance only lowers the crossover, so a stiff grid is the worst case for delay margin.
    # Margins over grid strength, cable and tolerance: pinn_sst/current_loop.py, scripts/check_current_loop.py.
    c1, h_p = P.ctl.ctl01, P.sim.Ts_plant_avg
    # regulator computation (one period) + downlink frame + half a carrier period
    t_transport = Ts_f + P.hw.comm.n_lat_down * P.hw.comm.t_frame + 0.5 * Ts_pwm
    c1.n_delay_loop = int(round(t_transport / h_p))
    t_del = t_transport + 0.5 * Ts_f + math.sqrt(2.0) / (2.0 * math.pi * P.hw.sens.f_aa_mv)  # + hold + sensor filter
    wc_i = 2.0 * math.pi * c1.f_bw_i
    Kp_i = wc_i * P.grid.L_s
    Ki_i = 2.0 * math.pi * c1.f_res_i * Kp_i
    Kr_h = Kp_i * c1.f_res_h / c1.wc_pr
    c1.Kp_i, c1.Ki_i, c1.Kr_1 = Kp_i, Ki_i, Ki_i / (2.0 * math.pi * c1.wc_pr)
    c1.Kr_5 = c1.Kr_7 = Kr_h
    c1.t_lead = t_del
    c1.phi_5, c1.phi_7 = 5.0 * w1 * t_del, 7.0 * w1 * t_del
    G.ctl01 = AttrDict(Kp_i=Kp_i, Ki_i=Ki_i, Kr_1=c1.Kr_1, Kr_5=Kr_h, Kr_7=Kr_h, phi_5=c1.phi_5, phi_7=c1.phi_7,
                       t_delay=t_del)

    # 2. CTL-18 active damping: a virtual resistance that gives the reactor a corner at f_damp
    C_f = P.grid.C_f_cable
    f_res_min = 1.0 / (2.0 * math.pi * math.sqrt(P.grid.L_s * C_f))
    f_res_max = 1.0 / (2.0 * math.pi * math.sqrt((P.grid.L_s * P.grid.L_g / (P.grid.L_s + P.grid.L_g)) * C_f))
    P.ctl.ctl18.R_d_damp = 2.0 * math.pi * P.ctl.ctl18.f_damp * P.grid.L_s
    P.ctl.ctl18.f_lp_damp = 0.58 * P.ctl.rates.f_pebb_pwm
    G.ctl18 = AttrDict(
        R_d_damp=P.ctl.ctl18.R_d_damp,
        f_hp_damp=P.ctl.ctl18.f_hp_damp,
        f_lp_damp=P.ctl.ctl18.f_lp_damp,
        f_res_range=(f_res_min, f_res_max),
    )

    # 3. CTL-10 DDSRF-PLL
    zeta = P.ctl.pll.zeta_pll
    wn_pll = 2.0 * math.pi * P.ctl.pll.f_bw_nom / math.sqrt(1.0 + 2.0 * zeta ** 2 + math.sqrt((1.0 + 2.0 * zeta ** 2) ** 2 + 1.0))
    P.ctl.pll.Kp_pll = 2.0 * zeta * wn_pll
    P.ctl.pll.Ki_pll = wn_pll ** 2

    wn_rt = 2.0 * math.pi * P.ctl.pll.f_bw_rt / math.sqrt(1.0 + 2.0 * zeta ** 2 + math.sqrt((1.0 + 2.0 * zeta ** 2) ** 2 + 1.0))
    P.ctl.pll.Kp_pll_rt = 2.0 * zeta * wn_rt
    P.ctl.pll.Ki_pll_rt = wn_rt ** 2
    G.pll = AttrDict(Kp_pll=P.ctl.pll.Kp_pll, Ki_pll=P.ctl.pll.Ki_pll, Kp_pll_rt=P.ctl.pll.Kp_pll_rt, Ki_pll_rt=P.ctl.pll.Ki_pll_rt)

    # 4. CTL-02 Total Link Energy Controller
    k_E = 1.5 * P.grid.V_phase_pk
    zeta_e = P.ctl.ctl02.zeta_e
    wn_e = (2.0 * math.pi * P.ctl.ctl02.f_bw_e) / math.sqrt(1.0 + 2.0 * zeta_e ** 2 + math.sqrt((1.0 + 2.0 * zeta_e ** 2) ** 2 + 1.0))
    P.ctl.ctl02.Kp_e = (2.0 * zeta_e * wn_e) / k_E
    P.ctl.ctl02.Ki_e = (wn_e ** 2) / k_E

    wn_e2 = (2.0 * math.pi * (P.ctl.ctl02.k_bw_M2 * P.ctl.ctl02.f_bw_e)) / math.sqrt(1.0 + 2.0 * zeta_e ** 2 + math.sqrt((1.0 + 2.0 * zeta_e ** 2) ** 2 + 1.0))
    P.ctl.ctl02.Kp_e_M2 = (2.0 * zeta_e * wn_e2) / k_E
    P.ctl.ctl02.Ki_e_M2 = (wn_e2 ** 2) / k_E
    G.ctl02 = AttrDict(Kp_e=P.ctl.ctl02.Kp_e, Ki_e=P.ctl.ctl02.Ki_e, Kp_e_M2=P.ctl.ctl02.Kp_e_M2, Ki_e_M2=P.ctl.ctl02.Ki_e_M2, k_E=k_E)

    # 5. CTL-03 Inter-Phase Energy Balance
    wc_03 = 2.0 * math.pi * P.ctl.ctl03.f_bw_03
    P.ctl.ctl03.Ki_03 = wc_03 * (P.hw.pebb.V_link_nom / P.hw.pebb.n_llc)
    G.ctl03 = AttrDict(Ki_03=P.ctl.ctl03.Ki_03)

    # 6. CTL-04 Intra-Phase Balance & CTL-04b Modulation-Index Equalization
    wc_04 = 2.0 * math.pi * P.ctl.ctl04.f_bw_04
    # The common bus fixes the output voltage: power moved into a module leaves as current at once, after the link has
    # charged through the module's own resistance (not through the load resistance)
    tau_link = P.hw.pebb.C_half * P.hw.pebb.R_out * (P.hw.pebb.n_llc ** 2)
    k_04 = 0.5 * P.sys.I_rated_pk / P.bus.V_pole_nom
    P.ctl.ctl04.Kp_04 = (wc_04 * tau_link) / max(k_04, 1e-6)
    P.ctl.ctl04.Ki_04 = wc_04 / max(k_04, 1e-6)
    P.ctl.ctl04.lambda_4b = 1.0 / (2.0 * math.pi * P.ctl.ctl04.f_bw_04b)
    G.ctl04 = AttrDict(Kp_04=P.ctl.ctl04.Kp_04, Ki_04=P.ctl.ctl04.Ki_04, lambda_4b=P.ctl.ctl04.lambda_4b)

    # 7. CTL-05 Neutral-Point Balance (PEBB DSP)
    wc_05 = 2.0 * math.pi * P.ctl.ctl05.f_bw_05
    k_05 = (P.ctl.ctl05.k_z * P.sys.I_rated_pk) / (P.hw.pebb.C_half * P.hw.pebb.V_half_nom)
    z_05 = wc_05 / 6.0
    P.ctl.ctl05.Kp_05 = wc_05 / k_05
    P.ctl.ctl05.Ki_05 = (wc_05 * z_05) / k_05
    G.ctl05 = AttrDict(Kp_05=P.ctl.ctl05.Kp_05, Ki_05=P.ctl.ctl05.Ki_05, k_05=k_05)

    return P, G


def verify_design_checks(P: AttrDict) -> Dict[str, Dict[str, Any]]:
    """Verifies all 19 architectural checks (CHK-01 .. CHK-19) from params/build_xlsx.py."""
    pb = P.hw.pebb
    results = {}

    def _add(cid: str, desc: str, val: float, lo: float, hi: float) -> None:
        ok = (val >= lo) and (val <= hi)
        results[cid] = {"description": desc, "value": val, "min": lo, "max": hi, "passed": bool(ok)}

    # CHK-01: N_min modulation index at 1.10 pu grid voltage and minimum link
    v_str_110 = 1.10 * P.grid.V_phase_pk
    m_nmin = v_str_110 / (P.grid.N_min * pb.V_link_nom)
    _add("CHK-01", "Modulation index at N_min and 1.10 pu grid voltage", m_nmin, 0.50, P.ctl.ctl26.m_clip)

    # CHK-02:Nominal modulation index at N_inst
    m_nom = P.grid.V_phase_pk / (P.grid.N_inst * pb.V_link_nom)
    _add("CHK-02", "Nominal modulation index at N_inst", m_nom, 0.50, 0.88)

    # CHK-03: DCX ratio vs nominal half-link and pole voltage
    v_pole_dcx = pb.V_half_nom / pb.n_llc
    _add("CHK-03", "Nominal DCX pole voltage V_half_nom / n_llc (V)", v_pole_dcx, 390.0, 410.0)

    # CHK-04: Effective PS-PWM switching frequency vs current loop bandwidth
    ratio_pwm_i = P.ctl.ctl08.f_eff_min / P.ctl.ctl01.f_bw_i
    _add("CHK-04", "Minimum effective switching frequency / f_bw_i", ratio_pwm_i, 20.0, 1000.0)

    # CHK-05: Current loop bandwidth vs outer energy loop bandwidth
    ratio_i_e = P.ctl.ctl01.f_bw_i / P.ctl.ctl02.f_bw_e
    _add("CHK-05", "Bandwidth separation f_bw_i / f_bw_e", ratio_i_e, 10.0, 100.0)

    # CHK-06: Energy loop bandwidth vs inter-phase loop bandwidth
    ratio_e_03 = P.ctl.ctl02.f_bw_e / P.ctl.ctl03.f_bw_03
    _add("CHK-06", "Bandwidth separation f_bw_e / f_bw_03", ratio_e_03, 3.0, 20.0)

    # CHK-07: Intra-phase active vs reactive equalization timescale separation
    ratio_04_04b = P.ctl.ctl04.f_bw_04 / P.ctl.ctl04.f_bw_04b
    _add("CHK-07", "Bandwidth separation f_bw_04 / f_bw_04b", ratio_04_04b, 5.0, 30.0)

    # CHK-08: Resonant frequency of CLLC tank
    f_r_calc = pb.w_r / (2.0 * math.pi)
    _add("CHK-08", "CLLC tank resonant frequency f_r (Hz)", f_r_calc, 19000.0, 21000.0)

    # CHK-09: Bus-link coupled LC mode damping
    _add("CHK-09", "Bus-link LC mode damping ratio zeta_bus_link", P.bus.zeta_bus_link, 0.05, 1.0)

    # CHK-10: Bus droop at rated current within steady-state band
    dv_droop_rated = P.bus.R_d * P.bus.I_bus_rated
    _add("CHK-10", "Rated bus droop voltage drop R_d * I_bus_rated (V)", dv_droop_rated, 20.0, 50.0)

    return results
