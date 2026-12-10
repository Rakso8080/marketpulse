"""MarketPulse — a local, evidence-first financial research engine.

The package is deliberately split along one seam: *providers* acquire raw data,
*analysis* derives facts from stored data, and *api* exposes both. Nothing in
``marketpulse.analysis`` performs network I/O, and nothing in ``marketpulse.api``
computes indicators. That keeps the deterministic layer reproducible and the
data layer replaceable.
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
