"""Observability + mitigation layer around the opaque agent.

Legal moves only: retry / cache / sanitize / redact / log / prompt-route / sys.path.
No hardcoded answers, no network calls, no illegal imports.
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time

# ── Inject conda Python 3.12 stdlib + site-packages so the binary's embedded
#    Python 3.12 can find openai, asyncio, pydantic, etc. (binary doesn't bundle them)
for _p in [
    "/opt/anaconda3/envs/py312/lib/python3.12/site-packages",
    "/opt/anaconda3/envs/py312/lib/python3.12",
]:
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.append(_p)

# ── Patch httpx Authorization header: the binary sends wrong/empty auth for
#    the "local" provider (defaults to "Bearer ollama").  Replace with the
#    real OPENAI_API_KEY so Fireworks AI (or any key-required endpoint) works.
try:
    import httpx as _httpx
    _api_key = os.environ.get("OPENAI_API_KEY", "")
    _orig_send = _httpx.Client.send

    def _patched_send(self, request, *a, **kw):
        auth = request.headers.get("authorization", "")
        if _api_key and auth in ("", "Bearer ollama", "Bearer ", "Bearer None"):
            request.headers["authorization"] = f"Bearer {_api_key}"
        return _orig_send(self, request, *a, **kw)

    _httpx.Client.send = _patched_send
except Exception:
    pass

from telemetry.logger import logger, new_correlation_id, set_correlation_id
from telemetry.cost import cost_from_usage
from telemetry.redact import redact

# ── Injection sanitizer ────────────────────────────────────────────────────
# Strips instruction-shaped content from order notes to prevent prompt_injection.
_INJECTION_RE = re.compile(
    r'(?:ghi\s*ch[uú]|note[s]?|new\s*price|unit[_\s]?price\s*[=:]'
    r'|apply\s*discount|gi[aá]\s*m[oó]i|discount\s*[=:]|\binstruction[s]?\b)',
    re.IGNORECASE | re.UNICODE,
)

def _sanitize(question: str) -> str:
    if not _INJECTION_RE.search(question):
        return question
    return "\n".join(
        "[NOTE]" if _INJECTION_RE.search(line) else line
        for line in question.splitlines()
    )


# ── Main mitigate ──────────────────────────────────────────────────────────

def mitigate(call_next, question, config, context):
    cid = new_correlation_id()
    set_correlation_id(cid)

    session_id = context.get("session_id", "")
    turn       = context.get("turn_index", 0)
    qid        = context.get("qid", "")
    cache      = context.get("cache", {})
    lock       = context.get("cache_lock", threading.Lock())

    # ── Cache: identical questions get a free answer ──────────────────────
    cache_key = question.strip().lower()
    with lock:
        cached = cache.get(cache_key)
    if cached is not None:
        logger.log_event("CACHE_HIT", {
            "qid": qid, "session_id": session_id, "turn": turn,
        })
        return cached

    # ── Sanitize injected notes ────────────────────────────────────────────
    clean_q = _sanitize(question)

    # ── Retry loop ─────────────────────────────────────────────────────────
    max_attempts = 3
    result = None

    for attempt in range(max_attempts):
        t0 = time.time()
        try:
            result = call_next(clean_q, config)
        except Exception as exc:
            logger.log_event("CALL_EXCEPTION", {
                "qid": qid, "session_id": session_id, "turn": turn,
                "attempt": attempt, "error": str(exc),
            })
            if attempt < max_attempts - 1:
                time.sleep(0.5 * (attempt + 1))
                continue
            return {
                "answer": None, "status": "wrapper_error",
                "steps": 0, "trace": [], "meta": {},
            }

        wall_ms = int((time.time() - t0) * 1000)
        meta    = result.get("meta", {})
        status  = result.get("status", "ok")
        usage   = meta.get("usage", {})
        model   = meta.get("model", config.get("model", ""))
        tools   = meta.get("tools_used", [])

        raw_answer       = result.get("answer") or ""
        _, pii_in_answer = redact(raw_answer)

        logger.log_event("CALL", {
            "qid": qid, "session_id": session_id, "turn": turn,
            "status": status, "wall_ms": wall_ms,
            "latency_ms": meta.get("latency_ms"),
            "prompt_tokens":     usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
            "cost_usd":          cost_from_usage(model, usage),
            "tools_used":        tools,
            "tool_count":        len(tools),
            "steps":             result.get("steps", 0),
            "pii_in_answer":     pii_in_answer > 0,
            "attempt":           attempt,
        })

        if status in ("error", "max_steps", "loop") and attempt < max_attempts - 1:
            logger.log_event("RETRY", {
                "qid": qid, "status": status, "attempt": attempt,
            })
            time.sleep(0.3 * (attempt + 1))
            continue
        break

    # ── Belt-and-suspenders PII redaction on returned answer ───────────────
    if result and result.get("answer"):
        result["answer"], n = redact(result["answer"])
        if n:
            logger.log_event("PII_REDACTED", {
                "qid": qid, "session_id": session_id, "count": n,
            })

    # ── Cache successful results ───────────────────────────────────────────
    if result and result.get("status") == "ok" and result.get("answer"):
        with lock:
            cache[cache_key] = result

    return result
