"""Response cache — identical question, identical answer, billed once.

Re-running an evaluation must not re-bill. That is a real operational saving and
it is reported SEPARATELY from measured spend, so a cache hit can never flatter
the cost-per-page story by pretending money was spent (or that it never was).

The key is the full identity of the question asked:

    provider | model | schema_version | field_name | crop_sha256 | request_id

`schema_version` and the prompt travel together (engine/escalation/contract.py
::SCHEMA_VERSION), which closes a real hole: without it, editing the prompt
silently serves answers produced under instructions that no longer exist.
`request_id` is derived from field + crop, so it is redundant with the two
components after it — it is included anyway because it is the identifier the
audit trail correlates on, and a cache row that cannot be joined to an audit row
is not auditable.

WHAT IS AND IS NOT STORED
  stored:     the answer, token usage, the ORIGINAL cost, the raw-body hash,
              and first-seen/last-served timestamps
  not stored: crop bytes, raw provider response bodies, prompts, API keys

The answer itself is transcribed form content, so a populated cache file is
PHI-bearing by construction. It is gitignored, local-only, and must never be
committed — the same rule that governs eval/results/vision_cache.jsonl.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from engine.escalation.contract import (CostBreakdown, ParsedAnswer, SCHEMA_VERSION,
                                        UsageMetadata)

DEFAULT_PATH = Path("eval/results/multimodal_cache.jsonl")


@dataclass(frozen=True)
class CacheKey:
    """Everything that can change an answer. Nothing that cannot."""
    provider: str
    model: str
    field_name: str
    crop_sha256: str
    request_id: str
    schema_version: str = SCHEMA_VERSION

    @classmethod
    def for_request(cls, provider: str, model: str, request) -> "CacheKey":
        return cls(provider=provider, model=model, field_name=request.field_name,
                   crop_sha256=request.crop.sha256, request_id=request.request_id)

    @property
    def digest(self) -> str:
        return hashlib.sha256("|".join((
            self.provider, self.model, self.schema_version, self.field_name,
            self.crop_sha256, self.request_id)).encode()).hexdigest()

    def safe_dict(self) -> dict:
        """Every component is an identifier or a hash — none is form content."""
        return {"provider": self.provider, "model": self.model,
                "schema_version": self.schema_version,
                "field_name": self.field_name, "crop_sha256": self.crop_sha256,
                "request_id": self.request_id, "digest": self.digest}


@dataclass
class CachedResponse:
    """A previously purchased answer, plus the receipt that proves it was paid
    for once. `original_cost_usd` is preserved so a hit reports zero INCREMENTAL
    spend without erasing the fact that the call was billed."""
    answer: Optional[ParsedAnswer]
    usage: UsageMetadata
    original_cost_usd: Optional[float]
    cost_basis: str
    price_row: str
    raw_sha256: str
    rejects: list
    first_seen: float

    def cost_breakdown(self) -> CostBreakdown:
        """A hit costs nothing to serve. The basis says so explicitly rather than
        leaving a zero that reads like a free model call."""
        return CostBreakdown(basis="cache_hit", measured_usd=0.0,
                             price_row=self.price_row,
                             previously_measured_usd=self.original_cost_usd)


class ResponseCache:
    """Append-only JSONL, loaded once per process. Last write wins on replay."""

    def __init__(self, path: Path | str = DEFAULT_PATH, *, enabled: bool = True):
        self.path = Path(path)
        self.enabled = enabled
        self.hits = 0
        self.misses = 0
        self._rows: Optional[dict] = None

    def _load(self) -> dict:
        if self._rows is None:
            self._rows = {}
            if self.path.exists():
                for line in self.path.open(encoding="utf-8"):
                    if line.strip():
                        row = json.loads(line)
                        self._rows[row["digest"]] = row
        return self._rows

    def get(self, key: CacheKey) -> Optional[CachedResponse]:
        if not self.enabled:
            return None
        row = self._load().get(key.digest)
        if row is None:
            self.misses += 1
            return None
        self.hits += 1
        a = row.get("answer")
        answer = (ParsedAnswer(a["value"], a["visible_text"], a["confidence"],
                               a.get("reason", "")) if a else None)
        return CachedResponse(
            answer=answer,
            usage=UsageMetadata(**row.get("usage_tokens", {})),
            original_cost_usd=row.get("original_cost_usd"),
            cost_basis=row.get("cost_basis", "unknown"),
            price_row=row.get("price_row", ""),
            raw_sha256=row.get("raw_sha256", ""),
            rejects=list(row.get("rejects", [])),
            first_seen=row.get("first_seen", 0.0))

    def put(self, key: CacheKey, result) -> None:
        """Store a completed call. Errors are NOT cached: a timeout is a property
        of the moment, not of the question, and caching one would make a
        transient outage permanent."""
        if not self.enabled or result.error is not None:
            return
        answer = result.answer
        row = {
            **key.safe_dict(),
            "answer": ({"value": answer.value, "visible_text": answer.visible_text,
                        "confidence": answer.confidence, "reason": answer.reason}
                       if answer else None),
            "rejects": list(result.rejects),
            "usage_tokens": {k: v for k, v in vars(result.usage).items()},
            "original_cost_usd": result.cost.measured_usd,
            "cost_basis": result.cost.basis,
            "price_row": result.cost.price_row,
            "raw_sha256": result.raw_sha256,
            "first_seen": time.time(),
        }
        self._load()[key.digest] = row
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")

    def stats(self) -> dict:
        return {"cache_hits": self.hits, "cache_misses": self.misses,
                "cache_enabled": self.enabled, "cache_entries": len(self._load())}
