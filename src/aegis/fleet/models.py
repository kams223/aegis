"""Guidance contracts shared between the 10 Hz C2 and an onboard edge.

The definitions live in ``aegis.core.types``; this module re-exports them
for the fleet-facing imports used by controllers and adapters.
"""

from aegis.core.types import GuidancePhase, TerminalPursuitCue

__all__ = ("GuidancePhase", "TerminalPursuitCue")
