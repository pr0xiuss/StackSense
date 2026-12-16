"""StackSense application configuration."""

from functools import lru_cache
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from the environment."""

    app_name: str = "StackSense API"
    app_version: str = "0.1.0"
    app_env: str = "development"
    debug: bool = False
    log_level: str = "INFO"
    storage_root: str = "data/storage"

    # P5 delivery: no unmeasured operational defaults or automatic activation.
    delivery_dispatch_enabled: bool = False
    delivery_operational_approval: bool = False
    delivery_runtime_json: str | None = None
    delivery_policy_json: str | None = None
    delivery_fleet_json: str | None = None
    delivery_manual_retry_json: str | None = None
    delivery_search_reprojection_json: str | None = None

    # M4 is opt-in; configuration is not evidence of deployment conformance.
    diagram_enabled: bool = False
    diagram_operational_approval: bool = False
    diagram_deployment_json: SecretStr | None = None
    diagram_artifact_root: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "STACKSENSE_DIAGRAM_ARTIFACT_ROOT", "DIAGRAM_ARTIFACT_ROOT"
        ),
    )
    diagram_runtime_mode: Literal["hardened", "portable"] = "hardened"
    stacksense_local_diagrams: bool = False

    # M5 is opt-in; configuration is not evidence of deployment conformance.
    report_enabled: bool = False
    report_operational_approval: bool = False
    report_deployment_json: SecretStr | None = None
    report_cursor_secret: SecretStr | None = None

    # Repository source acquisition
    allowed_source_roots: list[str] = [
        "data/staged",
        "/var/stacksense/staged",
    ]
    github_acquisition_timeout_seconds: int = 60
    github_acquisition_user_agent: str = "StackSense-Ingestion/0.1.0"

    # Analysis execution & lifecycle configuration (Phase 3 Module 1)
    analysis_max_duration_seconds: int = Field(default=1800, ge=1)
    analysis_stage_timeout_seconds: int = Field(default=600, ge=1)
    analysis_heartbeat_interval_seconds: int = Field(default=30, ge=1)
    analysis_stale_job_threshold_seconds: int = Field(default=120, ge=1)
    analysis_max_diagnostics_per_analysis: int = Field(default=1000, ge=1)
    analysis_default_page_size: int = 20
    analysis_max_page_size: int = 100

    # Celery & RabbitMQ orchestration (Phase 3 Module 1 Batch 3)
    celery_broker_url: str = "amqp://guest:guest@localhost:5672//"
    celery_result_backend: str | None = None
    analysis_queue_name: str = "analysis.jobs"
    analysis_worker_concurrency: int = 2
    analysis_worker_prefetch_multiplier: int = 1
    analysis_worker_max_tasks_per_child: int = Field(default=2, ge=1, le=1000)
    analysis_max_retries: int = Field(default=3, ge=0)
    analysis_retry_backoff_seconds: int = Field(default=5, ge=1)
    analysis_dispatch_recovery_interval_seconds: int = Field(default=60, ge=1)
    internal_api_secret_key: SecretStr = SecretStr(
        "internal-analysis-secret-key-change-in-production"
    )
    platform_api_base_url: str = "http://localhost:5000/api/v1/internal"
    platform_api_secret_key: SecretStr = SecretStr(
        "internal-platform-secret-key-change-in-production"
    )
    platform_api_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    platform_artifact_fetch_concurrency: int = Field(default=8, ge=1, le=32)
    sse_poll_interval_seconds: float = 0.5

    # Repository inspection & syntax analysis (Phase 3 Module 2)
    parser_per_file_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    parser_max_file_size_bytes: int = Field(default=5 * 1024 * 1024, gt=0)
    parser_max_memory_mb: int = Field(default=512, ge=64, le=4096)
    parser_max_stderr_bytes: int = Field(default=1024 * 1024, gt=0)
    parser_max_facts_per_artifact: int = Field(default=25_000, ge=1)
    parser_max_facts_per_analysis: int = Field(default=250_000, ge=1)
    parser_max_serialized_f2_bytes: int = Field(default=50 * 1024 * 1024, ge=1024)
    parser_worker_count: int = Field(default=4, ge=1, le=16)
    parser_worker_max_requests: int = Field(default=64, ge=1, le=1000)

    # Intermediate Representation (Phase 3 Module 3)
    ir_max_entities: int = Field(default=150_000, ge=1)
    ir_max_relationships: int = Field(default=500_000, ge=1)
    ir_max_evidence: int = Field(default=500_000, ge=1)
    ir_max_unresolved_references: int = Field(default=150_000, ge=1)
    ir_max_conflicts: int = Field(default=25_000, ge=1)
    ir_max_serialized_bytes: int = Field(default=512 * 1024 * 1024, ge=1024)

    # Architecture Model construction (Phase 3 Module 4)
    architecture_max_entities: int = Field(default=25_000, ge=1)
    architecture_max_relationships: int = Field(default=50_000, ge=1)
    architecture_max_evidence: int = Field(default=75_000, ge=1)
    architecture_max_unresolved_relationships: int = Field(default=10_000, ge=1)
    architecture_max_conflicts: int = Field(default=5_000, ge=1)
    architecture_max_serialized_bytes: int = Field(
        default=128 * 1024 * 1024,
        ge=1024,
    )

    # P5 search deployment is absent until operational limits are approved.
    search_deployment_json: SecretStr | None = None
    search_cursor_secret: SecretStr | None = None

    @field_validator("search_deployment_json", "search_cursor_secret", mode="before")
    @classmethod
    def optional_search_secret(cls, value: Any) -> Any:
        return None if value == "" else value

    # Architecture graph infrastructure (Phase 4 Module 1 Batch 1)
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: SecretStr = SecretStr(
        "neo4j-development-password-change-in-production"
    )
    neo4j_database: str = "neo4j"
    neo4j_connection_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    neo4j_connection_acquisition_timeout_seconds: float = Field(
        default=10.0,
        gt=0,
        le=120,
    )
    neo4j_health_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    neo4j_max_connection_pool_size: int = Field(default=20, ge=1, le=100)

    # Architecture graph scheduling (Phase 4 Module 1 Batch 3)
    graph_queue_name: str = "graph.projections"
    graph_maintenance_queue_name: str = "graph.maintenance"
    graph_worker_concurrency: int = Field(default=1, ge=1, le=16)
    graph_worker_prefetch_multiplier: int = Field(default=1, ge=1, le=16)
    graph_broker_health_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    graph_reconciliation_interval_seconds: int = Field(default=60, ge=5)
    graph_reconciliation_page_size: int = Field(default=100, ge=1, le=500)
    graph_dispatch_recovery_seconds: int = Field(default=60, ge=1)
    graph_lease_duration_seconds: int = Field(default=120, ge=10)
    graph_heartbeat_interval_seconds: int = Field(default=30, ge=1)
    graph_capability_ttl_seconds: int = Field(default=180, ge=10)
    graph_retry_backoff_seconds: int = Field(default=15, ge=1)
    graph_recovery_batch_size: int = Field(default=100, ge=1, le=500)
    # This remains false until M2 registers the P4-W1 executor capability.
    graph_projection_dispatch_enabled: bool = False

    # Architecture graph projection candidates (Phase 4 Module 2 Batch 1)
    # Measurement candidates only; not frozen production defaults.
    graph_projection_node_batch_size: int = Field(default=500, ge=1, le=5000)
    graph_projection_relationship_batch_size: int = Field(default=1000, ge=1, le=10000)
    graph_projection_query_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    graph_projection_cleanup_page_size: int = Field(default=1000, ge=1, le=5000)
    graph_projection_cleanup_grace_seconds: int = Field(default=86400, ge=60)
    graph_projection_max_meta_key_bytes: int = Field(default=64, ge=1, le=256)
    graph_projection_max_meta_string_bytes: int = Field(default=2048, ge=1, le=65536)
    graph_projection_max_meta_list_items: int = Field(default=64, ge=1, le=1000)
    graph_projection_max_meta_record_bytes: int = Field(default=16384, ge=1, le=1048576)
    graph_projection_max_projected_properties_bytes: int = Field(
        default=1048576, ge=1024, le=10485760
    )

    # Architecture graph query and exploration API (Phase 4 Module 3)
    graph_query_default_depth: int = Field(default=1, ge=1, le=5)
    graph_query_max_depth: int = Field(default=5, ge=1, le=5)
    graph_query_default_nodes: int = Field(default=100, ge=1, le=500)
    graph_query_max_nodes: int = Field(default=500, ge=1, le=500)
    graph_query_default_edges: int = Field(default=200, ge=1, le=1000)
    graph_query_max_edges: int = Field(default=1000, ge=1, le=1000)
    graph_query_default_paths: int = Field(default=5, ge=1, le=25)
    graph_query_max_paths: int = Field(default=25, ge=1, le=25)
    graph_query_default_page_size: int = Field(default=50, ge=1, le=100)
    graph_query_max_page_size: int = Field(default=100, ge=1, le=100)
    graph_query_default_timeout_seconds: float = Field(default=2.0, gt=0, le=5.0)
    graph_query_max_timeout_seconds: float = Field(default=5.0, gt=0, le=5.0)
    graph_query_cursor_secret_key: SecretStr = SecretStr(
        "stacksense-insecure-dev-graph-cursor-secret-at-least-32-bytes"
    )
    graph_query_cursor_ttl_seconds: int = Field(default=900, ge=60, le=86400)

    # Controlled Retrieval and Evidence Context (Phase 5 Module 3, optional/additive)
    retrieval_policy_json: str | None = None
    retrieval_cursor_secret: SecretStr | None = None

    jwt_secret_key: SecretStr = SecretStr(
        "stacksense-insecure-dev-secret-key-change-in-production-at-least-32-bytes"
    )
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 30
    bcrypt_rounds: int = 12

    @field_validator("allowed_source_roots", mode="before")
    @classmethod
    def _parse_allowed_source_roots(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            return [p.strip() for p in v.split(",") if p.strip()]
        if isinstance(v, list):
            return [str(p).strip() for p in v if str(p).strip()]
        return []

    @field_validator("neo4j_uri")
    @classmethod
    def _validate_neo4j_uri(cls, value: str) -> str:
        uri = value.strip()
        parsed = urlsplit(uri)
        allowed_schemes = {
            "bolt",
            "bolt+s",
            "bolt+ssc",
            "neo4j",
            "neo4j+s",
            "neo4j+ssc",
        }
        if parsed.scheme not in allowed_schemes or not parsed.hostname:
            raise ValueError("NEO4J_URI must be a supported Neo4j URI")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("NEO4J_URI must not contain credentials")
        return uri

    @field_validator(
        "neo4j_user",
        "neo4j_database",
        "graph_queue_name",
        "graph_maintenance_queue_name",
    )
    @classmethod
    def _validate_nonempty_neo4j_identifier(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("graph identifiers and queue names must not be empty")
        return normalized

    @field_validator("neo4j_password")
    @classmethod
    def _validate_neo4j_password(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 8:
            raise ValueError("NEO4J_PASSWORD must contain at least 8 characters")
        return value

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> Settings:
        if self.app_env.lower() in {"production", "prod"} and (
            self.internal_api_secret_key.get_secret_value()
            == "internal-analysis-secret-key-change-in-production"
        ):
            raise ValueError("INTERNAL_API_SECRET_KEY must be changed in production")
        if self.app_env.lower() in {"production", "prod"} and (
            self.platform_api_secret_key.get_secret_value()
            == "internal-platform-secret-key-change-in-production"
        ):
            raise ValueError("PLATFORM_API_SECRET_KEY must be changed in production")
        if self.app_env.lower() in {"production", "prod"} and (
            self.neo4j_password.get_secret_value()
            == "neo4j-development-password-change-in-production"
        ):
            raise ValueError("NEO4J_PASSWORD must be changed in production")
        if self.app_env.lower() in {"production", "prod"} and (
            self.graph_query_cursor_secret_key.get_secret_value()
            == "stacksense-insecure-dev-graph-cursor-secret-at-least-32-bytes"
        ):
            raise ValueError(
                "GRAPH_QUERY_CURSOR_SECRET_KEY must be changed in production"
            )
        if self.app_env.lower() in {"production", "prod"} and (
            len(self.graph_query_cursor_secret_key.get_secret_value()) < 32
        ):
            raise ValueError(
                "GRAPH_QUERY_CURSOR_SECRET_KEY must contain at least "
                "32 characters in production"
            )
        if (
            self.app_env.lower() in {"production", "prod"}
            and self.retrieval_cursor_secret is not None
            and len(self.retrieval_cursor_secret.get_secret_value()) < 32
        ):
            raise ValueError(
                "RETRIEVAL_CURSOR_SECRET must contain at least 32 characters "
                "in production"
            )
        if self.graph_query_default_depth > self.graph_query_max_depth:
            raise ValueError("graph query default depth cannot exceed max depth")
        if self.graph_query_default_nodes > self.graph_query_max_nodes:
            raise ValueError("graph query default nodes cannot exceed max nodes")
        if self.graph_query_default_edges > self.graph_query_max_edges:
            raise ValueError("graph query default edges cannot exceed max edges")
        if self.graph_query_default_paths > self.graph_query_max_paths:
            raise ValueError("graph query default paths cannot exceed max paths")
        if self.graph_query_default_page_size > self.graph_query_max_page_size:
            raise ValueError(
                "graph query default page size cannot exceed max page size"
            )
        if (
            self.graph_query_default_timeout_seconds
            > self.graph_query_max_timeout_seconds
        ):
            raise ValueError("graph query default timeout cannot exceed max timeout")
        if self.analysis_stage_timeout_seconds > self.analysis_max_duration_seconds:
            raise ValueError(
                "analysis stage timeout cannot exceed analysis max duration"
            )
        if self.graph_heartbeat_interval_seconds >= self.graph_lease_duration_seconds:
            raise ValueError("graph heartbeat interval must be shorter than its lease")
        if self.graph_capability_ttl_seconds <= self.graph_heartbeat_interval_seconds:
            raise ValueError("graph capability TTL must exceed its heartbeat interval")
        if self.graph_queue_name == self.graph_maintenance_queue_name:
            raise ValueError("graph execution and maintenance queues must be distinct")
        return self

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache(maxsize=4)
def _cached_settings(_env_mtime_ns: int | None) -> Settings:
    return Settings()


def get_settings() -> Settings:
    """Return the cached application settings, refreshing if .env changes."""
    from pathlib import Path

    try:
        mtime_ns: int | None = Path(".env").stat().st_mtime_ns
    except OSError:
        mtime_ns = None
    return _cached_settings(mtime_ns)


get_settings.cache_clear = _cached_settings.cache_clear  # type: ignore[attr-defined]
