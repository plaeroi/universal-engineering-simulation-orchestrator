"""Secure artifact collection, integrity hashing, and manifest registration."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

from ueso.contracts import ArtifactManifest, utc_now_iso
from ueso.errors import ArtifactError
from ueso.security import resolve_safe_relative_path

DEFAULT_MAX_ARTIFACT_BYTES: int = 10 * 1024 * 1024  # 10 MiB
_HASH_CHUNK_BYTES: int = 65_536


def collect_artifact(
    *,
    workspace_dir: Path,
    relative_path: str,
    run_id: str,
    attempt_number: int,
    adapter_name: str,
    artifact_type: str,
    synthetic: bool,
    max_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
) -> ArtifactManifest:
    """Validate, hash, and build an ArtifactManifest for a file inside workspace_dir.

    Protects against:
    - Path traversal ('..', absolute paths, drive letters)
    - Symlink escapes
    - Missing or non-regular files
    - Oversized artifacts
    - Concurrent file mutation during SHA-256 hashing
    """
    target = resolve_safe_relative_path(
        workspace_dir,
        relative_path,
        reject_symlinks=True,
    )

    if not target.exists():
        raise ArtifactError(f"Artifact file missing: {relative_path!r}")
    if target.is_symlink():
        raise ArtifactError(f"Artifact symlink rejected: {relative_path!r}")
    if not target.is_file():
        raise ArtifactError(f"Artifact path is not a regular file: {relative_path!r}")

    stat_before = target.stat()
    if stat_before.st_size > max_bytes:
        raise ArtifactError(
            f"Artifact {relative_path!r} exceeds max size {max_bytes} bytes "
            f"(got {stat_before.st_size})"
        )

    hasher = hashlib.sha256()
    total_read = 0
    with target.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            total_read += len(chunk)
            if total_read > max_bytes:
                raise ArtifactError(
                    f"Artifact {relative_path!r} exceeded max size {max_bytes} bytes while reading"
                )
            hasher.update(chunk)

    stat_after = target.stat()
    if (
        stat_after.st_size != stat_before.st_size
        or stat_after.st_mtime_ns != stat_before.st_mtime_ns
        or total_read != stat_before.st_size
    ):
        raise ArtifactError(f"Artifact {relative_path!r} changed during integrity hashing")

    return ArtifactManifest(
        artifact_id=f"art_{uuid.uuid4().hex[:16]}",
        run_id=run_id,
        attempt_number=attempt_number,
        adapter_name=adapter_name,
        relative_path=Path(relative_path).as_posix(),
        artifact_type=artifact_type,
        size_bytes=total_read,
        sha256=hasher.hexdigest(),
        collected_at=utc_now_iso(),
        synthetic=synthetic,
    )
