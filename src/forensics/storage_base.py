"""Abstract storage interface for pluggable backends (SQLite, PostgreSQL).

This defines the contract that all storage backends must implement.
"""

from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path

from forensics.models import (
    APIKey,
    ChatAttempt,
    ChatCase,
    Diagnosis,
    EvalCase,
    EvalResult,
    EvalRun,
    Flag,
    PromptTemplate,
    SourceCheckRecord,
    Tenant,
    Trace,
    TraceStatus,
)


class StorageBase(ABC):
    """Abstract base class for storage backends."""

    @abstractmethod
    def __init__(
        self,
        traces_dir: Path | None = None,
        db_path: Path | None = None,
    ) -> None:
        """Initialize the storage backend."""
        ...

    @abstractmethod
    def close(self) -> None:
        """Close any open connections."""
        ...

    # --- Trace operations ---

    @abstractmethod
    def save_trace(self, trace: Trace) -> Path:
        """Save trace: finalize status/totals, then write JSON + index."""
        ...

    @abstractmethod
    def load_trace(self, trace_id: str) -> Trace | None:
        """Load trace from JSON file."""
        ...

    @abstractmethod
    def list_traces(
        self,
        status: TraceStatus | None = None,
        limit: int = 100,
        offset: int = 0,
        tenant_id: str | None = None,
    ) -> list[Trace]:
        """List traces from index."""
        ...

    @abstractmethod
    def get_trace(self, trace_id: str, tenant_id: str | None = None) -> Trace | None:
        """Get a single trace by ID, optionally scoped to one tenant."""
        ...

    @abstractmethod
    def latest_root_cause_steps(
        self, trace_ids: list[str], tenant_id: str | None = None
    ) -> dict[str, str]:
        """Get latest root cause step for each trace ID."""
        ...

    # --- Flag operations ---

    @abstractmethod
    def create_flag(self, flag: Flag) -> Flag:
        """Create a new flag."""
        ...

    @abstractmethod
    def get_flag(self, flag_id: str, tenant_id: str | None = None) -> Flag | None:
        """Get a flag by ID."""
        ...

    @abstractmethod
    def list_flags_for_trace(self, trace_id: str, tenant_id: str | None = None) -> list[Flag]:
        """List all flags for a trace."""
        ...

    # --- Diagnosis operations ---

    @abstractmethod
    def create_diagnosis(self, diagnosis: Diagnosis) -> Diagnosis:
        """Create a new diagnosis."""
        ...

    @abstractmethod
    def get_diagnosis(self, diagnosis_id: str, tenant_id: str | None = None) -> Diagnosis | None:
        """Get a diagnosis by ID."""
        ...

    @abstractmethod
    def get_diagnosis_for_trace(
        self, trace_id: str, tenant_id: str | None = None
    ) -> Diagnosis | None:
        """Get the diagnosis for a trace (latest)."""
        ...

    @abstractmethod
    def update_diagnosis_confirmation(
        self,
        diagnosis_id: str,
        confirmed: bool,
        overridden: bool = False,
        override_category: str | None = None,
        override_reason: str | None = None,
        override_step: str | None = None,
        tenant_id: str | None = None,
    ) -> None:
        """Update diagnosis confirmation status."""
        ...

    # --- Prompt template operations ---

    @abstractmethod
    def save_prompt_template(self, template: PromptTemplate) -> None:
        """Insert or update a prompt template by (name, version).

        Idempotent: re-saving the same name + version is a no-op.
        """
        ...

    @abstractmethod
    def get_prompt_template(
        self, name: str, version: str, tenant_id: str | None = None
    ) -> PromptTemplate | None:
        """Get one prompt template by name and content hash."""
        ...

    @abstractmethod
    def list_prompt_templates(self, tenant_id: str | None = None) -> list[PromptTemplate]:
        """List every archived prompt template."""
        ...

    # --- Eval Case operations ---

    @abstractmethod
    def find_eval_case(
        self, trace_id: str, failing_step: str, tenant_id: str | None = None
    ) -> EvalCase | None:
        """Find an eval case by trace and failing step."""
        ...

    @abstractmethod
    def create_eval_case(self, case: EvalCase) -> EvalCase:
        """Create a new eval case, or return existing."""
        ...

    @abstractmethod
    def get_eval_case(self, case_id: str, tenant_id: str | None = None) -> EvalCase | None:
        """Get an eval case by ID."""
        ...

    @abstractmethod
    def list_eval_cases(
        self, limit: int = 100, offset: int = 0, tenant_id: str | None = None
    ) -> list[EvalCase]:
        """List all eval cases."""
        ...

    # --- Eval Run operations ---

    @abstractmethod
    def create_eval_run(self, run: EvalRun) -> EvalRun:
        """Create a new eval run."""
        ...

    @abstractmethod
    def update_eval_run(
        self,
        run_id: str,
        completed_at: datetime | None = None,
        passed_count: int | None = None,
        failed_count: int | None = None,
        total_cases: int | None = None,
        tenant_id: str | None = None,
        *,
        errored_count: int | None = None,
        error_code: str | None = None,
    ) -> None:
        """Update eval run completion status."""
        ...

    @abstractmethod
    def get_eval_run(self, run_id: str, tenant_id: str | None = None) -> EvalRun | None:
        """Get an eval run by ID."""
        ...

    @abstractmethod
    def list_eval_runs(
        self, limit: int = 100, offset: int = 0, tenant_id: str | None = None
    ) -> list[EvalRun]:
        """List all eval runs."""
        ...

    # --- Eval Result operations ---

    @abstractmethod
    def create_eval_result(self, result: EvalResult) -> EvalResult:
        """Create a new eval result."""
        ...

    @abstractmethod
    def get_eval_results_for_run(
        self, run_id: str, tenant_id: str | None = None
    ) -> list[EvalResult]:
        """Get all eval results for a run."""
        ...

    # --- Tenant operations ---
    #
    # Auth state lives behind the same interface as trace state: `AuthManager`
    # owns hashing and policy, the backend owns SQL. Reaching into a private
    # `_conn()` from `AuthManager` meant the PostgreSQL backend could not
    # authenticate at all, and the abstraction was a fiction.

    @abstractmethod
    def create_tenant(self, tenant: Tenant, *, ignore_existing: bool = False) -> None:
        """Insert a tenant.

        With ``ignore_existing=True`` an existing `tenant_id` is left untouched
        instead of raising, which is what `ensure_default_tenant` needs.
        """
        ...

    @abstractmethod
    def get_tenant(self, tenant_id: str, *, active_only: bool = True) -> Tenant | None:
        """Fetch one tenant, hiding inactive ones unless `active_only=False`."""
        ...

    @abstractmethod
    def list_tenants(self) -> list[Tenant]:
        """List every tenant, active or not, oldest first."""
        ...

    @abstractmethod
    def set_tenant_active(self, tenant_id: str, active: bool) -> bool:
        """Activate or deactivate a tenant. False when it does not exist."""
        ...

    # --- API key operations ---

    @abstractmethod
    def create_api_key(self, key: APIKey) -> None:
        """Store a key record. Only the hash is persisted, never the plaintext."""
        ...

    @abstractmethod
    def list_api_keys_by_prefix(self, prefix: str) -> list[APIKey]:
        """Every un-revoked key sharing `prefix`, for verification candidates."""
        ...

    @abstractmethod
    def touch_api_key(self, key_id: str, used_at: datetime) -> None:
        """Record a successful authentication."""
        ...

    @abstractmethod
    def list_api_keys(self, tenant_id: str) -> list[APIKey]:
        """List a tenant's keys, revoked ones included, oldest first."""
        ...

    @abstractmethod
    def get_api_key(self, key_id: str) -> APIKey | None:
        """Fetch one key record by ID."""
        ...

    @abstractmethod
    def revoke_api_key(self, key_id: str, revoked_at: datetime) -> bool:
        """Revoke a key. False when it does not exist or was already revoked."""
        ...

    # --- Chat review operations ---
    #
    # A chat case is user-supplied evidence, not an instrumented trace: the
    # four-stage pipeline never ran it. Both backends therefore own only
    # storage here, and the deterministic findings are derived by the shared
    # TypeScript checker in the clients.
    #
    # `create_*` is idempotent on the client-generated ID: a retried PUT with
    # identical content returns the stored record, while a different payload
    # under the same ID raises `ChatCaseConflictError` rather than silently
    # overwriting evidence a reviewer already saved.

    @abstractmethod
    def create_chat_case(self, case: ChatCase) -> ChatCase:
        """Store a reviewed case, or return the identical one already stored."""
        ...

    @abstractmethod
    def get_chat_case(self, case_id: str, tenant_id: str | None = None) -> ChatCase | None:
        """Fetch one case. A foreign tenant's case is indistinguishable from absent."""
        ...

    @abstractmethod
    def list_chat_cases(
        self, limit: int = 50, offset: int = 0, tenant_id: str | None = None
    ) -> list[ChatCase]:
        """List cases newest first."""
        ...

    @abstractmethod
    def delete_chat_case(self, case_id: str, tenant_id: str | None = None) -> bool:
        """Delete a case and its attempts. False when it does not exist."""
        ...

    @abstractmethod
    def create_chat_attempt(self, attempt: ChatAttempt) -> ChatAttempt:
        """Store a comparison attempt for an existing case."""
        ...

    @abstractmethod
    def list_chat_attempts(self, case_id: str, tenant_id: str | None = None) -> list[ChatAttempt]:
        """List a case's attempts, oldest first."""
        ...

    # --- Source check report history operations ---

    @abstractmethod
    def save_source_check(self, record: SourceCheckRecord) -> SourceCheckRecord:
        """Persist a source-check report, returning the existing record on identical retry."""
        ...

    @abstractmethod
    def get_source_check(
        self, check_id: str, tenant_id: str | None = None
    ) -> SourceCheckRecord | None:
        """Fetch one non-expired source-check report by ID."""
        ...

    @abstractmethod
    def list_source_checks(
        self,
        limit: int = 50,
        offset: int = 0,
        case_id: str | None = None,
        tenant_id: str | None = None,
    ) -> list[SourceCheckRecord]:
        """List non-expired source-check reports, newest first."""
        ...

    @abstractmethod
    def delete_source_check(self, check_id: str, tenant_id: str | None = None) -> bool:
        """Delete one source-check report. False when it does not exist."""
        ...

    @abstractmethod
    def purge_expired_source_checks(self, now: datetime | None = None) -> int:
        """Delete all source-check reports whose `expires_at` has passed."""
        ...


__all__ = ["StorageBase"]
