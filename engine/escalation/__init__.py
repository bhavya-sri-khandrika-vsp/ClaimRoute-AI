"""Multimodal escalation TRANSPORT — provider-independent Tier-2 calling.

STATUS: integrated as the transport layer beneath engine/vision. The pipeline
still speaks engine/vision.VisionResponse and still routes through
engine/escalate.py; this package replaces the hand-rolled HTTP calls that used to
live in each vision adapter. See docs/development/multimodal_adapter_status.md.

WHAT THIS PACKAGE DOES AND DOES NOT OWN

    owns:     transport, typed errors, bounded retries, timeouts, the request
              gate, token-usage normalisation, measured-vs-estimated cost,
              raw-response hashing, PHI-safe audit records, response caching
    does not: the wire schema or the grounding rules. Those are canonical in
              engine/vision/base.py::PROMPT and engine/grounding.py::check, and
              are imported here rather than restated, so the two escalation
              paths cannot drift into disagreeing about what a valid answer is.
    never:    healthcare validation. An answer is a CANDIDATE; engine/validators
              runs on governor re-entry, in engine/escalate.py.

DISABLED BY DEFAULT: configs/multimodal_providers.yaml ships `enabled: false`, so
importing or constructing a client cannot produce a network call.

Layout:
    errors.py      typed failure categories + retryability
    contract.py    request/result types, strict schema parse, usage, cost
    cache.py       response cache keyed by provider/model/schema/field/crop
    providers/     transport adapters (OpenAI, Gemini) + deterministic fakes
    client.py      policy gate, bounded retries, hashing, safe audit record
"""
from __future__ import annotations

from engine.escalation.cache import CachedResponse, CacheKey, ResponseCache
from engine.escalation.client import (MultimodalClient, build_request, load_config,
                                      region_px_for, request_from_page)
from engine.escalation.contract import (SCHEMA_VERSION, CostBreakdown, CropImage,
                                        MultimodalRequest, MultimodalResult,
                                        ParsedAnswer, UsageMetadata, ground_answer,
                                        parse_answer, reject_code)
from engine.escalation.errors import (RETRYABLE, ErrorCategory, MultimodalError,
                                      category_for_status)
from engine.escalation.providers import MultimodalProvider, ProviderCall, build_provider

__all__ = [
    "MultimodalClient", "MultimodalProvider", "ProviderCall",
    "MultimodalRequest", "MultimodalResult", "CropImage", "ParsedAnswer",
    "UsageMetadata", "CostBreakdown", "SCHEMA_VERSION",
    "ResponseCache", "CacheKey", "CachedResponse",
    "ErrorCategory", "MultimodalError", "RETRYABLE", "category_for_status",
    "parse_answer", "ground_answer", "reject_code",
    "build_request", "request_from_page", "region_px_for", "build_provider",
    "load_config",
]
