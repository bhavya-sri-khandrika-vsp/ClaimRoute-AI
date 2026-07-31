"""Gemini transport adapter: envelope, auth, blocking, usage normalisation.

The second provider exists to keep "model-agnostic" structural. These tests
cover only what DIFFERS from the OpenAI adapter — envelope shape, auth header
and usage field names — because everything else is decided above the provider
and is already covered once.

The HTTP opener is injected in every test, so nothing here touches the network.
"""
import io
import json
import urllib.error

import pytest
from PIL import Image

from engine.escalation.contract import CropImage, MultimodalRequest
from engine.escalation.errors import ErrorCategory, MultimodalError
from engine.escalation.providers import build_provider
from engine.escalation.providers.base import build_prompt
from engine.escalation.providers.gemini_provider import GeminiMultimodalProvider

KEY_ENV = "CLAIMROUTE_TEST_FAKE_GEMINI_KEY"


def _request(field_name="billing_provider_npi"):
    crop = CropImage.from_pil(Image.new("RGB", (90, 32), "white"),
                              source_page_px=(1700, 2200), region_px=(90, 32))
    return MultimodalRequest(field_name, crop, expectation="a 10-digit NPI number",
                             doc_id="synthetic-doc")


class _Response:
    def __init__(self, body, status=200):
        self._body = json.dumps(body).encode()
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _envelope(content, usage=None, finish="STOP"):
    return {"candidates": [{"content": {"parts": [{"text": content}]},
                            "finishReason": finish}],
            "usageMetadata": usage or {}}


def _opener_returning(body, capture=None):
    def opener(request, timeout=None):
        if capture is not None:
            capture.append({"request": request, "timeout": timeout})
        return _Response(body)
    return opener


def _provider(opener, monkeypatch, *, key="test-key-not-real"):
    if key is not None:
        monkeypatch.setenv(KEY_ENV, key)
    else:
        monkeypatch.delenv(KEY_ENV, raising=False)
    return GeminiMultimodalProvider(model="gemini-2.5-flash-lite", api_key_env=KEY_ENV,
                                    price_row="gemini-2.5-flash-lite", opener=opener)


# ------------------------------------------------------------------- config

def test_build_provider_constructs_the_gemini_adapter():
    provider = build_provider("gemini", {"kind": "gemini_generate_content",
                                         "model": "gemini-2.5-flash-lite",
                                         "api_key_env": "GEMINI_API_KEY",
                                         "price_row": "gemini-2.5-flash-lite"})
    assert isinstance(provider, GeminiMultimodalProvider)
    assert provider.name == "gemini" and provider.price_row == "gemini-2.5-flash-lite"


def test_missing_api_key_is_a_configuration_error_before_any_call(monkeypatch):
    calls = []
    provider = _provider(_opener_returning(_envelope("{}"), calls), monkeypatch,
                         key=None)
    with pytest.raises(MultimodalError) as excinfo:
        provider.invoke(_request(), timeout_s=5)

    assert excinfo.value.category == ErrorCategory.CONFIGURATION_ERROR
    assert calls == []                       # no socket was opened


# ------------------------------------------------------------------ request

def test_request_uses_gemini_auth_and_inline_image(monkeypatch):
    calls = []
    provider = _provider(_opener_returning(_envelope('{"value":null,'
                                                     '"visible_text":"",'
                                                     '"confidence":0.0}'), calls),
                         monkeypatch)
    request = _request()
    provider.invoke(request, timeout_s=9)

    sent = json.loads(calls[0]["request"].data.decode())
    assert calls[0]["timeout"] == 9
    # Gemini authenticates with a header, not a bearer token.
    assert calls[0]["request"].get_header("X-goog-api-key") == "test-key-not-real"
    assert "Authorization" not in calls[0]["request"].headers
    parts = sent["contents"][0]["parts"]
    assert parts[0]["text"] == build_prompt(request)
    assert parts[1]["inline_data"]["data"] == request.crop.b64
    assert sent["generationConfig"]["responseMimeType"] == "application/json"


def test_both_providers_send_the_identical_prompt(monkeypatch):
    """One question, two transports. If these ever diverge, the shared grounding
    check and the response cache are both reading answers to a question that was
    never asked."""
    from engine.escalation.providers.openai_provider import OpenAIMultimodalProvider

    monkeypatch.setenv(KEY_ENV, "test-key-not-real")
    gemini_calls, openai_calls = [], []
    request = _request()

    GeminiMultimodalProvider(
        api_key_env=KEY_ENV,
        opener=_opener_returning(_envelope('{"value":null,"visible_text":"",'
                                           '"confidence":0.0}'), gemini_calls),
    ).invoke(request, timeout_s=5)
    OpenAIMultimodalProvider(
        api_key_env=KEY_ENV,
        opener=_opener_returning(
            {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]},
            openai_calls),
    ).invoke(request, timeout_s=5)

    gemini_prompt = json.loads(
        gemini_calls[0]["request"].data.decode())["contents"][0]["parts"][0]["text"]
    openai_prompt = json.loads(
        openai_calls[0]["request"].data.decode())["messages"][0]["content"][0]["text"]
    assert gemini_prompt == openai_prompt == build_prompt(request)


# ------------------------------------------------------------------- errors

def test_a_blocked_prompt_returns_content_blocked_not_a_parse_failure(monkeypatch):
    """Gemini blocks with HTTP 200 and no candidate. Reading that as a malformed
    envelope would retry a request the provider will never answer."""
    body = {"promptFeedback": {"blockReason": "SAFETY"}}
    provider = _provider(_opener_returning(body), monkeypatch)
    with pytest.raises(MultimodalError) as excinfo:
        provider.invoke(_request(), timeout_s=5)

    assert excinfo.value.category == ErrorCategory.CONTENT_BLOCKED
    assert excinfo.value.retryable is False


def test_a_blocked_candidate_is_content_blocked(monkeypatch):
    provider = _provider(_opener_returning(_envelope("{}", finish="SAFETY")),
                         monkeypatch)
    with pytest.raises(MultimodalError) as excinfo:
        provider.invoke(_request(), timeout_s=5)
    assert excinfo.value.category == ErrorCategory.CONTENT_BLOCKED


def test_a_malformed_envelope_is_invalid_response(monkeypatch):
    provider = _provider(_opener_returning({"candidates": [{}]}), monkeypatch)
    with pytest.raises(MultimodalError) as excinfo:
        provider.invoke(_request(), timeout_s=5)
    assert excinfo.value.category == ErrorCategory.INVALID_RESPONSE


@pytest.mark.parametrize("status,category", [
    (401, ErrorCategory.AUTHENTICATION_ERROR),
    (429, ErrorCategory.RATE_LIMIT),
    (503, ErrorCategory.PROVIDER_5XX),
])
def test_http_status_maps_to_a_typed_category(monkeypatch, status, category):
    error = urllib.error.HTTPError("https://example.invalid", status, "err", {},
                                   io.BytesIO(b"{}"))

    def opener(request, timeout=None):
        raise error

    provider = _provider(opener, monkeypatch)
    with pytest.raises(MultimodalError) as excinfo:
        provider.invoke(_request(), timeout_s=5)
    assert excinfo.value.category == category


def test_error_details_never_echo_the_provider_message(monkeypatch):
    """A provider's human-readable message can quote request content."""
    secret = "SMITH, JOHN"
    error = urllib.error.HTTPError(
        "https://example.invalid", 400, "err", {},
        io.BytesIO(json.dumps({"error": {"status": "INVALID_ARGUMENT",
                                         "message": f"could not read {secret}"}}).encode()))

    def opener(request, timeout=None):
        raise error

    provider = _provider(opener, monkeypatch)
    with pytest.raises(MultimodalError) as excinfo:
        provider.invoke(_request(), timeout_s=5)
    assert secret not in str(excinfo.value) and secret not in excinfo.value.detail


# -------------------------------------------------------------------- usage

def test_usage_is_normalised_including_reported_image_tokens(monkeypatch):
    """Gemini DOES break out image tokens, so they are read — not invented, and
    not back-computed from a tile formula when the provider stays silent."""
    usage = {"promptTokenCount": 812, "candidatesTokenCount": 19,
             "cachedContentTokenCount": 640, "thoughtsTokenCount": 7,
             "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 554},
                                     {"modality": "IMAGE", "tokenCount": 258}]}
    provider = _provider(_opener_returning(_envelope('{"value":null,'
                                                     '"visible_text":"",'
                                                     '"confidence":0.0}', usage)),
                         monkeypatch)
    call = provider.invoke(_request(), timeout_s=5)

    assert call.usage.input_tokens == 812 and call.usage.output_tokens == 19
    assert call.usage.cached_tokens == 640 and call.usage.reasoning_tokens == 7
    assert call.usage.image_tokens == 258


def test_absent_usage_stays_unknown_rather_than_zero(monkeypatch):
    provider = _provider(_opener_returning(_envelope('{"value":null,'
                                                     '"visible_text":"",'
                                                     '"confidence":0.0}')),
                         monkeypatch)
    call = provider.invoke(_request(), timeout_s=5)

    assert call.usage.input_tokens is None and call.usage.output_tokens is None
    assert call.usage.image_tokens is None
    assert call.usage.billable_known is False
