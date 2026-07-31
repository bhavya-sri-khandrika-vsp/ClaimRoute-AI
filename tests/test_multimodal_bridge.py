"""The bridge: engine/vision adapters delegating to engine/escalation transport.

This is the seam the integration created — the vision adapters used to hand-roll
their own urllib calls, and now own only the pipeline-facing contract. The HTTP
opener is injected in every test, so nothing here touches the network and no API
key is ever real.

No test reads organiser, development, or holdout data.
"""
import io
import json
import socket
import urllib.error

import pytest
from PIL import Image

from engine.escalation.errors import ErrorCategory
from engine.vision.base import VisionResponse, get_vision_engine
from engine.vision.gemini_engine import GeminiVisionEngine
from engine.vision.openai_engine import OpenAIVisionEngine

SYNTHETIC_NPI = "1393521955"
ENABLE_ENV = "CLAIMROUTE_MULTIMODAL_ENABLED"


def _crop():
    return Image.new("RGB", (220, 60), "white")


def _answer(value=SYNTHETIC_NPI, visible_text=None):
    return json.dumps({"value": value,
                       "visible_text": value if visible_text is None else visible_text,
                       "confidence": 0.94, "reason": "single value visible in crop"})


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


def _openai_envelope(content, usage=None):
    return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "usage": usage or {"prompt_tokens": 800, "completion_tokens": 20}}


def _gemini_envelope(content, usage=None):
    return {"candidates": [{"content": {"parts": [{"text": content}]},
                            "finishReason": "STOP"}],
            "usageMetadata": usage or {"promptTokenCount": 800,
                                       "candidatesTokenCount": 20}}


def _opener(body, capture=None):
    def opener(request, timeout=None):
        if capture is not None:
            capture.append({"request": request, "timeout": timeout})
        return _Response(body)
    return opener


def _enabled(monkeypatch, *, openai_key="test-key-not-real", gemini_key=None):
    monkeypatch.setenv(ENABLE_ENV, "1")
    if openai_key:
        monkeypatch.setenv("OPENAI_API_KEY", openai_key)
    if gemini_key:
        monkeypatch.setenv("GEMINI_API_KEY", gemini_key)


# ------------------------------------------------------------ both gates hold

def test_missing_api_key_fails_loudly_at_construction(monkeypatch):
    monkeypatch.setenv(ENABLE_ENV, "1")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY not set"):
        OpenAIVisionEngine("gpt-5-nano")


def test_disabled_adapter_refuses_to_construct_a_live_engine(monkeypatch):
    """Disabled by default is enforced on the LIVE path too: a key alone is not
    enough, and the refusal is loud rather than a silent no-op."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    monkeypatch.delenv(ENABLE_ENV, raising=False)
    with pytest.raises(RuntimeError, match="disabled"):
        OpenAIVisionEngine("gpt-5-nano")


def test_gemini_requires_its_own_key(monkeypatch):
    monkeypatch.setenv(ENABLE_ENV, "1")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY not set"):
        GeminiVisionEngine("gemini-2.5-flash-lite")


# ------------------------------------------------------------- the round trip

def test_openai_engine_returns_a_grounded_vision_response(monkeypatch):
    _enabled(monkeypatch)
    engine = OpenAIVisionEngine("gpt-5-nano",
                                opener=_opener(_openai_envelope(_answer())))
    resp = engine.read_field(_crop(), "billing_provider_npi",
                             doc_id="synthetic-doc", page_px=(1700, 2200),
                             region_px=(220, 60))

    assert isinstance(resp, VisionResponse)
    assert resp.ok is True and resp.value == SYNTHETIC_NPI
    assert resp.visible_text == SYNTHETIC_NPI and resp.rejects == []
    assert resp.model == "gpt-5-nano"
    # Usage and cost arrive through the shared transport layer.
    assert resp.input_tokens == 800 and resp.output_tokens == 20
    assert resp.cost_usd > 0


def test_gemini_engine_returns_the_same_shape(monkeypatch):
    """Model-agnostic, structurally: two transports, one response type."""
    _enabled(monkeypatch, gemini_key="test-key-not-real")
    engine = GeminiVisionEngine("gemini-2.5-flash-lite",
                                opener=_opener(_gemini_envelope(_answer())))
    resp = engine.read_field(_crop(), "billing_provider_npi",
                             doc_id="synthetic-doc", page_px=(1700, 2200),
                             region_px=(220, 60))

    assert resp.ok is True and resp.value == SYNTHETIC_NPI
    assert resp.model == "gemini-2.5-flash-lite"


def test_hallucination_is_rejected_through_the_bridge(monkeypatch):
    """The end-to-end proof that grounding still runs on the live path: a clean,
    correctly shaped NPI that the model's own transcription does not support."""
    _enabled(monkeypatch)
    body = _answer(SYNTHETIC_NPI, visible_text="1393521900")
    engine = OpenAIVisionEngine("gpt-5-nano", opener=_opener(_openai_envelope(body)))
    resp = engine.read_field(_crop(), "billing_provider_npi",
                             page_px=(1700, 2200), region_px=(220, 60))

    assert resp.rejects and any("ungrounded" in r for r in resp.rejects)


def test_a_transport_failure_never_raises_into_the_pipeline(monkeypatch):
    """VisionEngine.read_field's contract: encode the failure, do not raise."""
    _enabled(monkeypatch)

    def boom(request, timeout=None):
        raise urllib.error.URLError(socket.gaierror("no such host"))

    engine = OpenAIVisionEngine("gpt-5-nano", opener=boom)
    resp = engine.read_field(_crop(), "billing_provider_npi",
                             page_px=(1700, 2200), region_px=(220, 60))

    assert resp.ok is False and resp.value is None
    assert ErrorCategory.NETWORK_ERROR.value in resp.parse_error


def test_a_full_page_is_refused_before_any_call(monkeypatch):
    _enabled(monkeypatch)
    calls = []
    engine = OpenAIVisionEngine("gpt-5-nano",
                                opener=_opener(_openai_envelope(_answer()), calls))
    # The "crop" is the whole page: provenance proves it, and the gate refuses.
    resp = engine.read_field(Image.new("RGB", (1700, 2200), "white"),
                             "billing_provider_npi",
                             page_px=(1700, 2200), region_px=(1700, 2200))

    assert calls == []                       # no socket was ever reached for
    assert resp.ok is False
    assert ErrorCategory.UNSUPPORTED_IMAGE.value in resp.parse_error


def test_unprovable_provenance_is_refused(monkeypatch):
    """A crop that cannot be SHOWN to be a crop is refused, not assumed benign."""
    _enabled(monkeypatch)
    calls = []
    engine = OpenAIVisionEngine("gpt-5-nano",
                                opener=_opener(_openai_envelope(_answer()), calls))
    resp = engine.read_field(_crop(), "billing_provider_npi")   # no page_px

    assert calls == [] and resp.ok is False


def test_registry_routes_model_names_to_the_bridged_engines(monkeypatch):
    _enabled(monkeypatch, gemini_key="test-key-not-real")
    import engine.vision.base as base
    monkeypatch.setattr(base, "_REGISTRY", {})

    assert isinstance(get_vision_engine("gpt-5-nano"), OpenAIVisionEngine)
    assert isinstance(get_vision_engine("gemini-2.5-flash-lite"), GeminiVisionEngine)


# ------------------------------------------------------ rung-level integration

def test_escalate_passes_page_provenance_so_crop_only_is_provable():
    """engine/escalate.py must hand the transport layer enough to PROVE the image
    is a field crop; without it every live call would be refused by the gate."""
    import inspect

    import engine.escalate as escalation

    source = inspect.getsource(escalation.escalate_field)
    assert "page_px=" in source and "region_px=" in source


def test_rung_cache_key_is_retired_by_a_schema_change():
    import engine.escalate as escalation
    from engine.escalation.contract import SCHEMA_VERSION

    key = escalation.cache_key("gpt-5-nano", "billing_provider_npi", "abc123")
    assert SCHEMA_VERSION in key
    assert key != f"gpt-5-nano|billing_provider_npi|abc123"


def test_offline_oracle_still_answers_the_canonical_schema():
    """The deterministic test double is unaffected by the transport unification —
    it never leaves the process, so it has no transport to share."""
    from engine.vision.offline_engine import OfflineOracleEngine

    resp = OfflineOracleEngine().read_field(
        _crop(), "billing_provider_npi", doc_id="cms1500_42_0000", tier="clean",
        page_px=(1700, 2200), region_px=(220, 60))
    assert isinstance(resp, VisionResponse)
    assert resp.model.startswith("offline-oracle")
