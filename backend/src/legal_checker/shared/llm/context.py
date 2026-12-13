"""Propagate tenant_id across worker threads during an assessment run without altering C01-C13."""

import threading
from contextlib import contextmanager
from contextvars import ContextVar

_CURRENT_TENANT: ContextVar[str | None] = ContextVar("legal_checker_current_tenant", default=None)
_RUN_TENANTS: dict[str, str] = {}
_LOCK = threading.Lock()


@contextmanager
def tenant_scope(run_id: str | None, tenant_id: str | None):
    """Bind run_id -> tenant_id so pooled worker threads resolve it cleanly."""
    token = _CURRENT_TENANT.set(tenant_id)
    registered = False
    if run_id and tenant_id:
        with _LOCK:
            _RUN_TENANTS[run_id] = tenant_id
            registered = True
    try:
        yield
    finally:
        _CURRENT_TENANT.reset(token)
        if registered and run_id:
            with _LOCK:
                _RUN_TENANTS.pop(run_id, None)


def get_tenant_for_run(run_id: str | None) -> str | None:
    if run_id:
        with _LOCK:
            found = _RUN_TENANTS.get(run_id)
            if found:
                return found
    return _CURRENT_TENANT.get()
