"""Installation marker for the Veristack distribution.

The executable and all domain logic live in the ``veristack-unified`` wheel;
this module exists only so the umbrella distribution is a real wheel rather
than a metadata-only artifact.
"""

from __future__ import annotations

__version__ = "1.0.0"

__all__ = ["__version__"]
