"""Language, runtime, and preliminary framework candidate detection."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID, uuid5

import yaml  # type: ignore[import-untyped]

from backend.platform.analysis.domain.constants import (
    DiagnosticCategory,
    DiagnosticScope,
    DiagnosticSeverity,
    FailureRetryability,
)
from backend.platform.analysis.domain.diagnostic import AnalysisDiagnostic
from backend.platform.analysis.domain.input import (
    AnalysisArtifact,
    ArtifactContentReader,
)
from backend.platform.analysis.inspection.inventory import (
    is_compose_filename,
    is_kubernetes_manifest_path,
)
from backend.platform.analysis.inspection.model import (
    ArtifactAnalysisRole,
    ArtifactInventoryEntry,
    ArtifactProcessingOutcome,
    DetectionEvidence,
    FrameworkDetection,
    LanguageDetection,
    RuntimeDetection,
)
from backend.platform.analysis.syntax.model import (
    ImportFact,
    ManifestFact,
    ParseStatus,
    SourceEncodingMetadata,
    SyntaxDocument,
    build_fact_key,
    sort_facts,
)

FRAMEWORK_TARGETS: tuple[str, ...] = (
    "django",
    "flask",
    "fastapi",
    "express",
    "nestjs",
    "nextjs",
)

_PACKAGE_NAME_RE = re.compile(
    r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*", re.IGNORECASE
)
_PYTHON_REQUIREMENT_NAME_RE = re.compile(
    r"(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[A-Za-z0-9_,.-]+\])?"
)
_SAFE_VERSION_RE = re.compile(r"(?:[vV]?\d|[<>=!~^*])[-+0-9A-Za-z.*<>=!~^,|& ]*")
_SHA256_HEX_RE = re.compile(r"[0-9a-fA-F]{64}")

# Deliberately limited to unambiguous official images. We retain neither image
# strings nor other YAML values; registry credentials and environment values
# cannot enter the fact model. Unknown and interpolated images stay unknown.
_COMPOSE_IMAGES = {
    "postgres": "postgresql",
    "mongo": "mongodb",
    "neo4j": "neo4j",
    "rabbitmq": "rabbitmq",
    "redis": "redis",
    "mysql": "mysql",
    "mariadb": "mariadb",
    "elasticsearch": "elasticsearch",
    "docker.elastic.co/elasticsearch/elasticsearch": "elasticsearch",
}


def _infrastructure_image(image: str) -> str | None:
    match = re.fullmatch(
        r"([a-z0-9./_-]+)(?::[A-Za-z0-9_.-]+)?(?:@sha256:[a-f0-9]{64})?",
        image,
    )
    if match is None:
        return None
    name = match.group(1)
    for prefix in ("docker.io/library/", "library/"):
        if name.startswith(prefix) and "/" not in name[len(prefix) :]:
            name = name[len(prefix) :]
            break
    return _COMPOSE_IMAGES.get(name)


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def parse_safe_kubernetes_workload(content: str) -> tuple[tuple[str, str], ...]:
    """Extract literal official images from a single Kubernetes JSON workload.

    No pod environment, command, connection string, or other configuration is
    retained. A declaration is not evidence of deployment or runtime health.
    """
    try:
        doc = json.loads(content, object_pairs_hook=_unique_json_object)
    except ValueError, RecursionError:
        return ()
    return _kubernetes_workload_records(doc)


def _kubernetes_workload_records(doc: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(doc, dict):
        return ()
    kind, api, metadata, spec = (
        doc.get("kind"),
        doc.get("apiVersion"),
        doc.get("metadata"),
        doc.get("spec"),
    )
    if (
        not isinstance(kind, str)
        or not isinstance(metadata, dict)
        or not isinstance(spec, dict)
    ):
        return ()
    name = metadata.get("name")
    if not isinstance(name, str) or not re.fullmatch(
        r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", name
    ):
        return ()
    if kind in {"Deployment", "StatefulSet", "DaemonSet"} and api == "apps/v1":
        template = spec.get("template")
        spec = template.get("spec") if isinstance(template, dict) else None
    elif kind != "Pod" or api != "v1":
        return ()
    if not isinstance(spec, dict) or not isinstance(spec.get("containers"), list):
        return ()
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for container in spec["containers"]:
        if not isinstance(container, dict):
            return ()
        container_name, image = container.get("name"), container.get("image")
        if not isinstance(container_name, str) or not re.fullmatch(
            r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", container_name
        ):
            return ()
        if container_name in seen:
            return ()
        seen.add(container_name)
        if "command" in container or "args" in container or not isinstance(image, str):
            continue
        engine = _infrastructure_image(image)
        if engine is not None:
            found.append((f"{name}/{container_name}", engine))
    return tuple(sorted(found))


class _UniqueSafeLoader(yaml.SafeLoader):  # type: ignore[misc]
    def construct_mapping(self, node: Any, deep: bool = False) -> dict[str, Any]:
        if not isinstance(node, yaml.MappingNode):
            raise ValueError("expected mapping")
        result: dict[str, Any] = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise ValueError("merge keys are unsupported")
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ValueError("invalid or duplicate key")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def parse_safe_kubernetes_yaml(content: str) -> tuple[tuple[str, str], ...]:
    """Parse a bounded YAML subset without aliases, custom tags or duplicate keys."""
    try:
        if len(content.encode("utf-8")) > 1024 * 1024:
            return ()
        depth = 0
        documents = 0
        for index, event in enumerate(yaml.parse(content, Loader=yaml.SafeLoader)):
            if index >= 100_000 or isinstance(event, yaml.AliasEvent):
                return ()
            if (
                getattr(event, "anchor", None) is not None
                or getattr(event, "tag", None) is not None
            ):
                return ()
            if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                depth += 1
                if depth > 64:
                    return ()
            elif isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                depth -= 1
            elif isinstance(event, yaml.DocumentStartEvent):
                documents += 1
                if documents > 32:
                    return ()
        records: dict[str, str] = {}
        for doc in yaml.load_all(content, Loader=_UniqueSafeLoader):
            for name, engine in _kubernetes_workload_records(doc):
                if name in records:
                    return ()
                records[name] = engine
        return tuple(sorted(records.items()))
    except yaml.YAMLError, ValueError, RecursionError, TypeError, UnicodeError:
        return ()


_SAFE_COMPOSE_DB_ENV_KEYS = frozenset(
    {
        "POSTGRES_DB",
        "MYSQL_DATABASE",
        "MARIADB_DATABASE",
        "MONGO_INITDB_DATABASE",
    }
)
_SAFE_HOSTNAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
_SAFE_DB_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _hash_identifier(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _strip_yaml_scalar(raw: str) -> str:
    text = raw.strip()
    if "#" in text and not (text.startswith("'") or text.startswith('"')):
        text = text.split("#", 1)[0].strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        return text[1:-1]
    return text


def parse_safe_compose_service_details(
    content: str,
) -> tuple[tuple[str, str, str | None], ...]:
    """Read simple, literal Compose service, host/alias, port and DB-name facts.

    Unsupported YAML forms and interpolated values are ignored, never guessed.
    Secrets and credentials are never retained.
    """
    in_services = False
    seen_services_section = False
    service: str | None = None
    subsection: str | None = None
    in_network_aliases = False
    found: dict[str, str] = {}
    overridden: set[str] = set()
    seen_services: set[str] = set()
    seen_images: set[str] = set()
    extra_hosts: dict[str, set[str]] = {}
    ports_by_service: dict[str, set[tuple[int, int]]] = {}
    db_by_service: dict[str, set[str]] = {}

    for line in content.splitlines():
        if "\t" in line:
            return ()
        if re.fullmatch(r"services:\s*(?:#.*)?", line):
            if seen_services_section:
                return ()
            seen_services_section = True
            in_services, service, subsection, in_network_aliases = (
                True,
                None,
                None,
                False,
            )
            continue
        if in_services and line and not line[0].isspace() and not line.startswith("#"):
            in_services, service, subsection, in_network_aliases = (
                False,
                None,
                None,
                False,
            )
        if not in_services:
            continue
        match = re.fullmatch(r"  ([A-Za-z0-9][A-Za-z0-9_.-]{0,127}):\s*(?:#.*)?", line)
        if match:
            service = match.group(1)
            subsection = None
            in_network_aliases = False
            if service in seen_services:
                overridden.add(service)
            seen_services.add(service)
            continue
        if (
            line.startswith("  ")
            and not line.startswith("    ")
            and line.strip()
            and not line.lstrip().startswith("#")
        ):
            service = None
            subsection = None
            in_network_aliases = False
            continue
        if service is None:
            continue
        # An image can be reused for setup tasks. Once a service overrides its
        # command or entrypoint the image alone cannot establish its role.
        if re.match(r"    (?:entrypoint|command|build|extends|<<):(?:\s|$)", line):
            overridden.add(service)
        if re.match(r"    image:(?:\s|$)", line):
            if service in seen_images:
                overridden.add(service)
            seen_images.add(service)
        if re.match(r"    [A-Za-z0-9_.-]+:(?:\s|$)", line):
            in_network_aliases = False
            key_match = re.match(r"    ([A-Za-z0-9_.-]+):(?:\s|$)", line)
            subsection = key_match.group(1) if key_match else None
            if subsection == "container_name":
                raw_val = line.split(":", 1)[1]
                val = _strip_yaml_scalar(raw_val)
                if "${" not in val and _SAFE_HOSTNAME_RE.fullmatch(val):
                    extra_hosts.setdefault(service, set()).add(val.lower())
        elif subsection == "ports":
            port_match = re.fullmatch(
                r"\s*-\s*(['\"]?)(?:[0-9.]+:)?"
                r"(?:([0-9]{1,5})|\$\{[A-Za-z_][A-Za-z0-9_]*:-([0-9]{1,5})\})"
                r":([0-9]{1,5})(?:/(?:tcp|udp))?\1\s*(?:#.*)?",
                line,
            )
            if port_match:
                host_port = int(port_match.group(2) or port_match.group(3))
                container_port = int(port_match.group(4))
                if 1 <= host_port <= 65535 and 1 <= container_port <= 65535:
                    ports_by_service.setdefault(service, set()).add(
                        (host_port, container_port)
                    )
        elif subsection == "environment":
            env_kv = re.fullmatch(
                r"      ([A-Za-z_][A-Za-z0-9_]*):\s*(.+?)\s*", line
            ) or re.fullmatch(
                r"      -\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)=(.+?)\1\s*(?:#.*)?", line
            )
            if env_kv:
                if len(env_kv.groups()) == 2:
                    env_key, env_raw = env_kv.group(1), env_kv.group(2)
                    env_val = _strip_yaml_scalar(env_raw)
                else:
                    env_key, env_val = env_kv.group(2), env_kv.group(3)
                if (
                    env_key in _SAFE_COMPOSE_DB_ENV_KEYS
                    and "${" not in env_val
                    and _SAFE_DB_NAME_RE.fullmatch(env_val)
                ):
                    db_by_service.setdefault(service, set()).add(env_val)
        elif subsection == "networks":
            if re.fullmatch(r"      [A-Za-z0-9_.-]+:\s*(?:#.*)?", line):
                in_network_aliases = False
            elif re.fullmatch(r"        aliases:\s*(?:#.*)?", line):
                in_network_aliases = True
            elif in_network_aliases:
                alias_match = re.fullmatch(r"          -\s*(.+?)\s*", line)
                if alias_match:
                    alias_val = _strip_yaml_scalar(alias_match.group(1))
                    if "${" not in alias_val and _SAFE_HOSTNAME_RE.fullmatch(alias_val):
                        extra_hosts.setdefault(service, set()).add(alias_val.lower())
        match = re.fullmatch(
            r"    image:\s*(['\"]?)([a-z0-9./_-]+)"
            r"(?::[A-Za-z0-9_.-]+)?(?:@sha256:[a-f0-9]{64})?\1\s*(?:#.*)?",
            line,
        )
        if match:
            engine = _infrastructure_image(match.group(2))
            if engine is not None:
                found[service] = engine

    results: list[tuple[str, str, str | None]] = []
    for svc in sorted(found):
        if svc in overridden:
            continue
        engine = found[svc]
        meta: dict[str, object] = {}
        svc_hosts = extra_hosts.get(svc, set()) - {svc.lower()}
        if svc_hosts:
            meta["hosts"] = sorted(_hash_identifier(h) for h in svc_hosts)
        svc_ports = ports_by_service.get(svc, set())
        if svc_ports:
            meta["ports"] = [list(p) for p in sorted(svc_ports)]
        svc_dbs = db_by_service.get(svc, set())
        if len(svc_dbs) == 1:
            meta["db"] = _hash_identifier(next(iter(svc_dbs)))
        meta_json = (
            json.dumps(meta, sort_keys=True, separators=(",", ":")) if meta else None
        )
        results.append((svc, engine, meta_json))
    return tuple(results)


def _parse_compose_app_config(
    content: str,
) -> tuple[tuple[tuple[str, str, str], ...], tuple[tuple[str, str], ...]]:
    """Extract separate, literal build contexts and startup-order declarations."""
    in_services = False
    service: str | None = None
    subsection: str | None = None
    build_contexts: dict[str, str] = {}
    ambiguous_contexts: set[str] = set()
    seen_services: set[str] = set()
    depends_on: dict[str, set[str]] = {}

    def record_context(svc: str, value: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", value) or value.startswith("/"):
            ambiguous_contexts.add(svc)
            return
        if svc in build_contexts:
            ambiguous_contexts.add(svc)
        else:
            build_contexts[svc] = value

    for raw_line in content.splitlines():
        if "\t" in raw_line:
            return (), ()
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not line.startswith(" "):
            in_services = line == "services:" or line.startswith("services: ")
            service = None
            subsection = None
            continue
        if not in_services:
            continue
        svc_match = re.fullmatch(r"  ([A-Za-z0-9_.-]+):\s*(?:#.*)?", line)
        if svc_match:
            service = svc_match.group(1)
            if service in seen_services:
                ambiguous_contexts.add(service)
            seen_services.add(service)
            subsection = None
            continue
        if service is None:
            continue
        sub_match = re.fullmatch(r"    ([a-zA-Z0-9_-]+):\s*(.*)", line)
        if sub_match:
            subsection = sub_match.group(1)
            inline_val = sub_match.group(2).strip()
            if subsection == "build" and inline_val and not inline_val.startswith("#"):
                ctx = _strip_yaml_scalar(inline_val)
                record_context(service, ctx)
            elif subsection == "depends_on" and inline_val.startswith("["):
                inner = inline_val.strip("[]")
                for item in inner.split(","):
                    dep = _strip_yaml_scalar(item.strip())
                    if dep and re.fullmatch(r"[A-Za-z0-9_.-]+", dep):
                        depends_on.setdefault(service, set()).add(dep)
            continue
        if subsection == "build":
            ctx_match = re.fullmatch(r"      context:\s*(.+?)\s*(?:#.*)?", line)
            if ctx_match:
                ctx = _strip_yaml_scalar(ctx_match.group(1))
                record_context(service, ctx)
        elif subsection == "depends_on":
            list_match = re.fullmatch(r"      -\s*(.+?)\s*(?:#.*)?", line)
            map_match = re.fullmatch(r"      ([A-Za-z0-9_.-]+):\s*(?:#.*)?", line)
            dep_name = (
                _strip_yaml_scalar(list_match.group(1))
                if list_match
                else (map_match.group(1) if map_match else None)
            )
            if dep_name and re.fullmatch(r"[A-Za-z0-9_.-]+", dep_name):
                depends_on.setdefault(service, set()).add(dep_name)
    results: list[tuple[str, str, str]] = []
    for svc in sorted(depends_on):
        ctx = "" if svc in ambiguous_contexts else build_contexts.get(svc, "")
        for dep in sorted(depends_on[svc]):
            results.append((svc, ctx, dep))
    contexts = tuple(
        (svc, ctx)
        for svc, ctx in sorted(build_contexts.items())
        if svc not in ambiguous_contexts
    )
    return tuple(results), contexts


def parse_safe_compose_app_links(content: str) -> tuple[tuple[str, str, str], ...]:
    """Return safe (service, build_context_or_empty, depends_on_service) links."""
    return _parse_compose_app_config(content)[0]


def parse_safe_prisma_datasource(content: str) -> dict[str, str | None]:
    """Extract safe datasource provider -> env var name from schema.prisma."""
    provider_map = {
        "postgresql": "postgresql",
        "postgres": "postgresql",
        "mysql": "mysql",
        "sqlite": "sqlite",
        "mongodb": "mongodb",
        "sqlserver": "mssql",
    }
    found: dict[str, str | None] = {}
    for block in re.finditer(
        r"\bdatasource\s+[A-Za-z_][A-Za-z0-9_]*\s*\{([^}]*)\}",
        content,
        re.DOTALL,
    ):
        body = block.group(1)
        prov_match = re.search(r'\bprovider\s*=\s*"([A-Za-z0-9_-]+)"', body)
        if not prov_match:
            continue
        engine = provider_map.get(prov_match.group(1).lower())
        if engine is None:
            continue
        env_match = re.search(r'\burl\s*=\s*env\(\s*"([A-Z0-9_]{2,64})"\s*\)', body)
        found[engine] = env_match.group(1) if env_match else None
    return found


def parse_safe_compose_services(content: str) -> tuple[tuple[str, str], ...]:
    """Read only simple, literal Compose service/image declarations.

    Unsupported YAML forms are ignored, never guessed. This is not a general
    YAML parser and makes no claim that declared services are running.
    """
    return tuple(
        (service, engine)
        for service, engine, _ in parse_safe_compose_service_details(content)
    )


_COMPOSE_ENV_DEFAULT_PORTS = {
    "postgresql": 5432,
    "mysql": 3306,
    "oracle": 1521,
    "amqp": 5672,
    "amqps": 5671,
    "redis": 6379,
    "rediss": 6380,
    "neo4j": 7687,
    "elasticsearch": 9200,
}
_COMPOSE_LOOPBACK = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})


def _safe_compose_env_endpoint(env_key: str, raw_url: str) -> tuple[str, str] | None:
    """Hash a literal Compose env URL without retaining credentials or raw URLs."""
    from urllib.parse import urlsplit

    if "${" in raw_url or "://" not in raw_url:
        return None
    scheme = raw_url.partition("://")[0].lower()
    engine: str | None = None
    allow_db = False
    if scheme in {"amqp", "amqps", "redis", "rediss"}:
        engine = scheme
    elif scheme in {"bolt", "bolt+s", "bolt+ssc", "neo4j", "neo4j+s", "neo4j+ssc"}:
        engine = "neo4j"
    elif scheme in {"http", "https"} and any(
        tok in env_key.upper() for tok in ("ELASTIC", "SEARCH")
    ):
        engine = "elasticsearch"
    else:
        db_match = re.fullmatch(
            r"(postgresql|mysql|sqlite|oracle)(?:\+[a-zA-Z0-9_]+)?", scheme
        )
        if db_match:
            engine = db_match.group(1)
            allow_db = True
    if engine is None:
        return None
    try:
        parsed = urlsplit(raw_url)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if (
        not host
        or port == 0
        or parsed.query
        or parsed.fragment
        or not _SAFE_HOSTNAME_RE.fullmatch(host.lower())
    ):
        return None
    norm_host = host.lower()
    db_name: str | None = None
    if allow_db:
        if not re.fullmatch(r"/[A-Za-z0-9_-]{1,64}", parsed.path):
            return None
        db_name = parsed.path[1:]
    elif parsed.path not in {"", "/", "//"}:
        return None
    eff_port = port if port is not None else _COMPOSE_ENV_DEFAULT_PORTS.get(engine)
    payload: dict[str, object] = {"h": _hash_identifier(norm_host)}
    if eff_port is not None:
        payload["p"] = eff_port
    if norm_host in _COMPOSE_LOOPBACK:
        payload["local"] = True
    if db_name is not None:
        payload["db"] = _hash_identifier(db_name)
        payload["ep"] = _hash_identifier(
            f"{engine}\0{norm_host}\0{eff_port}\0{db_name}"
        )
    else:
        payload["ep"] = _hash_identifier(f"{engine}\0{norm_host}\0{eff_port}")
    return engine, json.dumps(payload, sort_keys=True, separators=(",", ":"))


def parse_safe_compose_env_endpoints(
    content: str,
) -> tuple[tuple[str, str, str, str], ...]:
    """Extract hashed infrastructure endpoint refs from Compose environment blocks.

    Returns sorted (service, env_key, engine, endpoint_json) tuples.
    """
    in_services = False
    seen_services_section = False
    service: str | None = None
    in_env = False
    found: set[tuple[str, str, str, str]] = set()
    for line in content.splitlines():
        if "\t" in line:
            return ()
        if re.fullmatch(r"services:\s*(?:#.*)?", line):
            if seen_services_section:
                return ()
            seen_services_section = True
            in_services, service, in_env = True, None, False
            continue
        if in_services and line and not line[0].isspace() and not line.startswith("#"):
            in_services, service, in_env = False, None, False
        if not in_services:
            continue
        svc_match = re.fullmatch(
            r"  ([A-Za-z0-9][A-Za-z0-9_.-]{0,127}):\s*(?:#.*)?", line
        )
        if svc_match:
            service = svc_match.group(1)
            in_env = False
            continue
        if (
            line.startswith("  ")
            and not line.startswith("    ")
            and line.strip()
            and not line.lstrip().startswith("#")
        ):
            service, in_env = None, False
            continue
        if service is None:
            continue
        if re.match(r"    [A-Za-z0-9_.-]+:(?:\s|$)", line):
            in_env = bool(re.fullmatch(r"    environment:\s*(?:#.*)?", line))
            continue
        if not in_env:
            continue
        env_kv = re.fullmatch(
            r"      ([A-Za-z_][A-Za-z0-9_]*):\s*(.+?)\s*", line
        ) or re.fullmatch(
            r"      -\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)=(.+?)\1\s*(?:#.*)?", line
        )
        if not env_kv:
            continue
        if len(env_kv.groups()) == 2:
            env_key, env_val = env_kv.group(1), _strip_yaml_scalar(env_kv.group(2))
        else:
            env_key, env_val = env_kv.group(2), env_kv.group(3)
        parsed = _safe_compose_env_endpoint(env_key, env_val)
        if parsed is not None:
            engine, desc = parsed
            found.add((service, env_key, engine, desc))
    return tuple(sorted(found))


def _validate_manifest_content(artifact: AnalysisArtifact, content: bytes) -> None:
    if not _SHA256_HEX_RE.fullmatch(artifact.content_hash):
        return
    if len(content) != artifact.size_bytes:
        raise ValueError("manifest content size did not match immutable metadata")
    actual = hashlib.sha256(content).hexdigest()
    if actual.lower() != artifact.content_hash.lower():
        raise ValueError("manifest content hash did not match immutable metadata")


def _safe_dependency_version(value: object) -> str | None:
    """Retain registry-style version constraints, never URLs or local paths."""
    if value is None:
        return None
    version = str(value).strip()
    if not version or len(version) > 128:
        return None
    if any(marker in version for marker in ("://", "@", "/", "\\", "#", "%")):
        return None
    return version if _SAFE_VERSION_RE.fullmatch(version) else None


def _package_json_dependency_records(
    content: str,
) -> tuple[tuple[str, str | None, str, bool], ...]:
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("package.json root must be a JSON object")
    records: list[tuple[str, str | None, str, bool]] = []
    for section in ("dependencies", "devDependencies", "peerDependencies"):
        values = data.get(section)
        if not isinstance(values, dict):
            continue
        for raw_name, raw_version in values.items():
            name = str(raw_name).lower().strip()
            if not _PACKAGE_NAME_RE.fullmatch(name):
                continue
            records.append(
                (
                    name,
                    _safe_dependency_version(raw_version),
                    section,
                    section == "devDependencies",
                )
            )
    return tuple(sorted(records, key=lambda item: (item[2], item[0], item[1] or "")))


def _is_detection_eligible(entry: ArtifactInventoryEntry) -> bool:
    return (
        entry.analysis_role
        in (ArtifactAnalysisRole.CONFIGURATION, ArtifactAnalysisRole.SEMANTIC)
        and entry.processing_outcome
        not in (ArtifactProcessingOutcome.EXCLUDED, ArtifactProcessingOutcome.FAILED)
        and not entry.is_sensitive
    )


def parse_safe_requirements_txt(content: str) -> dict[str, str | None]:
    """Extract allowlisted package names and versions from requirements.txt."""
    dependencies: dict[str, str | None] = {}
    for line in content.splitlines():
        clean = line.strip()
        if not clean or clean.startswith("#") or clean.startswith("-"):
            continue
        clean = clean.split(" #", 1)[0].strip()
        match = _PYTHON_REQUIREMENT_NAME_RE.match(clean)
        if match is None:
            continue
        package_name = match.group("name").lower()
        remainder = clean[match.end() :].split(";", 1)[0].strip()
        # PEP 508 direct references may contain embedded credentials. The package
        # identity is useful evidence; the literal locator never is.
        version = None
        if not remainder.startswith("@"):
            for operator in ("==", ">=", "<=", "~=", "!=", ">", "<"):
                if remainder.startswith(operator):
                    version = _safe_dependency_version(
                        remainder[len(operator) :].strip()
                    )
                    break
        dependencies[package_name] = version
    return dependencies


def parse_safe_package_json(content: str) -> dict[str, str | None]:
    """Extract allowlisted dependencies from package.json without secrets."""
    return {
        name: version
        for name, version, _, _ in _package_json_dependency_records(content)
    }


class DetectionService:
    """Performs metadata/manifest-based language, runtime, and candidate
    framework detection.
    """

    def detect_languages(
        self, inventory: Iterable[ArtifactInventoryEntry]
    ) -> tuple[LanguageDetection, ...]:
        """Produce language detections for all inventory entries with
        identified languages.
        """
        detections: list[LanguageDetection] = []
        for entry in inventory:
            if entry.detected_language and _is_detection_eligible(entry):
                detections.append(
                    LanguageDetection(
                        artifact_id=entry.artifact_id,
                        path=entry.path,
                        language=entry.detected_language,
                        confidence="confirmed",
                        evidence_signals=(f"extension_match:{entry.path}",),
                    )
                )
        return tuple(sorted(detections, key=lambda d: d.path))

    def detect_runtimes(
        self, inventory: Iterable[ArtifactInventoryEntry]
    ) -> tuple[RuntimeDetection, ...]:
        """Detect execution runtimes (python, node, browser) from inventory metadata."""
        runtimes: list[RuntimeDetection] = []
        eligible = tuple(entry for entry in inventory if _is_detection_eligible(entry))
        paths = [e.path.lower() for e in eligible]
        langs = {e.detected_language for e in eligible if e.detected_language}

        has_python = "python" in langs or any(
            p.endswith(("requirements.txt", "pipfile", "pyproject.toml")) for p in paths
        )
        if has_python:
            runtimes.append(
                RuntimeDetection(
                    runtime="python",
                    target="cpython",
                    evidence_signals=("python_sources_or_manifests_present",),
                )
            )

        has_node = any(
            lang_name in langs for lang_name in ("javascript", "typescript")
        ) or any(p.endswith("package.json") for p in paths)
        if has_node:
            runtimes.append(
                RuntimeDetection(
                    runtime="node",
                    target="nodejs",
                    evidence_signals=("node_sources_or_package_json_present",),
                )
            )

        has_browser = any(lang_name in langs for lang_name in ("jsx", "tsx")) or any(
            p.endswith(
                ("index.html", "vite.config.js", "vite.config.ts", "next.config.js")
            )
            for p in paths
        )
        if has_browser:
            runtimes.append(
                RuntimeDetection(
                    runtime="browser",
                    target="web",
                    evidence_signals=("ui_markup_or_components_present",),
                )
            )

        return tuple(sorted(runtimes, key=lambda r: r.runtime))

    def detect_framework_candidates(
        self,
        artifacts: Iterable[AnalysisArtifact],
        inventory: Iterable[ArtifactInventoryEntry],
        content_reader: ArtifactContentReader | None = None,
        analysis_id: UUID | None = None,
        manifest_documents: list[SyntaxDocument] | None = None,
    ) -> tuple[
        tuple[FrameworkDetection, ...],
        tuple[DetectionEvidence, ...],
        tuple[AnalysisDiagnostic, ...],
    ]:
        """Detect preliminary framework candidates from path signals and
        permitted manifests.
        """
        artifacts_by_path = {a.path.replace("\\", "/"): a for a in artifacts}
        inv_by_path = {e.path.replace("\\", "/"): e for e in inventory}
        detections: list[FrameworkDetection] = []
        evidence_list: list[DetectionEvidence] = []
        diagnostics: list[AnalysisDiagnostic] = []

        manifest_dependencies: dict[str, list[tuple[str, UUID, str | None]]] = {}

        # Safely read permitted manifests if content reader is available
        if content_reader is not None:
            for path, art in sorted(artifacts_by_path.items()):
                entry = inv_by_path.get(path)
                if entry is None:
                    continue

                # Gate: strictly skip ineligible, ignored, sensitive,
                # or excluded entries
                if not _is_detection_eligible(entry):
                    continue

                posix_parts = PurePosixPath(path).parts
                if any(
                    p.lower()
                    in (
                        "node_modules",
                        ".venv",
                        "venv",
                        "__pycache__",
                        "dist",
                        "build",
                    )
                    for p in posix_parts
                ):
                    continue

                posix_name = PurePosixPath(path).name.lower()
                if is_compose_filename(posix_name):
                    try:
                        content_bytes = content_reader.read_bytes(
                            art, max_bytes=1024 * 1024
                        )
                        _validate_manifest_content(art, content_bytes)
                        text_content = content_bytes.decode("utf-8", errors="strict")
                        service_details = parse_safe_compose_service_details(
                            text_content
                        )
                        env_endpoints = parse_safe_compose_env_endpoints(text_content)
                        app_links, build_contexts = _parse_compose_app_config(
                            text_content
                        )
                        if manifest_documents is not None and (
                            service_details
                            or env_endpoints
                            or app_links
                            or build_contexts
                        ):
                            manifest_documents.append(
                                _manifest_document(
                                    art,
                                    path,
                                    content_bytes,
                                    "compose_service",
                                    {svc: eng for svc, eng, _ in service_details},
                                    compose_details=service_details,
                                    compose_env_endpoints=env_endpoints,
                                    compose_app_links=app_links,
                                    compose_build_contexts=build_contexts,
                                )
                            )
                    except UnicodeDecodeError, ValueError, OSError:
                        # Fail closed for unparseable or unreadable declarations.
                        continue
                elif posix_name != "package.json" and is_kubernetes_manifest_path(path):
                    try:
                        content_bytes = content_reader.read_bytes(
                            art, max_bytes=1024 * 1024
                        )
                        _validate_manifest_content(art, content_bytes)
                        content = content_bytes.decode("utf-8", errors="strict")
                        workloads = (
                            parse_safe_kubernetes_workload(content)
                            if posix_name.endswith(".json")
                            else parse_safe_kubernetes_yaml(content)
                        )
                        if manifest_documents is not None and workloads:
                            manifest_documents.append(
                                _manifest_document(
                                    art,
                                    path,
                                    content_bytes,
                                    "kubernetes_workload",
                                    dict(workloads),
                                )
                            )
                    except UnicodeDecodeError, ValueError, OSError:
                        continue
                elif posix_name == "schema.prisma" or posix_name.endswith(".prisma"):
                    try:
                        content_bytes = content_reader.read_bytes(
                            art, max_bytes=1024 * 1024
                        )
                        _validate_manifest_content(art, content_bytes)
                        prisma_deps = parse_safe_prisma_datasource(
                            content_bytes.decode("utf-8", errors="strict")
                        )
                        if manifest_documents is not None and prisma_deps:
                            manifest_documents.append(
                                _manifest_document(
                                    art,
                                    path,
                                    content_bytes,
                                    "prisma_datasource",
                                    prisma_deps,
                                )
                            )
                    except UnicodeDecodeError, ValueError, OSError:
                        continue
                elif posix_name == "package.json":
                    try:
                        content_bytes = content_reader.read_bytes(
                            art, max_bytes=1024 * 1024
                        )
                        _validate_manifest_content(art, content_bytes)
                        text = content_bytes.decode("utf-8", errors="strict")
                        try:
                            pkg_deps = parse_safe_package_json(text)
                            for name, version in sorted(pkg_deps.items()):
                                manifest_dependencies.setdefault(name, []).append(
                                    (path, art.id, version)
                                )
                            if manifest_documents is not None:
                                manifest_documents.append(
                                    _manifest_document(
                                        art,
                                        path,
                                        content_bytes,
                                        "package_json",
                                        pkg_deps,
                                    )
                                )
                        except Exception as json_err:
                            diagnostics.append(
                                AnalysisDiagnostic(
                                    id=uuid5(
                                        analysis_id or art.id,
                                        f"m2:manifest_syntax_error:{path}",
                                    ),
                                    analysis_id=analysis_id or art.id,
                                    code="manifest_syntax_error",
                                    category=DiagnosticCategory.PARSING,
                                    severity=DiagnosticSeverity.WARNING,
                                    scope=DiagnosticScope.FILE,
                                    message=(
                                        f"Failed to parse package.json at {path} "
                                        f"({type(json_err).__name__})"
                                    ),
                                    retryability=FailureRetryability.NON_RETRYABLE,
                                    created_at=datetime.now(UTC),
                                    stage="framework_detection",
                                    artifact_id=art.id,
                                    artifact_path=path,
                                )
                            )
                    except UnicodeDecodeError as decode_err:
                        diagnostics.append(
                            AnalysisDiagnostic(
                                id=uuid5(
                                    analysis_id or art.id,
                                    f"m2:manifest_decode_failed:{path}",
                                ),
                                analysis_id=analysis_id or art.id,
                                code="manifest_decode_failed",
                                category=DiagnosticCategory.PARSING,
                                severity=DiagnosticSeverity.WARNING,
                                scope=DiagnosticScope.FILE,
                                message=(
                                    f"Manifest at {path} is not valid UTF-8 "
                                    f"(byte {decode_err.start})"
                                ),
                                retryability=FailureRetryability.NON_RETRYABLE,
                                created_at=datetime.now(UTC),
                                stage="framework_detection",
                                artifact_id=art.id,
                                artifact_path=path,
                            )
                        )
                    except Exception as read_err:
                        diagnostics.append(
                            AnalysisDiagnostic(
                                id=uuid5(
                                    analysis_id or art.id,
                                    f"m2:manifest_read_failed:{path}",
                                ),
                                analysis_id=analysis_id or art.id,
                                code="manifest_read_failed",
                                category=DiagnosticCategory.PARSING,
                                severity=DiagnosticSeverity.WARNING,
                                scope=DiagnosticScope.FILE,
                                message=(
                                    f"Failed to read manifest at {path} "
                                    f"({type(read_err).__name__})"
                                ),
                                retryability=FailureRetryability.NON_RETRYABLE,
                                created_at=datetime.now(UTC),
                                stage="framework_detection",
                                artifact_id=art.id,
                                artifact_path=path,
                            )
                        )
                elif posix_name == "pyproject.toml":
                    try:
                        import tomllib

                        content_bytes = content_reader.read_bytes(
                            art, max_bytes=1024 * 1024
                        )
                        _validate_manifest_content(art, content_bytes)
                        text = content_bytes.decode("utf-8", errors="strict")
                        parsed_toml = tomllib.loads(text)
                        proj = parsed_toml.get("project")
                        deps = (
                            proj.get("dependencies") if isinstance(proj, dict) else None
                        )
                        if isinstance(deps, list):
                            dep_lines = [d for d in deps if isinstance(d, str)]
                            requirements = parse_safe_requirements_txt(
                                "\n".join(dep_lines)
                            )
                            for name, version in sorted(requirements.items()):
                                manifest_dependencies.setdefault(name, []).append(
                                    (path, art.id, version)
                                )
                            if manifest_documents is not None and requirements:
                                manifest_documents.append(
                                    _manifest_document(
                                        art,
                                        path,
                                        content_bytes,
                                        "pyproject_toml",
                                        requirements,
                                    )
                                )
                    except Exception:
                        continue
                elif posix_name == "requirements.txt":
                    try:
                        content_bytes = content_reader.read_bytes(
                            art, max_bytes=1024 * 1024
                        )
                        _validate_manifest_content(art, content_bytes)
                        text = content_bytes.decode("utf-8", errors="strict")
                        requirements = parse_safe_requirements_txt(text)
                        for name, version in sorted(requirements.items()):
                            manifest_dependencies.setdefault(name, []).append(
                                (path, art.id, version)
                            )
                        if manifest_documents is not None:
                            manifest_documents.append(
                                _manifest_document(
                                    art,
                                    path,
                                    content_bytes,
                                    "requirements_txt",
                                    requirements,
                                )
                            )
                    except UnicodeDecodeError as decode_err:
                        diagnostics.append(
                            AnalysisDiagnostic(
                                id=uuid5(
                                    analysis_id or art.id,
                                    f"m2:manifest_decode_failed:{path}",
                                ),
                                analysis_id=analysis_id or art.id,
                                code="manifest_decode_failed",
                                category=DiagnosticCategory.PARSING,
                                severity=DiagnosticSeverity.WARNING,
                                scope=DiagnosticScope.FILE,
                                message=(
                                    f"Manifest at {path} is not valid UTF-8 "
                                    f"(byte {decode_err.start})"
                                ),
                                retryability=FailureRetryability.NON_RETRYABLE,
                                created_at=datetime.now(UTC),
                                stage="framework_detection",
                                artifact_id=art.id,
                                artifact_path=path,
                            )
                        )
                    except Exception as read_err:
                        diagnostics.append(
                            AnalysisDiagnostic(
                                id=uuid5(
                                    analysis_id or art.id,
                                    f"m2:manifest_read_failed:{path}",
                                ),
                                analysis_id=analysis_id or art.id,
                                code="manifest_read_failed",
                                category=DiagnosticCategory.PARSING,
                                severity=DiagnosticSeverity.WARNING,
                                scope=DiagnosticScope.FILE,
                                message=(
                                    f"Failed to read manifest at {path} "
                                    f"({type(read_err).__name__})"
                                ),
                                retryability=FailureRetryability.NON_RETRYABLE,
                                created_at=datetime.now(UTC),
                                stage="framework_detection",
                                artifact_id=art.id,
                                artifact_path=path,
                            )
                        )

        inv_paths = {e.path.lower(): e for e in inventory if _is_detection_eligible(e)}

        def dependency_signals(
            framework: str, *package_names: str
        ) -> tuple[list[str], str | None]:
            signals: list[str] = []
            versions: set[str] = set()
            all_records: list[tuple[str, UUID, str | None, str]] = []
            for package_name in package_names:
                records = sorted(
                    manifest_dependencies.get(package_name, ()),
                    key=lambda record: (record[0], str(record[1]), record[2] or ""),
                )
                if records:
                    signals.append(f"dependency:{package_name}")
                for path, artifact_id, version in records:
                    all_records.append((path, artifact_id, version, package_name))
                    if version:
                        versions.add(version)
                    evidence_list.append(
                        DetectionEvidence(
                            artifact_id=artifact_id,
                            path=path,
                            signal_code=f"{framework}_dependency",
                            observed_token=package_name,
                            analyzer_id="m2_preliminary_detector",
                            polarity="supporting",
                        )
                    )
            if len(versions) > 1:
                for path, artifact_id, _, package_name in all_records:
                    evidence_list.append(
                        DetectionEvidence(
                            artifact_id=artifact_id,
                            path=path,
                            signal_code=f"{framework}_dependency_version_conflict",
                            observed_token=package_name,
                            analyzer_id="m2_preliminary_detector",
                            polarity="conflicting",
                        )
                    )
            return signals, next(iter(versions)) if len(versions) == 1 else None

        # 1. Django
        django_signals, django_version = dependency_signals("django", "django")
        for path_key, entry in inv_paths.items():
            if PurePosixPath(path_key).name in ("manage.py", "wsgi.py", "asgi.py"):
                django_signals.append(f"path_signal:{entry.path}")
                evidence_list.append(
                    DetectionEvidence(
                        artifact_id=entry.artifact_id,
                        path=entry.path,
                        signal_code="django_path_marker",
                        observed_token=PurePosixPath(entry.path).name,
                        analyzer_id="m2_preliminary_detector",
                        polarity="supporting",
                    )
                )
        if django_signals:
            detections.append(
                FrameworkDetection(
                    framework="django",
                    status="candidate",
                    version=django_version,
                    evidence_signals=tuple(django_signals),
                )
            )

        # 2. Flask
        flask_signals, flask_version = dependency_signals("flask", "flask")
        if flask_signals:
            detections.append(
                FrameworkDetection(
                    framework="flask",
                    status="candidate",
                    version=flask_version,
                    evidence_signals=tuple(flask_signals),
                )
            )

        # 3. FastAPI
        fastapi_signals, fastapi_version = dependency_signals("fastapi", "fastapi")
        if fastapi_signals:
            detections.append(
                FrameworkDetection(
                    framework="fastapi",
                    status="candidate",
                    version=fastapi_version,
                    evidence_signals=tuple(fastapi_signals),
                )
            )

        # 4. Express
        express_signals, express_version = dependency_signals("express", "express")
        if express_signals:
            detections.append(
                FrameworkDetection(
                    framework="express",
                    status="candidate",
                    version=express_version,
                    evidence_signals=tuple(express_signals),
                )
            )

        # 5. NestJS
        nestjs_signals, nestjs_version = dependency_signals(
            "nestjs", "@nestjs/core", "@nestjs/common"
        )
        if nestjs_signals:
            nestjs_signals = ["dependency:@nestjs"]
        for path_key, entry in inv_paths.items():
            if PurePosixPath(path_key).name == "nest-cli.json":
                nestjs_signals.append("path_signal:nest-cli.json")
                evidence_list.append(
                    DetectionEvidence(
                        artifact_id=entry.artifact_id,
                        path=entry.path,
                        signal_code="nest_cli_config",
                        observed_token="nest-cli.json",
                        analyzer_id="m2_preliminary_detector",
                        polarity="supporting",
                    )
                )
        if nestjs_signals:
            detections.append(
                FrameworkDetection(
                    framework="nestjs",
                    status="candidate",
                    version=nestjs_version,
                    evidence_signals=tuple(nestjs_signals),
                )
            )

        # 6. Next.js
        nextjs_signals, nextjs_version = dependency_signals("nextjs", "next")
        for path_key, entry in inv_paths.items():
            next_path = PurePosixPath(path_key)
            if next_path.name in (
                "next.config.js",
                "next.config.mjs",
                "next.config.ts",
            ):
                nextjs_signals.append(f"path_signal:{entry.path}")
                evidence_list.append(
                    DetectionEvidence(
                        artifact_id=entry.artifact_id,
                        path=entry.path,
                        signal_code="next_config",
                        observed_token=PurePosixPath(entry.path).name,
                        analyzer_id="m2_preliminary_detector",
                        polarity="supporting",
                    )
                )
            elif (
                next_path.name.startswith(("page.", "route."))
                and "app" in next_path.parts
            ) or "pages" in next_path.parts:
                nextjs_signals.append(f"path_signal:{entry.path}")
                evidence_list.append(
                    DetectionEvidence(
                        artifact_id=entry.artifact_id,
                        path=entry.path,
                        signal_code="next_route_convention",
                        observed_token=next_path.name,
                        analyzer_id="m2_preliminary_detector",
                        polarity="supporting",
                    )
                )
        if nextjs_signals:
            detections.append(
                FrameworkDetection(
                    framework="nextjs",
                    status="candidate",
                    version=nextjs_version,
                    evidence_signals=tuple(nextjs_signals),
                )
            )

        sorted_detections = tuple(sorted(detections, key=lambda d: d.framework))
        sorted_evidence = tuple(
            sorted(evidence_list, key=lambda e: (e.path, e.signal_code))
        )
        return sorted_detections, sorted_evidence, tuple(diagnostics)

    def finalize_framework_detections(
        self,
        candidates: Iterable[FrameworkDetection],
        syntax_documents: Iterable[SyntaxDocument],
    ) -> tuple[FrameworkDetection, ...]:
        """Finalize candidate state from the already-produced generic facts.

        This method never parses source and never creates framework-specific facts.
        A manifest/path-only candidate remains ``supported``; an allowlisted generic
        import signal upgrades it to ``confirmed``.
        """
        module_frameworks: tuple[tuple[str, tuple[str, ...]], ...] = (
            ("django", ("django",)),
            ("flask", ("flask",)),
            ("fastapi", ("fastapi",)),
            ("express", ("express",)),
            ("nestjs", ("@nestjs/",)),
            ("nextjs", ("next", "next/")),
        )
        imported_modules = {
            fact.source_module
            for document in syntax_documents
            if document.parse_status.value != "failed"
            for fact in document.facts
            if isinstance(fact, ImportFact)
        }
        candidate_map = {candidate.framework: candidate for candidate in candidates}
        finalized: list[FrameworkDetection] = []
        for framework, prefixes in module_frameworks:
            candidate = candidate_map.get(framework)
            syntax_matches = sorted(
                module
                for module in imported_modules
                if any(
                    (
                        module.startswith(prefix)
                        if prefix.endswith("/")
                        else module == prefix
                    )
                    for prefix in prefixes
                )
            )
            if candidate is None and not syntax_matches:
                continue
            signals = list(candidate.evidence_signals if candidate else ())
            signals.extend(f"syntax_import:{module}" for module in syntax_matches)
            independent_candidate_signals = {
                (
                    "dependency"
                    if signal.startswith("dependency:")
                    else "path" if signal.startswith("path_signal:") else signal
                )
                for signal in signals
            }
            corroborated_candidate = len(independent_candidate_signals) >= 2
            finalized.append(
                FrameworkDetection(
                    framework=framework,
                    status=(
                        "confirmed"
                        if syntax_matches or corroborated_candidate
                        else "supported"
                    ),
                    version=candidate.version if candidate else None,
                    evidence_signals=tuple(sorted(set(signals))),
                )
            )
        return tuple(finalized)


def _manifest_document(
    artifact: AnalysisArtifact,
    path: str,
    content: bytes,
    manifest_type: str,
    dependencies: dict[str, str | None],
    *,
    compose_details: tuple[tuple[str, str, str | None], ...] = (),
    compose_env_endpoints: tuple[tuple[str, str, str, str], ...] = (),
    compose_app_links: tuple[tuple[str, str, str], ...] = (),
    compose_build_contexts: tuple[tuple[str, str], ...] = (),
) -> SyntaxDocument:
    """Build safe dependency facts from one already-read permitted manifest."""
    dependency_records: list[tuple[str, str | None, str | None, bool, str]] = []
    if manifest_type == "package_json":
        dependency_records.extend(
            (name, ver, scope, is_dev, manifest_type)
            for name, ver, scope, is_dev in _package_json_dependency_records(
                content.decode("utf-8")
            )
        )
    elif manifest_type == "compose_service" and (
        compose_details
        or compose_env_endpoints
        or compose_app_links
        or compose_build_contexts
    ):
        dependency_records.extend(
            (engine, meta_json, service, False, "compose_service")
            for service, engine, meta_json in compose_details
        )
        dependency_records.extend(
            (engine, desc_json, f"{service}:{env_key}", False, "compose_env_endpoint")
            for service, env_key, engine, desc_json in compose_env_endpoints
        )
        dependency_records.extend(
            (dep_svc, build_ctx or None, app_svc, False, "compose_depends_on")
            for app_svc, build_ctx, dep_svc in compose_app_links
        )
        dependency_records.extend(
            ("build", context, service, False, "compose_build_context")
            for service, context in compose_build_contexts
        )
    elif manifest_type in {"compose_service", "kubernetes_workload"}:
        dependency_records.extend(
            (engine, None, service, False, manifest_type)
            for service, engine in dependencies.items()
            if engine is not None
        )
    else:
        dependency_records.extend(
            (name, version, "runtime", False, manifest_type)
            for name, version in dependencies.items()
        )
    facts = tuple(
        ManifestFact(
            fact_key=build_fact_key(
                path,
                "manifest_dependency",
                f"{mtype}:{scope}:{name}",
                None,
            ),
            manifest_type=mtype,
            name=name,
            version=version,
            scope=scope,
            is_dev=is_dev,
            raw_key=name,
            range=None,
        )
        for name, version, scope, is_dev, mtype in sorted(
            dependency_records,
            key=lambda record: (record[4], record[2] or "", record[0], record[1] or ""),
        )
    )
    return SyntaxDocument(
        artifact_id=artifact.id,
        path=path,
        content_hash=artifact.content_hash,
        language=manifest_type,
        language_version=None,
        parser_adapter_id="safe-manifest",
        parser_adapter_version=(
            "1.0.4" if manifest_type == "compose_service" else "1.0.0"
        ),
        grammar_abi_version=None,
        parse_status=ParseStatus.PARSED,
        encoding_metadata=SourceEncodingMetadata(
            detected_encoding="utf-8",
            has_bom=False,
            line_count=content.count(b"\n") + 1,
            byte_count=len(content),
            is_utf8_clean=True,
        ),
        facts=sort_facts(facts),
        diagnostic_ids=(),
    )
