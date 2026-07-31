"""Provider interface — transport only.

A provider's entire job is: take a MultimodalRequest, perform one call, and come
back with the raw body text plus normalised usage. It does NOT parse the answer,
ground it, price it, retry it, or decide policy. Keeping providers this thin is
what makes "model-agnostic" a structural property instead of a claim: a second
adapter cannot introduce a second opinion about what a valid answer is, because
it never sees that question.

Failures are raised as MultimodalError with a category. A provider must not
return a sentinel or swallow an error — the client needs the category to decide
retryability.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional

from engine.escalation.contract import MultimodalRequest, UsageMetadata
from engine.vision.base import PROMPT


@dataclass
class ProviderCall:
    """One completed round trip.

    `raw_text` is transient: the client hashes it, parses it, and drops it. It is
    never persisted, logged, or placed in an audit record.
    """
    raw_text: str
    usage: UsageMetadata = field(default_factory=UsageMetadata)
    latency_ms: float = 0.0
    http_status: Optional[int] = None

    def __repr__(self) -> str:                  # keep bodies out of tracebacks
        return (f"ProviderCall(chars={len(self.raw_text)}, "
                f"status={self.http_status}, latency_ms={self.latency_ms:.1f})")


class MultimodalProvider(ABC):
    """Transport adapter. Subclass + a price row in configs/prices.yaml is the
    entire cost of adding a provider."""

    name: str = "base"
    model: str = ""
    price_row: str = ""

    @abstractmethod
    def invoke(self, request: MultimodalRequest, *, timeout_s: float) -> ProviderCall:
        """One call. Raises MultimodalError (categorised) on any failure."""

    def estimate_text_tokens(self, request: MultimodalRequest) -> int:
        """Coarse prompt-size estimate used ONLY when a provider reports no usage.

        Text tokens only. Image tokens are not estimated here and are never
        invented — see CostBreakdown, where such an estimate is marked a lower
        bound rather than presented as the cost.
        """
        return max(1, len(build_prompt(request)) // 4)


def build_prompt(request: MultimodalRequest) -> str:
    """The strict, field-scoped instruction. One box, one value, no prose.

    The template is engine/vision/base.py::PROMPT — imported, not restated. A
    provider that asked a different question would receive answers the shared
    grounding check was never designed to read, and the response cache would
    serve answers produced under instructions that no longer exist.
    """
    return PROMPT.format(field_name=request.field_name,
                         expectation=request.expectation or "a short printed value")
