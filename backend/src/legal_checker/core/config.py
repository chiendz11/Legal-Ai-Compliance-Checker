import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from legal_checker.shared.llm.orchestration import DEPLOYMENTS, Policy

BACKEND_ROOT = Path(__file__).resolve().parents[3]
PROJECT_ROOT = BACKEND_ROOT.parent
DEFAULT_DATABASE_URL = (
    "postgresql://legal_checker:legal_checker_local_only@127.0.0.1:5433/legal_checker_dev"
)


def _project_path(value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


@dataclass(frozen=True)
class Settings:
    database_url: str
    knowledge_snapshot_sha256: str | None = None
    source_cache_dir: Path = PROJECT_ROOT / "data/private/source_cache"
    source_download_timeout_seconds: float = 30
    source_max_bytes: int = 100 * 1024 * 1024
    documents_extractor: str = "rules"
    documents_llm_provider: str = "ollama"
    documents_ollama_url: str = "http://127.0.0.1:11434"
    documents_ollama_model: str = "qwen3.5:9b-q4_K_M"
    documents_llm_max_calls: int = 2
    documents_llm_timeout_seconds: float = 240
    documents_llm_recheck_existing: bool = False
    c11_personalization: str = "off"
    c11_ollama_url: str = "http://127.0.0.1:11434"
    c11_ollama_model: str = "qwen3.5:9b-q4_K_M"
    c11_llm_timeout_seconds: float = 240
    c11_llm_context_tokens: int = 4096
    c11_llm_output_tokens: int = 512
    c11_llm_num_threads: int = 4
    c11_llm_max_calls: int = 10
    c11_llm_max_input_chars: int = 12000
    c11_llm_total_budget_seconds: float = 600
    # "modules": read real bytes (including remote URLs), never silently replay QA;
    # "modules_di_reference": explicitly allow dataset DI for development;
    # "reference": replay QA end to end; "none": fail clearly.
    assessment_modules: str = "none"
    # C07 observations: "offline" (no calls, UNKNOWN), "openai", "groq", or "ollama".
    assessment_llm: str = "offline"
    assessment_llm_max_calls: int = 20
    assessment_llm_batch_size: int = 1
    assessment_llm_max_context_chars: int = 80000
    c07_ollama_url: str = "http://127.0.0.1:11434"
    c07_ollama_model: str = "qwen3:4b-q4_K_M"
    c07_ollama_context_tokens: int = 8192
    c07_ollama_num_threads: int = 4
    c07_llm_timeout_seconds: float = 240
    c07_llm_max_output_tokens: int = 3000
    c07_escalation_ollama_model: str | None = None
    c07_escalation_context_tokens: int = 14336
    c07_escalation_output_tokens: int = 2048
    retrieval_mode: str = "lexical"
    retrieval_cache_dir: Path = PROJECT_ROOT / "data/private/embedding_cache"
    retrieval_min_rerank_score: float = 0.15
    # Explicit, hash-bound study sources. None keeps ordinary source-only checks.
    synthetic_scenario_path: Path | None = None
    assessment_full_document_review: bool = True
    # Concurrent C07 requests per run; 1 keeps calls sequential.
    assessment_llm_parallel: int = 4
    # Repeat a decisive AI answer N times and require agreement (1 = ask once; 2 = double-check,
    # ~2x LLM calls/latency; opt-in when using non-deterministic endpoints without adverse recheck).
    assessment_llm_agreement: int = 1
    # Also ask the AI about criteria that can never become a finding without a verified
    # fact (conditional, prohibited-clause, performance): its answer is only a hint for the
    # reviewer. Off by default: those calls were about 90% of the cost of a run.
    assessment_llm_hints: bool = False
    # "inline" runs jobs in the API process; "celery" sends them to the Redis-backed worker.
    assessment_queue: str = "inline"
    redis_url: str = "redis://127.0.0.1:6379/0"
    run_lease_seconds: int = 600
    run_requeue_after_seconds: int = 120
    report_export_dir: Path = PROJECT_ROOT / "data/private/report_exports"
    upload_dir: Path = PROJECT_ROOT / "data/private/uploads"
    # OCR for scanned PDF pages: "auto" (Tesseract if installed with the language data),
    # "tesseract" (required) or "off".
    document_ocr: str = "off"
    tesseract_cmd: str | None = None
    tessdata_dir: Path | None = None
    ocr_language: str = "vie"
    # Deployment pins for new cases; default to the versions existing cases of the release use.
    deployment_rule_version: str | None = None
    deployment_legal_knowledge_version: str | None = None
    # Caller identity when auth is off (local development only).
    dev_actor_id: str = "LOCAL_DEV"
    dev_tenant_id: str = "LOCAL_SOURCE_PDF360"
    # "on": login required (local accounts, signed session cookie); "off": dev identity above.
    auth_mode: str = "off"
    auth_secret: str | None = None
    auth_session_hours: int = 8
    # Anyone may create a client account with an e-mail and password (the e-mail is not verified).
    auth_self_registration: bool = False
    app_env: str = "development"
    storage_backend: str = "local"
    s3_bucket: str | None = None
    s3_region: str | None = None
    s3_endpoint_url: str | None = None
    s3_prefix: str = ""
    db_pool_enabled: bool = True
    db_pool_min_size: int = 0
    db_pool_max_size: int = 10
    db_pool_timeout_seconds: float = 10.0
    rate_limit_enabled: bool = False
    rate_limit_storage_url: str | None = None
    rate_limit_login: str = "20/minute"
    rate_limit_upload: str = "30/minute"
    rate_limit_runs: str = "30/minute"
    metrics_llm_cache_ttl_seconds: float = 30.0
    # Google sign-in (OIDC). Enabled only when AUTH_MODE=on and all three values are set.
    google_client_id: str | None = None
    google_client_secret: str | None = None
    google_redirect_uri: str | None = None
    # Tenant (law office) that new Google accounts join; defaults to dev_tenant_id.
    google_default_tenant_id: str | None = None
    # Public web address used to build report links in notification e-mails.
    app_public_base_url: str = "http://localhost:5173"
    # Outgoing mail. Empty SMTP_HOST: e-mails are skipped (email_status='SKIPPED').
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    smtp_use_tls: bool = True
    llm_orchestration: Policy | None = None

    @property
    def google_oauth_enabled(self) -> bool:
        return self.auth_mode == "on" and bool(
            self.google_client_id and self.google_client_secret and self.google_redirect_uri
        )

    @property
    def google_tenant_id(self) -> str:
        return self.google_default_tenant_id or self.dev_tenant_id

    @property
    def email_enabled(self) -> bool:
        return bool(self.smtp_host)

    @classmethod
    def from_env(cls):
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        cache_dir = _project_path(os.getenv("SOURCE_CACHE_DIR", "data/private/source_cache"))
        orchestration_path = os.getenv("LLM_ORCHESTRATION_CONFIG")
        policy = Policy.load(_project_path(orchestration_path)) if orchestration_path else None
        profile_name = os.getenv("LLM_DEPLOYMENT_PROFILE") or (
            policy.deployment if policy else None
        )
        if profile_name and profile_name not in DEPLOYMENTS:
            raise ValueError("Unknown LLM_DEPLOYMENT_PROFILE")
        if policy and profile_name != policy.deployment:
            raise ValueError("LLM_DEPLOYMENT_PROFILE does not match the orchestration policy")
        profile = DEPLOYMENTS.get(profile_name)
        app_env = os.getenv("APP_ENV", "development").strip().lower() or "development"
        assessment_queue = os.getenv("ASSESSMENT_QUEUE", "inline")
        redis_url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
        rate_limit_raw = os.getenv("RATE_LIMIT_ENABLED")
        rate_limit_enabled = (
            app_env == "production"
            if rate_limit_raw is None or not rate_limit_raw.strip()
            else rate_limit_raw.strip().lower() in {"1", "true", "yes", "on"}
        )
        rate_limit_storage_url = os.getenv("RATE_LIMIT_STORAGE_URL") or (
            redis_url
            if rate_limit_enabled and (assessment_queue == "celery" or app_env == "production")
            else "memory://"
        )
        return cls(
            database_url=os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL),
            llm_orchestration=policy,
            knowledge_snapshot_sha256=os.getenv("KNOWLEDGE_SNAPSHOT_SHA256") or None,
            source_cache_dir=cache_dir,
            source_download_timeout_seconds=float(
                os.getenv("SOURCE_DOWNLOAD_TIMEOUT_SECONDS", "30")
            ),
            source_max_bytes=int(os.getenv("SOURCE_MAX_BYTES", str(100 * 1024 * 1024))),
            documents_extractor=os.getenv("DOCUMENTS_EXTRACTOR", "rules"),
            documents_llm_provider=os.getenv("DOCUMENTS_LLM_PROVIDER", "ollama"),
            documents_ollama_url=os.getenv("DOCUMENTS_OLLAMA_URL", "http://127.0.0.1:11434"),
            documents_ollama_model=os.getenv(
                "DOCUMENTS_OLLAMA_MODEL", profile.model if profile else "qwen3.5:9b-q4_K_M"
            ),
            documents_llm_max_calls=int(os.getenv("DOCUMENTS_LLM_MAX_CALLS", "2")),
            documents_llm_timeout_seconds=float(os.getenv("DOCUMENTS_LLM_TIMEOUT_SECONDS", "240")),
            documents_llm_recheck_existing=os.getenv(
                "DOCUMENTS_LLM_RECHECK_EXISTING", "off"
            ).lower()
            in {"on", "true", "1"},
            c11_personalization=os.getenv("C11_PERSONALIZATION", "off"),
            c11_ollama_url=os.getenv("C11_OLLAMA_URL", "http://127.0.0.1:11434"),
            c11_ollama_model=os.getenv(
                "C11_OLLAMA_MODEL", profile.model if profile else "qwen3.5:9b-q4_K_M"
            ),
            c11_llm_timeout_seconds=float(os.getenv("C11_LLM_TIMEOUT_SECONDS", "240")),
            c11_llm_context_tokens=int(os.getenv("C11_LLM_CONTEXT_TOKENS", "4096")),
            c11_llm_output_tokens=int(
                os.getenv("C11_LLM_OUTPUT_TOKENS", str(profile.c11_output if profile else 512))
            ),
            c11_llm_num_threads=int(os.getenv("C11_LLM_NUM_THREADS", "4")),
            c11_llm_max_calls=int(os.getenv("C11_LLM_MAX_CALLS", "10")),
            c11_llm_max_input_chars=int(os.getenv("C11_LLM_MAX_INPUT_CHARS", "12000")),
            c11_llm_total_budget_seconds=float(os.getenv("C11_LLM_TOTAL_BUDGET_SECONDS", "600")),
            assessment_modules=os.getenv("ASSESSMENT_MODULES", "none"),
            assessment_llm=os.getenv("ASSESSMENT_LLM", "offline"),
            assessment_llm_max_calls=int(os.getenv("ASSESSMENT_LLM_MAX_CALLS", "20")),
            assessment_llm_batch_size=int(os.getenv("ASSESSMENT_LLM_BATCH_SIZE", "1")),
            assessment_llm_max_context_chars=int(
                os.getenv(
                    "ASSESSMENT_LLM_MAX_CONTEXT_CHARS", str(profile.c07_chars if profile else 80000)
                )
            ),
            c07_ollama_url=os.getenv("C07_OLLAMA_URL", "http://127.0.0.1:11434"),
            c07_ollama_model=os.getenv(
                "C07_OLLAMA_MODEL", profile.model if profile else "qwen3:4b-q4_K_M"
            ),
            c07_ollama_context_tokens=int(
                os.getenv(
                    "C07_OLLAMA_CONTEXT_TOKENS", str(profile.c07_context if profile else 8192)
                )
            ),
            c07_ollama_num_threads=int(os.getenv("C07_OLLAMA_NUM_THREADS", "4")),
            c07_llm_timeout_seconds=float(
                os.getenv("C07_LLM_TIMEOUT_SECONDS", str(profile.c07_timeout if profile else 240))
            ),
            c07_llm_max_output_tokens=int(
                os.getenv("C07_LLM_MAX_OUTPUT_TOKENS", str(profile.c07_output if profile else 3000))
            ),
            c07_escalation_ollama_model=(
                os.getenv("C07_ESCALATION_OLLAMA_MODEL")
                or (profile.escalation_model if profile else None)
            ),
            c07_escalation_context_tokens=int(
                os.getenv(
                    "C07_ESCALATION_CONTEXT_TOKENS",
                    str(profile.escalation_context if profile else 14336),
                )
            ),
            c07_escalation_output_tokens=int(
                os.getenv(
                    "C07_ESCALATION_OUTPUT_TOKENS",
                    str(profile.escalation_output if profile else 2048),
                )
            ),
            retrieval_mode=os.getenv("RETRIEVAL_MODE", "lexical"),
            retrieval_cache_dir=_project_path(
                os.getenv("RETRIEVAL_CACHE_DIR", "data/private/embedding_cache")
            ),
            retrieval_min_rerank_score=float(os.getenv("RETRIEVAL_MIN_RERANK_SCORE", "0.15")),
            synthetic_scenario_path=(
                _project_path(os.environ["SYNTHETIC_SCENARIO_PATH"])
                if os.getenv("SYNTHETIC_SCENARIO_PATH")
                else None
            ),
            assessment_full_document_review=os.getenv(
                "ASSESSMENT_FULL_DOCUMENT_REVIEW", "on"
            ).lower()
            in {"on", "true", "1"},
            assessment_llm_parallel=int(os.getenv("ASSESSMENT_LLM_PARALLEL", "4")),
            assessment_llm_agreement=int(os.getenv("ASSESSMENT_LLM_AGREEMENT", "1")),
            assessment_llm_hints=os.getenv("ASSESSMENT_LLM_HINTS", "off").strip().lower()
            in {"1", "true", "yes", "on"},
            assessment_queue=assessment_queue,
            redis_url=redis_url,
            run_lease_seconds=int(os.getenv("RUN_LEASE_SECONDS", "600")),
            run_requeue_after_seconds=int(os.getenv("RUN_REQUEUE_AFTER_SECONDS", "120")),
            report_export_dir=_project_path(
                os.getenv("REPORT_EXPORT_DIR", "data/private/report_exports")
            ),
            upload_dir=_project_path(os.getenv("UPLOAD_DIR", "data/private/uploads")),
            document_ocr=os.getenv("DOCUMENT_OCR", "auto"),
            tesseract_cmd=os.getenv("TESSERACT_CMD") or None,
            tessdata_dir=(
                _project_path(os.environ["TESSDATA_DIR"]) if os.getenv("TESSDATA_DIR") else None
            ),
            ocr_language=os.getenv("OCR_LANGUAGE", "vie"),
            deployment_rule_version=os.getenv("DEPLOYMENT_RULE_VERSION") or None,
            deployment_legal_knowledge_version=(
                os.getenv("DEPLOYMENT_LEGAL_KNOWLEDGE_VERSION") or None
            ),
            dev_actor_id=os.getenv("DEV_ACTOR_ID", "LOCAL_DEV"),
            dev_tenant_id=os.getenv("DEV_TENANT_ID", "LOCAL_SOURCE_PDF360"),
            auth_mode=os.getenv("AUTH_MODE", "off"),
            auth_secret=os.getenv("AUTH_SECRET") or None,
            auth_session_hours=int(os.getenv("AUTH_SESSION_HOURS", "8")),
            auth_self_registration=os.getenv("AUTH_SELF_REGISTRATION", "off").strip().lower()
            in {"1", "on", "true", "yes"},
            app_env=app_env,
            storage_backend=os.getenv("STORAGE_BACKEND", "local").strip().lower() or "local",
            s3_bucket=os.getenv("S3_BUCKET") or None,
            s3_region=os.getenv("S3_REGION") or os.getenv("AWS_REGION") or None,
            s3_endpoint_url=os.getenv("S3_ENDPOINT_URL") or None,
            s3_prefix=os.getenv("S3_PREFIX", ""),
            db_pool_enabled=os.getenv("DB_POOL_ENABLED", "on").strip().lower()
            in {"1", "true", "yes", "on"},
            db_pool_min_size=int(os.getenv("DB_POOL_MIN_SIZE", "0")),
            db_pool_max_size=int(os.getenv("DB_POOL_MAX_SIZE", "10")),
            db_pool_timeout_seconds=float(os.getenv("DB_POOL_TIMEOUT_SECONDS", "10")),
            rate_limit_enabled=rate_limit_enabled,
            rate_limit_storage_url=rate_limit_storage_url,
            rate_limit_login=os.getenv("RATE_LIMIT_LOGIN", "20/minute"),
            rate_limit_upload=os.getenv("RATE_LIMIT_UPLOAD", "30/minute"),
            rate_limit_runs=os.getenv("RATE_LIMIT_RUNS", "30/minute"),
            metrics_llm_cache_ttl_seconds=float(os.getenv("METRICS_LLM_CACHE_TTL_SECONDS", "30")),
            google_client_id=os.getenv("GOOGLE_CLIENT_ID") or None,
            google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET") or None,
            google_redirect_uri=os.getenv("GOOGLE_REDIRECT_URI") or None,
            google_default_tenant_id=os.getenv("GOOGLE_DEFAULT_TENANT_ID") or None,
            app_public_base_url=os.getenv("APP_PUBLIC_BASE_URL", "http://localhost:5173").rstrip(
                "/"
            ),
            smtp_host=os.getenv("SMTP_HOST") or None,
            smtp_port=int(os.getenv("SMTP_PORT", "587")),
            smtp_username=os.getenv("SMTP_USERNAME") or None,
            smtp_password=os.getenv("SMTP_PASSWORD") or None,
            smtp_from=os.getenv("SMTP_FROM") or None,
            smtp_use_tls=os.getenv("SMTP_USE_TLS", "on").strip().lower()
            in {"1", "true", "yes", "on"},
        )
