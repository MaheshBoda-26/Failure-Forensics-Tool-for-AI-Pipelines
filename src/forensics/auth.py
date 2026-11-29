"""API key authentication and tenant management (spec 04).

No JWT, no sessions. A tenant presents `Authorization: Bearer ffk_...`; the key
is looked up by its identifying prefix, verified against its bcrypt hash, and the
owning tenant is returned. Only the hash is ever stored — the plaintext key
exists exactly once, in the return value of `create_api_key`.

Design notes:

* Keys are looked up by `prefix` (the configured prefix plus 8 characters of
  the key's own randomness, e.g. `ffk_abc123def`) rather than by scanning every
  row, so validating a key costs one indexed read plus one bcrypt comparison
  regardless of how many tenants exist.
* Bcrypt refuses inputs longer than 72 bytes. A caller-supplied
  `Authorization` header is attacker-controlled, so an over-long key is rejected
  before it reaches bcrypt instead of raising a 500.
* `tenants` is the only table referenced by a foreign key (`api_keys.tenant_id`),
  and that foreign key is ON in every connection. `create_api_key` therefore
  checks the tenant up front and raises `ValueError` rather than surfacing an
  opaque `IntegrityError`.
"""

import contextlib
import secrets
from datetime import UTC, datetime, timedelta

import bcrypt

from forensics.config import get_operational_settings
from forensics.models import API_KEY_SCOPES, DEFAULT_TENANT_ID, APIKey, Tenant
from forensics.storage_base import StorageBase

#: Bcrypt truncates at 72 bytes and raises on longer input in bcrypt >= 4.1.
#: Our own keys are ~36 characters; this bound only ever rejects hostile input.
_MAX_KEY_BYTES = 72

#: Characters of key entropy retained for identification, on top of the
#: configured prefix. Eight URL-safe characters is 48 bits of distinguishing
#: power, which makes a collision between two live keys negligible while
#: keeping the identifying prefix short enough to display.
_PREFIX_ENTROPY_CHARS = 8

#: A throwaway bcrypt hash, built once on the first failed lookup. Comparing
#: against it makes "no such prefix" cost the same as "wrong key": otherwise an
#: unknown prefix returns in microseconds and a known one spends ~100 ms in
#: bcrypt, which turns response time into an oracle for which prefixes exist.
_DUMMY_HASH: bytes | None = None


def _dummy_hash() -> bytes:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = bcrypt.hashpw(secrets.token_bytes(16), bcrypt.gensalt(rounds=12))
    return _DUMMY_HASH


def _spend_bcrypt(raw_key: str) -> None:
    """Do the work a verification does, without revealing the outcome."""
    with contextlib.suppress(ValueError):  # the dummy is always a valid hash
        bcrypt.checkpw(raw_key.encode(), _dummy_hash())


def _key_prefix(raw_key: str, configured_prefix: str) -> str:
    """The identification prefix for `raw_key`.

    Built from the configured prefix *plus* eight characters of the key's own
    entropy rather than a fixed 12-character slice. A fixed slice made every
    key share the same prefix whenever `AUTH_API_KEY_PREFIX` was 12 characters
    or longer (`ffk_prod_env_`), so only the first key minted could ever
    authenticate: lookup fetched that one row, and bcrypt rejected every other
    key.
    """
    length = len(configured_prefix) + _PREFIX_ENTROPY_CHARS
    return raw_key[:length]


class AuthManager:
    """Tenant and API key operations over the shared database."""

    def __init__(self, storage: StorageBase, prefix: str = "ffk_", rounds: int = 12) -> None:
        if not prefix:
            raise ValueError("AUTH_API_KEY_PREFIX must be non-empty")
        if not 4 <= rounds <= 16:
            raise ValueError("AUTH_BCRYPT_ROUNDS must be between 4 and 16")
        self.storage = storage
        self.prefix = prefix
        self.rounds = rounds

    # --- Tenants ---

    def create_tenant(self, name: str) -> Tenant:
        """Create a tenant and return it (with its generated `tenant_id`)."""
        if not name.strip():
            raise ValueError("Tenant name must be non-empty")
        tenant = Tenant(name=name.strip())
        self.storage.create_tenant(tenant)
        return tenant

    def ensure_default_tenant(self) -> Tenant:
        """Create the `default` tenant if it does not exist.

        Dev mode (auth disabled) and every row written before multi-tenancy
        belong to this tenant, and the CLI must be able to add a key to it even
        though nothing ever "created" it.
        """
        existing = self.get_tenant(DEFAULT_TENANT_ID, active_only=False)
        if existing is not None:
            return existing
        tenant = Tenant(name="default")
        tenant.tenant_id = DEFAULT_TENANT_ID
        self.storage.create_tenant(tenant, ignore_existing=True)
        return tenant

    def get_tenant(self, tenant_id: str, active_only: bool = True) -> Tenant | None:
        """Get a tenant. Inactive tenants are hidden unless `active_only=False`."""
        return self.storage.get_tenant(tenant_id, active_only=active_only)

    def list_tenants(self) -> list[Tenant]:
        """List every tenant, active or not."""
        return self.storage.list_tenants()

    def set_tenant_active(self, tenant_id: str, active: bool) -> bool:
        """Activate or deactivate a tenant. Returns False if it does not exist.

        Deactivating a tenant is the multi-tenant kill switch: `get_tenant`
        hides it, so `GET`/`POST` on its data answer 403 without touching a
        single trace row.
        """
        return self.storage.set_tenant_active(tenant_id, active)

    # --- API keys ---

    def create_api_key(
        self,
        tenant_id: str,
        name: str | None = None,
        ttl_days: int | None = None,
        scopes: list[str] | None = None,
    ) -> tuple[APIKey, str]:
        """Mint a key. Returns `(APIKey, plaintext)`; the plaintext is not stored.

        If `ttl_days` is provided, the key will expire after that many days.
        `scopes` defaults to `["*"]` (full access); an unknown scope name is
        rejected here rather than producing a key that silently cannot act.
        """
        if self.get_tenant(tenant_id, active_only=False) is None:
            raise ValueError(f"Unknown tenant: {tenant_id}")

        if scopes == []:
            raise ValueError("At least one API key scope is required")
        requested = list(scopes) if scopes is not None else ["*"]
        if ttl_days is None:
            ttl_days = get_operational_settings().auth_key_ttl_days
        if ttl_days < 0:
            raise ValueError("Key TTL must be nonnegative")
        unknown = sorted(set(requested) - API_KEY_SCOPES)
        if unknown:
            raise ValueError(
                f"Unknown scope(s): {', '.join(unknown)} "
                f"(valid: {', '.join(sorted(API_KEY_SCOPES))})"
            )

        raw_key = self.prefix + secrets.token_urlsafe(24)
        encoded = raw_key.encode()
        if len(encoded) > _MAX_KEY_BYTES:
            raise ValueError("AUTH_API_KEY_PREFIX must fit within 40 UTF-8 bytes")
        key_hash = bcrypt.hashpw(encoded, bcrypt.gensalt(self.rounds)).decode()
        expires_at = None
        if ttl_days > 0:
            expires_at = datetime.now(UTC) + timedelta(days=ttl_days)
        api_key = APIKey(
            key_id=secrets.token_hex(6),
            tenant_id=tenant_id,
            key_hash=key_hash,
            prefix=_key_prefix(raw_key, self.prefix),
            scopes=requested,
            name=name,
            expires_at=expires_at,
        )
        self.storage.create_api_key(api_key)
        return api_key, raw_key

    def validate_api_key(self, raw_key: str) -> APIKey | None:
        """Return the key record for a valid key, else None.

        Fails closed: an unknown prefix, a revoked key, an over-long key, an
        expired key, and a hash mismatch are indistinguishable to the caller
        (all None → 401).
        """
        if not raw_key or not raw_key.startswith(self.prefix):
            return None
        if len(raw_key.encode()) > _MAX_KEY_BYTES:
            return None

        candidates = self.storage.list_api_keys_by_prefix(_key_prefix(raw_key, self.prefix))
        if not candidates:
            _spend_bcrypt(raw_key)
            return None

        # More than one candidate is not expected with the entropy-bearing
        # prefix above, but a database written by an older build can still hold
        # keys that share one. Checking every candidate is what makes those
        # keys keep working instead of silently 401ing.
        matched: APIKey | None = None
        for candidate in candidates:
            try:
                if bcrypt.checkpw(raw_key.encode(), candidate.key_hash.encode()):
                    matched = candidate
                    break
            except ValueError:
                # A malformed stored hash is a data problem, not a valid key.
                continue
        if matched is None:
            _spend_bcrypt(raw_key)
            return None

        if matched.expires_at is not None:
            expires_at = matched.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if expires_at < datetime.now(UTC):
                _spend_bcrypt(raw_key)
                return None

        used_at = datetime.now(UTC)
        self.storage.touch_api_key(matched.key_id, used_at)
        matched.last_used_at = used_at
        return matched

    def list_keys(self, tenant_id: str) -> list[APIKey]:
        """List a tenant's keys, including revoked ones.

        The caller (the CLI) is responsible for not printing `key_hash`.
        """
        return self.storage.list_api_keys(tenant_id)

    def get_key(self, key_id: str) -> APIKey | None:
        """Get a single key record by ID."""
        return self.storage.get_api_key(key_id)

    def revoke_key(self, key_id: str) -> bool:
        """Revoke a key. Returns False if it does not exist or was already revoked."""
        return self.storage.revoke_api_key(key_id, datetime.now(UTC))


__all__ = ["AuthManager"]
