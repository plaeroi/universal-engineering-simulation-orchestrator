"""Supervised background heartbeat renewal for active run leases."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from ueso.errors import (
    LeaseExpiredError,
    PersistenceError,
    StaleFencingTokenError,
    WorkerUnavailableError,
)

if TYPE_CHECKING:
    from ueso.contracts import LeasePolicy, LeaseToken
    from ueso.persistence import RunStore


class HeartbeatSupervisor:
    """Dedicated bounded thread that renews a RunLease without blocking adapter polling."""

    def __init__(
        self,
        *,
        store: RunStore,
        lease_token: LeaseToken,
        lease_policy: LeasePolicy,
        cancel_event: threading.Event,
        ownership_lost_event: threading.Event,
    ) -> None:
        self._store = store
        self._token = lease_token
        self._policy = lease_policy
        self._cancel_event = cancel_event
        self._ownership_lost_event = ownership_lost_event
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_error_reason: str | None = None
        self.consecutive_failures: int = 0

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"ueso-hb-{self._token.run_id[:12]}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout_seconds: float = 2.0) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout_seconds)

    def _run_loop(self) -> None:
        interval = self._policy.heartbeat_interval_seconds
        while not self._stop_event.wait(timeout=interval):
            try:
                self._store.renew_run_lease(self._token, lease_policy=self._policy)
                self.consecutive_failures = 0
            except (LeaseExpiredError, StaleFencingTokenError, WorkerUnavailableError) as exc:
                self.last_error_reason = str(exc)
                self._ownership_lost_event.set()
                self._cancel_event.set()
                return
            except PersistenceError as exc:
                self.consecutive_failures += 1
                self.last_error_reason = str(exc)
                if self.consecutive_failures > self._policy.max_renewal_failures:
                    self._ownership_lost_event.set()
                    self._cancel_event.set()
                    return
