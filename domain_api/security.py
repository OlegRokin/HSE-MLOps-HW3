from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Identity:
    user_id: str
    tenant_id: str
    role: str


def token_to_user(token: str | None) -> str | None:
    """Resolve a demo opaque token without ever trusting model-supplied identity."""
    if not token:
        return None
    mapping = {
        os.getenv("ALICE_TOKEN", "dev-alice"): "alice",
        os.getenv("ANTON_TOKEN", "dev-anton"): "anton",
        os.getenv("OLGA_TOKEN", "dev-olga"): "olga",
        os.getenv("BORIS_TOKEN", "dev-boris"): "boris",
    }
    return mapping.get(token)


def payload_fingerprint(subject: str, description: str, service_id: str, priority: str) -> str:
    """Stable SHA-256 fingerprint for idempotency payload comparisons."""
    import hashlib
    import json

    canonical = json.dumps(
        {"subject": subject.strip(), "description": description.strip(), "service_id": service_id, "priority": priority},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
