# Multimodal adapter — status

**Branch:** `integrate/multimodal-final` (pushed to `origin`) · **Status:** implemented and wired as
the transport layer beneath `engine/vision` · **Default:** disabled · **Real API spend to date:** $0

> **Scope of "wired".** The route from governor decision to provider response is structurally
> complete, but **every tracked non-test caller selects `offline-oracle` or disables escalation**:
> `app/service.py` hardcodes the oracle, and the eval harnesses pass `run_escalate=False`. **No real
> provider call has completed through the application path.** A provider adapter existing is not
> evidence of a real provider call; real-provider accuracy, latency and token cost are unproven.

A provider-independent Tier-2 escalation adapter lives in `engine/escalation/`. It generates
**one candidate for one field crop** and returns a typed result. `engine/vision/` now delegates
to it rather than hand-rolling its own HTTP, and no call happens unless explicitly enabled.

## Why it exists

Official CMS-1500 development currently resolves 46 of 77 populated fields and routes 35 to
`ESCALATE`. Those escalations had nowhere to go: the only responder was
`engine/vision/offline_engine.py`, a deterministic test double whose accuracy is not evidence
about any real model. This adapter is the real path those crops take.

## Architecture after integration

There is **one** production provider stack. The vision adapters kept the contract the pipeline
speaks; everything below it moved to `engine/escalation/`.

```
engine/escalate.py            the rung: policy gate, crop, rung cache, revalidation
  └── engine/vision/*_engine  pipeline-facing contract (VisionResponse), thin bridge
        └── engine/escalation/client.py    policy gate, retries, hashing, costing, audit
              └── providers/*              TRANSPORT ONLY — build a request, read an envelope
```

| Module | Responsibility |
|---|---|
| `engine/escalation/errors.py` | Ten typed categories; retryability decided once, centrally |
| `engine/escalation/contract.py` | Request/result types, strict parsing, usage, cost |
| `engine/escalation/cache.py` | Response cache — bill once, stay auditable |
| `engine/escalation/providers/base.py` | Provider interface + the canonical prompt |
| `engine/escalation/providers/openai_provider.py` | OpenAI chat-completions transport |
| `engine/escalation/providers/gemini_provider.py` | Gemini generateContent transport |
| `engine/escalation/providers/fake.py` | Deterministic test doubles — unreachable from config |
| `engine/escalation/client.py` | Policy gate, bounded retries, raw-response hashing, safe audit |
| `engine/vision/openai_engine.py` · `gemini_engine.py` | Bridges: `VisionResponse` in, transport out |
| `engine/vision/offline_engine.py` | Unchanged deterministic test double; has no transport to share |

Providers are deliberately thin. Parsing, grounding, costing and retry live above them, so a
second provider cannot introduce a second opinion about what a valid answer is — it never sees
that question. A test asserts both providers send a **byte-identical prompt**. Adding a provider
is a transport subclass, one row in `providers/__init__.py::_KINDS`, and a price row in
`configs/prices.yaml`.

### Reused, not rebuilt

`engine/cropper.py` (the structural PHI boundary and PNG encoding), **`engine/grounding.py`**,
`engine/vision/base.py::PROMPT` / `expectation_for` / `price_call`,
`engine/ocr/base.py::normalize_text`, and `engine/ledger.py`. The adapter adds no dependency:
transport is `urllib` from the standard library.

## Canonical response contract

```json
{"value": "visible field value or null", "visible_text": "what the model transcribes",
 "confidence": 0.97, "reason": "optional, carried, never used as evidence"}
```

The adapter originally proposed a 3-key schema with a boolean `visible`. The 4-key schema was
chosen because it **strictly subsumes** it — `visible = bool(visible_text)` — while the reverse
is impossible.

`visible_text` is an **evidence channel, not a label**. Grounding rule 3 checks that the value's
characters actually occur in the model's own transcription; that is the pipeline's primary
anti-hallucination check, and the offline oracle injects ungrounded answers through the same
channel. A boolean cannot express either, so adopting it would have silently deleted the check.

Rejected, mechanically: invalid JSON; explanatory prose; missing required keys; unexpected keys
(a second field means it read a neighbouring box); `confidence` outside 0–1 or a `bool`; wrong
primitive types; a value longer than one form box can hold; a value whose shape does not match
the requested field type; and a value not grounded in `visible_text`.

A JSON object embedded in commentary is **rejected, not extracted**. Fishing it out with a regex
would reward a model that broke the contract.

**The adapter performs no healthcare validation.** NPI checksums, ICD/CPT dictionaries and
cross-field arithmetic remain `engine/validators/`, applied by the caller on governor re-entry.
The answer is a candidate, never truth.

## Response cache

Keyed on `provider | model | schema_version | field_name | crop_sha256 | request_id`. Every
component can change the answer, so every component is in the key. A prompt change means a
`SCHEMA_VERSION` bump, which **retires stale answers** rather than serving replies produced under
instructions that no longer exist. The same fix was applied to the pre-existing rung cache in
`engine/escalate.py`, whose key previously omitted the prompt version entirely.

The cache stores identifiers, hashes, token counts and the parsed answer — **never crop bytes,
raw response bodies, or prompts**. A test asserts the exact key set of a stored row.

- **Errors are never cached.** A timeout is a property of the moment, not of the question.
- **Rejected answers are cached.** The call was made and the money was spent.
- A hit reports `basis: "cache_hit"` with `measured_usd: 0.0` and `previously_measured_usd` set
  to the original spend, and ledgers as `multimodal_cache_hit`. Zero *incremental* cost is not a
  free model call, and the two are never summed into one number.
- Opt-in. The live pipeline passes `cache=None` because `engine/escalate.py` already memoises at
  the rung level; enabling both would double-cache.

## Safety properties

- **Disabled by default.** `enabled: false` in tracked config. When disabled no provider object
  is constructed, so a missing key or bad endpoint cannot cause a call either. The live bridges
  raise `RuntimeError` at construction rather than silently no-op'ing — a key alone is not enough.
- **Crops only.** A request whose region exceeds `max_page_fraction` is refused before the call.
  An image with **no recorded source-page size is also refused** — unverifiable provenance is not
  assumed benign. Page fraction is measured on the region taken *from the page*, not on the
  encoded image, because `crop_field` upscales small boxes. `engine/escalate.py` therefore passes
  `page_px` and `region_px` so a live crop can be *proved* to be a crop.
- **Keys from the environment only.** Config names an env var; it never holds a value. Each
  provider reads its own key; there is no shared or fallback credential.
- **Raw responses are hashed and dropped.** A response can contain a transcribed claim value, so
  persisting one would move PHI into logs.
- **Audit records report shape, not content**: `has_value`, `value_chars`, `visible`,
  `visible_text_chars`, `reason_chars`, `confidence`, crop SHA-256, sizes, latency, attempts,
  usage, cost, `cache_hit`. No crop bytes, no extracted values, no prompt, no key.
- **Rejection reasons are reduced to audit-safe codes.** `engine/grounding.py` writes messages
  that quote the value and the transcription, so audit rows carry `reject_codes` — the leading
  category only. Reusing the full message would have written extracted values into the ledger.
- **Provider error messages are never surfaced.** Only the machine-readable code/type is
  inspected, since a human-readable message can quote request content.
- **Synthetic-only.** A request not marked synthetic is refused while `synthetic_data_only` is
  set — official-dataset governance is still unresolved (`docs/security_and_phi.md`).

## Cost and token accounting

`measured_usd` is **provider-reported tokens priced from `configs/prices.yaml`**. It is a
list-price computation over reported usage, **not a billed invoice amount**; `basis` records
which it is so no report can quietly promote one to the other. Bases are
`measured_usage | estimated_usage | cache_hit | unknown`.

When a provider reports no usage, the fallback estimate covers **text tokens only** and is
flagged `estimate_excludes_image_tokens` / `estimate_is_lower_bound`. **Image tokens are never
invented** — they are read when a provider reports them (Gemini breaks them out in
`promptTokensDetails`) and stay `unknown` when it does not, rather than being back-computed from
an unverifiable tile formula. Every absent count stays `unknown`; none is defaulted to zero.

A rejected answer still reports the cost it incurred. Hiding that would flatter the cost story.

## Measurement status

| Item | Status |
|---|---|
| Real API smoke test | **NOT RUN** — opt-in and skipped; not run during integration |
| Measured API spend | **$0** — zero real calls made |
| Network access during tests | **None** — proven by severing `socket.connect` under the full suite |
| Token accounting | Verified against **synthetic provider envelopes only** |
| Cost arithmetic | Verified against `configs/prices.yaml` list prices, synthetic token counts |
| Accuracy on escalated fields | **NOT MEASURED** — requires organiser-data governance first |

No number here is evidence about any real model's accuracy, latency, or cost.

## Verified environment (31 Jul 2026)

The venv was rebuilt on **Python 3.12.13** (via `uv 0.11.32`), which is what makes
`rapidocr-onnxruntime` installable at all — every published release declares
`Requires-Python <3.13`.

| Component | Version |
|---|---|
| Python | 3.12.13 |
| rapidocr-onnxruntime | 1.4.4 |
| onnxruntime | 1.28.0 |
| opencv-python | 5.0.0.93 (transitive; see README licence table) |
| pytesseract | 0.3.13 |
| Tesseract (native) | 5.4.0.20240606, `C:\Program Files\Tesseract-OCR\` — **not on PATH**, auto-discovered |
| numpy / pillow | 2.4.6 / 12.3.0 |

**Test results on this environment**

| Suite | Result |
|---|---|
| Focused multimodal (6 files) | **135 passed** |
| Focused multimodal + `tests/integration/`, sockets severed | **135 passed, 2 skipped** |
| Full suite (run in chunks) | **336 passed, 1 failed, 2 skipped** |

The single failure is `test_candidate_freeze_manifest_is_deterministic_and_nonvolatile` — a
pre-existing frozen-artifact defect, unrelated to this adapter. See the re-freeze note below.

**The full suite must be run in chunks on a 16 GB machine.** Run end-to-end in one process it
fails with onnxruntime `bad allocation`: each OCR-touching test builds an ONNX session the process
never releases. The same tests pass in every subset. This is memory exhaustion, not a defect — and
it is why `CLAUDE.md` already prescribes chunking.

**No-network proof.** A pytest plugin severs `socket.connect`, `connect_ex`, `create_connection`,
`getaddrinfo` and `ssl.SSLContext.wrap_socket`; the suite then passes 135/135 with 2 skips.

A green run under an unverified guard would prove nothing, so the guard is checked directly: with
it installed, each of `socket.create_connection`, `socket.getaddrinfo` and `socket.socket.connect`
is confirmed to be the blocking stub and to raise `NetworkAccessAttempted` before reaching the OS,
targeting `192.0.2.1` (TEST-NET-1, RFC 5737) and a `.invalid` name (RFC 6761) so nothing real could
be contacted even if the guard were absent. That direct check is the proof of record.

A pytest-wrapped version of the same control is **not** reliable on Windows: it hangs partway
through even when the guard is confirmed installed and the first assertion has passed. The cause
was not root-caused; it is a probe harness, not repository code, and no claim here rests on it.

**Request policy, proven with the adapter deliberately ENABLED:** a full page and a half page are
both refused by `engine/cropper.py` before a request object can be constructed; a crop with no
recorded page size is refused `UNSUPPORTED_IMAGE`; a non-synthetic request is refused
`CONFIGURATION_ERROR`. Only a genuine small field crop reaches the provider path.

## Resolved: candidate-manifest digest correction (1 Aug 2026, `a0ae47e`)

`eval/results/official_cms1500_freeze_manifest_candidate.json` was **mixed-provenance** and could
not be satisfied on any platform. Of its 14 entries, 11 held LF digests and 3 held CRLF digests:

| Path | Superseded (CRLF) | Canonical LF digest |
|---|---|---|
| `configs/field_policy.yaml` | `f08543f7…` | `4a5536cafa9a6042347006bb2b6ed10ac1cd0e6d16e5ca7a18b1cb01ab904478` |
| `configs/pipeline.yaml` | `dfb8afae…` | `e0a262d574a5542554af83f36da59ea030a1e4bf43e00071de82a0c5b872076d` |
| `engine/governor.py` | `04ad4605…` | `07628490a92539a8039d8afdba7f512b7863ea94554d2e2ae9487b5c4797a5a2` |

Adding `.gitattributes` (`eol=lf`) took this from 3/14 correct to 11/14 and **restored** those
digests without editing any committed hash; it could not close the remaining three, whose digests
were never LF digests to begin with.

Those three were corrected under explicit owner approval as a **digest transcription correction,
not a re-freeze**. The artifact declares `manifest_type: candidate_only_not_frozen`, is read only
by tests, gates no holdout and underwrites no scored result, so hard rule 6 does not apply — see
`docs/evaluation/official_cms1500_freeze_readiness.md` for the full provenance record.

The hashed content never changed: each superseded digest is byte-exactly the CRLF rendering of the
same bytes, and the Git blobs (`36b839a21e`, `e666717788`, `b589d316a4`) are identical to those at
`8db227a`, where the manifest was last written. The manifest now verifies **14/14**. Tier A remains
**DO NOT FREEZE**; the Tier C frozen manifest is independent and still verifies **18/18**.

## Running it

```bash
# 135 focused tests — no network, no key, no spend
.\.venv\Scripts\python.exe -m pytest tests/test_multimodal_*.py -q

# opt-in real call: ONE billable request against a freshly rendered synthetic crop
$env:CLAIMROUTE_REAL_PROVIDER_SMOKE="1"; $env:OPENAI_API_KEY="..."
.\.venv\Scripts\python.exe -m pytest tests/integration/test_real_multimodal_provider.py -q
```

The smoke test renders its crop in-process from `data_factory` with a seed used nowhere else. It
asserts on **shape only** — one call is not evidence of accuracy, so asserting that the model
read a specific string would be an accuracy claim the test cannot support.

## Remaining risks

1. **No live call has ever been made.** Every transport path is verified against injected
   openers. Authentication, real rate limits, and real envelopes remain unproven.
2. **`gpt-5-nano` is unverified against real crops.** Whether it can read a 1-bit legacy
   CMS-1500 field crop at all is unmeasured. The 35 escalated development fields are the natural
   first test, and that requires organiser-data governance to be resolved first.
3. **Not connected to the official benchmark.** Deliberately. `synthetic_data_only` blocks it.
4. **No provider-side zero-retention attestation.** `model_policy.require_zero_retention` is
   declared in `configs/pipeline.yaml` but nothing verifies the provider honours it.
5. **Rate limits are untested against a real endpoint.** Backoff is bounded and correct against
   scripted 429s; real concurrent behaviour under a live quota is unmeasured.
