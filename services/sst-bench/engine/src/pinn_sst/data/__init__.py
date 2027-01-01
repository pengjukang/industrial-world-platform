"""
Latin Hypercube Sampling (LHS) Dataset Generator for Milestone 1 (Isolated PEBB Training).
"""

from .lhs_generator import generate_afe_lhs_dataset, generate_llc_lhs_dataset

__all__ = ["generate_afe_lhs_dataset", "generate_llc_lhs_dataset"]
