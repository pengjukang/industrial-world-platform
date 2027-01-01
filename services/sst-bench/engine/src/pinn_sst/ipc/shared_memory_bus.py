"""
Section 3.1 & 3.3: Ultra-Fast Shared Memory Interface for DGX Spark ARM64 Workstation.
Allows compiled C/C++ or Python control firmware (representing production DSPs and FPGAs)
to poll the digital twin model server locally via zero-copy shared memory (`multiprocessing.shared_memory`)
completely divorced from network latency.

4-Step Spec-Driven Development Protocol:
- Step 1: Controller dispatches Modulation Indices (m_d, m_q, v_0) and frequency references (f_s)
          to the shared memory block.
- Step 2: Antigravity 2.x / PyTorch inference engine performs a ~10 us forward pass on the batched tensor.
- Step 3: Topological solver enforces the AC/DC stackup constraints.
- Step 4: Controller reads resulting phase voltages, DC links, and T_j temperatures.
"""

from multiprocessing import shared_memory
import numpy as np
import torch
from ..controllers.dsp_controller import ControllerCommands
from ..engine.isop_stackup import ISOPSystemState


class SharedMemoryHardwareBus:
    """
    Zero-copy POSIX shared memory block mapping [3N] control dispatches and
    telemetry vectors between the controller and the batched PINN inference engine.
    """

    def __init__(self, total_modules: int = 72, name: str = "pinn_sst_isop_shm", create: bool = True):
        self.n3 = total_modules
        self.name = name
        # Layout in float32 elements:
        # Command block: 4 * 3N (m_d, m_q, v_0, f_s)
        # Telemetry block: 4 * 3N (v_afe, v_dc, t_j_afe, t_j_llc) + 4 globals (v_phase_A, B, C, v_bus_800v)
        self.num_floats = 8 * self.n3 + 4
        self.nbytes = self.num_floats * 4

        if create:
            try:
                old = shared_memory.SharedMemory(name=self.name, create=False)
                old.close()
                old.unlink()
            except FileNotFoundError:
                pass
            self.shm = shared_memory.SharedMemory(name=self.name, create=True, size=self.nbytes)
        else:
            self.shm = shared_memory.SharedMemory(name=self.name, create=False)

        self.buffer = np.ndarray((self.num_floats,), dtype=np.float32, buffer=self.shm.buf)
        if create:
            self.buffer.fill(0.0)

    def dispatch_commands(self, cmd: ControllerCommands) -> None:
        """Step 1: Controller dispatches Modulation Indices and frequency references to shared memory."""
        n3 = self.n3
        self.buffer[0:n3] = cmd.m_d_cmd.detach().cpu().numpy()
        self.buffer[n3 : 2 * n3] = cmd.m_q_cmd.detach().cpu().numpy()
        self.buffer[2 * n3 : 3 * n3] = cmd.v_0_cmd.detach().cpu().numpy()
        self.buffer[3 * n3 : 4 * n3] = cmd.f_s_cmd.detach().cpu().numpy()

    def read_commands(self, device: torch.device) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        """Step 2 input: Inference engine reads dispatched references from shared memory."""
        n3 = self.n3
        m_d = torch.from_numpy(self.buffer[0:n3].copy()).to(device)
        m_q = torch.from_numpy(self.buffer[n3 : 2 * n3].copy()).to(device)
        v_0 = torch.from_numpy(self.buffer[2 * n3 : 3 * n3].copy()).to(device)
        f_s = torch.from_numpy(self.buffer[3 * n3 : 4 * n3].copy()).to(device)
        return m_d, m_q, v_0, f_s

    def publish_telemetry(self, state: ISOPSystemState) -> None:
        """Step 3 output: Topological solver writes phase voltages, DC links, and Tj to shared memory."""
        n3 = self.n3
        self.buffer[4 * n3 : 5 * n3] = state.v_afe.detach().cpu().numpy()
        self.buffer[5 * n3 : 6 * n3] = state.v_dc.detach().cpu().numpy()
        self.buffer[6 * n3 : 7 * n3] = state.t_j_afe.detach().cpu().numpy()
        self.buffer[7 * n3 : 8 * n3] = state.t_j_llc.detach().cpu().numpy()
        self.buffer[8 * n3 : 8 * n3 + 3] = state.v_phase_stack.detach().cpu().numpy()
        self.buffer[8 * n3 + 3] = float(state.v_bus_800v.item())

    def read_telemetry(self) -> dict[str, np.ndarray | float]:
        """Step 4: Controller reads resulting phase voltages, DC links, and Tj temperatures."""
        n3 = self.n3
        return {
            "v_afe": self.buffer[4 * n3 : 5 * n3].copy(),
            "v_dc": self.buffer[5 * n3 : 6 * n3].copy(),
            "t_j_afe": self.buffer[6 * n3 : 7 * n3].copy(),
            "t_j_llc": self.buffer[7 * n3 : 8 * n3].copy(),
            "v_phase_stack": self.buffer[8 * n3 : 8 * n3 + 3].copy(),
            "v_bus_800v": float(self.buffer[8 * n3 + 3]),
        }

    def close(self, unlink: bool = True) -> None:
        self.shm.close()
        if unlink:
            try:
                self.shm.unlink()
            except FileNotFoundError:
                pass
