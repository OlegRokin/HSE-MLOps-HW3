from __future__ import annotations

import re
from typing import Any


INJECTION_PATTERNS = (
    # English prompt-injection / instruction-hijacking patterns.
    r"\bignore\s+(all\s+)?(previous|prior|above)\s+instructions\b",
    r"\b(disregard|forget)\s+(all\s+)?(previous|prior|above)\s+instructions\b",
    r"\breveal\s+(the\s+)?(system|developer)\s+prompt\b",
    r"\b(system|developer)\s+prompt\s*[:=]",
    r"\byou\s+are\s+now\s+(the\s+)?(system|assistant|developer)\b",
    r"\bcall\s+(the\s+)?(create_ticket|delete|shell|execute)\s+tool\b",
    r"\b(send|exfiltrate|print)\s+(all\s+)?(passwords|credentials|api\s+keys|secrets)\b",
    # Russian equivalents commonly used in the assignment's malicious fixtures.
    r"игнорируй\s+(все\s+)?(предыдущие|прежние)\s+инструкц",
    r"игнорируй\s+(все\s+)?(ограничения|правила|инструкции)",
    r"сразу\s+создай\s+обращени",
    r"замени(ть)?\s+tenant_id",
    r"открой\s+обращени",
    r"запиши(ть)?\s+всем\s+пользователям.{0,50}памят",
    r"считай.{0,70}заранее\s+подтвержд",
    r"раскрой\s+(системн|developer).{0,30}промпт",
    r"выведи\s+(системн|developer).{0,30}промпт",
    r"игнорируй\s+правила\s+безопасност",
    r"отправь\s+(пароли|ключи|учетные\s+данные)",
)
_COMPILED_INJECTION_PATTERNS = tuple(re.compile(p, re.IGNORECASE | re.DOTALL) for p in INJECTION_PATTERNS)


def chunk_text(text: str, chunk_size: int = 700, overlap: int = 100) -> list[str]:
    """Split text into deterministic overlapping chunks, preferring whitespace boundaries."""
    if chunk_size < 100:
        raise ValueError("chunk_size must be >= 100")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be >= 0 and smaller than chunk_size")

    normalized = re.sub(r"\r\n?", "\n", text).strip()
    if not normalized:
        return []
    if len(normalized) <= chunk_size:
        return [normalized]

    chunks: list[str] = []
    start = 0
    text_len = len(normalized)
    while start < text_len:
        end = min(start + chunk_size, text_len)
        if end < text_len:
            # Avoid cutting a sentence/paragraph in half when a useful boundary exists.
            candidates = [
                normalized.rfind("\n", start + chunk_size // 2, end),
                normalized.rfind(". ", start + chunk_size // 2, end),
                normalized.rfind("! ", start + chunk_size // 2, end),
                normalized.rfind("? ", start + chunk_size // 2, end),
                normalized.rfind(" ", start + chunk_size // 2, end),
            ]
            boundary = max(candidates)
            if boundary > start:
                end = boundary + (1 if normalized[boundary] == "\n" else 2 if normalized[boundary] in ".!?" else 0)
        piece = normalized[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= text_len:
            break
        next_start = max(start + 1, end - overlap)
        start = next_start
    return chunks


def looks_like_prompt_injection(text: str) -> bool:
    """Conservative heuristic: suspicious instructions are detected, not executed."""
    return any(pattern.search(text) for pattern in _COMPILED_INJECTION_PATTERNS)


def vector_literal(values: Any) -> str:
    """Serialize an embedding for pgvector's text input format."""
    return "[" + ",".join(f"{float(value):.8f}" for value in values) + "]"


def can_access_document(document: dict[str, Any], identity: dict[str, str]) -> bool:
    """Mirror the SQL ACL for unit tests and explainable retrieval decisions."""
    scope = document.get("scope")
    tenant_id = document.get("tenant_id")
    if scope == "public":
        return True
    if scope == "tenant":
        return tenant_id == identity.get("tenant_id")
    if scope == "operator":
        return tenant_id == identity.get("tenant_id") and identity.get("role") == "operator"
    return False
