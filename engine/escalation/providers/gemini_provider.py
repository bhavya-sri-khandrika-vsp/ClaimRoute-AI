"""Gemini generateContent provider — transport only.

The second adapter exists to keep "model-agnostic" structural rather than
asserted: it differs from the OpenAI adapter in URL, auth header, payload shape
and usage field names, and in NOTHING else. Prompt, schema, parsing, grounding,
retry policy, costing and audit are all decided above it, so adding this provider
cannot introduce a second opinion about what a valid answer is.

The API key is read from the environment named in configs/multimodal_providers.yaml
at call time, never stored beyond the call, never logged, never placed in an
error detail. A missing key is a CONFIGURATION_ERROR raised before any socket is
opened.
"""
from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.request

from engine.escalation.contract import MultimodalRequest, UsageMetadata
from engine.escalation.errors import ErrorCategory, MultimodalError, category_for_status
from engine.escalation.providers.base import (MultimodalProvider, ProviderCall,
                                              build_prompt)

DEFAULT_ENDPOINT = ("https://generativelanguage.googleapis.com/v1beta/models/"
                    "{model}:generateContent")

# Matched against machine-readable status/reason fields only — never against the
# human message, which can quote request content.
_BLOCKED_REASONS = ("safety", "blocklist", "prohibited_content", "spii")


class GeminiMultimodalProvider(MultimodalProvider):
    name = "gemini"

    def __init__(self, *, model: str = "gemini-2.5-flash-lite",
                 endpoint: str = DEFAULT_ENDPOINT,
                 api_key_env: str = "GEMINI_API_KEY",
                 max_output_tokens: int = 200,
                 price_row: str = "", opener=None):
        self.model = model
        self.endpoint = endpoint
        self.api_key_env = api_key_env
        self.max_output_tokens = max_output_tokens
        self.price_row = price_row or model
        self._opener = opener or urllib.request.urlopen

    def _api_key(self) -> str:
        key = os.environ.get(self.api_key_env)
        if not key:
            raise MultimodalError(
                ErrorCategory.CONFIGURATION_ERROR,
                f"{self.api_key_env} is not set; refusing to call {self.model!r}")
        return key

    def invoke(self, request: MultimodalRequest, *, timeout_s: float) -> ProviderCall:
        key = self._api_key()
        payload = {
            "contents": [{"parts": [
                {"text": build_prompt(request)},
                {"inline_data": {"mime_type": "image/png",
                                 "data": request.crop.b64}},
            ]}],
            "generationConfig": {"responseMimeType": "application/json",
                                 "maxOutputTokens": self.max_output_tokens},
        }
        req = urllib.request.Request(
            self.endpoint.format(model=self.model),
            data=json.dumps(payload).encode(),
            headers={"x-goog-api-key": key, "Content-Type": "application/json"})

        t0 = time.perf_counter()
        try:
            with self._opener(req, timeout=timeout_s) as r:
                status = getattr(r, "status", 200)
                body_bytes = r.read()
        except urllib.error.HTTPError as e:
            raise self._http_error(e) from None
        except (socket.timeout, TimeoutError):
            raise MultimodalError(ErrorCategory.TIMEOUT,
                                  f"no response within {timeout_s}s") from None
        except urllib.error.URLError as e:
            if isinstance(getattr(e, "reason", None), (socket.timeout, TimeoutError)):
                raise MultimodalError(ErrorCategory.TIMEOUT,
                                      f"no response within {timeout_s}s") from None
            raise MultimodalError(ErrorCategory.NETWORK_ERROR,
                                  f"{type(e).__name__}") from None
        except Exception as e:
            raise MultimodalError(ErrorCategory.UNKNOWN_PROVIDER_ERROR,
                                  f"{type(e).__name__}") from None

        latency_ms = (time.perf_counter() - t0) * 1000

        try:
            body = json.loads(body_bytes.decode())
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise MultimodalError(ErrorCategory.INVALID_RESPONSE,
                                  "response body was not JSON",
                                  status_code=status) from None

        # A blocked prompt returns 200 with no candidate, so this is checked
        # before the envelope is treated as malformed.
        feedback = (body.get("promptFeedback") or {}).get("blockReason", "")
        if str(feedback).lower() in _BLOCKED_REASONS or (
                feedback and not body.get("candidates")):
            raise MultimodalError(ErrorCategory.CONTENT_BLOCKED,
                                  "provider blocked the prompt", status_code=status)

        candidate = (body.get("candidates") or [{}])[0]
        if str(candidate.get("finishReason", "")).lower() in _BLOCKED_REASONS:
            raise MultimodalError(ErrorCategory.CONTENT_BLOCKED,
                                  "provider blocked the response", status_code=status)

        try:
            text = candidate["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError):
            raise MultimodalError(
                ErrorCategory.INVALID_RESPONSE,
                "response envelope missing candidates[0].content.parts[0].text",
                status_code=status) from None

        return ProviderCall(raw_text=text or "",
                            usage=self._usage(body.get("usageMetadata") or {}),
                            latency_ms=latency_ms, http_status=status)

    def _http_error(self, e: urllib.error.HTTPError) -> MultimodalError:
        status = int(getattr(e, "code", 0) or 0)
        try:
            detail = json.loads(e.read().decode()).get("error") or {}
            code = str(detail.get("status") or "").lower()
        except Exception:
            code = ""

        if status == 400 and any(m in code for m in _BLOCKED_REASONS):
            return MultimodalError(ErrorCategory.CONTENT_BLOCKED,
                                   "provider blocked the request", status_code=status)
        if status == 400 and "image" in code:
            return MultimodalError(ErrorCategory.UNSUPPORTED_IMAGE,
                                   "provider rejected the image", status_code=status)

        retry_after = None
        try:
            raw_ra = (e.headers or {}).get("Retry-After")
            retry_after = float(raw_ra) if raw_ra else None
        except (TypeError, ValueError):
            retry_after = None
        return MultimodalError(category_for_status(status), f"HTTP {status}",
                               status_code=status, retry_after_s=retry_after)

    @staticmethod
    def _usage(usage: dict) -> UsageMetadata:
        """Normalise Gemini usage into the shared shape.

        Gemini reports a per-modality breakdown, so image tokens are read when
        the provider actually supplies them and left unknown otherwise — never
        back-computed from a tile formula.
        """
        def _int(value):
            return int(value) if isinstance(value, (int, float)) and not isinstance(
                value, bool) else None

        image_tokens = None
        for entry in usage.get("promptTokensDetails") or []:
            if str(entry.get("modality", "")).upper() == "IMAGE":
                image_tokens = _int(entry.get("tokenCount"))
        return UsageMetadata(
            input_tokens=_int(usage.get("promptTokenCount")),
            output_tokens=_int(usage.get("candidatesTokenCount")),
            image_tokens=image_tokens,
            cached_tokens=_int(usage.get("cachedContentTokenCount")),
            reasoning_tokens=_int(usage.get("thoughtsTokenCount")),
        )
