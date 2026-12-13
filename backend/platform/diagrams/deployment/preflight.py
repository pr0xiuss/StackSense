"""Read-only deployment preflight. No provisioning, chmod, DDL or service calls."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from backend.platform.config import get_settings
from backend.platform.diagrams.artifacts import resolve_store_root
from backend.platform.diagrams.dependencies import _portable_runtime_lock

if sys.platform != "win32":
    import pwd

    from backend.platform.diagrams.linux_runtime import delegation_root
else:
    pwd = None  # type: ignore[assignment]
    delegation_root = None  # type: ignore[assignment]


def inspect(*, mode: str | None = None) -> dict[str, object]:
    settings = get_settings()
    selected_mode = mode or settings.diagram_runtime_mode
    failures: list[str] = []
    store = resolve_store_root(settings.diagram_artifact_root)

    if selected_mode == "portable":
        if not settings.diagram_artifact_root:
            failures.append("STACKSENSE_DIAGRAM_ARTIFACT_ROOT: not configured")
        if shutil.which("node") is None:
            failures.append("node: missing from PATH")
        try:
            _portable_runtime_lock()
        except ValueError as exc:
            failures.append(f"portable layout runtime: {exc}")
        if not settings.diagram_enabled or not settings.diagram_operational_approval:
            failures.append(
                "diagram runtime flags: DIAGRAM_ENABLED and "
                "DIAGRAM_OPERATIONAL_APPROVAL must be true"
            )
        if not settings.diagram_deployment_json:
            failures.append("DIAGRAM_DEPLOYMENT_JSON: missing")
        if (
            not settings.delivery_dispatch_enabled
            or not settings.delivery_operational_approval
        ):
            failures.append(
                "delivery flags: DELIVERY_DISPATCH_ENABLED and "
                "DELIVERY_OPERATIONAL_APPROVAL must be true"
            )
        return {
            "mode": "portable",
            "os": platform.platform(),
            "store_root": str(store),
            "failures": failures,
            "ready": not failures,
        }

    if sys.platform == "win32" or pwd is None or delegation_root is None:
        failures.append("hardened mode requires Linux with POSIX accounts and cgroups")
        return {
            "mode": "hardened",
            "os": platform.platform(),
            "failures": failures,
            "ready": False,
        }

    for name in ("stacksense-worker", "stacksense-artifacts"):
        try:
            if pwd.getpwnam(name).pw_uid == 0:
                failures.append(name + ": root identity forbidden")
        except KeyError:
            failures.append(name + ": missing")
    root = Path("/opt/stacksense/diagram-artifacts")
    for path in (root, store):
        if not path.is_dir():
            failures.append(str(path) + ": missing")
    filesystem = subprocess.run(
        ["/usr/bin/findmnt", "-no", "FSTYPE", "-T", "/var/lib"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if store.exists():
        filesystem = subprocess.run(
            ["/usr/bin/findmnt", "-no", "FSTYPE", "-T", str(store)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    if filesystem not in ("ext4", "xfs"):
        failures.append("store filesystem must be ext4/XFS, got " + filesystem)
    for tool in ("setfacl", "getfacl", "visudo", "meson", "ninja", "pkg-config"):
        if shutil.which(tool) is None:
            failures.append(tool + ": missing")
    try:
        delegation_root()
    except OSError, ValueError:
        failures.append("worker leaf/delegated empty cgroup root unavailable")
    return {
        "mode": "hardened",
        "os": platform.platform(),
        "uid": os.geteuid(),
        "filesystem": filesystem,
        "store_root": str(store),
        "failures": failures,
        "ready": not failures,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Diagram deployment preflight.")
    parser.add_argument(
        "--mode",
        choices=("hardened", "portable"),
        default=None,
        help="Runtime mode to inspect (defaults to DIAGRAM_RUNTIME_MODE).",
    )
    args = parser.parse_args()
    result = inspect(mode=args.mode)
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result["ready"] else 78)
