"""Typed exception hierarchy for UESO."""

from __future__ import annotations


class UESOError(Exception):
    """Base exception for all UESO errors."""

    def __init__(self, message: str, *, code: str = "UESO_ERROR") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ValidationError(UESOError):
    """Raised when input data, schemas, or specs fail validation."""

    def __init__(self, message: str, *, code: str = "VALIDATION_ERROR") -> None:
        super().__init__(message, code=code)


class SecurityError(UESOError):
    """Raised when a security policy or boundary check is violated."""

    def __init__(self, message: str, *, code: str = "SECURITY_ERROR") -> None:
        super().__init__(message, code=code)


class LifecycleTransitionError(UESOError):
    """Raised when an illegal run state transition is attempted."""

    def __init__(
        self,
        from_status: str,
        to_status: str,
        *,
        message: str | None = None,
    ) -> None:
        msg = message or f"Illegal lifecycle transition: {from_status} -> {to_status}"
        super().__init__(msg, code="ILLEGAL_TRANSITION")
        self.from_status = from_status
        self.to_status = to_status


class ConcurrencyError(UESOError):
    """Raised when execution ownership or concurrency constraints are violated."""

    def __init__(self, message: str, *, code: str = "CONCURRENCY_ERROR") -> None:
        super().__init__(message, code=code)


class OwnershipError(ConcurrencyError):
    """Base error for cross-process lease and fencing violations."""

    def __init__(self, message: str, *, code: str = "OWNERSHIP_CONFLICT") -> None:
        super().__init__(message, code=code)


class OwnershipConflictError(OwnershipError):
    """Raised when another worker holds an active lease for the run."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="OWNERSHIP_CONFLICT")


class LeaseExpiredError(OwnershipError):
    """Raised when an operation references an expired lease."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="LEASE_EXPIRED")


class StaleFencingTokenError(OwnershipError):
    """Raised when a worker attempts a fenced write with a stale fencing epoch or session."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="STALE_FENCING_TOKEN")


class WorkerUnavailableError(UESOError):
    """Raised when a worker session is missing, inactive, or revoked."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="WORKER_UNAVAILABLE")


class RecoveryAmbiguousError(UESOError):
    """Raised when process ownership cannot be safely verified during recovery."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="RECOVERY_AMBIGUOUS")


class IdempotencyConflictError(UESOError):
    """Raised when an idempotency key is reused with conflicting parameters."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="IDEMPOTENCY_CONFLICT")


class MigrationError(UESOError):
    """Raised when SQLite schema migration fails or encounters an unsupported schema."""

    def __init__(self, message: str, *, code: str = "MIGRATION_ERROR") -> None:
        super().__init__(message, code=code)


class RunNotFoundError(UESOError):
    """Raised when a requested run ID does not exist."""

    def __init__(self, run_id: str) -> None:
        super().__init__(f"Run not found: {run_id}", code="RUN_NOT_FOUND")
        self.run_id = run_id


class UnsupportedAdapterError(UESOError):
    """Raised when an adapter is unknown, unavailable, or unsupported."""

    def __init__(self, message: str, *, code: str = "UNSUPPORTED_ADAPTER") -> None:
        super().__init__(message, code=code)


class AdapterError(UESOError):
    """Raised when an adapter encounters an operational error."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "ADAPTER_ERROR",
        retryable: bool = False,
        category: str = "EXECUTION",
    ) -> None:
        super().__init__(message, code=code)
        self.retryable = retryable
        self.category = category


class AdapterValidationError(AdapterError):
    """Raised when an adapter rejects a run specification during validation."""

    def __init__(self, message: str, *, code: str = "ADAPTER_VALIDATION_ERROR") -> None:
        super().__init__(
            message,
            code=code,
            retryable=False,
            category="VALIDATION",
        )


class ExecutionTimeoutError(UESOError):
    """Raised when a supervised phase exceeds its configured monotonic timeout."""

    def __init__(self, phase: str, timeout_seconds: float) -> None:
        super().__init__(
            f"Phase '{phase}' timed out after {timeout_seconds:.3f}s",
            code="EXECUTION_TIMEOUT",
        )
        self.phase = phase
        self.timeout_seconds = timeout_seconds


class ArtifactError(UESOError):
    """Raised when artifact collection, hashing, or registration fails."""

    def __init__(self, message: str, *, code: str = "ARTIFACT_ERROR") -> None:
        super().__init__(message, code=code)


class PersistenceError(UESOError):
    """Raised when SQLite persistence operations fail."""

    def __init__(self, message: str, *, code: str = "PERSISTENCE_ERROR") -> None:
        super().__init__(message, code=code)


class PluginError(UESOError):
    """Base error for plugin manifest, discovery, registry, and authorization failures."""

    def __init__(self, message: str, *, code: str = "PLUGIN_ERROR") -> None:
        super().__init__(message, code=code)


class PluginNotFoundError(PluginError):
    """Raised when a requested plugin ID is not registered."""

    def __init__(self, plugin_id: str) -> None:
        super().__init__(f"Plugin not found: {plugin_id}", code="PLUGIN_NOT_FOUND")
        self.plugin_id = plugin_id


class PluginIncompatibleError(PluginError):
    """Raised when a plugin manifest or adapter API version is incompatible."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="PLUGIN_INCOMPATIBLE")


class PluginConflictError(PluginError):
    """Raised on duplicate or conflicting plugin registrations."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="PLUGIN_CONFLICT")


class PluginUnauthorizedError(PluginError):
    """Raised when attempting to execute an unauthorized or disabled plugin."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="EXECUTION_NOT_AUTHORIZED")


class ComputeAdmissionRejectedError(UESOError):
    """Raised when required compute admission is rejected prior to solver launch."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="COMPUTE_ADMISSION_REJECTED")
