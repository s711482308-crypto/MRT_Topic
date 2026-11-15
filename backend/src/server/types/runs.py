"""Shared run-state groups used by coordination and transports."""

ACTIVE_STATES = frozenset({"starting", "running", "stopping"})
TERMINAL_STATES = frozenset({"completed", "stopped", "failed"})
