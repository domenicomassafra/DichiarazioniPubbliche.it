"""CLIProxyAPI model client for the DP-638 daily machine.

Owner decision, 4 December 2026: extraction uses CLIProxyAPI on the MiniPC.
The route must stay on the loopback gateway: no metered provider, no other host.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

DEFAULT_BASE_URL = "http://127.0.0.1:8317/v1"
BASE_URL_ENV = "DICHIARAZIONI_PUBBLICHE_MODEL_BASE_URL"
MODEL_ENV = "DICHIARAZIONI_PUBBLICHE_MODEL_ID"
API_KEY_ENV = "DICHIARAZIONI_PUBBLICHE_MODEL_API_KEY"
FALLBACK_KEY_ENV = "CLIPROXYAPI_KEY_SERVIZI"
DEFAULT_MODEL = "opencode-go/deepseek-v4.1-flash"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_RESPONSE_BYTES = 2_000_000


class ModelRouteError(RuntimeError):
    """A route that the owner decision does not allow."""


@dataclass(frozen=True)
class ModelReply:
    text: str
    model_id: str
    usage: dict = field(default_factory=dict)
    receipt_id: str | None = None


def route_from_environment() -> tuple[str, str, str]:
    base_url = os.environ.get(BASE_URL_ENV) or DEFAULT_BASE_URL
    model = os.environ.get(MODEL_ENV) or DEFAULT_MODEL
    api_key = os.environ.get(API_KEY_ENV) or os.environ.get(FALLBACK_KEY_ENV) or ""
    if model != DEFAULT_MODEL:
        raise ModelRouteError("DP638_MODEL_ID_NOT_AUTHORIZED")
    require_loopback(base_url)
    return base_url, model, api_key


def require_loopback(base_url: str) -> str:
    parsed = urlsplit(base_url)
    if (
        parsed.scheme != "http" or parsed.hostname not in LOOPBACK_HOSTS
        or parsed.username or parsed.password or parsed.query
    ):
        raise ModelRouteError("DP638_MODEL_ROUTE_NOT_LOOPBACK")
    return base_url.rstrip("/")


def http_reason(error: urllib.error.HTTPError) -> str:
    """HTTP status plus the gateway's own error code, never its free text."""
    try:
        code = json.loads(error.read(MAX_RESPONSE_BYTES))["error"]["code"]
    except (OSError, ValueError, KeyError, TypeError):
        code = None
    known = isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", code)
    return f"HTTP_{error.code}" + (f":{code}" if known else "")


def returned_matches(requested: str, returned: object) -> bool:
    """The gateway answers with the upstream id, without the provider prefix."""
    if not isinstance(returned, str) or not returned:
        return False
    return returned == requested or requested.endswith("/" + returned)


@dataclass(frozen=True)
class CliProxyModelClient:
    """OpenAI-compatible client pinned to one loopback gateway."""

    base_url: str
    api_key: str
    timeout_seconds: float = 180.0
    store: Any = None

    def __post_init__(self) -> None:
        require_loopback(self.base_url)
        if not isinstance(self.api_key, str) or not self.api_key.strip():
            raise ModelRouteError("DP638_MODEL_API_KEY_MISSING")

    def complete(
        self, model: str, messages: list[dict[str, str]], *,
        operation: str, max_tokens: int,
    ) -> ModelReply:
        if not isinstance(operation, str) or not operation.strip():
            raise ModelRouteError("DP638_MODEL_OPERATION_REQUIRED")
        if model != DEFAULT_MODEL:
            raise ModelRouteError("DP638_MODEL_ID_NOT_AUTHORIZED")
        body = json.dumps({
            "model": model, "messages": messages,
            "temperature": 0, "max_tokens": int(max_tokens),
        }).encode()
        request = urllib.request.Request(
            self.base_url + "/chat/completions", data=body,
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read(MAX_RESPONSE_BYTES)
        except urllib.error.HTTPError as error:
            raise ModelRouteError(f"DP638_MODEL_CALL_FAILED:{http_reason(error)}") from None
        except (urllib.error.URLError, TimeoutError) as error:
            raise ModelRouteError(f"DP638_MODEL_CALL_FAILED:{type(error).__name__}") from None
        payload = json.loads(raw)
        choices = payload.get("choices") if isinstance(payload, dict) else None
        text = choices[0].get("message", {}).get("content") if isinstance(choices, list) and choices else None
        if not isinstance(text, str) or not text.strip():
            raise ModelRouteError("DP638_MODEL_RESPONSE_EMPTY")
        returned = payload.get("model")
        if not returned_matches(model, returned):
            raise ModelRouteError("DP638_MODEL_ROUTE_MISMATCH")
        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        receipt_id = None
        if self.store is not None:
            receipt_id = self._record_receipt(operation, model, dict(usage), messages)
        return ModelReply(
            text=text,
            model_id=returned,
            usage=dict(usage),
            receipt_id=receipt_id,
        )

    def _record_receipt(
        self, operation: str, model: str, usage: dict, messages: list[dict[str, str]],
    ) -> str:
        """Provenance only: one idempotent row per identical request."""
        material = json.dumps([model, operation, messages], sort_keys=True, ensure_ascii=False)
        receipt_id = "provider-receipt:dp638:" + hashlib.sha256(material.encode()).hexdigest()[:32]
        self.store.run(
            """
            INSERT INTO provider_receipt (
                id, provider_id, model_id, operation, started_at, completed_at,
                total_tokens, request_count, billing_basis, status, receipt
            ) VALUES (
                :'id', 'cliproxyapi', :'model_id', :'operation', now(), now(),
                NULLIF(:'total_tokens','')::bigint, 1, 'ESTIMATED_ONLY', 'SUCCEEDED',
                :'receipt'::jsonb
            ) ON CONFLICT (id) DO NOTHING;
            """,
            id=receipt_id,
            model_id=model,
            operation=operation,
            total_tokens=str(usage.get("total_tokens") or ""),
            receipt=json.dumps({"usage": usage, "route": "loopback"}, ensure_ascii=False),
        )
        return receipt_id
