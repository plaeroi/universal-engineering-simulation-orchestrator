"""Public reports must not embed host home directories."""

import re
from pathlib import Path


def test_portable_release_reports() -> None:
    root = Path(__file__).resolve().parents[1]
    pattern = re.compile(
        r"(?i)(?:[a-z]:[\\/]+users[\\/]+|/(?:home|users|mnt/[a-z]/users)/)[^\\/\s<>]+"
    )
    for path in (root / "docs").rglob("*"):
        if (
            path.suffix.lower() in {".md", ".txt", ".json"}
            and path.is_file()
            and pattern.search(path.read_text(encoding="utf-8"))
        ):
            raise AssertionError(f"Local account path in {path.relative_to(root)}")
