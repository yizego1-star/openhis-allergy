"""Optional attribution, never an authorization or clinical execution context."""
from contextvars import ContextVar

CURRENT_RUN = ContextVar('openhis_observation_run', default=None)
