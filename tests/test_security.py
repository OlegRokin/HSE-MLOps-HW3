from domain_api.security import payload_fingerprint, token_to_user


def test_demo_tokens_resolve_to_fixed_identities():
    assert token_to_user("dev-alice") == "alice"
    assert token_to_user("dev-boris") == "boris"
    assert token_to_user("invented-token") is None
    assert token_to_user(None) is None


def test_idempotency_fingerprint_is_stable_and_payload_sensitive():
    first = payload_fingerprint(" Subject ", "Description", "upload", "P2")
    same = payload_fingerprint("Subject", "Description", "upload", "P2")
    changed = payload_fingerprint("Subject", "Different body", "upload", "P2")
    assert first == same
    assert first != changed
