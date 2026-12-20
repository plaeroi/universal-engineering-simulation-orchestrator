"""Security controls: strict JSON parsing, bounds checking, and path confinement."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import TypeAlias

from ueso.errors import SecurityError, ValidationError

JsonScalar: TypeAlias = str | int | float | bool | None
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]

MAX_JSON_BYTES: int = 1_048_576  # 1 MiB
MAX_STRING_LENGTH: int = 4096
MAX_IDENTIFIER_LENGTH: int = 128
MAX_ARRAY_LENGTH: int = 256
MAX_OBJECT_KEYS: int = 128
MAX_NESTING_DEPTH: int = 16

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_identifier(value: str, *, field_name: str = "identifier") -> str:
    """Validate a bounded identifier (no spaces, slashes, or control chars)."""
    if not isinstance(value, str):
        raise ValidationError(f"{field_name} must be a string")
    if "\x00" in value:
        raise SecurityError(f"{field_name} contains null byte")
    if not _IDENTIFIER_RE.fullmatch(value):
        raise ValidationError(
            f"{field_name} must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,127}}$; got {value!r}"
        )
    return value


def validate_bounded_string(
    value: object,
    *,
    field_name: str,
    max_length: int = MAX_STRING_LENGTH,
    allow_empty: bool = False,
) -> str:
    """Validate that value is a bounded string without null bytes."""
    if not isinstance(value, str):
        raise ValidationError(f"{field_name} must be a string")
    if "\x00" in value:
        raise SecurityError(f"{field_name} contains null byte")
    if not allow_empty and len(value.strip()) == 0:
        raise ValidationError(f"{field_name} must not be empty")
    if len(value) > max_length:
        raise ValidationError(
            f"{field_name} exceeds maximum length {max_length} (got {len(value)})"
        )
    return value


def _reject_duplicate_keys(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    """Object pairs hook for json.loads that rejects duplicate keys and oversized objects."""
    if len(pairs) > MAX_OBJECT_KEYS:
        raise ValidationError(f"JSON object exceeds maximum key count ({MAX_OBJECT_KEYS})")
    result: dict[str, JsonValue] = {}
    for key, val in pairs:
        if "\x00" in key:
            raise SecurityError("JSON key contains null byte")
        if len(key) > MAX_STRING_LENGTH:
            raise ValidationError(f"JSON key exceeds maximum length ({MAX_STRING_LENGTH})")
        if key in result:
            raise ValidationError(f"Duplicate JSON key rejected: {key!r}")
        result[key] = val
    return result


def _reject_nonfinite(constant: str) -> JsonValue:
    """Constant parser hook for json.loads that rejects NaN/Infinity/-Infinity."""
    raise ValidationError(f"Non-finite JSON constant rejected: {constant!r}")


def _validate_json_tree(value: JsonValue, *, depth: int = 0) -> None:
    """Recursively validate nesting depth, finite numbers, string bounds, and array bounds."""
    if depth > MAX_NESTING_DEPTH:
        raise ValidationError(f"JSON nesting depth exceeds maximum ({MAX_NESTING_DEPTH})")
    if isinstance(value, dict):
        if len(value) > MAX_OBJECT_KEYS:
            raise ValidationError(f"JSON object exceeds maximum key count ({MAX_OBJECT_KEYS})")
        for k, v in value.items():
            if "\x00" in k:
                raise SecurityError("JSON key contains null byte")
            _validate_json_tree(v, depth=depth + 1)
    elif isinstance(value, list):
        if len(value) > MAX_ARRAY_LENGTH:
            raise ValidationError(f"JSON array exceeds maximum length ({MAX_ARRAY_LENGTH})")
        for item in value:
            _validate_json_tree(item, depth=depth + 1)
    elif isinstance(value, str):
        if "\x00" in value:
            raise SecurityError("JSON string contains null byte")
        if len(value) > MAX_STRING_LENGTH:
            raise ValidationError(f"JSON string exceeds maximum length ({MAX_STRING_LENGTH})")
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValidationError("Non-finite float rejected")


def parse_strict_json(raw_text: str, *, max_bytes: int = MAX_JSON_BYTES) -> dict[str, JsonValue]:
    """Parse a JSON object strictly: bounded size, no duplicate keys, no non-finite numbers."""
    if not isinstance(raw_text, str):
        raise ValidationError("JSON input must be a string")
    encoded = raw_text.encode("utf-8")
    if len(encoded) > max_bytes:
        raise ValidationError(
            f"JSON input exceeds maximum size of {max_bytes} bytes (got {len(encoded)})"
        )
    try:
        parsed: JsonValue = json.loads(
            raw_text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite,
        )
    except (ValidationError, SecurityError):
        raise
    except json.JSONDecodeError as exc:
        raise ValidationError(f"Invalid JSON syntax: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValidationError("Top-level JSON value must be an object")

    _validate_json_tree(parsed, depth=0)
    return parsed


def load_strict_json_file(path: Path, *, max_bytes: int = MAX_JSON_BYTES) -> dict[str, JsonValue]:
    """Read and strictly parse a JSON file with bounded size."""
    if not path.exists():
        raise ValidationError(f"JSON file does not exist: {path}")
    if path.is_symlink():
        raise SecurityError(f"Refusing to read symlinked JSON file: {path}")
    if not path.is_file():
        raise ValidationError(f"Path is not a regular file: {path}")
    size = path.stat().st_size
    if size > max_bytes:
        raise ValidationError(f"JSON file exceeds maximum size of {max_bytes} bytes (got {size})")
    raw = path.read_text(encoding="utf-8")
    return parse_strict_json(raw, max_bytes=max_bytes)


def resolve_safe_relative_path(
    base_dir: Path,
    relative_path: str,
    *,
    reject_symlinks: bool = True,
) -> Path:
    """Resolve a relative path strictly within base_dir, rejecting traversal and symlink escapes."""
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise SecurityError("Relative path must be a non-empty string")
    if "\x00" in relative_path:
        raise SecurityError("Path contains null byte")
    if "\\" in relative_path and (
        relative_path.startswith("\\\\") or (len(relative_path) >= 2 and relative_path[1] == ":")
    ):
        raise SecurityError(f"Absolute or drive-qualified path rejected: {relative_path!r}")

    candidate_rel = Path(relative_path)
    if candidate_rel.is_absolute() or candidate_rel.drive or candidate_rel.root:
        raise SecurityError(f"Absolute path rejected: {relative_path!r}")

    for part in candidate_rel.parts:
        if part in ("", ".", ".."):
            if part == "..":
                raise SecurityError(f"Path traversal ('..') rejected: {relative_path!r}")
            if part == ".":
                raise SecurityError(
                    f"Dot segment ('.') rejected in relative path: {relative_path!r}"
                )

    base_resolved = base_dir.resolve()

    if reject_symlinks:
        # Walk each existing component from base_resolved down to target to catch symlinks.
        current = base_resolved
        for part in candidate_rel.parts:
            current = current / part
            if current.exists() and current.is_symlink():
                raise SecurityError(f"Symlink component rejected: {current}")

    target = (base_resolved / candidate_rel).resolve()
    if not target.is_relative_to(base_resolved) or target == base_resolved:
        raise SecurityError(f"Resolved path escapes base directory: {relative_path!r}")

    if reject_symlinks and target.exists() and target.is_symlink():
        raise SecurityError(f"Symlink target rejected: {target}")

    return target
