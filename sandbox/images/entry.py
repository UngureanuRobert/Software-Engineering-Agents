"""Sandbox entrypoint (runs inside the container as an unprivileged user, without network).

1. If the workspace pins requirements the image does not have (e.g. an upgraded dependency), install exactly those
   lines from the local wheelhouse into /tmp and put them first on PYTHONPATH. Nothing is downloaded.
2. Run the command (an argv list built by Software Engineering Agents's typed tools) and exit with its status.
3. With ENGINEERING_AGENTS_COLLECT_TO_LOG=1 (Kubernetes backend), print requested report files to stdout between markers.
"""

from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path

WORKSPACE = Path("/workspace")
BASELINE = Path("/opt/engineering-agents/requirements.txt")
DEPS = Path("/tmp/engineering-agents-deps")


def requirement_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    lines = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            lines.append(line.replace(" ", "").lower())
    return lines


def install_changed_requirements() -> int:
    wanted = requirement_lines(WORKSPACE / "requirements.txt")
    have = set(requirement_lines(BASELINE))
    added = [line for line in wanted if line not in have]
    if not added:
        return 0
    print(f"engineering-agents-sandbox: installing from the local wheelhouse: {', '.join(added)}", file=sys.stderr)
    proc = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "--no-index", "--find-links", "/wheelhouse",
         "--target", str(DEPS), *added],
        check=False,
    )
    if proc.returncode != 0:
        print("engineering-agents-sandbox: dependency installation failed (only packages in the wheelhouse can be installed)",
              file=sys.stderr)
        return 3
    os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [str(DEPS), os.environ.get("PYTHONPATH", "")]))
    return 0


def main(argv: list[str]) -> int:
    if not argv:
        print("engineering-agents-sandbox: no command", file=sys.stderr)
        return 2
    status = install_changed_requirements()
    if status:
        return status
    code = subprocess.run(argv, check=False).returncode
    if os.environ.get("ENGINEERING_AGENTS_COLLECT_TO_LOG") == "1":
        for name in filter(None, os.environ.get("ENGINEERING_AGENTS_COLLECT", "").split(",")):
            path = (WORKSPACE / name).resolve()
            if path.is_relative_to(WORKSPACE) and path.is_file():
                data = base64.b64encode(path.read_bytes()[:5_000_000]).decode()
                sys.stdout.write(f"\n@@Software Engineering Agents-COLLECT {name} {data}\n")
        sys.stdout.flush()
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
