"""Tests for parser adapters, canonical ranges, and isolated executor."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any
from uuid import uuid4

import pytest

from backend.platform.analysis.domain.constants import (
    DiagnosticCategory,
    DiagnosticSeverity,
)
from backend.platform.analysis.syntax import executor as executor_module
from backend.platform.analysis.syntax.base import (
    ParserRequest,
    normalize_source_encoding,
)
from backend.platform.analysis.syntax.executor import ParserExecutor
from backend.platform.analysis.syntax.javascript import TreeSitterJsTsAdapter
from backend.platform.analysis.syntax.model import (
    DeclarationKind,
    ImportFact,
    ManifestFact,
    ParseStatus,
    ReferenceFact,
    ReferenceKind,
)
from backend.platform.analysis.syntax.python import PythonAstAdapter
from backend.platform.analysis.syntax.sandbox import (
    ParserSandboxError,
    _apply_resource_limits,
)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (b"import importlib\nimportlib.import_module('elasticsearch')\n", True),
        (b"importlib.import_module('elasticsearch')\n", False),
        (
            b"import importlib\nfrom unrelated import importlib\n"
            b"importlib.import_module('elasticsearch')\n",
            False,
        ),
        (
            b"import importlib\nimportlib.import_module = fake\n"
            b"importlib.import_module('elasticsearch')\n",
            False,
        ),
        (
            b"import importlib\nimportlib = fake\n"
            b"importlib.import_module('elasticsearch')\n",
            False,
        ),
        (b"import importlib\nimportlib.import_module('postgres://secret')\n", False),
        (b"import importlib\nimportlib.import_module(variable)\n", False),
    ],
)
def test_literal_dynamic_import_requires_unshadowed_importlib(source, expected):
    result = PythonAstAdapter().parse(
        ParserRequest(
            artifact_id=uuid4(),
            path="src/clients.py",
            content=source,
            language="python",
        )
    )
    assert result.success and result.document is not None
    imports = [
        fact.source_module
        for fact in result.document.facts
        if isinstance(fact, ImportFact)
    ]
    assert ("elasticsearch" in imports) is expected
    assert all("secret" not in module for module in imports)


@pytest.mark.parametrize(
    ("suffix", "expected_alias"),
    [
        (b"", "client_module"),
        (b"client_module = other\n", None),
        (b"def f(client_module): pass\n", None),
        (b"from other import *\n", None),
    ],
)
def test_dynamic_import_binding_is_only_recorded_when_unambiguous(
    suffix, expected_alias
):
    result = PythonAstAdapter().parse(
        ParserRequest(
            artifact_id=uuid4(),
            path="src/clients.py",
            content=(
                b"import importlib\n"
                b"client_module = importlib.import_module('elasticsearch')\n" + suffix
            ),
            language="python",
        )
    )
    assert result.success and result.document is not None
    dynamic = next(
        item
        for item in result.document.facts
        if isinstance(item, ImportFact) and item.source_module == "elasticsearch"
    )
    assert dynamic.local_alias == expected_alias


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            b"from celery import Celery\napp = Celery('x', "
            b"broker='amqp://user:broker_secret@host:5672/vhost')",
            True,
        ),
        (b"from celery import Celery\napp = Celery('x', broker=URL)", False),
        (
            b"from celery import Celery\nCelery = fake\n"
            b"app = Celery('x', broker='amqp://host')",
            False,
        ),
        (
            b"from celery import Celery\napp = Celery('x', broker='unknown://host')",
            False,
        ),
        (
            b"from celery import Celery\n"
            b"app = Celery('x', broker='amqp://host', **opts)",
            False,
        ),
    ],
)
def test_celery_broker_protocol_only_from_literal_unambiguous_factory(source, expected):
    result = PythonAstAdapter().parse(
        ParserRequest(
            artifact_id=uuid4(), path="src/worker.py", content=source, language="python"
        )
    )
    assert result.success and result.document is not None
    facts = [
        item
        for item in result.document.facts
        if isinstance(item, ManifestFact)
        and item.manifest_type == "celery_broker_configuration"
    ]
    assert bool(facts) is expected
    if facts:
        assert facts[0].name == "amqp"
    assert "broker_secret" not in repr(result.document)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"return Settings()", True),
        (b"return dynamic()", False),
        (b"return Settings(custom=True)", False),
    ],
)
def test_settings_broker_default_retains_no_connection_value(body, expected):
    source = (
        b"from pydantic_settings import BaseSettings\n"
        b"class Settings(BaseSettings):\n"
        b"    broker_url: str = 'amqp://user:default_secret@host/v'\n"
        b"def get_settings():\n    " + body + b"\n"
    )
    result = PythonAstAdapter().parse(
        ParserRequest(
            artifact_id=uuid4(), path="app/config.py", content=source, language="python"
        )
    )
    assert result.success and result.document is not None
    facts = [
        item
        for item in result.document.facts
        if isinstance(item, ManifestFact)
        and item.manifest_type == "settings_broker_default"
    ]
    assert bool(facts) is expected
    if facts:
        assert (facts[0].name, facts[0].scope, facts[0].version) == (
            "amqp",
            "get_settings",
            "broker_url",
        )
    assert "default_secret" not in repr(result.document)


@pytest.mark.parametrize(
    "shadow",
    [
        b"import other as BaseSettings\n",
        b"from other import Settings\n",
        b"from other import get_settings\n",
    ],
)
def test_settings_broker_default_rejects_shadowed_provider_bindings(shadow):
    source = (
        b"from pydantic_settings import BaseSettings\n"
        b"class Settings(BaseSettings):\n"
        b"    broker_url: str = 'amqp://user:default_secret@host/v'\n"
        b"def get_settings():\n    return Settings()\n" + shadow
    )
    result = PythonAstAdapter().parse(
        ParserRequest(
            artifact_id=uuid4(), path="app/config.py", content=source, language="python"
        )
    )
    assert result.success and result.document is not None
    assert not any(
        isinstance(item, ManifestFact)
        and item.manifest_type == "settings_broker_default"
        for item in result.document.facts
    )
    assert "default_secret" not in repr(result.document)


@pytest.mark.parametrize(
    ("suffix", "expected"),
    [
        (b"", True),
        (b"settings = other\n", False),
        (b"settings.broker_url = other\n", False),
        (b"get_settings = other\n", False),
        (b"from unrelated import Celery\n", False),
        (b"from unrelated import *\n", False),
    ],
)
def test_celery_broker_settings_reference_requires_unambiguous_bindings(
    suffix, expected
):
    source = (
        b"from celery import Celery\n"
        b"from app.config import get_settings\n"
        b"settings = get_settings()\n"
        b"app = Celery('worker', broker=settings.broker_url)\n" + suffix
    )
    result = PythonAstAdapter().parse(
        ParserRequest(
            artifact_id=uuid4(), path="app/worker.py", content=source, language="python"
        )
    )
    assert result.success and result.document is not None
    facts = [
        item
        for item in result.document.facts
        if isinstance(item, ManifestFact)
        and item.manifest_type == "celery_broker_settings_reference"
    ]
    assert bool(facts) is expected
    if facts:
        assert (facts[0].scope, facts[0].version, facts[0].name) == (
            "app.config",
            "get_settings",
            "broker_url",
        )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            b"DATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql', "
            b"'PASSWORD': 'no-secret'}}",
            True,
        ),
        (b"DATABASES = {'default': {'ENGINE': chosen}}", False),
        (
            b"DATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql', "
            b"'ENGINE': 'django.db.backends.mysql'}}",
            False,
        ),
        (
            b"DATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql'}}\n"
            b"DATABASES.update(extra)",
            False,
        ),
        (
            b"DATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql', "
            b"**other}}",
            False,
        ),
        (b"DATABASES = {'default': {'ENGINE': 'custom.backend'}}", False),
    ],
)
def test_database_configuration_extracts_literal_engine_without_connection_values(
    source, expected
):
    result = PythonAstAdapter().parse(
        ParserRequest(
            artifact_id=uuid4(),
            path="backend/settings.py",
            content=source,
            language="python",
        )
    )
    assert result.success and result.document is not None
    facts = [
        item
        for item in result.document.facts
        if isinstance(item, ManifestFact)
        and item.manifest_type == "database_configuration"
    ]
    assert bool(facts) is expected
    if facts:
        assert (facts[0].name, facts[0].scope) == ("postgresql", "default")
    assert "no-secret" not in repr(result.document)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            b"from sqlalchemy import create_engine\n"
            b"db = create_engine('postgresql+psycopg://user:sql-secret@host/db')",
            True,
        ),
        (
            b"from sqlalchemy import create_engine\n"
            b"db = create_engine(DATABASE_URL)",
            False,
        ),
        (
            b"from sqlalchemy import create_engine\n"
            b"create_engine = custom\ncreate_engine('postgresql://host/db')",
            False,
        ),
        (b"def create_engine(url): pass\ncreate_engine('postgresql://host/db')", False),
        (
            b"from sqlalchemy import create_engine\n"
            b"create_engine('unknown://host/db')",
            False,
        ),
        (
            b"from sqlalchemy import create_engine\n"
            b"def f(create_engine): return create_engine('postgresql://host/db')",
            False,
        ),
        (
            b"from sqlalchemy import create_engine\nfrom other import *\n"
            b"create_engine('postgresql://host/db')",
            False,
        ),
        (
            b"from sqlalchemy import create_engine\n"
            b"from sqlalchemy.engine import make_url\n"
            b"create_engine(make_url(secret_url).set(drivername='postgresql+psycopg'))",
            True,
        ),
        (
            b"from sqlalchemy import create_engine\n"
            b"create_engine(fake_url(secret_url).set(drivername='postgresql+psycopg'))",
            False,
        ),
        (
            b"from sqlalchemy import create_engine\n"
            b"from sqlalchemy.engine import make_url\nmake_url = fake\n"
            b"create_engine(make_url(secret_url).set(drivername='postgresql+psycopg'))",
            False,
        ),
        (
            b"from sqlalchemy import create_engine\n"
            b"from sqlalchemy.engine import make_url\n"
            b"create_engine(make_url().set(drivername='postgresql+psycopg'))",
            False,
        ),
    ],
)
def test_sqlalchemy_literal_configuration_is_scoped_and_secret_free(source, expected):
    result = PythonAstAdapter().parse(
        ParserRequest(
            artifact_id=uuid4(), path="backend/db.py", content=source, language="python"
        )
    )
    assert result.success and result.document is not None
    facts = [
        item
        for item in result.document.facts
        if isinstance(item, ManifestFact)
        and item.manifest_type == "sqlalchemy_database_configuration"
    ]
    assert bool(facts) is expected
    if facts:
        assert facts[0].name == "postgresql"
    assert "sql-secret" not in repr(result.document)


def test_sqlalchemy_endpoint_identity_excludes_credentials_and_rejects_ambiguity():
    source = (
        b"from sqlalchemy import create_engine\n"
        b"a = create_engine('postgresql://one:secret1@DB:5432/name')\n"
        b"b = create_engine('postgresql+psycopg://two:secret2@db/name')\n"
        b"c = create_engine('postgresql://db/other')\n"
        b"d = create_engine('postgresql://db/name?token=secret3')\n"
    )
    result = PythonAstAdapter().parse(
        ParserRequest(
            artifact_id=uuid4(), path="app/db.py", content=source, language="python"
        )
    )
    assert result.success and result.document is not None
    facts = sorted(
        (
            item
            for item in result.document.facts
            if isinstance(item, ManifestFact)
            and item.manifest_type == "sqlalchemy_database_configuration"
        ),
        key=lambda item: item.scope or "",
    )
    assert len(facts) == 4
    assert facts[0].version == facts[1].version
    assert facts[2].version != facts[0].version
    assert facts[3].version is None
    assert all(
        secret not in repr(result.document)
        for secret in ("secret1", "secret2", "secret3")
    )


def test_python_adapter_valid_source_and_canonical_ranges() -> None:
    """Verify PythonAstAdapter extracts declarations and maps canonical UTF-8 ranges."""
    source = (
        b"import os\n"
        b"\n"
        b"@decorator\n"
        b"async def process_item(item_id: str) -> bool:\n"
        b"    return bool(item_id)\n"
        b"\n"
        b"class Worker:\n"
        b"    pass\n"
    )

    adapter = PythonAstAdapter()
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/worker.py",
        content=source,
        language="python",
    )
    res = adapter.parse(req)

    assert res.success is True
    assert res.document is not None
    doc = res.document
    assert doc.parse_status == ParseStatus.PARSED
    assert doc.language == "python"
    assert doc.parser_adapter_id == "python-ast"
    assert doc.encoding_metadata.is_utf8_clean is True

    # Check extracted facts
    decl_names = [f.name for f in doc.facts if hasattr(f, "name")]
    assert "process_item" in decl_names
    assert "Worker" in decl_names

    fn_fact = next(f for f in doc.facts if getattr(f, "name", "") == "process_item")
    assert fn_fact.declaration_range.start_line == 3  # @decorator start
    assert fn_fact.declaration_range.end_line == 5
    assert fn_fact.declaration_range.start_byte < fn_fact.declaration_range.end_byte
    # Slicing the canonical bytes with the range should match the function definition
    slice_bytes = source[
        fn_fact.declaration_range.start_byte : fn_fact.declaration_range.end_byte
    ]
    assert b"def process_item" in slice_bytes


def test_python_adapter_utf8_bom_and_crlf_preservation() -> None:
    """Verify UTF-8 BOM is excluded from coordinates while CRLF is preserved."""
    # Source with BOM and CRLF
    bom = b"\xef\xbb\xbf"
    code = b"def sample():\r\n    return 42\r\n"
    content = bom + code

    adapter = PythonAstAdapter()
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/bom_test.py",
        content=content,
        language="python",
    )
    res = adapter.parse(req)

    assert res.success is True
    assert res.document is not None
    doc = res.document
    assert doc.encoding_metadata.has_bom is True
    assert doc.encoding_metadata.detected_encoding.lower() == "utf-8-sig"

    fn_fact = next(f for f in doc.facts if getattr(f, "name", "") == "sample")
    # Coordinates must index into canonical bytes without the 3-byte BOM
    assert fn_fact.declaration_range.start_byte == 0
    canonical_bytes, _, _ = normalize_source_encoding(content, "python")
    extracted = canonical_bytes[
        fn_fact.declaration_range.start_byte : fn_fact.declaration_range.end_byte
    ]
    assert extracted.startswith(b"def sample():\r\n")


def test_python_bom_conflicting_encoding_cookie_fails_strictly() -> None:
    """A UTF-8 BOM cannot be combined with a conflicting PEP 263 cookie."""
    content = b"\xef\xbb\xbf# coding: latin-1\nvalue = 1\n"
    result = PythonAstAdapter().parse(
        ParserRequest(
            artifact_id=uuid4(),
            path="src/conflicting_encoding.py",
            content=content,
            language="python",
        )
    )

    assert result.success is False
    assert result.document is None
    assert result.diagnostics[0].code == "source_decode_error"


def test_python_adapter_pep263_latin1_encoding() -> None:
    """Verify PEP 263 non-UTF-8 Python is decoded strictly and normalized to UTF-8."""
    # Latin-1 encoded Python with accents
    latin1_content = (
        "# -*- coding: iso-8859-1 -*-\ndef résumé():\n    return 'success'\n"
    ).encode("iso-8859-1")

    adapter = PythonAstAdapter()
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/legacy.py",
        content=latin1_content,
        language="python",
    )
    res = adapter.parse(req)

    assert res.success is True
    assert res.document is not None
    doc = res.document
    assert doc.encoding_metadata.detected_encoding.lower() in ("iso-8859-1", "latin-1")

    fn_fact = next(f for f in doc.facts if getattr(f, "name", "") == "résumé")
    assert fn_fact.name == "résumé"


def test_python_adapter_syntax_error_handling() -> None:
    """Verify malformed Python produces diagnostic without crashing."""
    broken_source = b"def broken_function(\n    return 1\n"
    adapter = PythonAstAdapter()
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/broken.py",
        content=broken_source,
        language="python",
    )
    res = adapter.parse(req)

    assert res.success is True
    assert res.document is not None
    assert res.document.parse_status == ParseStatus.FAILED
    assert len(res.diagnostics) == 1
    diag = res.diagnostics[0]
    assert diag.code == "syntax_error"
    assert diag.category == DiagnosticCategory.PARSING
    assert diag.source_line is not None
    assert "text" not in diag.details


def test_python_decorator_facts_never_retain_literal_arguments() -> None:
    """Decorator evidence keeps the structural name without secret arguments."""
    source = b'@auth.require(token="literal-secret")\ndef handler():\n    pass\n'
    result = PythonAstAdapter().parse(
        ParserRequest(
            artifact_id=uuid4(),
            path="src/handler.py",
            content=source,
            language="python",
        )
    )

    assert result.document is not None
    declaration = next(
        fact for fact in result.document.facts if getattr(fact, "name", "") == "handler"
    )
    assert declaration.decorators == ("auth.require",)
    assert "literal-secret" not in str(declaration)


def test_python_adapter_file_size_ceiling() -> None:
    """Verify files exceeding max size limit are rejected with diagnostic."""
    large_content = b"# comment\n" * 1000
    adapter = PythonAstAdapter()
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/large.py",
        content=large_content,
        language="python",
        max_file_size_bytes=500,  # lower ceiling for test
    )
    res = adapter.parse(req)

    assert res.success is False
    assert res.document is None
    assert len(res.diagnostics) == 1
    assert res.diagnostics[0].code == "file_size_exceeded"


def test_treesitter_js_adapter_valid_source_and_ranges() -> None:
    """Verify TreeSitterJsTsAdapter parses JavaScript and JSX."""
    js_source = (
        b'import express from "express";\n'
        b"\n"
        b"class Server {\n"
        b"  start() {\n"
        b"    return true;\n"
        b"  }\n"
        b"}\n"
        b"\n"
        b"function createApp() {\n"
        b"  return new Server();\n"
        b"}\n"
    )

    adapter = TreeSitterJsTsAdapter()
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/server.js",
        content=js_source,
        language="javascript",
    )
    res = adapter.parse(req)

    assert res.success is True
    assert res.document is not None
    doc = res.document
    assert doc.parse_status == ParseStatus.PARSED
    assert doc.language == "javascript"
    assert doc.parser_adapter_id == "tree-sitter-javascript-typescript"

    decl_names = [f.name for f in doc.facts if hasattr(f, "name")]
    assert "Server" in decl_names
    assert "createApp" in decl_names


def test_treesitter_ts_adapter_interfaces_and_types() -> None:
    """Verify TreeSitterJsTsAdapter parses TypeScript interfaces and type aliases."""
    ts_source = (
        b"export interface UserDto {\n"
        b"  id: string;\n"
        b"  email: string;\n"
        b"}\n"
        b"\n"
        b"export type Role = 'admin' | 'user';\n"
    )

    adapter = TreeSitterJsTsAdapter()
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/types.ts",
        content=ts_source,
        language="typescript",
    )
    res = adapter.parse(req)

    assert res.success is True
    assert res.document is not None
    doc = res.document
    assert doc.parse_status == ParseStatus.PARSED

    facts_by_name = {getattr(f, "name", None): f for f in doc.facts}
    assert "UserDto" in facts_by_name
    assert facts_by_name["UserDto"].kind == DeclarationKind.INTERFACE
    assert "Role" in facts_by_name
    assert facts_by_name["Role"].kind == DeclarationKind.TYPE_ALIAS


def test_treesitter_tsx_react_composition() -> None:
    """Verify TSX parsing detects React component composition references."""
    tsx_source = (
        b"import React from 'react';\n"
        b"export const App = () => {\n"
        b"  return <Header title='Hello' />;\n"
        b"};\n"
    )

    adapter = TreeSitterJsTsAdapter()
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/App.tsx",
        content=tsx_source,
        language="tsx",
    )
    res = adapter.parse(req)

    assert res.success is True
    assert res.document is not None
    doc = res.document

    # Verify Header is recognized as React composition reference
    react_refs = [
        f
        for f in doc.facts
        if isinstance(f, ReferenceFact) and f.kind == ReferenceKind.REACT_COMPOSITION
    ]
    assert any(ref.target_name == "Header" for ref in react_refs)


def test_treesitter_recoverable_syntax_error() -> None:
    """Verify malformed JS parses with PARSED_WITH_ERRORS and diagnostic."""
    broken_js = b"function incomplete( { return 1; }"
    adapter = TreeSitterJsTsAdapter()
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/broken.js",
        content=broken_js,
        language="javascript",
    )
    res = adapter.parse(req)

    assert res.success is True
    assert res.document is not None
    assert res.document.parse_status == ParseStatus.PARSED_WITH_ERRORS
    assert len(res.diagnostics) >= 1
    assert res.diagnostics[0].severity == DiagnosticSeverity.WARNING


def test_treesitter_strict_utf8_decode_failure() -> None:
    """Verify non-UTF-8 bytes in JS fail with source_decode_error diagnostic."""
    bad_bytes = b"const x = '\xff\xfe\x00';"
    adapter = TreeSitterJsTsAdapter()
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/bad_enc.js",
        content=bad_bytes,
        language="javascript",
    )
    res = adapter.parse(req)

    assert res.success is False
    assert res.document is None
    assert len(res.diagnostics) == 1
    assert res.diagnostics[0].code == "source_decode_error"


def test_parser_executor_os_process_isolation() -> None:
    """Verify ParserExecutor runs parsing inside an isolated child process."""
    executor = ParserExecutor()
    assert executor.is_isolation_available() is True

    py_source = b"def compute(a, b):\n    return a + b\n"
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/math.py",
        content=py_source,
        language="python",
    )
    res = executor.execute(req)

    assert res.success is True
    assert res.document is not None
    assert res.document.path == "src/math.py"
    assert res.document.parse_status == ParseStatus.PARSED
    assert any(getattr(f, "name", None) == "compute" for f in res.document.facts)


@pytest.mark.skipif(sys.platform != "linux", reason="Production pool targets Linux")
def test_parser_pool_reuses_isolated_workers_and_preserves_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Batch execution reuses children while retaining byte-equivalent documents."""
    original_popen = executor_module.subprocess.Popen
    pool_commands: list[tuple[str, ...]] = []

    def tracking_popen(*args: Any, **kwargs: Any):  # type: ignore[no-untyped-def]
        command = args[0] if args else kwargs.get("args", ())
        if "--serve" in command:
            pool_commands.append(tuple(str(item) for item in command))
        return original_popen(*args, **kwargs)

    monkeypatch.setattr(executor_module.subprocess, "Popen", tracking_popen)
    executor = ParserExecutor(worker_count=2, worker_max_requests=64)
    requests = tuple(
        ParserRequest(
            artifact_id=uuid4(),
            path=f"src/module_{index}.py",
            content=f"def value_{index}():\n    return {index}\n".encode(),
            language="python",
        )
        for index in range(6)
    )

    pooled = executor.execute_many(requests)
    expected = tuple(executor.execute_in_process(request) for request in requests)

    assert len(pool_commands) == 2
    assert all(result.success for result in pooled)
    assert tuple(result.document for result in pooled) == tuple(
        result.document for result in expected
    )
    assert tuple(result.document.path for result in pooled if result.document) == tuple(
        request.path for request in requests
    )


@pytest.mark.skipif(sys.platform != "linux", reason="Production pool targets Linux")
def test_parser_pool_recycles_workers_at_request_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bounded worker is replaced after its approved request lifetime."""
    original_popen = executor_module.subprocess.Popen
    pool_starts = 0

    def tracking_popen(*args: Any, **kwargs: Any):  # type: ignore[no-untyped-def]
        nonlocal pool_starts
        command = args[0] if args else kwargs.get("args", ())
        if "--serve" in command:
            pool_starts += 1
        return original_popen(*args, **kwargs)

    monkeypatch.setattr(executor_module.subprocess, "Popen", tracking_popen)
    executor = ParserExecutor(worker_count=1, worker_max_requests=2)
    requests = tuple(
        ParserRequest(
            artifact_id=uuid4(),
            path=f"src/recycled_{index}.py",
            content=b"value = 1\n",
            language="python",
        )
        for index in range(5)
    )

    results = executor.execute_many(requests)

    assert all(result.success for result in results)
    assert pool_starts == 3


def test_parser_pool_enforces_file_ceiling_before_spawning_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Batch execution must not bypass the existing per-file size boundary."""
    executor = ParserExecutor(max_file_size_bytes=4, worker_count=1)
    executor._isolation_available = True

    def unexpected_popen(*args: Any, **kwargs: Any):  # type: ignore[no-untyped-def]
        raise AssertionError("Oversized input must be rejected before process spawn")

    monkeypatch.setattr(executor_module.subprocess, "Popen", unexpected_popen)
    result = executor.execute_many(
        (
            ParserRequest(
                artifact_id=uuid4(),
                path="src/oversized.py",
                content=b"value = 1\n",
                language="python",
                max_file_size_bytes=100,
            ),
        )
    )[0]

    assert result.success is False
    assert result.diagnostics[0].code == "file_size_exceeded"


@pytest.mark.skipif(sys.platform != "linux", reason="Production pool targets Linux")
def test_parser_pool_enforces_bounded_response_size() -> None:
    """Persistent responses retain the existing fail-closed IPC ceiling."""
    executor = ParserExecutor(max_ipc_result_bytes=10, worker_count=1)
    result = executor.execute_many(
        (
            ParserRequest(
                artifact_id=uuid4(),
                path="src/result_limit.py",
                content=b"value = 1\n",
                language="python",
            ),
        )
    )[0]

    assert result.success is False
    assert result.diagnostics[0].code == "parser_result_size_exceeded"


@pytest.mark.skipif(sys.platform != "linux", reason="Production pool targets Linux")
def test_parser_pool_timeout_kills_and_replaces_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timed-out pooled child is never reused for the next artifact."""
    original_popen = executor_module.subprocess.Popen
    pool_starts = 0

    def tracking_popen(*args: Any, **kwargs: Any):  # type: ignore[no-untyped-def]
        nonlocal pool_starts
        command = args[0] if args else kwargs.get("args", ())
        if "--serve" in command:
            pool_starts += 1
        return original_popen(*args, **kwargs)

    monkeypatch.setattr(executor_module.subprocess, "Popen", tracking_popen)
    executor = ParserExecutor(worker_count=1)
    requests = tuple(
        ParserRequest(
            artifact_id=uuid4(),
            path=f"src/timeout_{index}.py",
            content=b"value = 1\n",
            language="python",
            deadline_seconds=0.0001,
        )
        for index in range(2)
    )

    results = executor.execute_many(requests)

    assert [result.diagnostics[0].code for result in results] == [
        "parser_timeout",
        "parser_timeout",
    ]
    assert pool_starts == 2


def test_parser_executor_environment_sanitization() -> None:
    """Verify sensitive environment variables are stripped from child process."""
    os.environ["SECRET_API_TOKEN_FOR_TEST"] = "super-secret"
    os.environ["DATABASE_URL"] = "postgresql://user:pass@localhost:5432/db"

    executor = ParserExecutor()
    clean_env = executor._build_sanitized_environment()

    assert "SECRET_API_TOKEN_FOR_TEST" not in clean_env
    assert "DATABASE_URL" not in clean_env
    assert "PYTHONPATH" in clean_env


def test_parser_executor_timeout_enforcement() -> None:
    """Verify ParserExecutor kills child process and returns timeout diagnostic."""
    executor = ParserExecutor()
    # A request with virtually zero deadline to force timeout
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/timeout_test.py",
        content=b"x = 1\n",
        language="python",
        deadline_seconds=0.0001,
    )
    res = executor.execute(req)

    assert res.success is False
    assert len(res.diagnostics) == 1
    assert res.diagnostics[0].code == "parser_timeout"
    assert res.diagnostics[0].category == DiagnosticCategory.TIMEOUT


def test_parser_executor_fail_closed_when_isolation_unavailable() -> None:
    """Verify ParserExecutor fails closed if isolation cannot be verified."""
    executor = ParserExecutor(python_executable="non_existent_python_binary_xyz")
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/app.py",
        content=b"x = 1\n",
        language="python",
    )
    res = executor.execute(req)

    assert res.success is False
    assert len(res.diagnostics) == 1
    assert res.diagnostics[0].code == "parser_isolation_unavailable"


def test_parser_executor_bounded_ipc_result_size() -> None:
    """Verify ParserExecutor rejects child outputs that exceed max IPC result bytes."""
    executor = ParserExecutor(max_ipc_result_bytes=10)
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/app.py",
        content=b"x = 1\n",
        language="python",
    )
    res = executor.execute(req)

    assert res.success is False
    assert len(res.diagnostics) == 1
    assert res.diagnostics[0].code == "parser_result_size_exceeded"


def test_parser_executor_memory_limit_configuration() -> None:
    """Verify ParserExecutor configures OS memory limit and Job Object."""
    executor = ParserExecutor(max_memory_mb=256)
    assert executor._max_memory_mb == 256

    if sys.platform == "win32":
        job = executor._create_windows_job_object()
        assert job is not None
        import ctypes

        ctypes.windll.kernel32.CloseHandle(job)


@pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_AS is enforced on Linux")
def test_parser_memory_limit_contains_over_limit_allocation() -> None:
    """The parser child contains and identifies an RLIMIT_AS allocation failure."""
    limit_mb = 512
    child_script = "\n".join(
        (
            "import json, resource",
            "from backend.platform.analysis.syntax.sandbox import "
            "_apply_resource_limits",
            f"limit_mb = {limit_mb}",
            "_apply_resource_limits(limit_mb, 10.0)",
            "soft, hard = resource.getrlimit(resource.RLIMIT_AS)",
            "chunks = []",
            "allocated = 0",
            "try:",
            "    while True:",
            "        chunks.append(bytearray(32 * 1024 * 1024))",
            "        allocated += len(chunks[-1])",
            "except MemoryError:",
            "    print(json.dumps({'classification': 'memory_limit_exceeded', "
            "'document': None, 'soft': soft, 'hard': hard, "
            "'allocated': allocated}, sort_keys=True))",
        )
    )
    completed = subprocess.run(
        [sys.executable, "-c", child_script],
        capture_output=True,
        check=False,
        text=True,
        timeout=20.0,
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    expected_limit = limit_mb * 1024 * 1024
    assert payload == {
        "allocated": payload["allocated"],
        "classification": "memory_limit_exceeded",
        "document": None,
        "hard": expected_limit,
        "soft": expected_limit,
    }
    assert 0 < payload["allocated"] < expected_limit
    assert completed.stderr == ""

    unrelated = subprocess.run(
        [sys.executable, "-c", "raise RuntimeError('unrelated-worker-failure')"],
        capture_output=True,
        check=False,
        text=True,
        timeout=5.0,
    )
    assert unrelated.returncode != 0
    assert "unrelated-worker-failure" in unrelated.stderr
    assert "memory_limit_exceeded" not in unrelated.stdout


def test_grammar_abi_version_is_non_null() -> None:
    """Verify that both Python and JS/TS adapters emit non-null grammar ABI versions."""
    py_adapter = PythonAstAdapter()
    py_req = ParserRequest(
        artifact_id=uuid4(),
        path="src/sample.py",
        content=b"x = 1\n",
        language="python",
    )
    py_res = py_adapter.parse(py_req)
    assert py_res.document is not None
    assert py_res.document.grammar_abi_version is not None
    assert py_res.document.grammar_abi_version > 0

    js_adapter = TreeSitterJsTsAdapter()
    js_req = ParserRequest(
        artifact_id=uuid4(),
        path="src/sample.js",
        content=b"const x = 1;\n",
        language="javascript",
    )
    js_res = js_adapter.parse(js_req)
    assert js_res.document is not None
    assert js_res.document.grammar_abi_version is not None
    assert js_res.document.grammar_abi_version > 0


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows Job Object tests require Windows",
)
def test_windows_job_object_create_failure_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ParserExecutor fails closed if CreateJobObjectW fails."""
    import ctypes

    def mock_create(*args: Any, **kwargs: Any) -> int:
        return 0

    monkeypatch.setattr(ctypes.windll.kernel32, "CreateJobObjectW", mock_create)
    executor = ParserExecutor()
    assert executor.is_isolation_available() is False

    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/app.py",
        content=b"x = 1\n",
        language="python",
    )
    res = executor.execute(req)
    assert res.success is False
    assert len(res.diagnostics) == 1
    assert res.diagnostics[0].code in (
        "parser_isolation_unavailable",
        "parser_isolation_failed",
    )


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows Job Object tests require Windows",
)
def test_windows_job_object_set_information_failure_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ParserExecutor fails closed if SetInformationJobObject fails."""
    import ctypes

    def mock_set_info(*args: Any, **kwargs: Any) -> int:
        return 0

    monkeypatch.setattr(
        ctypes.windll.kernel32, "SetInformationJobObject", mock_set_info
    )
    executor = ParserExecutor()
    assert executor.is_isolation_available() is False

    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/app.py",
        content=b"x = 1\n",
        language="python",
    )
    res = executor.execute(req)
    assert res.success is False
    assert len(res.diagnostics) == 1
    assert res.diagnostics[0].code in (
        "parser_isolation_unavailable",
        "parser_isolation_failed",
    )


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows Job Object tests require Windows",
)
def test_windows_job_object_assign_failure_kills_child_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ParserExecutor kills child if AssignProcessToJobObject fails."""
    import ctypes

    def mock_assign(*args: Any, **kwargs: Any) -> int:
        return 0

    monkeypatch.setattr(ctypes.windll.kernel32, "AssignProcessToJobObject", mock_assign)
    executor = ParserExecutor()
    req = ParserRequest(
        artifact_id=uuid4(),
        path="src/app.py",
        content=b"x = 1\n",
        language="python",
    )
    res = executor.execute(req)
    assert res.success is False
    assert len(res.diagnostics) == 1
    assert res.diagnostics[0].code == "parser_isolation_failed"


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX resource limit tests require POSIX",
)
def test_posix_resource_limit_failure_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify the child sandbox fails closed if a resource limit cannot apply."""
    import resource

    def mock_setrlimit(*args: Any, **kwargs: Any) -> None:
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(resource, "setrlimit", mock_setrlimit)
    with pytest.raises(ParserSandboxError, match="Unable to apply RLIMIT_AS"):
        _apply_resource_limits(max_memory_mb=512, cpu_seconds=30.0)


def test_bounded_ipc_input_write_cannot_bypass_deadline() -> None:
    """A child that never reads stdin cannot deadlock the pytest process."""
    executor = ParserExecutor()
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(10)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    with pytest.raises(subprocess.TimeoutExpired):
        executor._communicate_bounded(
            proc=proc,
            input_data=b"A" * (2 * 1024 * 1024),
            deadline=0.1,
            max_stdout_bytes=1024,
            max_stderr_bytes=1024,
        )
    assert proc.poll() is not None


def test_truly_bounded_stdout_streaming_kills_child_early() -> None:
    """Verify bounded communicate terminates child before buffering excess stdout."""
    executor = ParserExecutor(max_ipc_result_bytes=50)
    cmd = "import sys; " "sys.stdout.write('A' * 5000); " "sys.stdout.flush()"
    proc = subprocess.Popen(
        [sys.executable, "-c", cmd],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    with pytest.raises(Exception) as exc_info:
        executor._communicate_bounded(
            proc=proc,
            input_data=b"",
            deadline=5.0,
            max_stdout_bytes=50,
            max_stderr_bytes=1024,
        )
    assert "ResultSizeExceededError" in exc_info.type.__name__
    assert proc.poll() is not None


def test_truly_bounded_stderr_streaming_kills_child_early() -> None:
    """Verify bounded communicate terminates child before buffering excess stderr."""
    executor = ParserExecutor(max_stderr_bytes=50)
    cmd = "import sys; " "sys.stderr.write('E' * 5000); " "sys.stderr.flush()"
    proc = subprocess.Popen(
        [sys.executable, "-c", cmd],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    with pytest.raises(Exception) as exc_info:
        executor._communicate_bounded(
            proc=proc,
            input_data=b"",
            deadline=5.0,
            max_stdout_bytes=1024,
            max_stderr_bytes=50,
        )
    assert "StderrOverflowError" in exc_info.type.__name__
    assert proc.poll() is not None


def test_child_cleanup_on_timeout_and_exceptions() -> None:
    """Verify _cleanup_process reliably kills processes and releases handles."""
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(10)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    executor = ParserExecutor()
    executor._cleanup_process(proc, win_job=None)
    assert proc.poll() is not None


def test_parser_executor_from_settings() -> None:
    """Verify ParserExecutor.from_settings() wires platform settings correctly."""
    from backend.platform.config import Settings

    custom_settings = Settings(
        parser_per_file_timeout_seconds=45.0,
        parser_max_file_size_bytes=2 * 1024 * 1024,
        parser_max_memory_mb=256,
        parser_max_stderr_bytes=512 * 1024,
        parser_max_facts_per_artifact=12_345,
        parser_worker_count=3,
        parser_worker_max_requests=17,
    )
    executor = ParserExecutor.from_settings(settings=custom_settings)
    assert executor._default_timeout_seconds == 45.0
    assert executor._max_file_size_bytes == 2 * 1024 * 1024
    assert executor._max_memory_mb == 256
    assert executor._max_stderr_bytes == 512 * 1024
    assert executor._max_facts_per_artifact == 12_345
    assert executor._worker_count == 3
    assert executor._worker_max_requests == 17

    # Default fallback to get_settings()
    default_executor = ParserExecutor.from_settings()
    assert default_executor._default_timeout_seconds == 30.0
    assert default_executor._max_file_size_bytes == 5 * 1024 * 1024
    assert default_executor._max_memory_mb == 512
    assert default_executor._max_stderr_bytes == 1024 * 1024
    assert default_executor._max_facts_per_artifact == 25_000
    assert default_executor._worker_count == 4
    assert default_executor._worker_max_requests == 64


def test_diagnostic_credential_and_secret_redaction() -> None:
    """Verify create_parsing_diagnostic redacts secrets, tokens, and URIs."""
    from backend.platform.analysis.syntax.base import create_parsing_diagnostic

    raw_msg = (
        "Failed connecting to postgresql://admin:super_secret_pw@db.prod:5432/core "
        "with Bearer eyJhbGciOiJIUzI1NiJ9.secret_token and password=hidden_pwd"
    )
    diag = create_parsing_diagnostic(
        analysis_id=uuid4(),
        artifact_id=uuid4(),
        artifact_path="src/main.py",
        code="auth_error",
        message=raw_msg,
        details={
            "raw_exception": "api_key=sk-1234567890abcdef",
            "nested": {"password": "password=still-hidden"},
            "safe_metric": 42,
        },
    )

    assert "super_secret_pw" not in diag.message
    assert "secret_token" not in diag.message
    assert "hidden_pwd" not in diag.message
    assert "***" in diag.message
    assert "sk-1234567890abcdef" not in str(diag.details)
    assert "still-hidden" not in str(diag.details)
    assert diag.details["safe_metric"] == 42


def test_parser_executor_environment_sanitization_flags() -> None:
    """Verify execution environment sets protective Python runtime flags."""
    executor = ParserExecutor()
    env = executor._build_sanitized_environment()

    assert env["PYTHONUNBUFFERED"] == "1"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert env["PYTHONNOUSERSITE"] == "1"
    assert "PYTHONPATH" in env
    assert not any("SECRET" in k for k in env)


def test_js_persistence_extraction_prisma_elasticsearch_s3_and_reads() -> None:
    """Verify JS AST extraction detects Prisma/ES/S3 writes and skips reads."""
    adapter = TreeSitterJsTsAdapter()

    def _parse(path: str, code: bytes) -> list[ManifestFact]:
        res = adapter.parse(
            ParserRequest(
                artifact_id=uuid4(),
                path=path,
                language="javascript",
                content=code,
            )
        )
        assert res.success is True and res.document is not None
        return [
            f
            for f in res.document.facts
            if isinstance(f, ManifestFact)
            and f.manifest_type == "persistence_operation"
            and f.name == "write"
        ]

    prisma_writes = _parse(
        "src/orders.js",
        b"""
import prisma from '../db/client.js';
export async function saveOrder(data) {
  await prisma.order.findMany();
  await prisma.order.create({ data });
  await prisma.order.update({ where: { id: 1 }, data });
  await prisma.$executeRawUnsafe('UPDATE orders SET active = true');
}
""",
    )
    assert [f.raw_key for f in prisma_writes] == [
        "create",
        "update",
        "$executeRawUnsafe",
    ]

    es_writes = _parse(
        "src/search.js",
        b"""
import { Client } from '@elastic/elasticsearch';
const es = new Client({ node: 'http://search:9200' });
export async function syncSearch(doc) {
  await es.indices.create({ index: 'items' });
  await es.search({ index: 'items' });
  await es.index({ index: 'items', document: doc });
  await es.bulk({ operations: [] });
  await es.deleteByQuery({ index: 'items', query: { match_all: {} } });
}
""",
    )
    assert [f.raw_key for f in es_writes] == ["index", "bulk", "deleteByQuery"]

    s3_writes = _parse(
        "src/blob.js",
        b"""
import {
  S3Client,
  PutObjectCommand as PutObj,
  GetObjectCommand,
} from '@aws-sdk/client-s3';
import { Upload } from '@aws-sdk/lib-storage';
const s3 = new S3Client({});
export async function storeBlob(params) {
  await s3.send(new GetObjectCommand(params));
  await s3.send(new PutObj(params));
  return new Upload({ client: s3, params });
}
""",
    )
    assert [f.raw_key for f in s3_writes] == ["PutObjectCommand", "Upload"]

    unbacked = _parse(
        "src/ui/widget.js",
        b"""
export function renderWidget(store) {
  store.create();
  store.update();
  store.delete();
}
""",
    )
    assert unbacked == []


def test_python_sqlalchemy_persistence_extraction_and_false_positive_guard() -> None:
    """Verify Python AST extraction detects SQLAlchemy writes and skips reads/sets."""
    adapter = PythonAstAdapter()

    def _parse(path: str, code: bytes) -> list[ManifestFact]:
        res = adapter.parse(
            ParserRequest(
                artifact_id=uuid4(),
                path=path,
                language="python",
                content=code,
            )
        )
        assert res.success is True and res.document is not None
        return [
            f
            for f in res.document.facts
            if isinstance(f, ManifestFact)
            and f.manifest_type == "persistence_operation"
            and f.name == "write"
        ]

    writes = _parse(
        "src/repos/order_repo.py",
        b"""
from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

class OrderRepo:
    def __init__(self, session: Session) -> None:
        self._session = session

    def save(self, obj, items) -> None:
        seen = set()
        seen.add(obj)
        self._session.add(obj)
        self._session.add_all(items)
        self._session.merge(obj)
        self._session.execute(insert(obj))
        stmt = update(obj).values(active=True)
        self._session.execute(stmt)
        self._session.execute(delete(obj))
        self._session.execute(select(obj))
        self._session.commit()
""",
    )
    assert [f.raw_key for f in writes] == [
        "add",
        "add_all",
        "merge",
        "execute:insert",
        "execute:dml",
        "execute:delete",
        "commit",
    ]

    reads_only = _parse(
        "src/repos/read_repo.py",
        b"""
from sqlalchemy import select
from sqlalchemy.orm import Session

def list_items(session: Session):
    seen = set()
    seen.add("x")
    return session.execute(select(1)).scalars().all()
""",
    )
    assert reads_only == []


def test_python_neo4j_cypher_and_elasticsearch_write_vs_read_extraction() -> None:
    """Verify Neo4j Cypher writes/reads and Elasticsearch _call writes/reads."""
    adapter = PythonAstAdapter()

    def _parse(path: str, code: bytes) -> list[ManifestFact]:
        res = adapter.parse(
            ParserRequest(
                artifact_id=uuid4(),
                path=path,
                language="python",
                content=code,
            )
        )
        assert res.success is True and res.document is not None
        return [
            f
            for f in res.document.facts
            if isinstance(f, ManifestFact)
            and f.manifest_type == "persistence_operation"
            and f.name == "write"
        ]

    neo4j_writes = _parse(
        "src/graph/projection_store.py",
        b"""
from neo4j import Transaction

_UPSERT_NODE = "MERGE (n:Node {id: $id}) SET n.name = $name"
_READ_NODE = "MATCH (n:Node {id: $id}) RETURN n"

def sync_graph(tx: Transaction) -> None:
    tx.run(_READ_NODE, id="1")
    tx.run(_UPSERT_NODE, id="1", name="a")
    tx.run("MATCH (n:Node) DELETE n")
""",
    )
    assert [f.raw_key for f in neo4j_writes] == ["cypher:write", "cypher:write"]

    neo4j_reads = _parse(
        "src/graph/query_repository.py",
        b"""
from neo4j import Transaction

_FIND_NODE = "MATCH (n:Node {id: $id}) RETURN n"

def get_node(tx: Transaction):
    return tx.run(_FIND_NODE, id="1")
""",
    )
    assert neo4j_reads == []

    es_writes = _parse(
        "src/search/es_backend.py",
        b"""
from elasticsearch import Elasticsearch

class SearchAdapter:
    def run_ops(self, client: Elasticsearch) -> None:
        self._call(client, "search", query={})
        self._call(client, "bulk", operations=[])
        client.index(index="docs", document={})
        client.indices.delete(index="docs")
""",
    )
    assert [f.raw_key for f in es_writes] == ["es:bulk", "index"]


def test_sqlalchemy_factory_alias_make_url_and_local_url_vars() -> None:
    adapter = PythonAstAdapter()

    def _parse(path: str, code: bytes) -> list[ManifestFact]:
        res = adapter.parse(
            ParserRequest(
                artifact_id=uuid4(),
                path=path,
                language="python",
                content=code,
            )
        )
        assert res.success is True and res.document is not None
        return [f for f in res.document.facts if isinstance(f, ManifestFact)]

    di_facts = _parse(
        "src/di.py",
        b"""
from src.config import AppDbSettings

def get_db_settings() -> AppDbSettings:
    return AppDbSettings()
""",
    )
    aliases = [f for f in di_facts if f.manifest_type == "settings_provider_alias"]
    assert len(aliases) == 1
    assert aliases[0].version == "get_db_settings"
    assert aliases[0].scope == "src.config:AppDbSettings"

    dep_facts = _parse(
        "src/service_deps.py",
        b"""
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from src.di import get_db_settings

def build_direct():
    return create_engine(
        make_url(get_db_settings().database_url.get_secret_value()).set(
            drivername="postgresql+psycopg"
        )
    )

def build_via_var():
    url = get_db_settings().database_url.get_secret_value()
    return create_engine(make_url(url).set(drivername="postgresql+psycopg"))
""",
    )
    refs = [f for f in dep_facts if f.manifest_type == "sqlalchemy_settings_reference"]
    assert len(refs) == 2
    assert all(
        (r.scope, r.version, r.name) == ("src.di", "get_db_settings", "database_url")
        for r in refs
    )
    spurious = [
        f for f in dep_facts if f.manifest_type == "sqlalchemy_database_configuration"
    ]
    assert spurious == []
