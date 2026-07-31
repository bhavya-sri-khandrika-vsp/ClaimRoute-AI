# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

ClaimRoute AI — a cost-governed healthcare claims extraction engine (Datamatics AI Engineering
Hackathon 2026, solo build, deadline Sun 2 Aug 2026). Architecture **v1.2 is locked**
(`docs/architecture.md`); its notes are normative for all code, not suggestions.

The thesis: deterministic OCR plus healthcare validation resolve most fields for fractions of a
cent; only the uncertain few earn a paid multimodal call. Every stage logs to a cost ledger, and
every submission number is a query over that ledger — nothing is hand-calculated.

## Environment and commands

There is no `pyproject.toml`, `setup.py`, or `pytest.ini`. The project is run as plain modules from
the repository root with a `.venv` that is **not committed** — a fresh checkout needs setup first:

```bash
uv venv --python 3.12
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
uv pip install --python .venv/Scripts/python.exe pytest
```

**Python 3.12 is required, not preferred.** `rapidocr-onnxruntime` — the primary OCR engine —
declares `Requires-Python <3.13` for *every* published release including the pinned 1.4.4. On
3.13 the install silently resolves to nothing and the whole Tier-1 path fails at import with
`ModuleNotFoundError: No module named 'rapidocr_onnxruntime'`, taking ~5 tests with it. Tesseract
5.4.0 must also be installed locally (see below) or the retry rung raises `TesseractNotFoundError`.

**Always run from the repository root.** `engine/extract.py`, `engine/governor.py`,
`engine/cropper.py` and others call `open("configs/*.yaml")` with relative paths at import time, so
a different working directory raises `FileNotFoundError` before anything executes.

```bash
# tests — chunk the run (see below); a few minutes total across chunks
.\.venv\Scripts\python.exe -m pytest tests\ -q

# one file / one test
.\.venv\Scripts\python.exe -m pytest tests/test_day7.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_day7.py::test_optional_empty_field_costs_nothing -vv

# dataset (mostly gitignored, reproducible from seed; required by most eval harnesses)
# --n-per-form 25 is NOT optional: eval/splits/split_v1.json is frozen over ids 0000-0024,
# and make_dataset refuses to write a split that does not match that manifest.
python -m data_factory.make_dataset --n-per-form 25 --seed 42 --out data/generated

# demo app -> http://localhost:8501
.\.venv\Scripts\python.exe -m streamlit run app\streamlit_app.py
```

Evaluation harnesses all share one CLI contract — `--tiers`, `--limit`, `--summarize`, resumable
JSONL rows flushed per row, results under `eval/results/`:

```bash
python -m eval.day7_funnel --tiers noisy --limit 12
python -m eval.day7_funnel --summarize
python -m eval.day8_escalation --tiers clean noisy ugly --summarize
```

Two harnesses use subcommands instead: `python -m eval.day11_frozen {freeze|run|summarize}` and
`python -m eval.official.benchmark {inspect|run} --dataset-root "<path>"`.

### Environment gotchas

- Shell calls are independent and long runs get killed — **chunk everything** with `--limit` and
  rely on the resumable JSONL rows.
- **The full test suite must also be chunked on a 16 GB machine.** Run end-to-end in one process it
  dies with onnxruntime `RUNTIME_EXCEPTION ... bad allocation`: every OCR-touching test builds an
  ONNX session that the process never releases, so the failures land on whichever tests happen to
  run late (`test_day3`, `test_day5`, `test_day6`). The same tests pass in every subset — this is
  memory exhaustion, not a defect, and lowering nothing will "fix" it. Split by file group, e.g.
  `test_day1-3`, `test_day5-7`, `test_day8-11`, `test_official_*`, `test_multimodal_*`.
  `HANDOFF.md` carries the current per-chunk counts.
- Tesseract 5.4.0 lives at `C:\Program Files\Tesseract-OCR\` and is **not on PATH**;
  `engine/ocr/tesseract_engine.py` auto-discovers it (PATH → standard locations → `TESSERACT_CMD`).
  Do not edit PATH to "fix" a Tesseract failure.
- `cv2` is imported directly by `engine/layout/official_cms1500_registration.py` and
  `eval/official/ocr_retry.py` but is not in `requirements.txt` — it arrives transitively via
  `rapidocr-onnxruntime`. Adding a dependency means also adding a row to the README licence table
  (documented licensing is a scored hackathon rule).
- `docs/*.docx` can be file-locked by Word and block `git switch`; use `git switch --force` (the
  blob is committed and identical). Stale `.git/*.lock` files have bitten twice.

## Architecture

### The spine

`engine/extract.py::run_page` is the only orchestrator. Everything else is a stage it calls:

```
preprocess (Tier 0) → route → OCR (Tier 1) → layout map → validate + fuse
→ governor decides → retry rung → governor re-decides → escalate (Tier 2) → governor re-decides
```

The load-bearing pattern is **decide → spend the cheapest remaining rung → re-decide**. Every
candidate a rung produces re-enters validation and then the governor; nothing reaches the final
output without a validation stamp. `page.decisions[field]` accumulates the full `(state, reason)`
trail, which is what makes the pipeline auditable.

### The governor is the product

`engine/governor.py::decide` is a pure function of exactly four inputs: fused confidence, validator
verdicts, field policy, and attempt history. It emits only `AUTOMATED_STATES`;
`ACCEPT_WITH_OVERRIDE` is structurally unreachable from code (`engine/schemas.py::set_state` raises)
and requires `human_override()` with reviewer identity and reason.

**Cost decisions live in config, not in governor logic.** Thresholds are in
`configs/pipeline.yaml` (presets economy/balanced/accuracy, `active_preset: balanced`), field
criticality and validator requirements in `configs/field_policy.yaml`, prices in
`configs/prices.yaml`, engine selection in `configs/engines.yaml`. When behaviour needs to change,
change the YAML — adding a branch to `decide()` is almost always the wrong move.

### Module map

| Path | Role |
|---|---|
| `engine/schemas.py` | `FieldResult` / `PageResult` / 6-state model — the shared contract every stage speaks |
| `engine/preprocess.py` | Tier 0, signal-gated; records `transform_history` so bboxes replay the same math |
| `engine/router.py` | Free, OCR-free form ID via red-dropout-ink layout profiles; also owns `form_extent`, the shared coordinate frame |
| `engine/ocr/` | `paddle` (primary) + `tesseract` (retry, PSM-aware) behind one adapter interface |
| `engine/layout/` | Template regions in normalized [0..1] coords; overlap-based span assignment |
| `engine/validators/` | 15 deterministic healthcare validators; verdicts are governor signals, never fused into confidence |
| `engine/fusion.py` | Explainable weighted confidence (OCR + span sanity + quality + charset fit) |
| `engine/retry_rung.py` | Crop re-OCR with the secondary engine; engine agreement is computed here and only here |
| `engine/cropper.py` | The PHI trust boundary — refuses to emit an oversized crop rather than trusting a config flag |
| `engine/escalate.py` / `grounding.py` / `vision/` | The one paid rung; policy gate → crop → cache → call → grounding → revalidation |
| `engine/escalation/` | The single provider/transport implementation beneath `engine/vision`; providers are transport only |
| `engine/ledger.py` | Append-only JSONL cost/latency log; source of every reported number |
| `data_factory/` | Synthetic CMS-1500 + UB-04, 3 degradation tiers, exact bboxes, ink guardrail |
| `app/` | Streamlit demo; `service.py` is framework-neutral and calls `run_page` directly |
| `eval/` | Day-numbered harnesses, `eval/frozen/` (frozen synthetic evidence), `eval/official/` (organiser adapter) |

### The paid rung has one transport layer

`engine/vision/*_engine.py` is the **pipeline-facing contract** (`VisionResponse`) and nothing more —
a thin bridge. `engine/escalation/` is the **single provider implementation**: policy gate, bounded
retries, response hashing, cost accounting and audit live in `client.py`, and everything under
`providers/` is transport only (build a request, read an envelope). Parsing, grounding and costing
must never move into a provider, or a second provider becomes a second opinion about what a valid
answer is. Adding a provider is a transport subclass, one row in `providers/__init__.py::_KINDS`,
and a price row in `configs/prices.yaml`.

The canonical response schema is `value` / `visible_text` / `confidence` / `reason`. **`visible_text`
is an evidence channel, not a label** — grounding checks that the value's characters actually occur
in the model's own transcription, which is the primary anti-hallucination check. Never reduce it to
a boolean `visible`; that silently deletes the check.

The provider is **disabled by default** and `synthetic_data_only` is set. A real provider call costs
money and must never be made incidentally.

### Two template families, deliberately separate

`engine/layout/templates/*.json` are the **synthetic red-grid** templates, registered against
`router.form_extent` (red-ink mass quantiles). `engine/layout/templates/official/cms1500_02_12.yaml`
is the **official monochrome CMS-1500 (02-12)** family, registered by
`engine/layout/official_cms1500_registration.py` using long horizontal rules for vertical bounds and
band-local vertical segments for horizontal bounds. The synthetic form is a stylized approximation,
not a faithful reproduction of real CMS-1500 box geometry — never register one family with the
other's rules.

### Official organiser dataset (`eval/official/`)

Read-only, local-only adapter for the organiser sample; the dataset is **never copied into the
repo**. Repository outputs contain field names, booleans, counts and timings only — no OCR strings,
expected values, source filenames, crops, or PHI. Rendered diagnostics go to the gitignored
`eval/official/diagnostics/`.

`eval/official/splits/tier_a_split_v1.json` freezes a 3-document development set and an
**8-document holdout that must not be opened**. Current status is **DO NOT FREEZE** — do not open,
render, register, crop, OCR, or score the holdout without a new, explicit frozen-scoring task.
`tier_c_split_v1.json` freezes the UB-04 equivalent, and its **3-document holdout has already been
run once and is consumed**: the receipt is immutable, the run must never be repeated, and no
denominator, template, registration, normalization, dictionary, retry profile, validator, governor,
evaluator, split or manifest may be changed in response to its result.
`eval/official/cms1500_field_map.yaml` is the authoritative field map, guarded by
`tests/test_cms1500_field_map.py`, which re-derives every mechanical column from the code it maps.

## Hard rules

These encode defects already paid for. Re-litigating them costs a session.

1. **Never use Python `hash()` for reproducible seeds** — it is randomized per process. Use stable
   indices or crc32.
2. **The bbox-ink guardrail measures geometry, not legibility.** It compares each crop against its
   own 90th-percentile background. Never "fix" a failure by lowering an absolute darkness threshold:
   that passes today's images and silently loses drift detection on darker paper.
3. **Crop OCR asks Tesseract for PSM 6.** Default PSM 3 assumes prose and returns nothing for
   isolated glyphs (`patient_sex`, `line*_units`, `line*_diagnosis_pointer`) — exactly the fields the
   retry rung exists to rescue. The adapter default stays unchanged so the Day-4 bake-off path is
   untouched.
4. **Optional blank boxes are never escalated.** `optional: true` fields ACCEPT as empty and their
   validators return `INAPPLICABLE`, not `FAIL`. Paying a model to inspect a legitimately blank box
   is pure waste; hallucinating into it is penalised by the metric.
5. **On the CMS-1500 path use `billing_provider_npi`, not `provider_npi`** — the bare name resolves
   to the UB-04 policy entry. Likewise `total_charge` (CMS-1500 box 28) vs `total_charges` (UB-04
   box 47); unifying them breaks one form's policy lookup. A wrong field name does not raise — it
   silently governs the field under `defaults` and surfaces only as a slightly worse accuracy number.
6. **Do not tune thresholds after a freeze**, and do not weaken governor thresholds to convert
   conservatively-escalated-but-correct fields into accepts. Report the limitation instead.
7. **Do not weaken a test threshold to get green.** Both remaining known accuracy gaps were real
   defects found precisely because the gates held.

Full rationale for 1–4 is in `docs/assumptions.md` (numbered decision log); extend it rather than
re-deriving.

## Wording rules for anything user- or judge-facing

A judge will test these, so they are correctness constraints on generated prose and UI copy:

1. Tier-0's result is **pipeline recovery**, never "OCR uplift" — 0% → 99.4% on ugly pages because
   rotation correction makes routing and layout mapping viable, not because OCR got better.
2. The retry rung is **"local compute only" / "near-zero incremental cost"** — never "$0" or "free".
   It burns CPU, that CPU is priced in `configs/prices.yaml`, and every retry hits the ledger.
3. `offline-oracle` is a **deterministic test double**. Its accuracy is not evidence about any real
   model, and its cost is *projected* from token counts, never measured spend.
4. Label every number **MEASURED**, **PROJECTED**, or **CONFIGURED ASSUMPTION**. Cache hits and
   grounding rejections are reported separately so neither flatters the cost story.
5. The 99.716% headline is a **frozen synthetic** result. Never convert it into a real-claims,
   real-provider, production-scale, or official-dataset claim, and never let synthetic evidence
   stand in for an official number.
6. **Official results are reported per tier, never as one number.** Each tier has its own
   population, denominator and status, and they are not commensurable:

   | Tier | Form | Status |
   |---|---|---|
   | A | CMS-1500 (02-12) | Development only, ~46/77 normalized. **DO NOT FREEZE.** 8 holdout documents untouched; **no Tier A holdout score exists** |
   | B | mixed / attachments | Claim-page selection 4/4 and attachment rejection 15/15 are proven; **no complete field benchmark**, and it depends on the Tier A template |
   | C | UB-04 | **Consumed frozen holdout: 36/42 normalized (85.714%)**, critical 16/18 (88.889%), registration 3/3, 0 external calls, $0 measured spend, under a **provisional denominator policy** |
   | D | unstructured | Minimally implemented; exact extraction ~1/168 |

   Never combine these into a single "official accuracy" unless a valid frozen cross-tier
   methodology has been approved. Tier C's number always travels with the words *provisional
   denominator policy* and *consumed one-time holdout*; it is not a universal UB-04 benchmark.
7. **A provider adapter existing is not evidence of a real provider call.** `engine/escalation/`
   and both transports are implemented and tested against injected openers, but no real call has
   completed through the application path, measured provider spend is **$0**, and real-provider
   accuracy, latency and token cost are **unproven**. Say "implemented" or "wired", never
   "integrated with" or "running on" a named model. Offline-oracle output is never described as
   measured provider performance (see rule 3).

## Session conventions

- `HANDOFF.md` (newest session log at the top) and `docs/MEMORY.md` are the durable receipts. Update
  both at the end of substantive work, including the **next exact command**.
- Keep commits separated by kind: engine/feature, tests, evidence/results, docs/handoff. Do not mix
  a defect fix into unfinished feature work.
- Before staging, scan the diff for PHI, organiser values, source filenames, TIFFs, crops, overlays,
  OCR output, and generated datasets — none of these may ever be committed.
- Evidence files under `eval/frozen/` are frozen artifacts; regenerate them only via a deliberate
  freeze task.

### Git collaboration

This checkout is a **fork**, and the two remotes are not interchangeable:

| Remote | Repository | Role |
|---|---|---|
| `origin` | `bhavya-sri-khandrika-vsp/ClaimRoute-AI` | Personal fork — the only push target |
| `upstream` | `iamnawin/ClaimRoute-AI` | Shared trunk — **read-only; never push** |

Push feature work to a named branch on `origin` and let a PR carry it upstream. Never push to
`upstream/main`, and never push local `main` directly. Confirm after any push that `upstream/main`
is unchanged.

### Prohibited without a new, explicit task

- Making a **real (paid) provider call**, or enabling the provider by default.
- Opening, rendering, registering, cropping, OCRing, or scoring **any official holdout** — Tier A or
  Tier C. Tier C is additionally consumed and must never be rerun.
- Editing a frozen artifact: freeze manifests, holdout receipts, denominator policy, official
  benchmark results, governor thresholds, or the frozen synthetic benchmark.
- Committing PHI, organiser values, extracted values, source filenames, TIFFs, crops, overlays, OCR
  output, credentials, or generated datasets.
