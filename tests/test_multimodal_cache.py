"""Response cache: bill once, stay auditable, store no bytes and no raw bodies.

Every provider here is a deterministic in-process fake. No test opens a socket,
and no test reads organiser, development, or holdout data.
"""
import json

from PIL import Image

from engine.escalation.cache import CacheKey, ResponseCache
from engine.escalation.client import MultimodalClient, request_from_page
from engine.escalation.contract import SCHEMA_VERSION
from engine.escalation.errors import ErrorCategory, MultimodalError
from engine.escalation.providers.fake import ScriptedProvider

SYNTHETIC_NPI = "1393521955"

CONFIG = {
    "enabled": False, "active_provider": "openai",
    "request_policy": {"crop_only": True, "max_page_fraction": 0.25,
                       "require_page_provenance": True, "max_crop_bytes": 2_000_000,
                       "synthetic_data_only": True},
    "transport": {"timeout_seconds": 7, "max_attempts": 3,
                  "backoff_initial_seconds": 0.5, "backoff_multiplier": 2.0,
                  "backoff_max_seconds": 8.0, "retry_on_invalid_response": False},
    "response_policy": {"max_value_chars": 120},
    "providers": {"openai": {"kind": "openai_chat_completions", "model": "gpt-5-nano",
                             "api_key_env": "OPENAI_API_KEY",
                             "price_row": "gpt-5-nano"}},
}


def _request(field_name="billing_provider_npi", page=None):
    return request_from_page(page or Image.new("RGB", (1700, 2200), "white"),
                             [200, 300, 420, 340], field_name,
                             doc_id="synthetic-doc", page_id="p1")


def _body(value=SYNTHETIC_NPI):
    return json.dumps({"value": value, "visible_text": value, "confidence": 0.96,
                       "reason": "single value visible in crop"})


def _client(provider, cache, **kw):
    return MultimodalClient(config=CONFIG, provider=provider, enabled=True,
                            sleep=lambda s: None, env={}, cache=cache, **kw)


def _cache(tmp_path):
    return ResponseCache(tmp_path / "multimodal_cache.jsonl")


def _live_key(field_name="billing_provider_npi"):
    """The key the client actually writes: the identity is the PROVIDER's own
    name and model, not the configured entry, so a fake cannot collide with a
    real provider's cached answers."""
    return CacheKey.for_request("fake-scripted", "fake-model", _request(field_name))


# ------------------------------------------------------------------- the key

def test_key_covers_everything_that_can_change_the_answer(tmp_path):
    request = _request()
    base = CacheKey.for_request("openai", "gpt-5-nano", request)
    assert base.schema_version == SCHEMA_VERSION

    import dataclasses
    for field, other in [("provider", "gemini"), ("model", "gpt-5-mini"),
                         ("schema_version", "cms-field-v2"),
                         ("field_name", "patient_name"),
                         ("crop_sha256", "deadbeef"), ("request_id", "0123456789abcdef")]:
        assert dataclasses.replace(base, **{field: other}).digest != base.digest


def test_key_is_stable_for_the_same_question():
    a = CacheKey.for_request("openai", "gpt-5-nano", _request())
    b = CacheKey.for_request("openai", "gpt-5-nano", _request())
    assert a.digest == b.digest


def test_a_different_crop_is_a_different_key():
    other = Image.new("RGB", (1700, 2200), "white")
    other.putpixel((205, 305), (0, 0, 0))
    a = CacheKey.for_request("openai", "gpt-5-nano", _request())
    b = CacheKey.for_request("openai", "gpt-5-nano", _request(page=other))
    assert a.digest != b.digest


def test_key_components_are_identifiers_never_form_content():
    safe = CacheKey.for_request("openai", "gpt-5-nano", _request()).safe_dict()
    assert set(safe) == {"provider", "model", "schema_version", "field_name",
                         "crop_sha256", "request_id", "digest"}
    assert SYNTHETIC_NPI not in json.dumps(safe)


# ----------------------------------------------------------------- behaviour

def test_second_identical_request_does_not_call_the_provider(tmp_path):
    cache = _cache(tmp_path)
    provider = ScriptedProvider([_body()])        # exactly one answer available
    client = _client(provider, cache)

    first = client.read_field(_request())
    second = client.read_field(_request())

    assert first.ok and second.ok
    assert provider.call_count == 1               # the script was not exhausted
    assert first.cache_hit is False and second.cache_hit is True
    assert second.answer.value == first.answer.value


def test_a_cache_hit_costs_nothing_incrementally_but_records_the_original_spend(tmp_path):
    from engine.escalation.contract import UsageMetadata

    cache = _cache(tmp_path)
    provider = ScriptedProvider(
        [_body()], usage=UsageMetadata(input_tokens=1000, output_tokens=100))
    client = _client(provider, cache)

    paid = client.read_field(_request())
    free = client.read_field(_request())

    assert paid.cost.basis == "measured_usage" and paid.cost.measured_usd > 0
    # Zero INCREMENTAL cost, and the original spend is preserved rather than
    # erased — a cache hit must not read as a free model call.
    assert free.cost.basis == "cache_hit"
    assert free.cost.measured_usd == 0.0
    assert free.cost.previously_measured_usd == paid.cost.measured_usd


def test_cache_survives_a_new_process(tmp_path):
    path = tmp_path / "multimodal_cache.jsonl"
    _client(ScriptedProvider([_body()]), ResponseCache(path)).read_field(_request())

    reloaded = ResponseCache(path)                # fresh instance, cold memory
    provider = ScriptedProvider([])               # any call would raise
    result = _client(provider, reloaded).read_field(_request())
    assert result.cache_hit is True and provider.call_count == 0


def test_a_changed_schema_version_retires_cached_answers(tmp_path):
    """The hole this closes: editing the prompt without a version bump would
    silently serve answers produced under instructions that no longer exist."""
    cache = _cache(tmp_path)
    _client(ScriptedProvider([_body()]), cache).read_field(_request())

    import dataclasses
    key = _live_key()
    assert cache.get(key) is not None
    assert cache.get(dataclasses.replace(key, schema_version="cms-field-v2")) is None


def test_errors_are_never_cached(tmp_path):
    """A timeout is a property of the moment, not of the question. Caching one
    would make a transient outage permanent."""
    cache = _cache(tmp_path)
    provider = ScriptedProvider([
        MultimodalError(ErrorCategory.TIMEOUT, "no response"),
        MultimodalError(ErrorCategory.TIMEOUT, "no response"),
        MultimodalError(ErrorCategory.TIMEOUT, "no response"),
        _body(),
    ])
    client = _client(provider, cache)

    failed = client.read_field(_request())
    assert failed.error == "TIMEOUT"
    assert cache.get(_live_key()) is None

    recovered = client.read_field(_request())
    assert recovered.ok is True and recovered.cache_hit is False


def test_a_rejected_answer_is_cached_because_it_was_already_paid_for(tmp_path):
    cache = _cache(tmp_path)
    # Correctly shaped but ungrounded: the value is absent from visible_text.
    body = json.dumps({"value": SYNTHETIC_NPI, "visible_text": "1393521900",
                       "confidence": 0.99, "reason": "read from crop"})
    provider = ScriptedProvider([body])
    client = _client(provider, cache)

    first = client.read_field(_request())
    second = client.read_field(_request())

    assert first.rejects and first.ok is False
    assert second.cache_hit is True and second.rejects == first.rejects
    assert provider.call_count == 1


def test_cache_can_be_disabled(tmp_path):
    cache = ResponseCache(tmp_path / "c.jsonl", enabled=False)
    provider = ScriptedProvider([_body(), _body()])
    client = _client(provider, cache)
    client.read_field(_request())
    client.read_field(_request())
    assert provider.call_count == 2
    assert not (tmp_path / "c.jsonl").exists()


# -------------------------------------------------------------- what is stored

def test_cache_file_stores_no_crop_bytes_and_no_raw_response_body(tmp_path):
    path = tmp_path / "multimodal_cache.jsonl"
    raw = _body()
    _client(ScriptedProvider([raw]), ResponseCache(path)).read_field(_request())

    row = json.loads(path.read_text(encoding="utf-8").strip())
    # The raw body is represented by its hash alone.
    assert row["raw_sha256"] and raw not in path.read_text(encoding="utf-8")
    assert "png_bytes" not in row and "crop_b64" not in row and "prompt" not in row
    assert set(row) == {"provider", "model", "schema_version", "field_name",
                        "crop_sha256", "request_id", "digest", "answer", "rejects",
                        "usage_tokens", "original_cost_usd", "cost_basis",
                        "price_row", "raw_sha256", "first_seen"}


def test_cache_hit_is_ledgered_as_a_hit_with_zero_cost(tmp_path):
    from engine.ledger import CostLedger

    ledger = CostLedger(tmp_path / "ledger.jsonl")
    cache = _cache(tmp_path)
    provider = ScriptedProvider([_body()])
    client = _client(provider, cache, ledger=ledger)
    client.read_field(_request())
    client.read_field(_request())

    rows = [json.loads(line) for line in
            (tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert rows[-1]["operation"] == "multimodal_cache_hit"
    assert rows[-1]["cost_usd"] == 0.0
    # Cache hits are reported separately so they never flatter the cost story.
    assert rows[0]["operation"] != rows[-1]["operation"]
    assert SYNTHETIC_NPI not in json.dumps(rows)


def test_cache_stats_are_reportable(tmp_path):
    cache = _cache(tmp_path)
    client = _client(ScriptedProvider([_body()]), cache)
    client.read_field(_request())
    client.read_field(_request())
    stats = cache.stats()
    assert stats["cache_hits"] == 1 and stats["cache_misses"] == 1
    assert stats["cache_entries"] == 1
