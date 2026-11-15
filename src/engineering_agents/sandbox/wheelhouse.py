"""What the sandbox's offline package index contains (name -> versions).

The sandbox image ships a wheelhouse built from both target repositories' pins, the checking tools and both
versions of the internal ledgerfmt package. The add_dependency tool refuses anything that is not in it.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


@lru_cache
def available_packages() -> dict[str, list[str]]:
    index_file = os.environ.get("ENGINEERING_AGENTS_WHEELHOUSE_INDEX")
    lines: list[str] = []
    if index_file and Path(index_file).exists():
        lines = Path(index_file).read_text(encoding="utf-8").splitlines()
    else:
        for req in (ROOT / "targets").glob("*/requirements.txt"):
            lines += req.read_text(encoding="utf-8").splitlines()
        tools = ROOT / "sandbox" / "images" / "tools.txt"
        if tools.exists():
            lines += tools.read_text(encoding="utf-8").splitlines()
        for source in (ROOT / "targets" / "wheelhouse").glob("*-*"):
            name, _, version = source.name.rpartition("-")
            lines.append(f"{name}=={version}")
    packages: dict[str, set[str]] = {}
    for line in lines:
        match = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*==\s*([^\s#;]+)", line)
        if match:
            packages.setdefault(match.group(1).lower().replace("_", "-"), set()).add(match.group(2))
    return {name: sorted(versions) for name, versions in packages.items()}
