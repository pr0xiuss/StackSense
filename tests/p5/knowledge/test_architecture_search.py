"""Unit tests for Architecture Search ranking, relationship resolution, and sorting."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

from backend.platform.delivery.contracts import (
    ArtifactReference,
    HandlerProfile,
    OutputDigests,
    ProducerProfile,
    WorkKind,
    WorkSlot,
)
from backend.platform.knowledge.contracts import SearchRequest
from backend.platform.knowledge.es_backend import (
    ElasticsearchBackend,
    SearchBudgets,
    SearchClients,
)
from backend.platform.knowledge.model import (
    KnowledgeDocumentKind,
    KnowledgeRecord,
)
from backend.platform.knowledge.reader import (
    SearchReader,
    _fallback_label_from_logical_id,
)
from tests.p5.knowledge.conftest import make_test_scope


def test_fallback_label_from_logical_id_extracts_readable_name():
    uri = (
        "architecture://project/p/repository/r/service/"
        "application~root%3Afastapi/backend%2Fplatform%2Fauth_service.py~service"
    )
    assert _fallback_label_from_logical_id(uri) == "auth_service.py"
    assert (
        _fallback_label_from_logical_id("FastAPI application") == "FastAPI application"
    )


def test_es_backend_builds_prefix_fuzzy_multitoken_and_aggs_query():
    captured: list[dict] = []
    fake_reader = MagicMock()
    fake_reader.options.return_value = fake_reader

    def fake_submit(**kwargs):
        captured.append(kwargs)
        return {
            "id": None,
            "is_running": False,
            "is_partial": False,
            "error": None,
            "response": {
                "took": 7,
                "pit_id": "pit-1",
                "hits": {"total": {"value": 1}, "hits": []},
                "aggregations": {
                    "by_document_kind": {
                        "buckets": [
                            {"key": "entity", "doc_count": 1},
                            {"key": "relationship", "doc_count": 3},
                        ]
                    }
                },
            },
        }

    fake_reader.async_search.submit.side_effect = fake_submit
    clients = SearchClients(
        provisioner=fake_reader,
        writer=fake_reader,
        sealer=fake_reader,
        reader=fake_reader,
        cleanup=fake_reader,
    )
    backend = ElasticsearchBackend(
        clients,
        SearchBudgets(
            request_seconds=5.0,
            bulk_documents=100,
            bulk_bytes=1048576,
            readback_page=100,
            pit_seconds=30.0,
            cancel_seconds=1.0,
        ),
    )
    scope = make_test_scope()

    rows, total, pit = backend.search_page(
        "stacksense-search-test",
        pit_id="pit-0",
        scope=scope,
        generation_id=str(uuid4()),
        index_uuid="idx-uuid",
        query="fastpai",
        document_kinds=("entity",),
        entity_kinds=None,
        statuses=None,
        size=10,
        after=None,
        sort_order="name_asc",
    )
    assert rows == []
    assert total == 1
    assert pit == "pit-1"
    assert len(captured) == 1
    body = captured[0]
    assert body["post_filter"] == {"terms": {"document_kind": ["entity"]}}
    assert "by_document_kind" in body["aggs"]
    assert body["sort"][0] == {"title.keyword": "asc"}
    should_clauses = body["query"]["script_score"]["query"]["bool"]["should"]
    assert any("match_phrase_prefix" in c for c in should_clauses)
    assert any(
        c.get("multi_match", {}).get("fuzziness") == "AUTO" for c in should_clauses
    )
    meta = backend.get_last_search_meta()
    assert meta == {"category_counts": {"entity": 1, "relationship": 3}, "took_ms": 7}


def test_search_reader_populates_category_counts_and_resolves_relationships(
    monkeypatch,
):
    scope = make_test_scope()
    gen_id = uuid4()
    rel_rec = KnowledgeRecord.create(
        scope=scope,
        document_kind=KnowledgeDocumentKind.RELATIONSHIP,
        canonical_reference="architecture://rel/1",
        title="architecture://src -> architecture://tgt",
        kind="persists_to",
        status="supported",
        source_logical_id="architecture://src",
        target_logical_id="architecture://tgt",
    ).to_stored_envelope(generation_id=gen_id, index_uuid="idx-uuid")
    rel_rec["_score"] = 1.85
    rel_rec["_rank_tier"] = 2
    rel_rec["_sort"] = [1.85, rel_rec["knowledge_key"], 0]

    class FakeBackend:
        def operation(self, deadline):
            from contextlib import nullcontext

            return nullcontext()

        def inspect_index(self, index_name):
            return {"uuid": "idx-uuid", "sealed": True}

        def open_pit(self, index_name, ttl):
            return "pit-1"

        def close_pit(self, pit_id):
            pass

        def search_page(self, *args, **kwargs):
            return [rel_rec], 1, "pit-1"

        def get_last_search_meta(self):
            return {"category_counts": {"entity": 2, "relationship": 1}, "took_ms": 5}

        def resolve_entity_summaries(self, index_name, *, pit_id, canonical_references):
            return {
                "architecture://src": {"title": "Access Service", "kind": "service"},
                "architecture://tgt": {"title": "PostgreSQL", "kind": "database"},
            }

    from backend.platform.knowledge import repository as repo_mod

    slot = WorkSlot(kind=WorkKind.SEARCH)
    ref = ArtifactReference(
        scope=scope,
        input_fingerprint="e" * 64,
        resource_id=uuid4(),
        candidate_id=uuid4(),
        generation_id=gen_id,
        artifact_id=uuid4(),
        size_bytes=128,
        sealed=True,
        binding=HandlerProfile(
            slot=slot,
            profile=ProducerProfile(
                producer_id="search_projection",
                producer_version="1.0.0",
                generator_version="1.0.0",
                output_schema_version="1.0.0",
                configuration_fingerprint="a" * 64,
            ),
        ),
        digests=OutputDigests(content="b" * 64),
    )
    monkeypatch.setattr(
        repo_mod.SearchPublicationPort,
        "require_accepted",
        lambda self, r: SimpleNamespace(
            index_name="stacksense-search-test", index_uuid="idx-uuid"
        ),
    )

    fake_repo = SimpleNamespace(
        _session=SimpleNamespace(flush=lambda: None),
        read_deadline=lambda d: None,
        get_resource=lambda p, v: SimpleNamespace(active_generation_id=gen_id),
        get_generation=lambda g: SimpleNamespace(generation_id=gen_id),
        get_publication_receipt=lambda g: SimpleNamespace(
            artifact_reference=ref.model_dump(mode="json")
        ),
        acquire_read_pin=lambda **kw: SimpleNamespace(pin_id=uuid4()),
        require_read_pin=lambda pid, gid, pit: SimpleNamespace(pit_id=pit),
        release_read_pin=lambda pid: None,
        get_active_generation=lambda **kw: SimpleNamespace(generation_id=gen_id),
    )

    reader = SearchReader(
        backend=FakeBackend(),
        repository=fake_repo,
        cursor_secret="x" * 32,
        cursor_ttl_seconds=60.0,
    )
    page = reader.search(
        SearchRequest(
            project_id=scope.project_id,
            architecture_version_id=scope.architecture_version_id,
            q="PostgreSQL",
            document_kinds=(KnowledgeDocumentKind.RELATIONSHIP,),
        )
    )
    assert page.took_ms == 5
    assert page.category_counts == {"entity": 2, "relationship": 1}
    assert len(page.items) == 1
    hit = page.items[0]
    assert hit.title == "Access Service -> PostgreSQL"
    assert hit.source_title == "Access Service"
    assert hit.source_kind == "service"
    assert hit.target_title == "PostgreSQL"
    assert hit.target_kind == "database"
