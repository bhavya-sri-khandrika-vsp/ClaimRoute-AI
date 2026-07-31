"""Gemini vision adapter (gemini-2.5-flash-lite / gemini-3.1-flash-lite).

Second provider, same interface — that is the point. Model-agnostic
orchestration is demonstrated by two adapters differing only in which transport
entry they select, with zero pipeline changes between them.

Like the OpenAI adapter this is a thin bridge over engine/escalation; see
openai_engine.py for why transport lives there. Requires GEMINI_API_KEY and an
enabled adapter, and fails loudly at construction when either is missing.
"""
from __future__ import annotations

import os

from engine.escalation.client import MultimodalClient, build_request
from engine.vision.base import VisionEngine, VisionResponse
from engine.vision.openai_engine import ENABLE_HINT, _client_for

PROVIDER = "gemini"


class GeminiVisionEngine(VisionEngine):
    key_env = "GEMINI_API_KEY"
    provider = PROVIDER

    def __init__(self, model: str = "gemini-2.5-flash-lite", *,
                 client: MultimodalClient | None = None, opener=None):
        self.name = model
        self.model = model

        if client is not None:
            self._client = client
        else:
            if not os.environ.get(self.key_env):
                raise RuntimeError(
                    f"{self.key_env} not set — cannot run vision engine {model!r}. "
                    "Use the offline-oracle adapter for boundary testing, and label "
                    "its numbers as projected.")
            self._client = _client_for(self.provider, model, opener)
            if not self._client.enabled:
                raise RuntimeError(
                    f"multimodal adapter is disabled — refusing to run {model!r}. "
                    f"{ENABLE_HINT}.")

    def read_field(self, crop, field_name: str, *, doc_id: str = "",
                   tier: str = "clean", crop_hash: str = "",
                   page_px=None, region_px=None, synthetic: bool = True,
                   **kw) -> VisionResponse:
        request = build_request(crop, field_name, source_page_px=page_px,
                                region_px=region_px, doc_id=doc_id, page_id=tier,
                                synthetic=synthetic)
        result = self._client.read_field(request)
        resp = result.to_vision_response()
        resp.model = self.model
        return resp
