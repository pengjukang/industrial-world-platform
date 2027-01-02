"""
Section 1.1 & 1.2 Physics Loss Formulations:
1. L_AFE:
   - AC Filter Constraint: || L_s * dI_grid/dt + R_s * I_grid - (V_grid - V_AFE) ||^2
   - NPC Split-Link Constraint: || C_1 * dV_c1/dt - i_c1 ||^2 + || C_2 * dV_c2/dt - i_c2 ||^2
   - Thermal (Foster) Constraint: || Z_th * P_loss(i_grid, m) + T_a - T_j ||^2

2. L_LLC:
   - Resonant Gain Constraint: || V_sec - V_dc * M(f_s) * (1 / n) ||^2
   - ZVS Boundary Constraint: Penalty if magnetizing current I_m fails to discharge C_oss within t_dead.
"""

import math
import torch
import torch.nn as nn
from ..config import PEBBHardwareParams
from ..models.llc_pinn import LLCSurrogatePINN


class AFELoss(nn.Module):
    """
    Composite Physics + Data Loss for the AFE Surrogate PINN (Section 1.1).
    Residuals are normalized by nominal base values so that physics loss < 1e-4
    corresponds to < 1% RMS physical residual across all conservation laws.
    """

    def __init__(self, params: PEBBHardwareParams = PEBBHardwareParams()):
        super().__init__()
        self.params = params
        self.mse = nn.MSELoss()

    def forward(
        self,
        inputs: torch.Tensor,
        preds: torch.Tensor,
        targets: torch.Tensor,
        di_grid_dt: torch.Tensor,
        dvc1_dt: torch.Tensor,
        dvc2_dt: torch.Tensor,
        v_dc: torch.Tensor | None = None,
    ) -> dict[str, torch.Tensor]:
        """
        inputs:  [batch, 6] -> [m_d, m_q, theta_c, v_0, v_grid, t_a]
        preds:   [batch, 4] -> [v_afe, i_grid, i_charge, t_j_afe]
        targets: [batch, 4] -> ground-truth L3 EMT target tensor
        """
        m_d = inputs[:, 0:1]
        m_q = inputs[:, 1:2]
        v_0 = inputs[:, 3:4]
        v_grid = inputs[:, 4:5]
        t_a = inputs[:, 5:6]

        v_afe = preds[:, 0:1]
        i_grid = preds[:, 1:2]
        i_charge = preds[:, 2:3]
        t_j = preds[:, 3:4]

        v_dc_val = (
            torch.full_like(v_grid, self.params.v_dc_nom)
            if v_dc is None
            else v_dc.view_as(v_grid)
        )

        # 1. AC Filter Constraint: || L_s dI_grid/dt + R_s I_grid - (V_grid - V_AFE) ||^2
        ac_residual = (
            self.params.l_s_per_pebb_h * di_grid_dt
            + self.params.r_s_per_pebb_ohm * i_grid
            - (v_grid - v_afe)
        ) / self.params.v_dc_nom
        loss_ac_filter = torch.mean(ac_residual**2)

        # 2. NPC Split-Link Constraint: || C_1 dV_c1/dt - i_c1 ||^2 + || C_2 dV_c2/dt - i_c2 ||^2
        # Zero-sequence injection v_0 redistributes neutral-point current between C_1 and C_2
        delta_i_np = (v_0 / self.params.v_dc_half_nom) * i_grid * 0.25
        i_c1 = i_charge + delta_i_np
        i_c2 = i_charge - delta_i_np
        i_base = 120.0  # Nominal DC link charging current base (A)
        res_c1 = (self.params.c_1_f * dvc1_dt - i_c1) / i_base
        res_c2 = (self.params.c_2_f * dvc2_dt - i_c2) / i_base
        loss_npc_split = 0.5 * (torch.mean(res_c1**2) + torch.mean(res_c2**2))

        # 3. Thermal (Foster) Constraint: || Z_th * P_loss(i_grid, m) + T_a - T_j ||^2
        m_mag = torch.sqrt(m_d**2 + m_q**2 + 1e-8)
        p_cond = 2.0 * self.params.r_dson_afe_ohm * (i_grid**2) * (1.0 + 0.15 * m_mag)
        p_sw = (
            self.params.f_sw_afe_hz
            * self.params.e_sw_afe_j
            * (torch.abs(i_grid) / 150.0)
            * (v_dc_val / self.params.v_dc_nom)
        )
        p_loss = p_cond + p_sw
        thermal_res = (
            self.params.r_th_jc_afe_kw * p_loss + t_a - t_j
        ) / self.params.t_j_max_c
        loss_thermal = torch.mean(thermal_res**2)

        # Normalized Data MSE Loss
        scale = torch.tensor(
            [1200.0, 200.0, 120.0, 175.0], device=preds.device, dtype=preds.dtype
        )
        loss_data = self.mse(preds / scale, targets / scale)

        loss_physics = loss_ac_filter + loss_npc_split + loss_thermal
        loss_total = loss_data + loss_physics

        return {
            "total": loss_total,
            "physics": loss_physics,
            "data": loss_data,
            "ac_filter": loss_ac_filter,
            "npc_split": loss_npc_split,
            "thermal": loss_thermal,
        }


class LLCLoss(nn.Module):
    """
    Composite Physics + Data Loss for the LLC Surrogate PINN (Section 1.2).
    """

    def __init__(
        self,
        llc_model: LLCSurrogatePINN,
        params: PEBBHardwareParams = PEBBHardwareParams(),
    ):
        super().__init__()
        self.llc_model = llc_model
        self.params = params
        self.mse = nn.MSELoss()

    def forward(
        self,
        inputs: torch.Tensor,
        preds: torch.Tensor,
        targets: torch.Tensor,
    ) -> dict[str, torch.Tensor]:
        """
        inputs:  [batch, 4] -> [v_dc, f_s, i_800v, t_dead]
        preds:   [batch, 4] -> [i_discharge, v_sec, i_r, t_j_llc]
        targets: [batch, 4] -> ground-truth L3 EMT target tensor
        """
        v_dc = inputs[:, 0:1]
        f_s = inputs[:, 1:2]
        i_800v = inputs[:, 2:3]
        t_dead = inputs[:, 3:4]

        i_discharge = preds[:, 0:1]
        v_sec = preds[:, 1:2]

        # 1. Resonant Gain Constraint: || V_sec - V_dc * M(f_s) * (1 / n) ||^2
        m_gain = self.llc_model.compute_fha_gain(f_s, i_800v)
        n = self.params.mft_turns_ratio_n
        v_sec_fha = v_dc * m_gain / n
        gain_res = (v_sec - v_sec_fha) / self.params.v_bus_lv_nom
        loss_gain = torch.mean(gain_res**2)

        # Power balance consistency between primary discharge current and secondary load
        i_dis_fha = i_800v * (m_gain / n) / 0.992
        loss_power = torch.mean(((i_discharge - i_dis_fha) / 150.0) ** 2)

        # 2. ZVS Boundary Constraint:
        # Penalty function applied if magnetizing current I_m fails to fully discharge C_oss within t_dead
        i_m_peak = 0.5 * v_dc / (4.0 * self.params.l_m_h * torch.clamp(f_s, min=10_000.0))
        q_avail = i_m_peak * t_dead
        q_oss_req = 2.0 * self.params.c_oss_sic_f * v_dc
        zvs_violation = torch.relu(q_oss_req - q_avail) / (q_oss_req + 1e-9)
        loss_zvs = torch.mean(zvs_violation**2)

        scale = torch.tensor(
            [150.0, 800.0, 180.0, 175.0], device=preds.device, dtype=preds.dtype
        )
        loss_data = self.mse(preds / scale, targets / scale)

        loss_physics = loss_gain + loss_power + loss_zvs
        loss_total = loss_data + loss_physics

        return {
            "total": loss_total,
            "physics": loss_physics,
            "data": loss_data,
            "resonant_gain": loss_gain,
            "power_balance": loss_power,
            "zvs_boundary": loss_zvs,
        }
