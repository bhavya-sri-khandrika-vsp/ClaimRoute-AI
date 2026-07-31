"""Provider-independent request/result contract for Tier-2 escalation.

Every provider speaks these types or it does not play. Transport lives in an
adapter; parsing, usage normalisation and costing live HERE, once, so a second
provider cannot quietly disagree with the first about what a valid answer is.

THE ANSWER IS A CANDIDATE, NEVER TRUTH. This module decides only whether a
response is well-formed and evidence-backed enough to compete. Healthcare
validation (NPI checksum, ICD/CPT dictionaries, cross-field arithmetic) is
deliberately NOT performed here — that is engine/validators/, applied by the
caller on governor re-entry.

CANONICAL RESPONSE SCHEMA (engine/vision/base.py::PROMPT, shared with the
existing Tier-2 rung — there is exactly one wire contract in this repository):

    {"value": "...", "visible_text": "...", "confidence": 0.97, "reason": "..."}

`visible_text` is an EVIDENCE CHANNEL, not a label. engine/grounding.py checks
that the reported value's characters actually occur in the model's own
transcription, which is this architecture's primary defence against a confident
hallucination. A boolean "visible" flag cannot support that check, so the
four-key schema is canonical and the boolean is derived from it.

Semantic grounding is NOT reimplemented here: it is delegated to
engine/grounding.py::check so both escalation paths reject on identical terms.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Optional

from engine.cropper import crop_png_bytes
from engine.grounding import check as ground_check
from engine.ocr.base import normalize_text
from engine.vision.base import VisionResponse

# The wire contract's version. It is part of the response-cache key, so changing
# the prompt or the schema retires cached answers instead of silently serving
# answers produced under different instructions.
SCHEMA_VERSION = "cms-field-v1"

REQUIRED_KEYS = frozenset({"value", "visible_text", "confidence"})
OPTIONAL_KEYS = frozenset({"reason"})       # carried, never used as evidence
UNKNOWN = "unknown"

_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def reject_code(reason: str) -> str:
    """The audit-safe form of a rejection reason.

    engine/grounding.py writes genuinely useful messages that quote the value and
    the transcription ("ungrounded: value 'X' not present in visible_text 'Y'").
    Those are fine in a traceback and unacceptable in a ledger row, so audit
    records carry only the leading category. Full reasons stay in-process on
    MultimodalResult.rejects.
    """
    return str(reason).split(":", 1)[0].strip()


# --------------------------------------------------------------- crop input

@dataclass(frozen=True)
class CropImage:
    """PNG bytes of ONE field crop, plus the provenance needed to prove it is a
    crop and not a page.

    `png_bytes` is payload: it is never logged, never placed in an audit record,
    and never included in a repr. Everything downstream identifies this image by
    `sha256` alone.
    """
    png_bytes: bytes
    width: int
    height: int
    sha256: str
    source_page_px: Optional[tuple] = None      # (page_w, page_h) when known
    # Size of the region actually taken FROM the page, before any upscaling.
    # engine/cropper.py enlarges small boxes so a model can see them, which would
    # otherwise make a tiny field look like a large share of the page.
    region_px: Optional[tuple] = None

    @classmethod
    def from_pil(cls, crop, *, source_page_px: Optional[tuple] = None,
                 region_px: Optional[tuple] = None) -> "CropImage":
        data = crop_png_bytes(crop)             # reuses the PHI-boundary encoder
        return cls(png_bytes=data, width=crop.width, height=crop.height,
                   sha256=hashlib.sha256(data).hexdigest(),
                   source_page_px=tuple(source_page_px) if source_page_px else None,
                   region_px=tuple(region_px) if region_px else None)

    def __repr__(self) -> str:                  # never leak pixels into a traceback
        return (f"CropImage(sha256={self.sha256[:16]}, {self.width}x{self.height}, "
                f"bytes={len(self.png_bytes)})")

    @property
    def b64(self) -> str:
        return base64.b64encode(self.png_bytes).decode("ascii")

    @property
    def page_fraction(self) -> Optional[float]:
        """Area share of the source page, or None when provenance is unrecorded.

        Measured on the region taken from the page, not on the encoded image:
        upscaling a small box must not be mistaken for capturing more of the page.
        """
        if not self.source_page_px:
            return None
        pw, ph = self.source_page_px
        if pw <= 0 or ph <= 0:
            return None
        rw, rh = self.region_px or (self.width, self.height)
        return (rw * rh) / float(pw * ph)

    def safe_dict(self) -> dict:
        return {"crop_sha256": self.sha256, "crop_px": [self.width, self.height],
                "crop_bytes": len(self.png_bytes),
                "region_px": list(self.region_px) if self.region_px else None,
                "source_page_px": list(self.source_page_px) if self.source_page_px
                else None,
                "page_fraction": (round(self.page_fraction, 6)
                                  if self.page_fraction is not None else None)}


@dataclass(frozen=True)
class MultimodalRequest:
    """One field, one crop, one question. Provider-independent by construction."""
    field_name: str
    crop: CropImage
    expectation: str = ""
    doc_id: str = ""
    page_id: str = ""
    synthetic: bool = True

    @property
    def request_id(self) -> str:
        """Deterministic: identical crop + field = identical id, so an audit trail
        can be correlated across runs without storing anything identifying."""
        return hashlib.sha256(
            f"{self.field_name}|{self.crop.sha256}".encode()).hexdigest()[:16]

    def safe_dict(self) -> dict:
        return {"request_id": self.request_id, "field_name": self.field_name,
                "doc_id": self.doc_id, "page_id": self.page_id,
                "synthetic_data": self.synthetic, **self.crop.safe_dict()}


# --------------------------------------------------------------- usage & cost

@dataclass
class UsageMetadata:
    """Normalised token counts. None means UNKNOWN and stays unknown.

    Providers report wildly different subsets. Defaulting a missing count to 0
    would silently understate spend and fabricate precision, so absent values are
    preserved as unknown all the way into the audit record. In particular:
    IMAGE TOKENS ARE NEVER INVENTED — no provider in scope reports them
    separately, so `image_tokens` stays None unless one actually does.
    """
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    image_tokens: Optional[int] = None
    cached_tokens: Optional[int] = None
    reasoning_tokens: Optional[int] = None

    @property
    def billable_known(self) -> bool:
        return self.input_tokens is not None and self.output_tokens is not None

    def to_dict(self) -> dict:
        return {k: (UNKNOWN if v is None else v) for k, v in {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "image_tokens": self.image_tokens,
            "cached_tokens": self.cached_tokens,
            "reasoning_tokens": self.reasoning_tokens,
        }.items()}


@dataclass
class CostBreakdown:
    """Measured and estimated spend, never blended into one number.

    `measured_usd` = provider-reported tokens priced from configs/prices.yaml. It
    is a LIST-PRICE COMPUTATION OVER REPORTED USAGE, not a billed invoice amount;
    the distinction is kept in `basis` so no report can quietly promote it.

    `estimated_usd` is used only when the provider reported no usage. It covers
    text tokens alone and excludes image tokens (which are unknown), so it is an
    explicit LOWER BOUND — flagged as such rather than padded with a guess.
    """
    basis: str = "unknown"      # measured_usage | estimated_usage | cache_hit | unknown
    measured_usd: Optional[float] = None
    estimated_usd: Optional[float] = None
    price_row: str = ""
    estimate_excludes_image_tokens: bool = False
    # What the answer cost when it was first bought. Only set on a cache hit,
    # where incremental spend is 0.0 but the money was still spent once.
    previously_measured_usd: Optional[float] = None

    def to_dict(self) -> dict:
        return {"basis": self.basis, "price_row": self.price_row,
                "measured_usd": self.measured_usd,
                "estimated_usd": self.estimated_usd,
                "previously_measured_usd": self.previously_measured_usd,
                "estimate_excludes_image_tokens": self.estimate_excludes_image_tokens,
                "estimate_is_lower_bound": self.estimate_excludes_image_tokens}


# --------------------------------------------------------------- answer

@dataclass
class ParsedAnswer:
    """A structurally valid, grounded candidate. Not yet healthcare-validated."""
    value: Optional[str]
    visible_text: str
    confidence: float
    reason: str = ""

    @property
    def visible(self) -> bool:
        """The boolean the three-key schema used to carry, derived rather than
        transmitted: a model that saw nothing has nothing to transcribe."""
        return bool(self.visible_text)

    def to_vision_response(self, model: str = "") -> VisionResponse:
        """The pipeline-facing type. engine/vision.VisionResponse is the contract
        the governor, the cache and the funnel harnesses already speak."""
        return VisionResponse(self.value, self.visible_text, self.confidence,
                              reason=self.reason, model=model)

    def safe_dict(self) -> dict:
        """Audit-safe: reports THAT a value exists and how long it is, never what
        it says. Extracted values are PHI-adjacent and never leave the process,
        and `reason` is model-authored prose that can quote the value, so only
        its length is recorded."""
        return {"has_value": self.value is not None,
                "value_chars": len(self.value or ""),
                "visible": self.visible,
                "visible_text_chars": len(self.visible_text),
                "reason_chars": len(self.reason),
                "confidence": self.confidence}


@dataclass
class MultimodalResult:
    """The single return type of the adapter. Success and every failure mode."""
    request_id: str
    provider: str = ""
    model: str = ""
    field_name: str = ""
    answer: Optional[ParsedAnswer] = None
    rejects: list = field(default_factory=list)
    error: Optional[str] = None                  # ErrorCategory value
    error_detail: str = ""
    usage: UsageMetadata = field(default_factory=UsageMetadata)
    cost: CostBreakdown = field(default_factory=CostBreakdown)
    latency_ms: float = 0.0                      # wall time across all attempts
    provider_latency_ms: list = field(default_factory=list)
    attempts: int = 0
    called_provider: bool = False
    cache_hit: bool = False
    raw_sha256: str = ""                         # hash of the raw body; body discarded
    audit: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """A usable candidate: no transport error, no rejection, an answer."""
        return self.error is None and not self.rejects and self.answer is not None

    def to_vision_response(self) -> VisionResponse:
        """Bridge to the pipeline-facing contract. A failed or rejected result
        becomes a VisionResponse carrying parse_error, which is exactly how
        engine/escalate.py already expects a bad answer to arrive."""
        if self.answer is None:
            # The CATEGORY leads: it is the machine-readable part a caller can
            # branch on, and dropping it would turn a typed failure back into an
            # opaque string the moment it crossed into the pipeline.
            if self.error is not None:
                detail = f"{self.error}: {self.error_detail}".rstrip(": ")
            else:
                detail = "; ".join(reject_code(r) for r in self.rejects) or "no answer"
            resp = VisionResponse(None, "", 0.0, model=self.model, parse_error=detail)
        else:
            resp = self.answer.to_vision_response(self.model)
        resp.input_tokens = self.usage.input_tokens or 0
        resp.output_tokens = self.usage.output_tokens or 0
        resp.cost_usd = self.cost.measured_usd or 0.0
        resp.latency_ms = self.latency_ms
        resp.cached = self.cache_hit
        resp.rejects = list(self.rejects)
        return resp


# --------------------------------------------------------------- parsing

def _strip_fence(text: str) -> str:
    m = _FENCE.match(text.strip())
    return m.group(1) if m else text.strip()


def parse_answer(raw: str) -> tuple[Optional[dict], list]:
    """Structural parse only. -> (payload, rejects).

    Strict on purpose. The body must BE a JSON object; a JSON object buried in
    commentary is rejected rather than fished out with a regex, because a model
    that explains itself has not followed the contract and its next answer cannot
    be trusted to be parseable either.
    """
    text = _strip_fence(raw or "")
    if not text:
        return None, ["empty response body"]

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        head = "prose or non-JSON body" if not text.lstrip().startswith(("{", "[")) \
            else "malformed JSON body"
        return None, [f"invalid JSON: {head}"]

    if not isinstance(payload, dict):
        return None, [f"expected a JSON object, got {type(payload).__name__}"]

    keys = set(payload)
    missing = REQUIRED_KEYS - keys
    if missing:
        return None, [f"missing required keys: {sorted(missing)}"]

    extra = keys - REQUIRED_KEYS - OPTIONAL_KEYS
    if extra:
        # More than the asked-for field came back. One crop, one field, one answer:
        # anything else means the model read neighbouring boxes.
        return None, [f"unexpected keys (multiple unrelated fields): {sorted(extra)}"]

    return payload, []


def ground_answer(payload: dict, field_name: str,
                  *, max_value_chars: int = 120) -> tuple[Optional[ParsedAnswer], list]:
    """Schema checks here, semantic grounding in engine/grounding.py.

    The split is deliberate. Primitive types and bounds are properties of the
    WIRE CONTRACT and belong to whoever owns the schema — this module. Whether an
    answer is evidence-backed is a property of the ARCHITECTURE and has exactly
    one implementation, shared with engine/escalate.py, so the two escalation
    paths can never drift into disagreeing about what counts as a hallucination.

    Schema layer (here):
      1. typed   - primitives match the schema's declared types
      2. bounded - confidence is a real probability
    Grounding layer (engine/grounding.py::check):
      3. grounded    - the value's characters occur in the model's own visible_text
      4. no-invention - one form box cannot hold a paragraph
      5. shaped      - the value looks like the field it claims to be
      6. blank rule  - an empty answer is legitimate only where policy allows it
    """
    rejects: list = []

    raw_value = payload.get("value")
    visible_text = payload.get("visible_text")
    confidence = payload.get("confidence")
    reason = payload.get("reason", "")

    # 1. Typed. bool is a subclass of int in Python, so `confidence` is checked
    #    explicitly rather than by duck-typing.
    if raw_value is not None and not isinstance(raw_value, str):
        rejects.append(f"'value' must be a string or null, got {type(raw_value).__name__}")
    if not isinstance(visible_text, str):
        rejects.append(
            f"'visible_text' must be a string, got {type(visible_text).__name__}")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        rejects.append(
            f"'confidence' must be a number, got {type(confidence).__name__}")
    if reason is not None and not isinstance(reason, str):
        rejects.append(f"'reason' must be a string, got {type(reason).__name__}")
    if rejects:
        return None, rejects

    # 2. Bounded. Clamping would hide a model that does not understand the scale.
    conf = float(confidence)
    if not 0.0 <= conf <= 1.0:
        rejects.append(f"confidence {conf} outside 0-1")
        return None, rejects

    # Normalise at the schema boundary (repo-wide rule: full-width punctuation
    # from a multilingual model head must never reach a validator).
    answer = ParsedAnswer(
        value=normalize_text(raw_value) or None if isinstance(raw_value, str) else None,
        visible_text=normalize_text(visible_text),
        confidence=conf,
        reason=str(reason or "")[:120])

    # 3-6. One grounding implementation, shared with the production rung.
    rejects = ground_check(answer.to_vision_response(), field_name)
    if rejects:
        return None, rejects
    if answer.value is not None and len(answer.value) > max_value_chars:
        return None, [f"value too long ({len(answer.value)} chars) for one field box"]
    return answer, []
