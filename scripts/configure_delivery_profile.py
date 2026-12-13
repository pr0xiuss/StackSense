#!/usr/bin/env python3
"""Generate or validate StackSense diagram & delivery environment profiles."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from backend.platform.config import get_settings  # noqa: E402
from backend.platform.diagrams.deployment.preflight import inspect  # noqa: E402
from backend.platform.diagrams.profiles import generate_profile_env  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate or validate StackSense diagram/delivery profile env vars."
    )
    parser.add_argument(
        "--profile",
        choices=("local_dev", "ci_protected", "single_server_prod"),
        default="local_dev",
    )
    parser.add_argument("--artifact-root", default=None)
    parser.add_argument("--worker-id", default="stacksense-worker@localhost")
    parser.add_argument("--queue", default="analysis.default")
    parser.add_argument(
        "--validate-current",
        action="store_true",
        help="Validate the active environment using preflight instead of printing.",
    )
    args = parser.parse_args()

    if args.validate_current:
        settings = get_settings()
        report = inspect(mode=settings.diagram_runtime_mode)
        print(report)
        return 0 if report["ready"] else 78

    env_map = generate_profile_env(
        args.profile,
        artifact_root=Path(args.artifact_root) if args.artifact_root else None,
        worker_id=args.worker_id,
        queue_name=args.queue,
    )
    for key, value in env_map.items():
        print(f"{key}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
