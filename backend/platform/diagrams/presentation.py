"""Canonical-safe, versioned visual projection for persisted diagram layouts."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from hashlib import sha256
from typing import Literal

from backend.platform.analysis.architecture.model import (
    ArchitectureEntityKind as Kind,
)
from backend.platform.analysis.architecture.model import (
    ArchitectureFactStatus as Status,
)
from backend.platform.analysis.architecture.model import (
    ArchitectureRelationshipKind as Rel,
)
from backend.platform.delivery.contracts import DiagramTemplate
from backend.platform.diagrams.contracts import (
    DiagramPresentation,
    DiagramSpec,
    PresentationEdge,
    PresentationStatusCount,
    RelationshipRef,
)
from backend.platform.diagrams.model import digest, visual_id

PRESENTATION_VERSION = "15.0.0"
PRESENTATION_FINGERPRINT = sha256(
    f"stacksense-diagram-presentation:{PRESENTATION_VERSION}:component-hierarchy-v1".encode()
).hexdigest()


def build_presentation(
    spec: DiagramSpec,
    labels: Mapping[str, str],
    *,
    entity_owners: Mapping[str, str | None],
    application_groups: Mapping[str, str],
    hidden_relationship_ids: Iterable[str] = (),
) -> DiagramPresentation:
    """Project canonical edge members into display bundles without rewriting them."""
    nodes_by_id = {node.id: node for node in spec.nodes}
    groups_by_id = {group.id: group for group in spec.groups}
    entities_by_logical = {
        member.relationship.logical_id: member
        for edge in spec.edges
        for member in edge.members
    }
    visual_kinds: dict[str, Kind] = {
        key: node.kind for key, node in nodes_by_id.items()
    }
    visual_kinds.update(
        {group_id: Kind.APPLICATION for group_id in application_groups.values()}
    )
    for group in spec.groups:
        if group.container is not None:
            node = next(
                (n for n in spec.nodes if n.entity.id == group.container.id), None
            )
            if node is not None:
                visual_kinds[group.id] = node.kind
    # Presentation role groups are typed by their canonical member kinds.
    for group in spec.groups:
        if group.kind != "presentation_layer":
            continue
        kind = group.label.split(" · ", 1)[0].lower()
        visual_kinds[group.id] = {
            "endpoints": Kind.ENDPOINT,
            "controllers": Kind.CONTROLLER,
            "services": Kind.SERVICE,
            "workers": Kind.WORKER,
            "repositories": Kind.DATA_REPOSITORY,
            "components": Kind.COMPONENT,
            "modules": Kind.MODULE,
        }.get(kind, Kind.UNKNOWN)

    grouped: dict[
        tuple[
            str,
            str,
            Rel,
            str,
            Literal["canonical", "reversed_consumes"],
        ],
        list[tuple[RelationshipRef, Status, str]],
    ] = defaultdict(list)
    hidden = set(hidden_relationship_ids)
    seen: set[tuple[str, str, Rel, str]] = set()
    for edge in spec.edges:
        for member in edge.members:
            relation_id = member.relationship.logical_id
            if relation_id in hidden:
                continue
            source_owner = entity_owners.get(member.source.logical_id)
            target_owner = entity_owners.get(member.target.logical_id)
            # The legacy compact overview replaced each application boundary
            # with a compound container and suppressed direct links from that
            # boundary to its own nested role groups. Keep those canonical
            # relationships in the hidden catalog rather than drawing a
            # redundant parent connector in the persisted summary.
            source_is_application = member.source.logical_id in application_groups
            target_is_application = member.target.logical_id in application_groups
            source_visual_group = groups_by_id.get(edge.source_visual_id)
            target_visual_group = groups_by_id.get(edge.target_visual_id)
            if spec.template in (
                DiagramTemplate.OVERVIEW,
                DiagramTemplate.COMPONENT,
            ) and (
                source_is_application
                and (
                    target_owner == member.source.logical_id
                    or target_visual_group is not None
                    and target_visual_group.parent_group_id
                    == application_groups[member.source.logical_id]
                )
                or target_is_application
                and (
                    source_owner == member.target.logical_id
                    or source_visual_group is not None
                    and source_visual_group.parent_group_id
                    == application_groups[member.target.logical_id]
                )
            ):
                hidden.add(relation_id)
                continue
            if (
                source_owner is not None
                and source_owner == target_owner
                and (
                    edge.source_visual_id in application_groups.values()
                    or edge.target_visual_id in application_groups.values()
                )
            ):
                hidden.add(relation_id)
                continue
            source, target = edge.source_visual_id, edge.target_visual_id
            direction: Literal["canonical", "reversed_consumes"] = "canonical"
            if (
                spec.template == DiagramTemplate.DATA_FLOW
                and member.kind == Rel.CONSUMES
            ):
                source, target = target, source
                direction = "reversed_consumes"
            if source not in nodes_by_id and source not in groups_by_id:
                hidden.add(relation_id)
                continue
            if target not in nodes_by_id and target not in groups_by_id:
                hidden.add(relation_id)
                continue
            if source == target and member.source != member.target:
                hidden.add(relation_id)
                continue
            duplicate_key = (source, target, member.kind, relation_id)
            if duplicate_key in seen:
                continue
            seen.add(duplicate_key)
            bucket = (
                "conflicting" if member.status == Status.CONFLICTING else "compatible"
            )
            label = labels.get(relation_id, edge.label)
            if (
                spec.template == DiagramTemplate.DATA_FLOW
                and member.kind == Rel.CONSUMES
            ):
                # Presentation reverses the flow arrow for readability while
                # the canonical edge retains its original consumes semantics.
                label = "delivers to consumer"
            grouped[(source, target, member.kind, bucket, direction)].append(
                (member.relationship, member.status, label)
            )

    # Match the compact overview's redundant app→broker suppression while the
    # retained hidden refs continue to disclose every affected canonical record.
    rows = list(grouped.items())
    if spec.template == DiagramTemplate.OVERVIEW:
        queue_to_broker = {
            target
            for (source, target, kind, _, _), members in rows
            if visual_kinds.get(source) == Kind.QUEUE
            and visual_kinds.get(target) == Kind.MESSAGE_BROKER
            and kind in (Rel.DEPENDS_ON, Rel.CONNECTS_TO)
        }
        app_uses_queue = {
            source
            for (source, target, kind, _, _), members in rows
            if visual_kinds.get(target) == Kind.QUEUE
            and kind in (Rel.PRODUCES, Rel.CONSUMES)
        }
        redundant = []
        for key, members in rows:
            source, target, kind, _, _ = key
            if (
                source in app_uses_queue
                and target in queue_to_broker
                and kind in (Rel.DEPENDS_ON, Rel.CONNECTS_TO)
                and all(
                    entities_by_logical[item[0].logical_id].kind
                    in (Rel.DEPENDS_ON, Rel.CONNECTS_TO)
                    for item in members
                )
            ):
                redundant.append(key)
        for key in redundant:
            hidden.update(member[0].logical_id for member in grouped.pop(key))

    result = []
    for key, members in sorted(
        grouped.items(),
        key=lambda item: (
            item[0][0],
            item[0][1],
            item[0][2].value,
            item[0][3],
            item[0][4],
        ),
    ):
        source, target, kind, bucket, direction = key
        members.sort(key=lambda item: str(item[0].id))
        by_status: dict[Status, int] = defaultdict(int)
        distinct_labels = set()
        for _, status, label in members:
            by_status[status] += 1
            distinct_labels.add(label)
        mixed = len(by_status) > 1
        label = (
            next(iter(distinct_labels))
            if len(distinct_labels) == 1
            else ", ".join(sorted({kind.value.replace("_", " ") for _ in members}))
        )
        if len(members) > 1:
            label += f" ({len(members)})"
        if mixed:
            label += " · mixed"
        refs = tuple(item[0] for item in members)
        payload = (
            spec.diagram_id,
            "presentation_edge_v1",
            source,
            target,
            kind,
            bucket,
            direction,
            refs,
        )
        result.append(
            PresentationEdge(
                id=visual_id("presentation", payload),
                source_visual_id=source,
                target_visual_id=target,
                kind=kind,
                direction=direction,
                members=refs,
                label=label,
                statuses=tuple(
                    PresentationStatusCount(status=status, count=count)
                    for status, count in sorted(
                        by_status.items(), key=lambda pair: pair[0].value
                    )
                ),
                mixed_status=mixed,
            )
        )
    hidden_refs = tuple(
        sorted(
            (
                member.relationship
                for edge in spec.edges
                for member in edge.members
                if member.relationship.logical_id in hidden
            ),
            key=lambda ref: str(ref.id),
        )
    )
    # C2 treats these arrays as sets in canonical serialization, so digest the
    # same stable ID order that the frozen record serializer emits.
    result.sort(key=lambda edge: edge.id)
    presentation_payload = dict(
        version=PRESENTATION_VERSION,
        diagram_id=spec.diagram_id,
        semantic_digest=spec.semantic_digest,
        edges=tuple(result),
        hidden_relationships=hidden_refs,
    )
    return DiagramPresentation.model_validate(
        {
            **presentation_payload,
            "presentation_digest": digest(
                "ss.diagram.presentation", presentation_payload
            ),
        }
    )
