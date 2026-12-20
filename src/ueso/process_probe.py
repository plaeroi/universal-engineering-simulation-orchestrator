"""OS-level process identity capture and safe reconciliation probing."""

from __future__ import annotations

import os
import sys

from ueso.contracts import ProcessIdentity, RecoveryClassification


def capture_process_create_time(pid: int) -> str | None:
    """Best-effort capture of OS process creation timestamp for PID-reuse detection."""
    if pid <= 0:
        return None
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            process_query_limited_info = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(process_query_limited_info, False, pid)
            if not handle:
                return None
            try:
                creation = wintypes.FILETIME()
                exit_t = wintypes.FILETIME()
                kernel_t = wintypes.FILETIME()
                user_t = wintypes.FILETIME()
                ok = ctypes.windll.kernel32.GetProcessTimes(
                    handle,
                    ctypes.byref(creation),
                    ctypes.byref(exit_t),
                    ctypes.byref(kernel_t),
                    ctypes.byref(user_t),
                )
                if not ok:
                    return None
                val = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
                return str(val)
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            return None
    return None


def probe_process_identity(identity: ProcessIdentity) -> tuple[RecoveryClassification, str]:
    """Safely classify whether the recorded OS process is missing, alive, or ambiguous.

    Never terminates an unrelated process when PID reuse cannot be ruled out.
    """
    pid = identity.pid
    if pid <= 0:
        return RecoveryClassification.PROCESS_MISSING, "Invalid non-positive PID"

    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            process_query_limited_info = 0x1000
            still_active = 259
            handle = ctypes.windll.kernel32.OpenProcess(process_query_limited_info, False, pid)
            if not handle:
                err = ctypes.windll.kernel32.GetLastError()
                # ERROR_INVALID_PARAMETER (87) means PID does not exist
                if err == 87:
                    return RecoveryClassification.PROCESS_MISSING, f"PID {pid} no longer exists"
                return (
                    RecoveryClassification.PROCESS_AMBIGUOUS,
                    f"Cannot open PID {pid} for inspection (win32 error {err})",
                )
            try:
                exit_code = wintypes.DWORD()
                if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return (
                        RecoveryClassification.PROCESS_AMBIGUOUS,
                        f"Failed to query exit code for PID {pid}",
                    )
                if exit_code.value != still_active:
                    return (
                        RecoveryClassification.PROCESS_MISSING,
                        f"PID {pid} already exited with code {exit_code.value}",
                    )
                observed_ctime = capture_process_create_time(pid)
                if identity.process_create_time is not None and observed_ctime is not None:
                    if observed_ctime != identity.process_create_time:
                        return (
                            RecoveryClassification.PROCESS_MISSING,
                            f"PID {pid} was reused by a different process (creation time mismatch)",
                        )
                    return (
                        RecoveryClassification.PROCESS_ALIVE,
                        f"PID {pid} is alive with matching process creation time",
                    )
                return (
                    RecoveryClassification.PROCESS_AMBIGUOUS,
                    f"PID {pid} is alive but creation time could not be verified",
                )
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception as exc:
            return (
                RecoveryClassification.PROCESS_AMBIGUOUS,
                f"Process probe error for PID {pid}: {exc}",
            )

    # POSIX fallback
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return RecoveryClassification.PROCESS_MISSING, f"PID {pid} does not exist"
    except PermissionError:
        return (
            RecoveryClassification.PROCESS_AMBIGUOUS,
            f"Permission denied probing PID {pid}",
        )
    except OSError as exc:
        return (
            RecoveryClassification.PROCESS_AMBIGUOUS,
            f"OS error probing PID {pid}: {exc}",
        )

    # Process exists; without verified start-time match, treat as ambiguous
    # to prevent PID-reuse bugs.
    return (
        RecoveryClassification.PROCESS_AMBIGUOUS,
        f"PID {pid} exists on POSIX; start-time identity cannot be verified without procfs match",
    )
