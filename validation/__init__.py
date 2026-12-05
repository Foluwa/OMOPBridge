"""OMOPBridge scientific validation framework (research infrastructure, not the core).

Native R is the reference; OMOPBridge runs the same calls in an independent process.
See ADR 0009 and validation/README.md.
"""
from .compare import (EQUIVALENT, EXACT, FAILED, NOT_VALIDATED, SKIPPED, ComparisonResult,
                      Tolerance, compare_outputs, compare_table, overall_status)

__all__ = ["EQUIVALENT", "EXACT", "FAILED", "NOT_VALIDATED", "SKIPPED", "ComparisonResult",
           "Tolerance", "compare_outputs", "compare_table", "overall_status"]
