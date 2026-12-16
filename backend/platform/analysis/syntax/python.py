"""Python built-in AST parser and parser-neutral generic fact extraction."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Callable
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from backend.platform.analysis.domain.constants import DiagnosticSeverity
from backend.platform.analysis.syntax.base import (
    ParserAdapter,
    ParserRequest,
    ParserResult,
    SourceEncodingError,
    create_parsing_diagnostic,
    normalize_source_encoding,
)
from backend.platform.analysis.syntax.limits import (
    FactAccumulator,
    FactLimitExceededError,
)
from backend.platform.analysis.syntax.model import (
    DeclarationFact,
    DeclarationKind,
    ExportFact,
    ExportKind,
    ImportFact,
    ImportKind,
    ManifestFact,
    ParseStatus,
    ReferenceFact,
    ReferenceKind,
    SourceEncodingMetadata,
    SourceRange,
    SyntaxDocument,
    SyntaxFact,
    build_fact_key,
    sort_facts,
)

_SAFE_DOTTED_NAME = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$")
_MAX_SIGNATURE_CHARS = 2_048
_DJANGO_DATABASE_ENGINES = {
    "django.db.backends.postgresql": "postgresql",
    "django.db.backends.postgresql_psycopg2": "postgresql",
    "django.db.backends.mysql": "mysql",
    "django.db.backends.sqlite3": "sqlite",
    "django.db.backends.oracle": "oracle",
}
_HTTP_METHOD_BY_SUFFIX = {
    "get": "GET",
    "post": "POST",
    "put": "PUT",
    "patch": "PATCH",
    "delete": "DELETE",
    "options": "OPTIONS",
    "head": "HEAD",
    "websocket": "WEBSOCKET",
    "route": "GET",
}


def _safe_route_path(value: object) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 2_048:
        return None
    if "://" in value or any(ord(char) < 32 for char in value):
        return None
    return value


def _is_django_starter_sqlite_name(node: ast.AST) -> bool:
    """Return True if NAME matches unmodified django-admin startproject sqlite3."""
    if isinstance(node, ast.Constant) and node.value == "db.sqlite3":
        return True
    if (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Div)
        and isinstance(node.left, ast.Name)
        and node.left.id == "BASE_DIR"
        and isinstance(node.right, ast.Constant)
        and node.right.value == "db.sqlite3"
    ):
        return True
    if (
        isinstance(node, ast.Call)
        and PythonAstAdapter._dotted_name(node.func) == "os.path.join"
        and len(node.args) == 2
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id == "BASE_DIR"
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "db.sqlite3"
    ):
        return True
    return False


def _literal_database_configurations(
    tree: ast.Module,
) -> tuple[tuple[str, str, bool, ast.AST], ...]:
    """Extract only literal Django engine declarations, never connection values."""
    assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "DATABASES"
        and isinstance(node.value, ast.Dict)
    ]
    if len(assignments) != 1:
        return ()
    uses = sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id == "DATABASES"
    )
    if uses != 1:
        return ()
    databases = assignments[0].value
    assert isinstance(databases, ast.Dict)
    found: list[tuple[str, str, bool, ast.AST]] = []
    aliases: set[str] = set()
    for key, value in zip(databases.keys, databases.values, strict=True):
        if (
            not isinstance(key, ast.Constant)
            or not isinstance(key.value, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key.value)
        ):
            return ()
        if key.value in aliases or not isinstance(value, ast.Dict):
            return ()
        aliases.add(key.value)
        engine_values = [
            item
            for inner_key, item in zip(value.keys, value.values, strict=True)
            if isinstance(inner_key, ast.Constant) and inner_key.value == "ENGINE"
        ]
        if len(engine_values) != 1 or any(
            not isinstance(inner_key, ast.Constant)
            or not isinstance(inner_key.value, str)
            for inner_key in value.keys
        ):
            continue
        engine_node = engine_values[0]
        if isinstance(engine_node, ast.Constant) and isinstance(engine_node.value, str):
            engine = _DJANGO_DATABASE_ENGINES.get(engine_node.value)
            if engine is not None:
                is_starter = False
                if key.value == "default" and engine == "sqlite":
                    name_values = [
                        item
                        for inner_key, item in zip(
                            value.keys, value.values, strict=True
                        )
                        if isinstance(inner_key, ast.Constant)
                        and inner_key.value == "NAME"
                    ]
                    if len(name_values) == 1 and _is_django_starter_sqlite_name(
                        name_values[0]
                    ):
                        is_starter = True
                found.append((key.value, engine, is_starter, engine_node))
    return tuple(sorted(found, key=lambda item: (item[0], item[1])))


def _django_settings_modules(tree: ast.Module) -> tuple[tuple[str, ast.AST], ...]:
    """Extract DJANGO_SETTINGS_MODULE references from os.environ.setdefault."""
    found: list[tuple[str, ast.AST]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        callee = PythonAstAdapter._dotted_name(node.func)
        if callee not in {"os.environ.setdefault", "environ.setdefault"}:
            continue
        if (
            len(node.args) >= 2
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "DJANGO_SETTINGS_MODULE"
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
            and re.fullmatch(r"[A-Za-z0-9_.]{1,128}", node.args[1].value)
        ):
            found.append((node.args[1].value, node))
    return tuple(found)


def _celery_task_definitions(
    tree: ast.Module,
) -> tuple[tuple[str, str, str | None, ast.AST], ...]:
    """Extract @*.task / @shared_task definitions."""
    found: list[tuple[str, str, str | None, ast.AST]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            call = dec if isinstance(dec, ast.Call) else None
            callee = (
                PythonAstAdapter._dotted_name(call.func)
                if call is not None
                else PythonAstAdapter._dotted_name(dec)
            )
            if callee is None or not (
                callee.endswith(".task") or callee == "shared_task"
            ):
                continue
            task_name: str | None = None
            queue_name: str | None = None
            if call is not None:
                for kw in call.keywords:
                    if (
                        kw.arg == "name"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                    ):
                        task_name = kw.value.value
                    elif (
                        kw.arg == "queue"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                    ):
                        queue_name = kw.value.value
            if task_name and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", task_name):
                found.append((task_name, node.name, queue_name, node))
    return tuple(found)


def _celery_task_dispatches(
    tree: ast.Module,
) -> tuple[tuple[str, str, str | None, ast.AST], ...]:
    """Extract send_task/.delay/.apply_async calls."""
    found: list[tuple[str, str, str | None, ast.AST]] = []

    def visit(node: ast.AST, owner: str) -> None:
        next_owner = owner
        if isinstance(node, ast.ClassDef):
            next_owner = node.name
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not owner:
            next_owner = node.name
        if isinstance(node, ast.Call):
            callee = PythonAstAdapter._dotted_name(node.func)
            if callee is not None and callee.endswith(".send_task"):
                task_name: str | None = None
                if (
                    node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    task_name = node.args[0].value
                else:
                    for kw in node.keywords:
                        if (
                            kw.arg == "name"
                            and isinstance(kw.value, ast.Constant)
                            and isinstance(kw.value.value, str)
                        ):
                            task_name = kw.value.value
                queue_hint: str | None = None
                for kw in node.keywords:
                    if kw.arg == "queue":
                        if isinstance(kw.value, ast.Constant) and isinstance(
                            kw.value.value, str
                        ):
                            queue_hint = kw.value.value
                        elif isinstance(kw.value, ast.Attribute):
                            queue_hint = PythonAstAdapter._dotted_name(kw.value)
                if task_name and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", task_name):
                    found.append((task_name, owner or "module", queue_hint, node))
            elif callee is not None and (
                callee.endswith(".delay") or callee.endswith(".apply_async")
            ):
                base = callee.rsplit(".", 1)[0]
                queue_hint = None
                for kw in node.keywords:
                    if (
                        kw.arg == "queue"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                    ):
                        queue_hint = kw.value.value
                found.append((base, owner or "module", queue_hint, node))
        for child in ast.iter_child_nodes(node):
            visit(child, next_owner)

    visit(tree, "")
    return tuple(found)


def _celery_queue_routes(tree: ast.Module) -> tuple[tuple[str, str, ast.AST], ...]:
    """Extract static task_routes task->queue or attr mappings."""
    found: list[tuple[str, str, ast.AST]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for k, v in zip(node.keys, node.values, strict=True):
            if (
                isinstance(k, ast.Constant)
                and isinstance(k.value, str)
                and "." in k.value
                and isinstance(v, ast.Dict)
            ):
                for rk, rv in zip(v.keys, v.values, strict=True):
                    if isinstance(rk, ast.Constant) and rk.value == "queue":
                        if isinstance(rv, ast.Constant) and isinstance(rv.value, str):
                            found.append((k.value, rv.value, node))
                        elif isinstance(rv, ast.Attribute):
                            dotted = PythonAstAdapter._dotted_name(rv)
                            if dotted:
                                found.append((k.value, dotted, node))
    return tuple(found)


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})
_BROKER_DEFAULT_PORTS = {
    "amqp": 5672,
    "amqps": 5671,
    "redis": 6379,
    "rediss": 6380,
}
_NEO4J_SCHEMES = frozenset(
    {"bolt", "bolt+s", "bolt+ssc", "neo4j", "neo4j+s", "neo4j+ssc"}
)
_DATABASE_DEFAULT_PORTS = {"postgresql": 5432, "mysql": 3306, "oracle": 1521}


def _hash_value(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _safe_endpoint_descriptor(
    value: str,
    *,
    engine: str,
    default_port: int | None,
    allow_db_path: bool = False,
) -> str | None:
    """Hash a literal endpoint's host, port and optional DB without keeping URLs."""
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if (
        not host
        or port == 0
        or parsed.query
        or parsed.fragment
        or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", host.lower())
    ):
        return None
    norm_host = host.lower()
    db_name: str | None = None
    if allow_db_path:
        if not re.fullmatch(r"/[A-Za-z0-9_-]{1,64}", parsed.path):
            return None
        db_name = parsed.path[1:]
    elif parsed.path not in {"", "/", "//"}:
        return None
    effective_port = port if port is not None else default_port
    payload: dict[str, object] = {"h": _hash_value(norm_host)}
    if effective_port is not None:
        payload["p"] = effective_port
    if norm_host in _LOOPBACK_HOSTS:
        payload["local"] = True
    if db_name is not None:
        payload["db"] = _hash_value(db_name)
        canonical = f"{engine}\0{norm_host}\0{effective_port}\0{db_name}"
        payload["ep"] = _hash_value(canonical)
    else:
        canonical = f"{engine}\0{norm_host}\0{effective_port}"
        payload["ep"] = _hash_value(canonical)
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _has_unshadowed_os_import(tree: ast.Module) -> tuple[bool, bool]:
    """Return (has_os_import, has_getenv_import) when unshadowed."""
    has_os = any(
        isinstance(node, ast.Import)
        and any(alias.name == "os" and alias.asname is None for alias in node.names)
        for node in tree.body
    )
    has_getenv = any(
        isinstance(node, ast.ImportFrom)
        and node.level == 0
        and node.module == "os"
        and any(alias.name == "getenv" and alias.asname is None for alias in node.names)
        for node in tree.body
    )
    if has_os and any(
        (
            isinstance(n, ast.Name)
            and n.id == "os"
            and isinstance(n.ctx, (ast.Store, ast.Del))
        )
        or (isinstance(n, ast.arg) and n.arg == "os")
        or (
            isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.name == "os"
        )
        for n in ast.walk(tree)
    ):
        has_os = False
    if has_getenv and any(
        (
            isinstance(n, ast.Name)
            and n.id == "getenv"
            and isinstance(n.ctx, (ast.Store, ast.Del))
        )
        or (isinstance(n, ast.arg) and n.arg == "getenv")
        or (
            isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.name == "getenv"
        )
        for n in ast.walk(tree)
    ):
        has_getenv = False
    return has_os, has_getenv


def _literal_or_env_default(
    node: ast.AST, *, has_os: bool, has_getenv: bool
) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if not isinstance(node, ast.Call):
        return None
    is_os_getenv = (
        has_os
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "getenv"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "os"
    )
    is_os_environ_get = (
        has_os
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "environ"
        and isinstance(node.func.value.value, ast.Name)
        and node.func.value.value.id == "os"
    )
    is_direct_getenv = (
        has_getenv and isinstance(node.func, ast.Name) and node.func.id == "getenv"
    )
    if not (is_os_getenv or is_os_environ_get or is_direct_getenv):
        return None
    if (
        len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and isinstance(node.args[1].value, str)
    ):
        return node.args[1].value
    for kw in node.keywords:
        if (
            kw.arg == "default"
            and isinstance(kw.value, ast.Constant)
            and isinstance(kw.value.value, str)
        ):
            return kw.value.value
    return None


def _literal_celery_brokers(
    tree: ast.Module,
) -> tuple[tuple[str, str, str | None, ast.AST], ...]:
    """Record protocol and safe endpoint evidence from literal Celery brokers."""
    imports = [
        node
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.level == 0
        and node.module == "celery"
        for alias in node.names
        if alias.name == "Celery" and alias.asname is None
    ]
    if len(imports) != 1:
        return ()
    if any(
        (
            isinstance(node, ast.Name)
            and node.id == "Celery"
            and isinstance(node.ctx, (ast.Store, ast.Del))
        )
        or (isinstance(node, ast.arg) and node.arg == "Celery")
        or (isinstance(node, ast.ExceptHandler) and node.name == "Celery")
        or (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == "Celery"
        )
        or (isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names))
        or (
            isinstance(node, (ast.Import, ast.ImportFrom))
            and node is not imports[0]
            and any((a.asname or a.name.split(".")[0]) == "Celery" for a in node.names)
        )
        for node in ast.walk(tree)
    ):
        return ()
    has_os, has_getenv = _has_unshadowed_os_import(tree)
    found: list[tuple[str, str, str | None, ast.AST]] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Celery"
            and all(arg.arg is not None for arg in node.keywords)
        ):
            continue
        brokers = [arg.value for arg in node.keywords if arg.arg == "broker"]
        if len(brokers) != 1:
            continue
        value = _literal_or_env_default(
            brokers[0], has_os=has_os, has_getenv=has_getenv
        )
        if not isinstance(value, str):
            continue
        protocol = value.partition("://")[0].lower() if "://" in value else ""
        if protocol in _BROKER_DEFAULT_PORTS:
            endpoint = _safe_endpoint_descriptor(
                value,
                engine=protocol,
                default_port=_BROKER_DEFAULT_PORTS[protocol],
                allow_db_path=False,
            )
            found.append(
                (
                    f"celery_{node.lineno}_{node.col_offset}",
                    protocol,
                    endpoint,
                    node.func,
                )
            )
    return tuple(sorted(found, key=lambda item: item[0]))


def _extract_settings_field_literal(
    value: ast.AST | None, *, has_field: bool
) -> str | None:
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value
    if (
        has_field
        and isinstance(value, ast.Call)
        and isinstance(value.func, ast.Name)
        and value.func.id == "Field"
    ):
        for kw in value.keywords:
            if (
                kw.arg == "default"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
            ):
                return kw.value.value
    return None


def _settings_env_prefix(settings_class: ast.ClassDef) -> str:
    for item in settings_class.body:
        if (
            isinstance(item, ast.Assign)
            and len(item.targets) == 1
            and isinstance(item.targets[0], ast.Name)
            and item.targets[0].id == "model_config"
            and isinstance(item.value, ast.Call)
        ):
            for kw in item.value.keywords:
                if (
                    kw.arg == "env_prefix"
                    and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                ):
                    return kw.value.value
    return ""


def _settings_field_env_var(
    assignment: ast.AnnAssign,
    *,
    env_prefix: str,
    has_field: bool,
) -> str | None:
    if not isinstance(assignment.target, ast.Name):
        return None
    attr = assignment.target.id
    if (
        has_field
        and isinstance(assignment.value, ast.Call)
        and isinstance(assignment.value.func, ast.Name)
        and assignment.value.func.id == "Field"
    ):
        for key in ("validation_alias", "alias"):
            for kw in assignment.value.keywords:
                if (
                    kw.arg == key
                    and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                    and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", kw.value.value)
                ):
                    return kw.value.value.upper()
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", f"{env_prefix}{attr}"):
        return f"{env_prefix}{attr}".upper()
    return None


def _settings_provider_classes(
    tree: ast.Module,
) -> tuple[list[tuple[str, ast.ClassDef]], dict[str, ast.ClassDef], bool]:
    """Return (providers, all_settings_classes, has_field)."""
    if not any(
        isinstance(item, ast.ImportFrom)
        and item.level == 0
        and item.module == "pydantic_settings"
        and any(a.name == "BaseSettings" and a.asname is None for a in item.names)
        for item in tree.body
    ):
        return [], {}, False
    if any(
        (
            isinstance(item, ast.Name)
            and item.id == "BaseSettings"
            and isinstance(item.ctx, (ast.Store, ast.Del))
        )
        or (isinstance(item, ast.arg) and item.arg == "BaseSettings")
        or (
            isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and item.name == "BaseSettings"
        )
        or (
            isinstance(item, ast.ImportFrom)
            and any(
                alias.name == "*"
                or (
                    (alias.asname or alias.name) == "BaseSettings"
                    and item.module != "pydantic_settings"
                )
                for alias in item.names
            )
        )
        or (
            isinstance(item, ast.Import)
            and any(
                (alias.asname or alias.name.split(".")[0]) == "BaseSettings"
                for alias in item.names
            )
        )
        for item in ast.walk(tree)
    ):
        return [], {}, False
    has_field = any(
        isinstance(item, ast.ImportFrom)
        and item.level == 0
        and item.module == "pydantic"
        and any(a.name == "Field" and a.asname is None for a in item.names)
        for item in tree.body
    ) and not any(
        (
            isinstance(n, ast.Name)
            and n.id == "Field"
            and isinstance(n.ctx, (ast.Store, ast.Del))
        )
        or (isinstance(n, ast.arg) and n.arg == "Field")
        or (
            isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.name == "Field"
        )
        for n in ast.walk(tree)
    )
    settings_classes = [
        item
        for item in tree.body
        if isinstance(item, ast.ClassDef)
        and any(
            isinstance(base, ast.Name) and base.id == "BaseSettings"
            for base in item.bases
        )
    ]
    definition_counts = Counter(
        item.name
        for item in tree.body
        if isinstance(item, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    )
    assigned_names = {
        item.id
        for item in ast.walk(tree)
        if isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del))
    }
    assigned_names.update(
        alias.asname or alias.name.split(".")[0]
        for item in tree.body
        if isinstance(item, ast.Import)
        for alias in item.names
    )
    assigned_names.update(
        alias.asname or alias.name
        for item in tree.body
        if isinstance(item, ast.ImportFrom)
        for alias in item.names
    )
    classes = {
        item.name: item
        for item in settings_classes
        if definition_counts[item.name] == 1 and item.name not in assigned_names
    }
    providers: list[tuple[str, ast.ClassDef]] = []
    for item in tree.body:
        if not isinstance(item, ast.FunctionDef):
            continue
        if definition_counts[item.name] != 1 or item.name in assigned_names:
            continue
        body = [
            part
            for part in item.body
            if not (
                isinstance(part, ast.Expr)
                and isinstance(part.value, ast.Constant)
                and isinstance(part.value.value, str)
            )
        ]
        if len(body) != 1 or not isinstance(body[0], ast.Return):
            continue
        value = body[0].value
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and not value.args
            and not value.keywords
            and value.func.id in classes
        ):
            providers.append((item.name, classes[value.func.id]))
    return providers, classes, has_field


def _settings_env_fields(
    tree: ast.Module,
) -> tuple[tuple[str, str, str, ast.AST], ...]:
    """Identify (cls_or_provider, attr, env_var, node) on BaseSettings classes."""
    providers, classes, has_field = _settings_provider_classes(tree)
    provider_by_cls = {cls.name: prov for prov, cls in providers}
    found: list[tuple[str, str, str, ast.expr]] = []
    for cls_name, settings_class in sorted(classes.items()):
        env_prefix = _settings_env_prefix(settings_class)
        prov_name = provider_by_cls.get(cls_name, cls_name)
        for assignment in settings_class.body:
            if not (
                isinstance(assignment, ast.AnnAssign)
                and isinstance(assignment.target, ast.Name)
            ):
                continue
            env_var = _settings_field_env_var(
                assignment, env_prefix=env_prefix, has_field=has_field
            )
            if env_var is not None:
                found.append(
                    (prov_name, assignment.target.id, env_var, assignment.target)
                )
                if prov_name != cls_name:
                    found.append(
                        (cls_name, assignment.target.id, env_var, assignment.target)
                    )
    return tuple(sorted(set(found), key=lambda item: (item[0], item[1], item[2])))


def _settings_infrastructure_defaults(
    tree: ast.Module,
) -> tuple[tuple[str, str, str, str, str | None, ast.AST], ...]:
    """Identify literal broker/neo4j/database defaults on BaseSettings providers.

    Returns (category, provider, attribute, tech_or_protocol, endpoint_json, node).
    """
    providers, _, has_field = _settings_provider_classes(tree)
    found: list[tuple[str, str, str, str, str | None, ast.AST]] = []
    for provider, settings_class in providers:
        env_prefix = _settings_env_prefix(settings_class)
        for assignment in settings_class.body:
            if not (
                isinstance(assignment, ast.AnnAssign)
                and isinstance(assignment.target, ast.Name)
            ):
                continue
            default_url = _extract_settings_field_literal(
                assignment.value, has_field=has_field
            )
            if default_url is None or "://" not in default_url:
                continue
            env_var = _settings_field_env_var(
                assignment, env_prefix=env_prefix, has_field=has_field
            )
            scheme = default_url.partition("://")[0].lower()
            if scheme in _BROKER_DEFAULT_PORTS:
                ep = _safe_endpoint_descriptor(
                    default_url,
                    engine=scheme,
                    default_port=_BROKER_DEFAULT_PORTS[scheme],
                )
                if ep is not None and env_var is not None:
                    ep_payload = json.loads(ep)
                    ep_payload["env"] = env_var
                    ep = json.dumps(ep_payload, sort_keys=True, separators=(",", ":"))
                found.append(
                    (
                        "broker",
                        provider,
                        assignment.target.id,
                        scheme,
                        ep,
                        assignment.target,
                    )
                )
            elif scheme in _NEO4J_SCHEMES:
                ep = _safe_endpoint_descriptor(
                    default_url, engine="neo4j", default_port=7687
                )
                if ep is not None:
                    ep_payload = json.loads(ep)
                    ep_payload["cls"] = settings_class.name
                    if env_var is not None:
                        ep_payload["env"] = env_var
                    ep = json.dumps(ep_payload, sort_keys=True, separators=(",", ":"))
                found.append(
                    (
                        "neo4j",
                        provider,
                        assignment.target.id,
                        "neo4j",
                        ep,
                        assignment.target,
                    )
                )
            else:
                db_match = re.fullmatch(
                    r"(postgresql|mysql|sqlite|oracle)(?:\+[a-zA-Z0-9_]+)?", scheme
                )
                if db_match:
                    engine = db_match.group(1)
                    ep = _safe_endpoint_descriptor(
                        default_url,
                        engine=engine,
                        default_port=_DATABASE_DEFAULT_PORTS.get(engine),
                        allow_db_path=True,
                    )
                    if ep is not None:
                        ep_payload = json.loads(ep)
                        ep_payload["cls"] = settings_class.name
                        if env_var is not None:
                            ep_payload["env"] = env_var
                        ep = json.dumps(
                            ep_payload, sort_keys=True, separators=(",", ":")
                        )
                    found.append(
                        (
                            "database",
                            provider,
                            assignment.target.id,
                            engine,
                            ep,
                            assignment.target,
                        )
                    )
    return tuple(sorted(found, key=lambda item: (item[0], item[1], item[2], item[3])))


def _settings_broker_defaults(
    tree: ast.Module,
) -> tuple[tuple[str, str, str, ast.AST], ...]:
    """Identify literal broker defaults returned by a simple settings provider."""
    return tuple(
        (provider, attr, tech, node)
        for category, provider, attr, tech, _, node in (
            _settings_infrastructure_defaults(tree)
        )
        if category == "broker"
    )


def _celery_settings_references(
    tree: ast.Module,
) -> tuple[tuple[str, str, str, ast.AST], ...]:
    """Record simple imported-provider references used as Celery broker inputs."""
    imports = [item for item in tree.body if isinstance(item, ast.ImportFrom)]
    if any(alias.name == "*" for item in imports for alias in item.names):
        return ()
    if (
        sum(
            item.level == 0
            and item.module == "celery"
            and sum(
                alias.name == "Celery" and alias.asname is None for alias in item.names
            )
            for item in imports
        )
        != 1
    ):
        return ()
    providers: dict[str, tuple[str, str]] = {}
    for imported in imports:
        if (
            imported.level
            or not imported.module
            or not _SAFE_DOTTED_NAME.fullmatch(imported.module)
        ):
            continue
        for alias in imported.names:
            binding = alias.asname or alias.name
            if binding in providers:
                providers[binding] = ("", "")
            else:
                providers[binding] = (imported.module, alias.name)
    writes: dict[str, int] = {}
    for item in ast.walk(tree):
        if isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del)):
            writes[item.id] = writes.get(item.id, 0) + 1
        elif isinstance(item, ast.arg):
            writes[item.arg] = writes.get(item.arg, 0) + 1
        elif isinstance(item, ast.ExceptHandler) and item.name:
            writes[item.name] = writes.get(item.name, 0) + 1
        elif isinstance(item, ast.Import):
            for alias in item.names:
                binding = alias.asname or alias.name.split(".")[0]
                writes[binding] = writes.get(binding, 0) + 1
        elif (
            isinstance(item, ast.Attribute)
            and isinstance(item.ctx, (ast.Store, ast.Del))
            and isinstance(item.value, ast.Name)
        ):
            writes[item.value.id] = writes.get(item.value.id, 0) + 1
        elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            writes[item.name] = writes.get(item.name, 0) + 1
    if writes.get("Celery", 0) or providers.get("Celery") != ("celery", "Celery"):
        return ()
    settings: dict[str, tuple[str, str]] = {}
    for item in tree.body:
        if not (
            isinstance(item, ast.Assign)
            and len(item.targets) == 1
            and isinstance(item.targets[0], ast.Name)
            and isinstance(item.value, ast.Call)
            and isinstance(item.value.func, ast.Name)
            and not item.value.args
            and not item.value.keywords
        ):
            continue
        target, provider = item.targets[0].id, item.value.func.id
        if (
            writes.get(target) != 1
            or writes.get(provider, 0)
            or provider not in providers
        ):
            continue
        module, function = providers[provider]
        if module and function.isidentifier():
            settings[target] = (module, function)
    found: list[tuple[str, str, str, ast.expr]] = []
    for item in ast.walk(tree):
        if not (
            isinstance(item, ast.Call)
            and isinstance(item.func, ast.Name)
            and item.func.id == "Celery"
            and all(keyword.arg is not None for keyword in item.keywords)
        ):
            continue
        brokers = [
            keyword.value for keyword in item.keywords if keyword.arg == "broker"
        ]
        if len(brokers) != 1 or not isinstance(brokers[0], ast.Attribute):
            continue
        broker = brokers[0]
        if not isinstance(broker.value, ast.Name) or broker.value.id not in settings:
            continue
        module, provider = settings[broker.value.id]
        found.append((module, provider, broker.attr, item.func))
    return tuple(sorted(found, key=lambda item: (item[0], item[1], item[2])))


def _database_endpoint_fingerprint(value: str, engine: str) -> str | None:
    """Hash a simple literal endpoint without retaining credentials or URLs."""
    defaults = {"postgresql": 5432, "mysql": 3306, "oracle": 1521}
    if engine not in defaults:
        return None
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if (
        not host
        or port == 0
        or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", host)
        or not re.fullmatch(r"/[A-Za-z0-9_-]{1,64}", parsed.path)
        or parsed.query
        or parsed.fragment
    ):
        return None
    effective_port = port if port is not None else defaults[engine]
    canonical = f"{engine}\0{host}\0{effective_port}\0{parsed.path[1:]}"
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def _literal_sqlalchemy_configurations(
    tree: ast.Module,
) -> tuple[tuple[str, str, str | None, ast.AST], ...]:
    """Identify exact imported engine factories without retaining their URLs."""
    imports = [
        node
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.level == 0
        and node.module == "sqlalchemy"
        for item in node.names
        if item.name == "create_engine" and item.asname is None
    ]
    if len(imports) != 1:
        return ()
    if any(
        (
            isinstance(node, ast.Name)
            and node.id == "create_engine"
            and isinstance(node.ctx, (ast.Store, ast.Del))
        )
        or (isinstance(node, ast.arg) and node.arg == "create_engine")
        or (isinstance(node, ast.ExceptHandler) and node.name == "create_engine")
        or (
            isinstance(node, ast.ImportFrom)
            and any(item.name == "*" for item in node.names)
        )
        or (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == "create_engine"
        )
        or (
            isinstance(node, (ast.Import, ast.ImportFrom))
            and any(
                (item.asname or item.name.split(".")[0]) == "create_engine"
                for item in node.names
            )
            and node is not imports[0]
        )
        for node in ast.walk(tree)
    ):
        return ()
    make_url_imports = [
        node
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.level == 0
        and node.module == "sqlalchemy.engine"
        for item in node.names
        if item.name == "make_url" and item.asname is None
    ]
    make_url_safe = len(make_url_imports) == 1 and not any(
        (
            isinstance(node, ast.Name)
            and node.id == "make_url"
            and isinstance(node.ctx, (ast.Store, ast.Del))
        )
        or (isinstance(node, ast.arg) and node.arg == "make_url")
        or (isinstance(node, ast.ExceptHandler) and node.name == "make_url")
        or (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == "make_url"
        )
        or (
            isinstance(node, (ast.Import, ast.ImportFrom))
            and node is not make_url_imports[0]
            and any(
                (item.asname or item.name.split(".")[0]) == "make_url"
                for item in node.names
            )
        )
        for node in ast.walk(tree)
    )
    found = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "create_engine"
            and node.args
        ):
            continue
        url = node.args[0]
        scheme = None
        if isinstance(url, ast.Constant) and isinstance(url.value, str):
            scheme = url.value.partition("://")[0] if "://" in url.value else None
        elif (
            make_url_safe
            and isinstance(url, ast.Call)
            and isinstance(url.func, ast.Attribute)
            and url.func.attr == "set"
            and isinstance(url.func.value, ast.Call)
            and isinstance(url.func.value.func, ast.Name)
            and url.func.value.func.id == "make_url"
            and len(url.func.value.args) == 1
            and not url.func.value.keywords
            and not url.args
            and all(keyword.arg is not None for keyword in url.keywords)
        ):
            driver = [
                keyword.value for keyword in url.keywords if keyword.arg == "drivername"
            ]
            if len(driver) == 1 and isinstance(driver[0], ast.Constant):
                scheme = driver[0].value if isinstance(driver[0].value, str) else None
        match = re.fullmatch(
            r"(postgresql|mysql|sqlite|oracle)(?:\+[a-zA-Z0-9_]+)?", scheme or ""
        )
        if match:
            endpoint = (
                _database_endpoint_fingerprint(url.value, match.group(1))
                if isinstance(url, ast.Constant) and isinstance(url.value, str)
                else None
            )
            found.append(
                (
                    f"engine_{node.lineno}_{node.col_offset}",
                    match.group(1),
                    endpoint,
                    node.func,
                )
            )
    return tuple(sorted(found, key=lambda item: item[0]))


def _sqlalchemy_endpoint_details(
    tree: ast.Module,
) -> tuple[tuple[str, str, str, ast.AST], ...]:
    """Emit safe host/port/db descriptors for literal SQLAlchemy URLs."""
    # Reuse _literal_sqlalchemy_configurations's import/shadowing gate by
    # only emitting details when at least one literal config was validated.
    configs = _literal_sqlalchemy_configurations(tree)
    if not configs:
        return ()
    valid_locs = {alias for alias, _, _, _ in configs}
    has_os, has_getenv = _has_unshadowed_os_import(tree)
    details: list[tuple[str, str, str, ast.AST]] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "create_engine"
            and node.args
        ):
            continue
        alias = f"engine_{node.lineno}_{node.col_offset}"
        if alias not in valid_locs:
            continue
        url_str = _literal_or_env_default(
            node.args[0], has_os=has_os, has_getenv=has_getenv
        )
        if not isinstance(url_str, str) or "://" not in url_str:
            continue
        scheme = url_str.partition("://")[0].lower()
        match = re.fullmatch(
            r"(postgresql|mysql|sqlite|oracle)(?:\+[a-zA-Z0-9_]+)?", scheme
        )
        if not match:
            continue
        engine = match.group(1)
        desc = _safe_endpoint_descriptor(
            url_str,
            engine=engine,
            default_port=_DATABASE_DEFAULT_PORTS.get(engine),
            allow_db_path=True,
        )
        if desc is not None:
            details.append((alias, engine, desc, node.func))
    return tuple(sorted(details, key=lambda item: item[0]))


def _is_unshadowed_import(tree: ast.Module, *, module: str, symbol: str) -> bool:
    """Return True if `from <module> import <symbol>` is unique and unshadowed."""
    imports = [
        node
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.level == 0
        and node.module == module
        for item in node.names
        if item.name == symbol and item.asname is None
    ]
    if len(imports) != 1:
        return False
    return not any(
        (
            isinstance(node, ast.Name)
            and node.id == symbol
            and isinstance(node.ctx, (ast.Store, ast.Del))
        )
        or (isinstance(node, ast.arg) and node.arg == symbol)
        or (isinstance(node, ast.ExceptHandler) and node.name == symbol)
        or (isinstance(node, ast.ImportFrom) and any(i.name == "*" for i in node.names))
        or (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == symbol
        )
        or (
            isinstance(node, (ast.Import, ast.ImportFrom))
            and node is not imports[0]
            and any((i.asname or i.name.split(".")[0]) == symbol for i in node.names)
        )
        for node in ast.walk(tree)
    )


def _literal_neo4j_configurations(
    tree: ast.Module,
) -> tuple[tuple[str, str, ast.AST], ...]:
    """Identify literal Neo4j driver endpoints without retaining URIs or auth."""
    driver_classes = [
        name
        for name in ("GraphDatabase", "AsyncGraphDatabase")
        if _is_unshadowed_import(tree, module="neo4j", symbol=name)
    ]
    if not driver_classes:
        return ()
    has_os, has_getenv = _has_unshadowed_os_import(tree)
    found: list[tuple[str, str, ast.AST]] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "driver"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in driver_classes
        ):
            continue
        uri_node = (
            node.args[0]
            if node.args
            else next((kw.value for kw in node.keywords if kw.arg == "uri"), None)
        )
        if uri_node is None:
            continue
        uri_val = _literal_or_env_default(
            uri_node, has_os=has_os, has_getenv=has_getenv
        )
        if not isinstance(uri_val, str) or "://" not in uri_val:
            continue
        scheme = uri_val.partition("://")[0].lower()
        if scheme not in _NEO4J_SCHEMES:
            continue
        desc = _safe_endpoint_descriptor(uri_val, engine="neo4j", default_port=7687)
        if desc is not None:
            found.append((f"neo4j_{node.lineno}_{node.col_offset}", desc, node.func))
    return tuple(sorted(found, key=lambda item: item[0]))


def _neo4j_settings_references(
    tree: ast.Module,
) -> tuple[tuple[str, str, str, ast.AST], ...]:
    """Record imported settings references passed to Neo4j driver creation."""
    driver_classes = [
        name
        for name in ("GraphDatabase", "AsyncGraphDatabase")
        if _is_unshadowed_import(tree, module="neo4j", symbol=name)
    ]
    if not driver_classes:
        return ()
    imports = [item for item in tree.body if isinstance(item, ast.ImportFrom)]
    if any(alias.name == "*" for item in imports for alias in item.names):
        return ()
    providers: dict[str, tuple[str, str]] = {}
    for imported in imports:
        if (
            imported.level
            or not imported.module
            or not _SAFE_DOTTED_NAME.fullmatch(imported.module)
        ):
            continue
        for alias in imported.names:
            binding = alias.asname or alias.name
            providers[binding] = (
                ("", "") if binding in providers else (imported.module, alias.name)
            )
    settings_vars: dict[str, tuple[str, str]] = {}
    for item in tree.body:
        if (
            isinstance(item, ast.Assign)
            and len(item.targets) == 1
            and isinstance(item.targets[0], ast.Name)
            and isinstance(item.value, ast.Call)
            and isinstance(item.value.func, ast.Name)
            and not item.value.args
            and not item.value.keywords
            and item.value.func.id in providers
        ):
            mod, prov = providers[item.value.func.id]
            if mod and prov.isidentifier():
                settings_vars[item.targets[0].id] = (mod, prov)
    found: list[tuple[str, str, str, ast.expr]] = []
    for node in ast.walk(tree):
        # Match GraphDatabase.driver(settings.attr) or typed driver_factory(...)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            local_settings = dict(settings_vars)
            local_factories: set[str] = set()
            for arg in (*node.args.args, *node.args.kwonlyargs):
                if (
                    isinstance(arg.annotation, ast.Name)
                    and arg.annotation.id in providers
                ):
                    mod, prov = providers[arg.annotation.id]
                    if mod and prov.isidentifier():
                        local_settings[arg.arg] = (mod, prov)
            defaults = list(node.args.defaults)
            for idx, arg in enumerate(
                node.args.args[len(node.args.args) - len(defaults) :]
            ):
                dflt = defaults[idx]
                if (
                    isinstance(dflt, ast.Attribute)
                    and dflt.attr == "driver"
                    and isinstance(dflt.value, ast.Name)
                    and dflt.value.id in driver_classes
                ):
                    local_factories.add(arg.arg)
            for arg, kw_dflt in zip(
                node.args.kwonlyargs, node.args.kw_defaults, strict=True
            ):
                if (
                    isinstance(kw_dflt, ast.Attribute)
                    and kw_dflt.attr == "driver"
                    and isinstance(kw_dflt.value, ast.Name)
                    and kw_dflt.value.id in driver_classes
                ):
                    local_factories.add(arg.arg)
            for sub in ast.walk(node):
                if not isinstance(sub, ast.Call):
                    continue
                is_driver = (
                    isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "driver"
                    and isinstance(sub.func.value, ast.Name)
                    and sub.func.value.id in driver_classes
                ) or (isinstance(sub.func, ast.Name) and sub.func.id in local_factories)
                if not is_driver:
                    continue
                uri_node = (
                    sub.args[0]
                    if sub.args
                    else next(
                        (kw.value for kw in sub.keywords if kw.arg == "uri"), None
                    )
                )
                if (
                    isinstance(uri_node, ast.Attribute)
                    and isinstance(uri_node.value, ast.Name)
                    and uri_node.value.id in local_settings
                ):
                    mod, prov = local_settings[uri_node.value.id]
                    found.append((mod, prov, uri_node.attr, sub.func))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "driver"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in driver_classes
        ):
            uri_node = (
                node.args[0]
                if node.args
                else next((kw.value for kw in node.keywords if kw.arg == "uri"), None)
            )
            if (
                isinstance(uri_node, ast.Attribute)
                and isinstance(uri_node.value, ast.Name)
                and uri_node.value.id in settings_vars
            ):
                mod, prov = settings_vars[uri_node.value.id]
                found.append((mod, prov, uri_node.attr, node.func))
    return tuple(sorted(set(found), key=lambda item: (item[0], item[1], item[2])))


def _literal_elasticsearch_configurations(
    tree: ast.Module,
) -> tuple[tuple[str, str, ast.AST], ...]:
    """Identify literal Elasticsearch client endpoints without retaining URLs."""
    es_classes = [
        name
        for name in ("Elasticsearch", "AsyncElasticsearch")
        if _is_unshadowed_import(tree, module="elasticsearch", symbol=name)
    ]
    if not es_classes:
        return ()
    has_os, has_getenv = _has_unshadowed_os_import(tree)
    found: list[tuple[str, str, ast.AST]] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in es_classes
        ):
            continue
        hosts_node = (
            node.args[0]
            if node.args
            else next((kw.value for kw in node.keywords if kw.arg == "hosts"), None)
        )
        if isinstance(hosts_node, (ast.List, ast.Tuple)) and len(hosts_node.elts) == 1:
            hosts_node = hosts_node.elts[0]
        if hosts_node is None:
            continue
        url_val = _literal_or_env_default(
            hosts_node, has_os=has_os, has_getenv=has_getenv
        )
        if not isinstance(url_val, str) or "://" not in url_val:
            continue
        scheme = url_val.partition("://")[0].lower()
        if scheme not in {"http", "https"}:
            continue
        desc = _safe_endpoint_descriptor(
            url_val, engine="elasticsearch", default_port=9200
        )
        if desc is not None:
            found.append((f"es_{node.lineno}_{node.col_offset}", desc, node.func))
    return tuple(sorted(found, key=lambda item: item[0]))


def _unwrap_settings_attribute(
    node: ast.AST,
    settings_names: dict[str, tuple[str, str]],
    *,
    url_vars: dict[str, tuple[str, str, str]] | None = None,
    make_url_names: frozenset[str] = frozenset(),
) -> tuple[str, str, str] | None:
    """Resolve `settings.attr`, `.get_secret_value()`, `.replace`, or `make_url`."""
    cur = node
    for _ in range(6):
        if (
            isinstance(cur, ast.Call)
            and isinstance(cur.func, ast.Attribute)
            and cur.func.attr
            in {"get_secret_value", "replace", "strip", "render_as_string"}
        ):
            cur = cur.func.value
        elif (
            make_url_names
            and isinstance(cur, ast.Call)
            and isinstance(cur.func, ast.Attribute)
            and cur.func.attr == "set"
            and isinstance(cur.func.value, ast.Call)
            and isinstance(cur.func.value.func, ast.Name)
            and cur.func.value.func.id in make_url_names
            and len(cur.func.value.args) == 1
        ):
            cur = cur.func.value.args[0]
        elif (
            make_url_names
            and isinstance(cur, ast.Call)
            and isinstance(cur.func, ast.Name)
            and cur.func.id in make_url_names
            and len(cur.args) == 1
        ):
            cur = cur.args[0]
        else:
            break
    if url_vars and isinstance(cur, ast.Name) and cur.id in url_vars:
        return url_vars[cur.id]
    if isinstance(cur, ast.Attribute):
        if isinstance(cur.value, ast.Name) and cur.value.id in settings_names:
            mod, prov = settings_names[cur.value.id]
            return mod, prov, cur.attr
        if (
            isinstance(cur.value, ast.Call)
            and isinstance(cur.value.func, ast.Name)
            and not cur.value.args
            and not cur.value.keywords
            and cur.value.func.id in settings_names
        ):
            mod, prov = settings_names[cur.value.func.id]
            return mod, prov, cur.attr
    return None


def _settings_provider_aliases(
    tree: ast.Module,
) -> tuple[tuple[str, str, str, ast.AST], ...]:
    """Identify zero-required-arg factories returning an imported settings class."""
    imports = [item for item in tree.body if isinstance(item, ast.ImportFrom)]
    if any(alias.name == "*" for item in imports for alias in item.names):
        return ()
    providers: dict[str, tuple[str, str]] = {}
    for imported in imports:
        if (
            imported.level
            or not imported.module
            or not _SAFE_DOTTED_NAME.fullmatch(imported.module)
        ):
            continue
        for alias in imported.names:
            binding = alias.asname or alias.name
            providers[binding] = (
                ("", "") if binding in providers else (imported.module, alias.name)
            )
    aliases: list[tuple[str, str, str, ast.AST]] = []
    for item in tree.body:
        if not isinstance(item, ast.FunctionDef):
            continue
        req_pos = (
            len(item.args.posonlyargs) + len(item.args.args) - len(item.args.defaults)
        )
        req_kw = sum(1 for d in item.args.kw_defaults if d is None)
        if req_pos > 0 or req_kw > 0:
            continue
        ret_target: tuple[str, str] | None = None
        if isinstance(item.returns, ast.Name) and item.returns.id in providers:
            mod, cls = providers[item.returns.id]
            if mod and cls.isidentifier():
                ret_target = (mod, cls)
        returned_target: tuple[str, str] | None = None
        body_stmts = [
            stmt
            for stmt in item.body
            if not (
                isinstance(stmt, ast.Expr)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
            )
        ]
        if (
            len(body_stmts) == 1
            and isinstance(body_stmts[0], ast.Return)
            and isinstance(body_stmts[0].value, ast.Call)
            and isinstance(body_stmts[0].value.func, ast.Name)
            and not body_stmts[0].value.args
            and not body_stmts[0].value.keywords
            and body_stmts[0].value.func.id in providers
        ):
            mod, cls = providers[body_stmts[0].value.func.id]
            if mod and cls.isidentifier():
                returned_target = (mod, cls)
        target = returned_target or ret_target
        if target is not None and (
            returned_target is not None or ret_target is not None
        ):
            if (
                ret_target is not None
                and returned_target is not None
                and ret_target != returned_target
            ):
                continue
            aliases.append((item.name, target[0], target[1], item))
    return tuple(sorted(aliases, key=lambda entry: (entry[0], entry[1], entry[2])))


def _sqlalchemy_settings_references(
    tree: ast.Module,
) -> tuple[tuple[str, str, str, ast.expr], ...]:
    """Record imported settings references passed to SQLAlchemy create_engine."""
    if not _is_unshadowed_import(tree, module="sqlalchemy", symbol="create_engine"):
        return ()
    imports = [item for item in tree.body if isinstance(item, ast.ImportFrom)]
    if any(alias.name == "*" for item in imports for alias in item.names):
        return ()
    providers: dict[str, tuple[str, str]] = {}
    make_url_names: set[str] = set()
    for imported in imports:
        if (
            imported.level
            or not imported.module
            or not _SAFE_DOTTED_NAME.fullmatch(imported.module)
        ):
            continue
        for alias in imported.names:
            binding = alias.asname or alias.name
            if (
                imported.module in {"sqlalchemy", "sqlalchemy.engine"}
                and alias.name == "make_url"
            ):
                make_url_names.add(binding)
            providers[binding] = (
                ("", "") if binding in providers else (imported.module, alias.name)
            )
    # Only accept make_url if not shadowed as a local/function/class name.
    shadowed = {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name)
        and isinstance(node.ctx, (ast.Store, ast.Del))
        and node.id in make_url_names
    } | {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and node.name in make_url_names
    }
    safe_make_url = frozenset(make_url_names - shadowed)

    def _collect_assignments(
        stmts: list[ast.stmt],
        prov_map: dict[str, tuple[str, str]],
        s_vars: dict[str, tuple[str, str]],
        u_vars: dict[str, tuple[str, str, str]],
        *,
        include_imports: bool = True,
    ) -> None:
        for stmt in stmts:
            if (
                include_imports
                and isinstance(stmt, ast.ImportFrom)
                and not stmt.level
                and stmt.module
                and _SAFE_DOTTED_NAME.fullmatch(stmt.module)
            ):
                for alias in stmt.names:
                    if alias.name == "*":
                        continue
                    binding = alias.asname or alias.name
                    prov_map[binding] = (
                        ("", "") if binding in prov_map else (stmt.module, alias.name)
                    )
                continue
            target_id: str | None = None
            value_node: ast.AST | None = None
            if (
                isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
            ):
                target_id = stmt.targets[0].id
                value_node = stmt.value
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                target_id = stmt.target.id
                value_node = stmt.value
            if target_id is None or value_node is None:
                continue
            if (
                isinstance(value_node, ast.Call)
                and isinstance(value_node.func, ast.Name)
                and not value_node.args
                and not value_node.keywords
                and value_node.func.id in prov_map
            ):
                mod, prov = prov_map[value_node.func.id]
                if mod and prov.isidentifier():
                    s_vars[target_id] = (mod, prov)
                    u_vars.pop(target_id, None)
                    continue
            resolved_url = _unwrap_settings_attribute(
                value_node,
                s_vars
                | {k: v for k, v in prov_map.items() if v[0] and v[1].isidentifier()},
                url_vars=u_vars,
                make_url_names=safe_make_url,
            )
            if resolved_url is not None:
                u_vars[target_id] = resolved_url
                s_vars.pop(target_id, None)
            else:
                s_vars.pop(target_id, None)
                u_vars.pop(target_id, None)

    settings_vars: dict[str, tuple[str, str]] = {}
    url_vars: dict[str, tuple[str, str, str]] = {}
    _collect_assignments(
        tree.body, providers, settings_vars, url_vars, include_imports=False
    )
    found: list[tuple[str, str, str, ast.expr]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            local_provs = dict(providers)
            local_settings = dict(settings_vars)
            local_urls = dict(url_vars)
            for arg in (*node.args.args, *node.args.kwonlyargs):
                if (
                    isinstance(arg.annotation, ast.Name)
                    and arg.annotation.id in local_provs
                ):
                    mod, prov = local_provs[arg.annotation.id]
                    if mod and prov.isidentifier():
                        local_settings[arg.arg] = (mod, prov)
            _collect_assignments(node.body, local_provs, local_settings, local_urls)
            combined_settings = local_settings | {
                k: v for k, v in local_provs.items() if v[0] and v[1].isidentifier()
            }
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Name)
                    and sub.func.id == "create_engine"
                    and sub.args
                ):
                    resolved = _unwrap_settings_attribute(
                        sub.args[0],
                        combined_settings,
                        url_vars=local_urls,
                        make_url_names=safe_make_url,
                    )
                    if resolved is not None:
                        found.append((*resolved, sub.func))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "create_engine"
            and node.args
        ):
            combined_settings = settings_vars | {
                k: v for k, v in providers.items() if v[0] and v[1].isidentifier()
            }
            resolved = _unwrap_settings_attribute(
                node.args[0],
                combined_settings,
                url_vars=url_vars,
                make_url_names=safe_make_url,
            )
            if resolved is not None:
                found.append((*resolved, node.func))
    return tuple(
        sorted(
            set(found),
            key=lambda item: (
                item[0],
                item[1],
                item[2],
                item[3].lineno,
                item[3].col_offset,
            ),
        )
    )


class PythonAstAdapter(ParserAdapter):
    """Parse Python without executing it and emit parser-neutral F2 facts."""

    adapter_id = "python-ast"
    language_version = (
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    )
    adapter_version = f"{language_version}+di.2+db.11+mq.7+n4j.3+es.2+dj.2"
    supported_languages = ("python",)

    @staticmethod
    def _dotted_name(node: ast.AST | None) -> str:
        if isinstance(node, ast.Call):
            return PythonAstAdapter._dotted_name(node.func)
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            prefix = PythonAstAdapter._dotted_name(node.value)
            return f"{prefix}.{node.attr}" if prefix else node.attr
        return ""

    @staticmethod
    def _safe_annotation(node: ast.AST | None) -> str:
        """Render bounded structural type syntax without retaining literals."""
        if node is None:
            return ""
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return PythonAstAdapter._dotted_name(node)
        if isinstance(node, ast.Subscript):
            base = PythonAstAdapter._safe_annotation(node.value)
            arg = PythonAstAdapter._safe_annotation(node.slice)
            return f"{base}[{arg}]" if base and arg else base
        if isinstance(node, (ast.Tuple, ast.List)):
            return ", ".join(
                part
                for item in node.elts
                if (part := PythonAstAdapter._safe_annotation(item))
            )
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            left = PythonAstAdapter._safe_annotation(node.left)
            right = PythonAstAdapter._safe_annotation(node.right)
            return f"{left} | {right}" if left and right else left or right
        return ""

    @classmethod
    def _signature(cls, node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
        pieces: list[str] = []
        for arg in (*node.args.posonlyargs, *node.args.args):
            annotation = cls._safe_annotation(arg.annotation)
            pieces.append(f"{arg.arg}: {annotation}" if annotation else arg.arg)
        if node.args.vararg:
            pieces.append(f"*{node.args.vararg.arg}")
        for arg in node.args.kwonlyargs:
            annotation = cls._safe_annotation(arg.annotation)
            pieces.append(f"{arg.arg}: {annotation}" if annotation else arg.arg)
        if node.args.kwarg:
            pieces.append(f"**{node.args.kwarg.arg}")
        result = f"({', '.join(pieces)})"
        returns = cls._safe_annotation(node.returns)
        if returns:
            result += f" -> {returns}"
        return result[:_MAX_SIGNATURE_CHARS]

    @staticmethod
    def _module_name(path: str) -> tuple[str, DeclarationKind]:
        parts = list(PurePosixPath(path).with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts.pop()
            return ".".join(parts) or "__root__", DeclarationKind.PACKAGE
        return ".".join(parts), DeclarationKind.MODULE

    def parse(self, request: ParserRequest) -> ParserResult:
        start_time = time.perf_counter()
        if len(request.content) > request.max_file_size_bytes:
            return self._failure(
                request,
                start_time,
                "file_size_exceeded",
                "Artifact exceeds maximum allowed size of "
                f"{request.max_file_size_bytes} bytes",
            )

        try:
            canonical_bytes, text, encoding_meta = normalize_source_encoding(
                request.content, "python"
            )
        except SourceEncodingError as exc:
            return self._failure(
                request,
                start_time,
                "source_decode_error",
                f"Strict encoding decode failed: {exc}",
            )

        content_hash = hashlib.sha256(canonical_bytes).hexdigest()
        framework_hints: dict[str, dict[str, str]] = {}
        django_url_imported = False
        try:
            tree = ast.parse(text, filename=request.path)
        except SyntaxError as exc:
            diag = create_parsing_diagnostic(
                request.analysis_id,
                request.artifact_id,
                request.path,
                "syntax_error",
                f"Python syntax error: {exc.msg}",
                DiagnosticSeverity.ERROR,
                exc.lineno,
                exc.offset,
            )
            return ParserResult(
                success=True,
                document=self._document(
                    request,
                    content_hash,
                    encoding_meta,
                    ParseStatus.FAILED,
                    (),
                    (str(diag.id),),
                ),
                diagnostics=(diag,),
                execution_time_seconds=time.perf_counter() - start_time,
            )
        except Exception as exc:
            return self._failure(
                request,
                start_time,
                "parser_exception",
                f"Unexpected parser failure: {type(exc).__name__}",
            )

        line_starts = [0]
        for index, byte in enumerate(canonical_bytes):
            if byte == 10:
                line_starts.append(index + 1)

        def source_range(node: ast.AST) -> SourceRange:
            line = max(1, min(getattr(node, "lineno", 1), len(line_starts)))
            end_line = max(
                line, min(getattr(node, "end_lineno", line), len(line_starts))
            )
            column = max(0, getattr(node, "col_offset", 0))
            end_column = max(0, getattr(node, "end_col_offset", column))
            start_byte = min(line_starts[line - 1] + column, len(canonical_bytes))
            end_byte = min(
                max(start_byte, line_starts[end_line - 1] + end_column),
                len(canonical_bytes),
            )
            return SourceRange(
                start_byte,
                end_byte,
                line,
                end_line,
                column,
                end_column,
            )

        def identifier_range(
            node: ast.AST, name: str, keyword_bytes: int
        ) -> SourceRange:
            line = getattr(node, "lineno", 1)
            column = getattr(node, "col_offset", 0) + keyword_bytes
            proxy = ast.Name(id=name, ctx=ast.Load())
            proxy.lineno = line
            proxy.end_lineno = line
            proxy.col_offset = column
            proxy.end_col_offset = column + len(name.encode("utf-8"))
            return source_range(proxy)

        def outer_declaration_range(
            node: ast.AST, decorators: list[ast.expr]
        ) -> SourceRange:
            outer = source_range(node)
            if not decorators:
                return outer
            start = source_range(decorators[0])
            return SourceRange(
                start.start_byte,
                outer.end_byte,
                start.start_line,
                outer.end_line,
                start.start_column,
                outer.end_column,
            )

        accumulator = FactAccumulator(request.max_facts_per_artifact)
        try:
            # Recognize only an explicitly imported, unshadowed standard-library
            # importlib binding. Dynamic expressions and non-module literals
            # remain opaque and are never retained as evidence.
            importlib_bound = any(
                isinstance(node, ast.Import)
                and any(
                    alias.name == "importlib" and alias.asname is None
                    for alias in node.names
                )
                for node in tree.body
            )
            importlib_shadowed = importlib_bound and any(
                (
                    isinstance(node, ast.Name)
                    and isinstance(node.ctx, ast.Store)
                    and node.id == "importlib"
                )
                or (isinstance(node, ast.arg) and node.arg == "importlib")
                or (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.ctx, (ast.Store, ast.Del))
                    and self._dotted_name(node) == "importlib.import_module"
                )
                or (
                    isinstance(
                        node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                    )
                    and node.name == "importlib"
                )
                or (
                    isinstance(node, (ast.Import, ast.ImportFrom))
                    and any(
                        alias.asname == "importlib"
                        or (
                            isinstance(node, ast.ImportFrom)
                            and alias.name == "importlib"
                            and alias.asname is None
                        )
                        for alias in node.names
                    )
                )
                for node in ast.walk(tree)
            )
            dynamic_aliases: dict[int, str] = {}
            if (
                importlib_bound
                and not importlib_shadowed
                and not any(
                    isinstance(item, ast.ImportFrom)
                    and any(alias.name == "*" for alias in item.names)
                    for item in ast.walk(tree)
                )
            ):
                assignments = [
                    item
                    for item in ast.walk(tree)
                    if isinstance(item, ast.Assign)
                    and len(item.targets) == 1
                    and isinstance(item.targets[0], ast.Name)
                    and isinstance(item.value, ast.Call)
                    and self._dotted_name(item.value.func) == "importlib.import_module"
                ]
                writes: dict[str, int] = {}
                for item in ast.walk(tree):
                    if isinstance(item, ast.Name) and isinstance(
                        item.ctx, (ast.Store, ast.Del)
                    ):
                        writes[item.id] = writes.get(item.id, 0) + 1
                    elif isinstance(item, ast.arg):
                        writes[item.arg] = writes.get(item.arg, 0) + 1
                    elif isinstance(
                        item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                    ):
                        writes[item.name] = writes.get(item.name, 0) + 1
                    elif isinstance(item, ast.ExceptHandler) and item.name:
                        writes[item.name] = writes.get(item.name, 0) + 1
                    elif isinstance(item, (ast.Import, ast.ImportFrom)):
                        for alias in item.names:
                            binding = alias.asname or alias.name.split(".")[0]
                            writes[binding] = writes.get(binding, 0) + 1
                for assignment in assignments:
                    target = assignment.targets[0]
                    assert isinstance(target, ast.Name)
                    if writes.get(target.id) == 1:
                        dynamic_aliases[id(assignment.value)] = target.id
            module_name, module_kind = self._module_name(request.path)
            last_line = canonical_bytes.rsplit(b"\n", 1)[-1]
            full_range = SourceRange(
                0,
                len(canonical_bytes),
                1,
                max(1, encoding_meta.line_count),
                0,
                len(last_line),
            )
            module_key = build_fact_key(
                request.path, f"decl_{module_kind.value}", module_name, full_range
            )
            accumulator.add(
                DeclarationFact(
                    module_key,
                    module_kind,
                    module_name,
                    module_name,
                    None,
                    (),
                    (),
                    None,
                    full_range,
                    full_range,
                )
            )
            for (
                database_alias,
                engine,
                is_starter,
                node,
            ) in _literal_database_configurations(tree):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "database_configuration",
                            f"{database_alias}:{engine}",
                            rng,
                        ),
                        manifest_type="database_configuration",
                        name=engine,
                        version="starter_default" if is_starter else None,
                        scope=database_alias,
                        is_dev=False,
                        raw_key=engine,
                        range=rng,
                    )
                )

            for settings_mod, node in _django_settings_modules(tree):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "django_settings_module",
                            settings_mod,
                            rng,
                        ),
                        manifest_type="django_settings_module",
                        name=settings_mod,
                        version=None,
                        scope="django",
                        is_dev=False,
                        raw_key="django_settings_module",
                        range=rng,
                    )
                )

            for task_name, func_name, queue_name, node in _celery_task_definitions(
                tree
            ):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "celery_task_definition",
                            f"{task_name}:{func_name}",
                            rng,
                        ),
                        manifest_type="celery_task_definition",
                        name=task_name,
                        version=queue_name,
                        scope=func_name,
                        is_dev=False,
                        raw_key="celery_task_definition",
                        range=rng,
                    )
                )

            for task_or_callee, owner, queue_hint, node in _celery_task_dispatches(
                tree
            ):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "celery_task_dispatch",
                            f"{task_or_callee}:{owner}",
                            rng,
                        ),
                        manifest_type="celery_task_dispatch",
                        name=task_or_callee,
                        version=queue_hint,
                        scope=owner,
                        is_dev=False,
                        raw_key="celery_task_dispatch",
                        range=rng,
                    )
                )

            for task_name, queue_ref, node in _celery_queue_routes(tree):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "celery_queue_route",
                            f"{task_name}:{queue_ref}",
                            rng,
                        ),
                        manifest_type="celery_queue_route",
                        name=task_name,
                        version=None,
                        scope=queue_ref,
                        is_dev=False,
                        raw_key="celery_queue_route",
                        range=rng,
                    )
                )

            sqlalchemy_settings_refs = _sqlalchemy_settings_references(tree)
            resolved_settings_calls = {
                (node.lineno, node.col_offset)
                for _, _, _, node in sqlalchemy_settings_refs
            }

            for (
                database_alias,
                engine,
                endpoint,
                node,
            ) in _literal_sqlalchemy_configurations(tree):
                if (
                    endpoint is None
                    and (
                        getattr(node, "lineno", 0),
                        getattr(node, "col_offset", 0),
                    )
                    in resolved_settings_calls
                ):
                    continue
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "sqlalchemy_database_configuration",
                            f"{database_alias}:{engine}",
                            rng,
                        ),
                        manifest_type="sqlalchemy_database_configuration",
                        name=engine,
                        version=endpoint,
                        scope=database_alias,
                        is_dev=False,
                        raw_key=engine,
                        range=rng,
                    )
                )

            for (
                database_alias,
                engine,
                desc,
                node,
            ) in _sqlalchemy_endpoint_details(tree):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "database_endpoint_details",
                            f"{database_alias}:{engine}",
                            rng,
                        ),
                        manifest_type="database_endpoint_details",
                        name=engine,
                        version=desc,
                        scope=database_alias,
                        is_dev=False,
                        raw_key=engine,
                        range=rng,
                    )
                )

            for module, provider, attribute, node in _celery_settings_references(tree):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "celery_broker_settings_reference",
                            f"{module}:{provider}:{attribute}",
                            rng,
                        ),
                        manifest_type="celery_broker_settings_reference",
                        name=attribute,
                        version=provider,
                        scope=module,
                        is_dev=False,
                        raw_key=attribute,
                        range=rng,
                    )
                )

            for cls_or_prov, attribute, env_var, node in _settings_env_fields(tree):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "settings_env_field",
                            f"{cls_or_prov}:{attribute}:{env_var}",
                            rng,
                        ),
                        manifest_type="settings_env_field",
                        name=env_var,
                        version=attribute,
                        scope=cls_or_prov,
                        is_dev=False,
                        raw_key=env_var,
                        range=rng,
                    )
                )

            for module, provider, attribute, node in sqlalchemy_settings_refs:
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "sqlalchemy_settings_reference",
                            f"{module}:{provider}:{attribute}",
                            rng,
                        ),
                        manifest_type="sqlalchemy_settings_reference",
                        name=attribute,
                        version=provider,
                        scope=module,
                        is_dev=False,
                        raw_key=attribute,
                        range=rng,
                    )
                )

            for fn_name, target_module, target_cls, node in _settings_provider_aliases(
                tree
            ):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "settings_provider_alias",
                            f"{fn_name}:{target_module}:{target_cls}",
                            rng,
                        ),
                        manifest_type="settings_provider_alias",
                        name=target_cls,
                        version=fn_name,
                        scope=f"{target_module}:{target_cls}",
                        is_dev=False,
                        raw_key=fn_name,
                        range=rng,
                    )
                )

            for (
                category,
                provider,
                attribute,
                tech,
                endpoint_desc,
                node,
            ) in _settings_infrastructure_defaults(tree):
                rng = source_range(node)
                if category == "broker":
                    accumulator.add(
                        ManifestFact(
                            fact_key=build_fact_key(
                                request.path,
                                "settings_broker_default",
                                f"{provider}:{attribute}:{tech}",
                                rng,
                            ),
                            manifest_type="settings_broker_default",
                            name=tech,
                            version=attribute,
                            scope=provider,
                            is_dev=False,
                            raw_key=tech,
                            range=rng,
                        )
                    )
                    if endpoint_desc is not None:
                        accumulator.add(
                            ManifestFact(
                                fact_key=build_fact_key(
                                    request.path,
                                    "settings_broker_endpoint",
                                    f"{provider}:{attribute}:{tech}",
                                    rng,
                                ),
                                manifest_type="settings_broker_endpoint",
                                name=tech,
                                version=endpoint_desc,
                                scope=f"{provider}:{attribute}",
                                is_dev=False,
                                raw_key=tech,
                                range=rng,
                            )
                        )
                elif category == "neo4j" and endpoint_desc is not None:
                    payload = json.loads(endpoint_desc)
                    payload["attr"] = attribute
                    accumulator.add(
                        ManifestFact(
                            fact_key=build_fact_key(
                                request.path,
                                "settings_neo4j_default",
                                f"{provider}:{attribute}",
                                rng,
                            ),
                            manifest_type="settings_neo4j_default",
                            name="neo4j",
                            version=json.dumps(
                                payload, sort_keys=True, separators=(",", ":")
                            ),
                            scope=provider,
                            is_dev=False,
                            raw_key="neo4j",
                            range=rng,
                        )
                    )
                elif category == "database" and endpoint_desc is not None:
                    payload = json.loads(endpoint_desc)
                    payload["attr"] = attribute
                    accumulator.add(
                        ManifestFact(
                            fact_key=build_fact_key(
                                request.path,
                                "settings_database_default",
                                f"{provider}:{attribute}:{tech}",
                                rng,
                            ),
                            manifest_type="settings_database_default",
                            name=tech,
                            version=json.dumps(
                                payload, sort_keys=True, separators=(",", ":")
                            ),
                            scope=provider,
                            is_dev=False,
                            raw_key=tech,
                            range=rng,
                        )
                    )

            for broker_alias, protocol, endpoint_desc, node in _literal_celery_brokers(
                tree
            ):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "celery_broker_configuration",
                            f"{broker_alias}:{protocol}",
                            rng,
                        ),
                        manifest_type="celery_broker_configuration",
                        name=protocol,
                        version=endpoint_desc,
                        scope=broker_alias,
                        is_dev=False,
                        raw_key=protocol,
                        range=rng,
                    )
                )

            for neo4j_alias, endpoint_desc, node in _literal_neo4j_configurations(tree):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "neo4j_database_configuration",
                            f"{neo4j_alias}:neo4j",
                            rng,
                        ),
                        manifest_type="neo4j_database_configuration",
                        name="neo4j",
                        version=endpoint_desc,
                        scope=neo4j_alias,
                        is_dev=False,
                        raw_key="neo4j",
                        range=rng,
                    )
                )

            for module, provider, attribute, node in _neo4j_settings_references(tree):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "neo4j_settings_reference",
                            f"{module}:{provider}:{attribute}",
                            rng,
                        ),
                        manifest_type="neo4j_settings_reference",
                        name=attribute,
                        version=provider,
                        scope=module,
                        is_dev=False,
                        raw_key=attribute,
                        range=rng,
                    )
                )

            for es_alias, endpoint_desc, node in _literal_elasticsearch_configurations(
                tree
            ):
                rng = source_range(node)
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            request.path,
                            "elasticsearch_database_configuration",
                            f"{es_alias}:elasticsearch",
                            rng,
                        ),
                        manifest_type="elasticsearch_database_configuration",
                        name="elasticsearch",
                        version=endpoint_desc,
                        scope=es_alias,
                        is_dev=False,
                        raw_key="elasticsearch",
                        range=rng,
                    )
                )

            decorator_call_nodes: set[int] = set()
            string_constants: dict[str, str] = {}
            for top_node in tree.body:
                if isinstance(top_node, (ast.Assign, ast.AnnAssign)):
                    val = top_node.value
                    if isinstance(val, ast.Constant) and isinstance(val.value, str):
                        t_list = (
                            top_node.targets
                            if isinstance(top_node, ast.Assign)
                            else [top_node.target]
                        )
                        for tgt in t_list:
                            if isinstance(tgt, ast.Name):
                                string_constants[tgt.id] = val.value
            stack: list[tuple[ast.AST, str, str, bool]] = [
                (tree, module_key, module_name, False)
            ]
            while stack:
                node, container_key, qualified_container, in_class = stack.pop()
                next_key, next_qualified, next_in_class = (
                    container_key,
                    qualified_container,
                    in_class,
                )

                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    decorator_call_nodes.update(
                        id(item)
                        for item in node.decorator_list
                        if isinstance(item, ast.Call)
                    )
                    declaration_range = outer_declaration_range(
                        node, node.decorator_list
                    )
                    kind = (
                        DeclarationKind.METHOD if in_class else DeclarationKind.FUNCTION
                    )
                    qualified = f"{qualified_container}.{node.name}"
                    key = build_fact_key(
                        request.path, f"decl_{kind.value}", qualified, declaration_range
                    )
                    decorators = tuple(
                        name
                        for item in node.decorator_list
                        if (name := self._dotted_name(item))
                    )
                    accumulator.add(
                        DeclarationFact(
                            key,
                            kind,
                            node.name,
                            qualified,
                            container_key,
                            (
                                ("async",)
                                if isinstance(node, ast.AsyncFunctionDef)
                                else ()
                            ),
                            decorators,
                            self._signature(node),
                            declaration_range,
                            identifier_range(
                                node,
                                node.name,
                                10 if isinstance(node, ast.AsyncFunctionDef) else 4,
                            ),
                        )
                    )
                    self._add_decorators(
                        accumulator,
                        request.path,
                        node.decorator_list,
                        key,
                        source_range,
                        framework_hints,
                    )
                    next_key, next_qualified, next_in_class = key, qualified, False

                elif isinstance(node, ast.ClassDef):
                    decorator_call_nodes.update(
                        id(item)
                        for item in node.decorator_list
                        if isinstance(item, ast.Call)
                    )
                    declaration_range = outer_declaration_range(
                        node, node.decorator_list
                    )
                    qualified = f"{qualified_container}.{node.name}"
                    key = build_fact_key(
                        request.path, "decl_class", qualified, declaration_range
                    )
                    decorators = tuple(
                        name
                        for item in node.decorator_list
                        if (name := self._dotted_name(item))
                    )
                    accumulator.add(
                        DeclarationFact(
                            key,
                            DeclarationKind.CLASS,
                            node.name,
                            qualified,
                            container_key,
                            (),
                            decorators,
                            None,
                            declaration_range,
                            identifier_range(node, node.name, 6),
                        )
                    )
                    for base in node.bases:
                        name = self._dotted_name(base)
                        if name:
                            rng = source_range(base)
                            accumulator.add(
                                ReferenceFact(
                                    build_fact_key(
                                        request.path, "inheritance", name, rng
                                    ),
                                    ReferenceKind.INHERITANCE,
                                    key,
                                    name,
                                    rng,
                                )
                            )
                    self._add_decorators(
                        accumulator,
                        request.path,
                        node.decorator_list,
                        key,
                        source_range,
                        framework_hints,
                    )
                    next_key, next_qualified, next_in_class = key, qualified, True

                elif isinstance(node, ast.Import):
                    rng = source_range(node)
                    for alias in node.names:
                        if alias.name in {
                            "django.urls",
                            "django.conf.urls",
                        } or alias.name.startswith("django.urls."):
                            django_url_imported = True
                        accumulator.add(
                            ImportFact(
                                build_fact_key(request.path, "import", alias.name, rng),
                                ImportKind.MODULE,
                                alias.name,
                                0,
                                None,
                                alias.asname,
                                False,
                                False,
                                rng,
                            )
                        )

                elif isinstance(node, ast.ImportFrom):
                    rng = source_range(node)
                    mod_name = node.module or ""
                    if mod_name in {
                        "django.urls",
                        "django.conf.urls",
                    } or mod_name.startswith("django.urls."):
                        django_url_imported = True
                    for alias in node.names:
                        accumulator.add(
                            ImportFact(
                                build_fact_key(
                                    request.path,
                                    "import_from",
                                    f"{node.module or ''}:{alias.name}",
                                    rng,
                                ),
                                (
                                    ImportKind.ALL
                                    if alias.name == "*"
                                    else ImportKind.NAMED
                                ),
                                node.module or "",
                                node.level,
                                alias.name,
                                alias.asname,
                                False,
                                False,
                                rng,
                            )
                        )

                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = (
                        node.targets if isinstance(node, ast.Assign) else [node.target]
                    )
                    for target in targets:
                        if isinstance(target, ast.Name):
                            rng = source_range(target)
                            qualified = f"{qualified_container}.{target.id}"
                            accumulator.add(
                                DeclarationFact(
                                    build_fact_key(
                                        request.path, "decl_variable", qualified, rng
                                    ),
                                    DeclarationKind.VARIABLE,
                                    target.id,
                                    qualified,
                                    container_key,
                                    ("constant",) if target.id.isupper() else (),
                                    (),
                                    (
                                        self._safe_annotation(node.annotation)
                                        if isinstance(node, ast.AnnAssign)
                                        else None
                                    ),
                                    rng,
                                    rng,
                                )
                            )
                    if (
                        isinstance(node, ast.Assign)
                        and any(
                            isinstance(target, ast.Name) and target.id == "__all__"
                            for target in node.targets
                        )
                        and isinstance(node.value, (ast.List, ast.Tuple))
                    ):
                        for exported in node.value.elts:
                            if (
                                isinstance(exported, ast.Constant)
                                and isinstance(exported.value, str)
                                and exported.value.isidentifier()
                            ):
                                rng = source_range(exported)
                                accumulator.add(
                                    ExportFact(
                                        build_fact_key(
                                            request.path,
                                            "export_named",
                                            exported.value,
                                            rng,
                                        ),
                                        ExportKind.NAMED,
                                        exported.value,
                                        exported.value,
                                        None,
                                        False,
                                        False,
                                        rng,
                                    )
                                )

                elif isinstance(node, ast.Call):
                    if id(node) in decorator_call_nodes:
                        for child in reversed(list(ast.iter_child_nodes(node))):
                            stack.append(
                                (child, next_key, next_qualified, next_in_class)
                            )
                        continue
                    name = self._dotted_name(node.func)
                    if (
                        name == "importlib.import_module"
                        and importlib_bound
                        and not importlib_shadowed
                        and len(node.args) == 1
                        and not node.keywords
                        and isinstance(node.args[0], ast.Constant)
                        and isinstance(node.args[0].value, str)
                        and len(node.args[0].value) <= 256
                        and _SAFE_DOTTED_NAME.fullmatch(node.args[0].value)
                    ):
                        module = node.args[0].value
                        rng = source_range(node)
                        accumulator.add(
                            ImportFact(
                                build_fact_key(
                                    request.path, "dynamic_import", module, rng
                                ),
                                ImportKind.MODULE,
                                module,
                                0,
                                None,
                                dynamic_aliases.get(id(node)),
                                False,
                                False,
                                rng,
                            )
                        )
                    if name and _SAFE_DOTTED_NAME.fullmatch(name):
                        rng = source_range(node.func)
                        fact_key = build_fact_key(request.path, "call", name, rng)
                        accumulator.add(
                            ReferenceFact(
                                fact_key,
                                ReferenceKind.CALL,
                                container_key,
                                name,
                                rng,
                            )
                        )
                        self._add_route_hint(framework_hints, fact_key, name, node)
                        if django_url_imported:
                            self._add_django_url_facts(
                                accumulator,
                                request.path,
                                framework_hints,
                                fact_key,
                                name,
                                node,
                                rng,
                            )
                        self._add_persistence_operation(
                            accumulator,
                            request.path,
                            name,
                            rng,
                            node,
                            string_constants,
                        )

                elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                    name = self._dotted_name(node)
                    if name and _SAFE_DOTTED_NAME.fullmatch(name):
                        rng = source_range(node)
                        accumulator.add(
                            ReferenceFact(
                                build_fact_key(request.path, "attribute", name, rng),
                                ReferenceKind.ATTRIBUTE,
                                container_key,
                                name,
                                rng,
                            )
                        )

                elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    rng = source_range(node)
                    accumulator.add(
                        ReferenceFact(
                            build_fact_key(request.path, "name", node.id, rng),
                            ReferenceKind.NAME,
                            container_key,
                            node.id,
                            rng,
                        )
                    )

                for child in reversed(list(ast.iter_child_nodes(node))):
                    stack.append((child, next_key, next_qualified, next_in_class))

        except FactLimitExceededError as exc:
            diag = create_parsing_diagnostic(
                request.analysis_id,
                request.artifact_id,
                request.path,
                "resource_limit_exceeded",
                str(exc),
                DiagnosticSeverity.ERROR,
                details={
                    "limit": request.max_facts_per_artifact,
                    "scope": "artifact_facts",
                },
            )
            return ParserResult(
                success=True,
                document=self._document(
                    request,
                    content_hash,
                    encoding_meta,
                    ParseStatus.FAILED,
                    (),
                    (str(diag.id),),
                ),
                diagnostics=(diag,),
                execution_time_seconds=time.perf_counter() - start_time,
                error_message="Artifact fact limit exceeded",
            )

        try:
            facts = sort_facts(accumulator.facts)  # type: ignore[arg-type]
        except ValueError:
            return self._fact_integrity_failure(
                request, start_time, content_hash, encoding_meta
            )
        return ParserResult(
            success=True,
            document=self._document(
                request, content_hash, encoding_meta, ParseStatus.PARSED, facts, ()
            ),
            execution_time_seconds=time.perf_counter() - start_time,
            framework_hints=framework_hints,
        )

    def _add_decorators(
        self,
        accumulator: FactAccumulator,
        path: str,
        decorators: list[ast.expr],
        source_key: str,
        range_builder: Callable[[ast.AST], SourceRange],
        framework_hints: dict[str, dict[str, str]],
    ) -> None:
        for decorator in decorators:
            name = self._dotted_name(decorator)
            if name:
                rng = range_builder(decorator)
                fact_key = build_fact_key(path, "decorator", name, rng)
                accumulator.add(
                    ReferenceFact(
                        fact_key,
                        ReferenceKind.DECORATOR,
                        source_key,
                        name,
                        rng,
                    )
                )
                if isinstance(decorator, ast.Call):
                    self._add_route_hint(framework_hints, fact_key, name, decorator)

    @staticmethod
    def _add_route_hint(
        framework_hints: dict[str, dict[str, str]],
        fact_key: str,
        name: str,
        call: ast.Call,
    ) -> None:
        suffix = name.rsplit(".", 1)[-1]
        method = _HTTP_METHOD_BY_SUFFIX.get(suffix)
        if method is None or not call.args:
            return
        first = call.args[0]
        path = (
            _safe_route_path(first.value) if isinstance(first, ast.Constant) else None
        )
        if path is not None:
            framework_hints[fact_key] = {"method": method, "path": path}

    @classmethod
    def _add_django_url_facts(
        cls,
        accumulator: FactAccumulator,
        path: str,
        framework_hints: dict[str, dict[str, str]],
        fact_key: str,
        name: str,
        call: ast.Call,
        rng: SourceRange,
    ) -> None:
        suffix = name.rsplit(".", 1)[-1]
        if suffix not in {"path", "re_path", "url"} or len(call.args) < 2:
            return
        first = call.args[0]
        raw_route = (
            first.value
            if isinstance(first, ast.Constant) and isinstance(first.value, str)
            else None
        )
        if raw_route is None:
            return
        if suffix in {"re_path", "url"}:
            raw_route = raw_route.lstrip("^").rstrip("$")
        second = call.args[1]
        second_name = (
            cls._dotted_name(second.func) if isinstance(second, ast.Call) else None
        )
        if second_name and second_name.rsplit(".", 1)[-1] == "include":
            cleaned = raw_route.strip("/")
            if cleaned and re.fullmatch(r"[A-Za-z0-9_./:{}-]+", cleaned):
                prefix = f"/{cleaned}"
                accumulator.add(
                    ManifestFact(
                        fact_key=build_fact_key(
                            path, "api_route_prefix", f"{name}:{prefix}", rng
                        ),
                        manifest_type="api_route_prefix",
                        name=prefix,
                        version=None,
                        scope=name,
                        is_dev=False,
                        raw_key=prefix,
                        range=rng,
                    )
                )
            return
        stripped = raw_route.lstrip("/")
        norm_path = f"/{stripped}" if stripped else "/"
        safe = _safe_route_path(norm_path)
        if safe is not None:
            framework_hints[fact_key] = {"method": "ANY", "path": safe}

    @classmethod
    def _root_call_name(cls, node: ast.AST) -> str | None:
        cur: ast.AST = node
        while isinstance(cur, ast.Call):
            func = cur.func
            if isinstance(func, ast.Name):
                return func.id
            if isinstance(func, ast.Attribute):
                if isinstance(func.value, ast.Call):
                    cur = func.value
                    continue
                return func.attr
            return None
        return None

    @classmethod
    def _is_cypher_write(cls, query_text: str) -> bool:
        return bool(
            re.search(
                r"\b(?:MERGE|CREATE|DELETE|DETACH\s+DELETE|SET|REMOVE)\b",
                query_text,
                re.IGNORECASE,
            )
        )

    @classmethod
    def _add_persistence_operation(
        cls,
        accumulator: FactAccumulator,
        path: str,
        name: str,
        rng: SourceRange,
        call_node: ast.Call | None = None,
        string_constants: dict[str, str] | None = None,
    ) -> None:
        if "." not in name:
            return
        prefix, method = name.rsplit(".", 1)
        receiver = prefix.rsplit(".", 1)[-1].lower()
        sa_session_methods = {
            "add",
            "add_all",
            "merge",
            "delete",
            "commit",
            "bulk_save_objects",
            "bulk_insert_mappings",
            "bulk_update_mappings",
        }
        es_write_methods = {
            "index",
            "bulk",
            "async_bulk",
            "update",
            "delete_by_query",
        }
        other_write_methods = {
            "insert_one",
            "insert_many",
            "update_one",
            "save",
        }
        if (
            method not in sa_session_methods
            and method not in es_write_methods
            and method not in other_write_methods
            and method not in {"execute", "execute_write", "run", "_call"}
        ):
            return
        db_imports = [
            f
            for f in accumulator.facts
            if isinstance(f, ImportFact)
            and any(
                tok in f.source_module.lower()
                for tok in (
                    "sqlalchemy",
                    "elasticsearch",
                    "neo4j",
                    "pymongo",
                    "psycopg",
                    "django.db",
                )
            )
        ]
        if not db_imports:
            return
        is_sa_receiver = any(
            tok in receiver
            for tok in ("session", "db", "conn", "tx", "uow", "engine", "cursor")
        )
        raw_key = method
        if method in {"execute_write", "run"}:
            has_neo4j = any("neo4j" in f.source_module.lower() for f in db_imports)
            if not has_neo4j:
                return
            if method == "execute_write":
                if not any(
                    tok in receiver for tok in ("session", "tx", "driver", "neo4j")
                ):
                    return
                raw_key = "execute_write"
            else:
                if (
                    not any(
                        tok in receiver for tok in ("session", "tx", "driver", "neo4j")
                    )
                    or call_node is None
                    or not call_node.args
                ):
                    return
                q_arg = call_node.args[0]
                q_text: str | None = None
                if isinstance(q_arg, ast.Constant) and isinstance(q_arg.value, str):
                    q_text = q_arg.value
                elif (
                    isinstance(q_arg, ast.Name)
                    and string_constants is not None
                    and q_arg.id in string_constants
                ):
                    q_text = string_constants[q_arg.id]
                if q_text is None or not cls._is_cypher_write(q_text):
                    return
                raw_key = "cypher:write"
        elif method == "_call":
            has_es = any("elasticsearch" in f.source_module.lower() for f in db_imports)
            if not has_es or call_node is None or len(call_node.args) < 2:
                return
            op_arg = call_node.args[1]
            if not (isinstance(op_arg, ast.Constant) and isinstance(op_arg.value, str)):
                return
            if op_arg.value not in {
                "bulk",
                "index",
                "update",
                "delete",
                "delete_by_query",
            }:
                return
            raw_key = f"es:{op_arg.value}"
        elif method == "execute":
            if not is_sa_receiver or call_node is None or not call_node.args:
                return
            first_arg = call_node.args[0]
            root_fn = cls._root_call_name(first_arg)
            if root_fn in {"select", "exists", "func"}:
                return
            if root_fn in {"insert", "update", "delete"}:
                raw_key = f"execute:{root_fn}"
            else:
                has_sa_dml_import = any(
                    f.source_module.lower().startswith("sqlalchemy")
                    and f.imported_name in {"insert", "update", "delete"}
                    for f in db_imports
                )
                has_dml_call = any(
                    isinstance(f, ReferenceFact)
                    and f.kind == ReferenceKind.CALL
                    and f.target_name.rsplit(".", 1)[-1]
                    in {"insert", "update", "delete"}
                    for f in accumulator.facts
                )
                if not (has_sa_dml_import and has_dml_call):
                    return
                raw_key = "execute:dml"
        elif method in sa_session_methods:
            has_sa_or_django = any(
                "sqlalchemy" in f.source_module.lower()
                or "django.db" in f.source_module.lower()
                for f in db_imports
            )
            if not has_sa_or_django or not is_sa_receiver:
                return
        elif method in es_write_methods:
            if ".indices." in name or ".async_search." in name:
                return
            has_es = any("elasticsearch" in f.source_module.lower() for f in db_imports)
            if not has_es:
                return
        accumulator.add(
            ManifestFact(
                fact_key=build_fact_key(
                    path, "persistence_operation", f"{name}:write", rng
                ),
                manifest_type="persistence_operation",
                name="write",
                version=None,
                scope=name,
                is_dev=False,
                raw_key=raw_key,
                range=rng,
            )
        )

    def _document(
        self,
        request: ParserRequest,
        content_hash: str,
        encoding: SourceEncodingMetadata,
        status: ParseStatus,
        facts: tuple[SyntaxFact, ...],
        diagnostic_ids: tuple[str, ...],
    ) -> SyntaxDocument:
        return SyntaxDocument(
            request.artifact_id,
            request.path,
            content_hash,
            "python",
            self.language_version,
            self.adapter_id,
            self.adapter_version,
            sys.version_info.major * 100 + sys.version_info.minor,
            status,
            encoding,
            facts,
            diagnostic_ids,
        )

    def _fact_integrity_failure(
        self,
        request: ParserRequest,
        start_time: float,
        content_hash: str,
        encoding: SourceEncodingMetadata,
    ) -> ParserResult:
        diag = create_parsing_diagnostic(
            request.analysis_id,
            request.artifact_id,
            request.path,
            "fact_integrity_error",
            "Conflicting parser-neutral fact identities were produced",
            DiagnosticSeverity.ERROR,
        )
        return ParserResult(
            True,
            self._document(
                request,
                content_hash,
                encoding,
                ParseStatus.FAILED,
                (),
                (str(diag.id),),
            ),
            (diag,),
            time.perf_counter() - start_time,
            error_message="Fact identity collision",
        )

    @staticmethod
    def _failure(
        request: ParserRequest, start_time: float, code: str, message: str
    ) -> ParserResult:
        diag = create_parsing_diagnostic(
            request.analysis_id,
            request.artifact_id,
            request.path,
            code,
            message,
            DiagnosticSeverity.ERROR,
        )
        return ParserResult(
            False,
            None,
            (diag,),
            time.perf_counter() - start_time,
            error_message=message,
        )
