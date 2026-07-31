# ClaimRoute AI — project completion status

**Authoritative single source of truth for current project state.** Derived from the repository
reconstruction audit performed at `062d85f` on 1 Aug 2026. Where this document and any other
document disagree about *current* state, this one wins; historical session logs remain valid as
history.

Status labels used throughout: `COMPLETE_AND_PROVEN` · `IMPLEMENTED_NOT_PROVEN` ·
`PARTIALLY_IMPLEMENTED` · `FROZEN` · `CANDIDATE_NOT_FROZEN` · `MISSING`.

Two statements govern every claim made about this project:

> **ClaimRoute is not yet a production batch-processing platform.**

> **ClaimRoute's core innovation — field-level governed escalation — is implemented, but
> real-provider benefit has not yet been measured.**

---

## 1. Product definition

A cost-governed healthcare claims extraction engine. Deterministic OCR plus healthcare validation
resolve most fields for fractions of a cent; only the uncertain few earn a paid multimodal call.
Every stage logs to an append-only cost ledger, and every reported number is a query over that
ledger rather than a hand calculation.

The product thesis is **the governor**, not the model: `engine/governor.py::decide` is a pure
function of fused confidence, validator verdicts, field policy and attempt history, and cost
decisions live in YAML rather than in branching logic.

## 2. Current implemented architecture

```
engine/extract.py::run_page          <- the only product orchestrator
  Tier 0 preprocess (signal-gated)
  -> router (free, red-ink layout profiles; cms1500 | ub04 only)
  -> Tier 1 OCR (rapidocr/paddle)
  -> layout mapper (template regions, overlap span assignment)
  -> 19 validators + confidence fusion
  -> GOVERNOR decide
       |- ACCEPT / ACCEPT_WITH_FLAG
       |- RETRY     -> engine/retry_rung.py (tesseract PSM 6) -> GOVERNOR re-decide
       |- ESCALATE  -> engine/escalate.py                     -> GOVERNOR re-decide
       |                  policy gate -> crop -> cache -> vision engine
       |                  -> grounding -> revalidate -> explainable selection
       \- HUMAN_REVIEW (terminal state only; no queue exists)
  -> engine/ledger.py (append-only JSONL)
```

Multimodal layering, one contract and one implementation beneath it:

```
engine/vision/base.py        VisionResponse contract + prompt + engine registry
  engine/vision/*_engine.py  thin bridges (offline / openai / gemini)
    engine/escalation/client.py    policy gate, retries, hashing, costing, audit
      providers/*                  TRANSPORT ONLY
```

Documents that route to anything other than `cms1500` or `ub04` return an empty `PageResult` —
there is no unstructured path in the product spine.

## 3. Two execution paths

These are **separate orchestrators by design**. The official path does not call `run_page`.

### 3.1 Product / synthetic spine — `COMPLETE_AND_PROVEN`

`app/streamlit_app.py` → `app/service.py::process_document` → `engine/extract.py::run_page` →
receipt → 5 UI tabs. Escalation runs only for bundled synthetic samples and is **hardcoded to
`offline-oracle`** (`app/service.py`). Benchmarked by `eval/day11_frozen.py` into `eval/frozen/`.

### 3.2 Official evaluation spine — mixed status

`eval/official/adapter.py` (TIFF) → `parsers.py` (NSF-320 / UB-192) → `linker.py` (abstaining) →
`pages.py` (tier page selection) → `engine/layout/official_*_registration.py` → official YAML
template → crop → OCR → `eval/official/ocr_retry.py` → `normalization.py` → validators →
`evaluator.py` → receipt. Implemented in `eval/official/extraction.py`, which reuses engine
components but runs its own page loop.

## 4. Component status summary

| Component | Status |
|---|---|
| Extraction spine, governor, 6-state schema | `COMPLETE_AND_PROVEN` |
| Tier-0 preprocessing, router (synthetic), fusion | `COMPLETE_AND_PROVEN` |
| Primary OCR (paddle) + retry rung (tesseract PSM 6) | `COMPLETE_AND_PROVEN` |
| 19 healthcare validators + dictionaries | `COMPLETE_AND_PROVEN` |
| Cropper (structural PHI boundary), grounding, cost ledger | `COMPLETE_AND_PROVEN` |
| Data factory (synthetic CMS-1500/UB-04, 3 tiers, exact bboxes) | `COMPLETE_AND_PROVEN` |
| Offline oracle (deterministic test double) | `COMPLETE_AND_PROVEN` *as a double* |
| Streamlit demo, JSON + audit export, overlays, dashboard | `COMPLETE_AND_PROVEN` |
| Official adapter, parsers, abstaining linkage | `COMPLETE_AND_PROVEN` |
| Frozen synthetic benchmark evidence | `FROZEN` |
| Vision contract + OpenAI/Gemini bridges + transports | `IMPLEMENTED_NOT_PROVEN` |
| Escalation client, contract, error taxonomy | `IMPLEMENTED_NOT_PROVEN` |
| Response cache (`engine/escalation/cache.py`) | `IMPLEMENTED_NOT_PROVEN` (`enabled: false`) |
| Official CMS-1500 (02-12) template + registration | `CANDIDATE_NOT_FROZEN` |
| Official UB-04 template, registration, denominator policy | `FROZEN` |
| Tier B page selection | `PARTIALLY_IMPLEMENTED` |
| Tier D unstructured extraction | `PARTIALLY_IMPLEMENTED` |
| Human-review workflow (state exists, queue does not) | `PARTIALLY_IMPLEMENTED` |
| API endpoint, queue/workers, rate limiting, batch | `MISSING` |
| PDF support, multipage upload | `MISSING` |
| CI/CD, durable encrypted audit store | `MISSING` |

## 5. Tier-by-tier evidence

**Official results are reported per tier and are never combined.** The tiers use different
templates, denominators and populations; there is no valid cross-tier official score.

### Frozen synthetic benchmark — `FROZEN`

30 documents / 90 pages / **3,168 evaluated fields**. Field accuracy **99.716%** (`MEASURED`),
critical-field accuracy 99.936%. Measured local cost $0.0000722/page; projected total automated
$0.0000949/page; **measured external spend $0 across 0 calls**. Throughput 9.20 pages/min.

**Boundary:** the escalation arm is the **offline oracle**, a deterministic test double. Its
accuracy is not evidence about any real model and its cost is *projected* from token counts.
Escalation resolution on the ugly tier is **0%**. This is a synthetic result and must never be
converted into a real-claims, real-provider, production-scale or official-dataset claim.

### Tier A — CMS-1500 (02-12) — `CANDIDATE_NOT_FROZEN`

Development work exists and the official monochrome template exists. Geometry is 123/123 crops
correct. Development normalized accuracy is **approximately 46/77**; critical 26/41. The candidate
manifest `eval/results/official_cms1500_freeze_manifest_candidate.json` **verifies 14/14** and
declares `manifest_type: candidate_only_not_frozen`.

**Tier A remains DO NOT FREEZE.** Eight holdout documents remain untouched. **No official Tier A
holdout score exists.** Blockers: 31 unresolved populated instances, six confidently misclassified
checkboxes, and failure clusters in text, date and diagnosis-code families.

### Tier B — `PARTIALLY_IMPLEMENTED`

Claim-page selection (**4/4**) and attachment rejection (**15/15**) on deterministically linked,
page-evaluable containers are proven. The **full field-extraction benchmark is not complete**
(0/121 exact on the first run). Tier B depends on the official Tier A template and cannot exceed
its quality.

### Tier C — UB-04 — `FROZEN`, holdout consumed

Frozen manifest `eval/results/official_ub04_freeze_manifest.json` **verifies 18/18**. The one-time
holdout ran **exactly once** over **3 documents / 3 pages**:

| Measure | Result |
|---|---:|
| Primary normalized accuracy | **36/42 (85.714%)** |
| Critical-field normalized accuracy | **16/18 (88.889%)** |
| Structural registration | **3/3 (100%)** |
| Extended nonblank coverage | 36/63 (57.143%) |
| External calls / measured spend | **0 / $0** |

Under a **provisional denominator policy** (visible-and-supported fields only) adopted because
organiser clarification was unavailable. **Not a universal UB-04 benchmark.** The holdout **must
not be rerun or retuned**, including to recover missing telemetry: raw exact-match, primary
correctness, retry attempts, validator correctness and terminal governor states were not persisted
and are permanently unavailable.

### Tier D — `PARTIALLY_IMPLEMENTED`

Very limited conservative label extraction exists. Current exact result is **approximately 1/168**.
There is no organiser-confirmed required-field subset, no denominator, no template and no freeze.
**Do not represent Tier D as complete.**

## 6. Multimodal status — `IMPLEMENTED_NOT_PROVEN`

**Implemented:** a provider-independent contract (`engine/vision/base.py`), a single implementation
layer (`engine/escalation/`), OpenAI and Gemini bridges, two transport adapters, typed error
categories, bounded retries, response hashing, cost accounting, PHI-safe audit records, a response
cache, and 115 focused tests. Canonical response schema is `value` / `visible_text` / `confidence` /
`reason`, where `visible_text` is the evidence channel that grounding checks against.

**Not proven, and this is the project's largest evidence gap:**

- The real-provider route is **structurally wired but unreachable from the application path**.
  Every tracked non-test caller selects `offline-oracle` or disables escalation: `app/service.py`
  hardcodes the oracle, `configs/pipeline.yaml` defaults `active_model: offline-oracle`, and the
  eval harnesses pass `run_escalate=False`.
- **No real provider call has completed through the integrated application path.**
- **Measured provider spend is $0.** Real-provider accuracy, latency and token cost are unproven.
- Every transport test uses an injected opener, so authentication, live rate limits and real
  response envelopes remain unverified.
- The only real-call site is `tests/integration/test_real_multimodal_provider.py`, skipped unless
  both `CLAIMROUTE_REAL_PROVIDER_SMOKE=1` and a provider key are present.

Safety posture: disabled by default, `synthetic_data_only: true`, crops only, page-provenance
required, and both enablement gates fail loudly at construction rather than degrading silently.

## 7. UI limitations

`COMPLETE_AND_PROVEN` for what it does; deliberately narrow. Single page only
(`MAX_PAGE_COUNT = 1`), 10 MB cap, PNG / JPEG / single-page TIFF only, mandatory synthetic
attestation before decode, temporary files and ledgers deleted after the run, 120-second timeout.
**Uploads never invoke escalation**; bundled samples escalate only to the offline oracle, so the UI
cannot reach an external provider by any configuration. No PDF, no multipage, no batch, no
human-review workflow, no real-provider control.

## 8. Missing capabilities — `MISSING`

API endpoint · queue and workers · rate limiting · batch processing · PDF support · multipage TIFF
upload · CI/CD pipeline · human-review queue and override UI · durable encrypted audit store ·
retention enforcement · authentication, authorization and tenant isolation.

`docs/security_and_phi.md` states the security position: the prototype must remain local or
access-controlled and synthetic-only until those controls and organiser rules are verified.

## 9. Frozen and protected artifacts

Do not edit, regenerate or rerun any of these without a new, explicit, separately authorized task:

| Artifact | Protection |
|---|---|
| `eval/frozen/` (12 files) | Frozen synthetic benchmark evidence |
| `eval/splits/split_v1.json` | Frozen synthetic split (ids 0000–0024) |
| `eval/results/official_ub04_freeze_manifest.json` | Tier C freeze; gates holdout access; 18/18 |
| `eval/results/official_ub04_holdout_summary.json` | **Consumed** Tier C receipt — never rerun |
| `eval/official/splits/tier_c_split_v1.json` | Immutable Tier C split |
| `eval/official/ub04_denominator_policy.yaml` | Provisional Tier C denominator |
| `eval/official/splits/tier_a_split_v1.json` | Immutable Tier A split; 8 untouched holdout docs |
| `eval/results/official_cms1500_freeze_manifest_candidate.json` | Candidate, **not frozen**; 14/14 |
| `engine/governor.py`, `engine/validators/registry.py`, `configs/{pipeline,field_policy,prices}.yaml` | Hashed by the Tier C frozen manifest — changing them breaks a manifest that **cannot be re-frozen**, because its holdout is consumed |

## 10. Branch status

| Branch | HEAD | Relationship |
|---|---|---|
| `integrate/multimodal-final` | `062d85f` | **Authoritative.** 11 ahead / **0 behind** `upstream/main` |
| `upstream/main` | `a2ffd69` | Shared trunk — **read-only, never push** |
| `main` (local) | `022490f` | Ancestor of the integration branch |
| `origin/main` | `2e05052` | Stale fork default, 31 behind `upstream/main` |
| `origin/Bhavya` | `597972f` | **Legacy** — 0 ahead / 22 behind `main`; fully absorbed, nothing unique |
| `integration/multimodal-adapter` | `022490f` | **Duplicate** of local `main` |

Because the integration branch is **0 behind**, integration is a **fast-forward** and requires no
merge commit. There are no competing multimodal architectures: `597972f` introduced a self-contained
adapter, and `433cd5b` unified it onto the single transport layer.

## 11. Immediate remaining work

1. Open the PR from `integrate/multimodal-final` into `upstream/main` (fast-forward). Eleven
   commits currently exist only on the personal fork.
2. Run one opt-in real-provider smoke call against a freshly rendered synthetic crop, labelled
   `MEASURED (n=1)` and explicitly not accuracy evidence. This is the single highest-value gap.
3. Refresh `docs/submission/*` with the Tier C result.
4. Declare `opencv-python` in `requirements.txt` and the README licence table — it is imported
   directly but arrives only transitively.
5. Add CI running the documented test chunks.
6. Post-submission only: Tier A OCR gap work, Tier B field extraction, Tier D scope decision,
   `pyproject.toml`, and the newline-normalized hashing change in `freeze_readiness.py`.

## 12. Safe claim language for the presentation

- "Balanced mode achieved **99.716% exact field accuracy** on the **frozen synthetic** benchmark
  (3,168 fields), with **$0 measured external API spend**."
- "Tier-0 preprocessing delivers **pipeline recovery** — 0% to 99.4% on ugly pages — because
  rotation correction makes routing and layout mapping viable."
- "The retry rung is **local compute only**, at **near-zero incremental cost** — every retry is
  priced and hits the ledger."
- "On the official organiser UB-04 tier, a **one-time frozen holdout** scored **36/42 normalized
  fields (85.714%)** under a **provisional denominator policy**."
- "The multimodal escalation adapter is **implemented and wired**, provider-independent, and
  **disabled by default**. Real-provider performance is **not yet measured**."
- "Cost figures are labelled **MEASURED**, **PROJECTED**, or **CONFIGURED ASSUMPTION**, and cache
  hits and grounding rejections are reported separately."
- "This is a **prototype**, not a production platform."

## 13. Claims that must not be made

- ❌ Any single combined "official accuracy" number across tiers.
- ❌ Presenting 99.716% as real-claim, real-provider, production-scale or official-dataset accuracy.
- ❌ Describing offline-oracle output as measured provider performance, or its cost as measured spend.
- ❌ "Integrated with GPT-5 nano / Gemini", "running on a multimodal model", or any phrasing implying
  a real call has occurred. **A provider adapter existing is not evidence of a real provider call.**
- ❌ Quoting Tier C's 85.714% without "provisional denominator policy" and "consumed one-time
  holdout", or calling it a universal UB-04 benchmark.
- ❌ Any Tier A holdout number — none exists.
- ❌ Describing Tier B or Tier D as complete or benchmarked.
- ❌ "Production-ready", "HIPAA-compliant", "batch processing", or "scales to N pages" as
  implemented capabilities.
- ❌ Describing the retry rung as "$0" or "free".
