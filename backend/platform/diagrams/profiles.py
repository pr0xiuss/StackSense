"""Validated delivery and diagram runtime configuration profiles.

Provides explicit, schema-validated environment profiles for:
- local_dev: Portable mode for Fedora/Linux (including Btrfs) and Windows devs.
- ci_protected: Single-machine CI integration profile.
- single_server_prod: Hardened Linux production template (approval flags stay false).
"""

from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path
from typing import Literal

from backend.platform.delivery.api_contracts import ManualRetryPolicy
from backend.platform.delivery.contracts import (
    DeliveryPolicy,
    DiagramTemplate,
    HandlerProfile,
    ProducerProfile,
    WorkKind,
    WorkSlot,
    fingerprint,
)
from backend.platform.delivery.service import FleetManifest, RuntimeBudgets
from backend.platform.diagrams.configuration import DiagramLimits, DiagramRuntimeConfig
from backend.platform.diagrams.dependencies import _portable_runtime_lock
from backend.platform.diagrams.fonts import DiagramFonts
from backend.platform.diagrams.layout import verify_installation
from backend.platform.diagrams.presentation import PRESENTATION_FINGERPRINT

ProfileName = Literal["local_dev", "ci_protected", "single_server_prod"]


def default_runtime_budgets() -> RuntimeBudgets:
    return RuntimeBudgets(
        lease_seconds=120,
        heartbeat_seconds=15,
        execution_seconds=180,
        publication_seconds=30,
        lock_timeout_ms=2000,
        max_executions=3,
        retry_seconds=5,
        retry_max_seconds=60,
        retry_jitter_fraction=0.1,
        redispatch_seconds=15,
        reservation_seconds=30,
        capability_ttl_seconds=60,
        scan_seconds=10,
        scan_lease_seconds=30,
        revisit_seconds=300,
        broker_timeout_seconds=10,
        reconcile_seconds=3,
        max_items=6,
        quarantine_max_records=100,
        page_size=50,
        per_project_running=3,
    )


def default_manual_retry_policy() -> ManualRetryPolicy:
    return ManualRetryPolicy(
        max_rounds=3,
        window_seconds=300,
        max_actor_requests=10,
        max_project_requests=20,
    )


def build_diagram_deployment_config(
    *,
    enabled: bool = True,
    cursor_key_id: str = "stacksense-dev-k1",
    cursor_secret: str | None = None,
    selection_profile: Literal["standard500", "compact150"] = "standard500",
) -> DiagramRuntimeConfig:
    secret = cursor_secret or secrets.token_hex(32)
    return DiagramRuntimeConfig(
        enabled=enabled,
        selection_profile=selection_profile,
        operational_limits=DiagramLimits(),
        runtime_version="24.22.3",
        layout_version="0.12.1",
        font_version="dejavu_paths_2_37_v1",
        export_version="svg_paths_v1",
        schema_version="1.0.0",
        cursor_key_id=cursor_key_id,
        cursor_secret=secret,
    )


def build_delivery_policy(
    *,
    diagram_config: DiagramRuntimeConfig,
    runtime_mode: Literal["portable", "hardened"],
    budgets: RuntimeBudgets,
    policy_version: str = "p5-v1",
) -> DeliveryPolicy:
    if runtime_mode == "portable":
        lock = _portable_runtime_lock()
    else:
        lock = verify_installation()  # type: ignore[assignment]
    fonts = DiagramFonts()
    try:
        font_digest = fonts.manifest_digest()
    finally:
        fonts.close()
    diag_fp = diagram_config.fingerprint(
        {
            **{f.path: f.sha256 for f in lock.files},
            "font_manifest": font_digest,
            # Keep the published M1 binding aligned with the registered M4
            # handler. A presentation change must create successor work for
            # already-published architecture versions.
            "diagram_presentation": PRESENTATION_FINGERPRINT,
        }
    )
    from backend.platform.reports.configuration import RendererProfile, ReportLimits
    from backend.platform.reports.model import c4_digest

    stub_fp = hashlib.sha256(b"stacksense.stub.profile.v1").hexdigest()
    report_fp = c4_digest(
        "ss.report.configuration",
        {
            "profile": RendererProfile().model_dump(mode="python"),
            "limits": ReportLimits().model_dump(mode="python"),
        },
    )
    profiles: list[HandlerProfile] = [
        HandlerProfile(
            slot=WorkSlot(kind=WorkKind.SEARCH),
            profile=ProducerProfile(
                producer_id="stacksense.knowledge",
                producer_version="1.0.0",
                generator_version="1.0.0",
                output_schema_version="1.0.0",
                configuration_fingerprint=stub_fp,
            ),
        ),
        HandlerProfile(
            slot=WorkSlot(kind=WorkKind.REPORT, template="architecture_analysis"),
            profile=ProducerProfile(
                producer_id="stacksense.reports",
                producer_version="1.0.0",
                generator_version="1.0.0",
                output_schema_version="1.0.0",
                configuration_fingerprint=report_fp,
            ),
        ),
    ]
    for template in DiagramTemplate:
        profiles.append(
            HandlerProfile(
                slot=WorkSlot(kind=WorkKind.DIAGRAM, template=template),
                profile=ProducerProfile(
                    producer_id="stacksense.diagrams",
                    producer_version="1.0.0",
                    generator_version="1.0.0",
                    output_schema_version="1.0.0",
                    configuration_fingerprint=diag_fp,
                ),
            )
        )
    exec_fp = fingerprint("delivery.runtime", budgets)
    return DeliveryPolicy(
        policy_version=policy_version,
        execution_policy_fingerprint=exec_fp,
        profiles=tuple(profiles),
    )


def generate_profile_env(
    profile: ProfileName,
    *,
    artifact_root: str | Path | None = None,
    worker_id: str = "stacksense-worker@localhost",
    queue_name: str = "analysis.default",
    deployment_epoch: str = "epoch-1",
    cursor_secret: str | None = None,
) -> dict[str, str]:
    """Build validated environment variables for the requested profile.

    Production (`single_server_prod`) keeps operational approval flags false so
    an administrator must explicitly approve after host provisioning.
    """
    is_prod = profile == "single_server_prod"
    runtime_mode: Literal["portable", "hardened"] = (
        "hardened" if is_prod else "portable"
    )
    resolved_root = str(
        artifact_root
        or ("/var/lib/stacksense/diagrams" if is_prod else "./data/diagrams")
    )
    budgets = default_runtime_budgets()
    manual_retry = default_manual_retry_policy()
    fleet = FleetManifest(
        queue=queue_name,
        deployment_epoch=deployment_epoch,
        workers=(worker_id,),
        admission_approved=True,
    )
    diag_cfg = build_diagram_deployment_config(
        enabled=not is_prod,
        cursor_key_id=f"stacksense-{profile}-k1",
        cursor_secret=cursor_secret,
    )
    # In single_server_prod without hardened install yet, callers may supply
    # policy after provisioning; only build policy when runtime lock is readable.
    policy_json = ""
    if runtime_mode == "portable":
        policy_json = build_delivery_policy(
            diagram_config=diag_cfg,
            runtime_mode="portable",
            budgets=budgets,
        ).model_dump_json()

    diag_dump = diag_cfg.model_dump(mode="json")
    diag_dump["cursor_secret"] = (
        cursor_secret or "CHANGE_ME_AT_LEAST_32_CHARS_HEX_SECRET_0000"
    )

    return {
        "DIAGRAM_RUNTIME_MODE": runtime_mode,
        "STACKSENSE_DIAGRAM_ARTIFACT_ROOT": resolved_root,
        "DIAGRAM_ENABLED": "false" if is_prod else "true",
        "DIAGRAM_OPERATIONAL_APPROVAL": "false" if is_prod else "true",
        "STACKSENSE_LOCAL_DIAGRAMS": "false" if is_prod else "true",
        "DIAGRAM_DEPLOYMENT_JSON": json.dumps(diag_dump, separators=(",", ":")),
        "DELIVERY_DISPATCH_ENABLED": "false" if is_prod else "true",
        "DELIVERY_OPERATIONAL_APPROVAL": "false" if is_prod else "true",
        "DELIVERY_RUNTIME_JSON": budgets.model_dump_json(),
        "DELIVERY_FLEET_JSON": fleet.model_dump_json(),
        "DELIVERY_MANUAL_RETRY_JSON": manual_retry.model_dump_json(),
        "DELIVERY_POLICY_JSON": policy_json,
    }
