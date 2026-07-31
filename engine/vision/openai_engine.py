"""OpenAI vision adapter (gpt-5-nano / gpt-5-mini).

Live path. This class is now a THIN BRIDGE: it owns the pipeline-facing contract
(VisionResponse, the type the governor, cache and funnel harnesses speak) and
delegates every byte of transport to engine/escalation. That layer supplies the
things a hand-rolled urllib call did not have — typed error categories, bounded
retries with Retry-After, timeout classification, token-usage normalisation,
measured-versus-estimated cost separation, raw-response hashing and a PHI-safe
audit record — and supplies them identically to every provider.

Two gates must BOTH be open before a call happens, and both fail loudly at
construction rather than degrading into a pipeline that quietly stops calling the
model it claims to call:

  1. OPENAI_API_KEY is set
  2. the adapter is enabled (configs/multimodal_providers.yaml or
     CLAIMROUTE_MULTIMODAL_ENABLED=1) — disabled is the default

Zero-retention and crops-only are enforced upstream: engine/escalate.py checks
policy, engine/cropper.py physically bounds what can be sent, and the escalation
client refuses any request whose crop provenance cannot be proven.
"""
from __future__ import annotations

import os

from engine.escalation.client import MultimodalClient, build_request
from engine.vision.base import VisionEngine, VisionResponse

PROVIDER = "openai"
ENABLE_HINT = ("set CLAIMROUTE_MULTIMODAL_ENABLED=1 (or enabled: true in "
               "configs/multimodal_providers.yaml) to allow paid calls")


class OpenAIVisionEngine(VisionEngine):
    key_env = "OPENAI_API_KEY"
    provider = PROVIDER

    def __init__(self, model: str = "gpt-5-nano", *, client: MultimodalClient | None = None,
                 opener=None):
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
        """One crop in, one candidate out. Never raises on a bad model answer —
        every failure is encoded in VisionResponse.parse_error."""
        request = build_request(crop, field_name, source_page_px=page_px,
                                region_px=region_px, doc_id=doc_id, page_id=tier,
                                synthetic=synthetic)
        result = self._client.read_field(request)
        resp = result.to_vision_response()
        resp.model = self.model
        return resp


def _client_for(provider: str, model: str, opener=None) -> MultimodalClient:
    """Build a client pinned to one provider entry, overriding only the model.

    The provider is constructed from tracked config so endpoint, key variable,
    output cap and price row all come from one reviewable place; `opener` is the
    injection point that lets the whole bridge be tested without a socket.
    """
    from engine.escalation.client import load_config
    from engine.escalation.providers import build_provider

    config = load_config()
    spec = dict((config.get("providers") or {}).get(provider) or {})
    if not spec:
        raise RuntimeError(
            f"provider {provider!r} is not configured in configs/multimodal_providers.yaml")
    spec["model"] = model
    spec.setdefault("price_row", model)
    spec["price_row"] = model
    adapter = build_provider(provider, spec)
    if opener is not None:
        adapter._opener = opener
    return MultimodalClient(config=config, provider=adapter)
