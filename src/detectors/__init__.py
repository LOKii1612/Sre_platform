"""Detectors (signals → Finding). Deterministic, millisecond hot path.

Empty in Step 0. The real PVC-pressure detector lands in Step 3 (hardest step).
Detectors produce `contracts.Finding`; they never call the LLM.
"""
