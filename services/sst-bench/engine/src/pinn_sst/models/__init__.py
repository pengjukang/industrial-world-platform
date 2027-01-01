"""
Decoupled Physics-Informed Neural Network (PINN) Surrogates for a 135 kW PEBB:
1. AFESurrogatePINN (Grid Synchronization & Rectification)
2. LLCSurrogatePINN (Resonant DCX Pass-Through)
"""

from .afe_pinn import AFESurrogatePINN, inject_pspwm_ripple
from .llc_pinn import LLCSurrogatePINN

__all__ = ["AFESurrogatePINN", "LLCSurrogatePINN", "inject_pspwm_ripple"]
