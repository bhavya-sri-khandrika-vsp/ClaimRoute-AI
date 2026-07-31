# Cross-account recovery — `integrate/multimodal-final`

This document exists so a **different Claude account, with no chat history**, can pick up this
branch safely. It assumes nothing except a clone of the repository.

Read alongside: `CLAUDE.md` (permanent rules), `HANDOFF.md` (current state, newest entry at the
top), `docs/MEMORY.md` (durable findings), `docs/development/multimodal_adapter_status.md` (the
adapter in full).

## Identity

| Item | Value |
|---|---|
| Repository | `ClaimRoute-AI` |
| Branch | `integrate/multimodal-final` |
| Current commit | the commit carrying this revision — `docs: record the candidate-manifest digest correction` |
| Previous commit | `a0ae47e` — `eval: correct stale CRLF digests in CMS-1500 candidate manifest` |
| Branch base | `022490f` — `docs: record the integrated multimodal architecture` |
| Merge status | **not merged; no PR opened** |

### Remotes and their roles

| Remote | Repository | Role |
|---|---|---|
| `origin` | `bhavya-sri-khandrika-vsp/ClaimRoute-AI` | Personal fork. **The only push target.** This branch tracks `origin/integrate/multimodal-final`. |
| `upstream` | `iamnawin/ClaimRoute-AI` | Shared trunk, at `a2ffd69`. **Read-only. Never push.** |

Local `main` sits at `022490f` and is deliberately **unpushed**. `origin/main` is an older fork
state (`2e05052`) and is not the trunk — do not treat it as one.

## Completed implementation

The provider-independent Tier-2 multimodal escalation adapter is integrated and unified onto a
single transport layer. It produces **one candidate for one field crop** and returns a typed result;
the answer is a candidate, never truth, and re-enters validation and the governor like any other.

```
engine/escalate.py              the rung: policy gate, crop, rung cache, revalidation
  └── engine/vision/*_engine    pipeline-facing contract (VisionResponse), thin bridge
        └── engine/escalation/client.py    policy gate, retries, hashing, costing, audit
              └── providers/*              TRANSPORT ONLY — build a request, read an envelope
```

| Path | Role |
|---|---|
| `engine/vision/` | Pipeline-facing contract. Bridges only; `offline_engine.py` remains a deterministic test double with no transport to share. |
| `engine/escalation/client.py` | Policy gate, bounded retries, raw-response hashing, cost accounting, audit-safe records |
| `engine/escalation/contract.py` | Request/result types, strict parsing, usage, cost |
| `engine/escalation/cache.py` | Response cache — bill once, stay auditable |
| `engine/escalation/errors.py` | Ten typed categories; retryability decided once, centrally |
| `engine/escalation/providers/` | Transport subclasses plus deterministic fakes unreachable from config |

Reused rather than rebuilt: `engine/cropper.py` (the structural PHI boundary and PNG encoding),
`engine/grounding.py`, `engine/vision/base.py`, `engine/ocr/base.py::normalize_text`,
`engine/ledger.py`. The adapter adds **no dependency** — transport is `urllib` from the standard
library.

**Canonical response schema:** `value` / `visible_text` / `confidence` / `reason`. `visible_text` is
an evidence channel, not a label — grounding checks that the value's characters occur in the model's
own transcription. Do not reduce it to a boolean.

## Test evidence

| Suite | Result |
|---|---|
| Focused multimodal (`tests/test_multimodal_*.py`, 6 files) | **135 passed** |
| Focused multimodal + `tests/integration/`, sockets severed | **135 passed, 2 skipped** |
| Full suite, run in chunks | **337 passed, 2 skipped** (green since `a0ae47e`) |

Environment: Python **3.12.13**, `rapidocr-onnxruntime 1.4.4`, `onnxruntime 1.28.0`,
`opencv-python 5.0.0.93`, `pytesseract 0.3.13`, native **Tesseract 5.4.0.20240606**, numpy 2.4.6,
pillow 12.3.0.

The 2 skips are the opt-in real-provider smoke test, which stays skipped unless *both*
`CLAIMROUTE_REAL_PROVIDER_SMOKE=1` and a provider key are present.

**The full suite must be chunked on a 16 GB machine.** Each OCR-touching test builds an ONNX session
the process never releases, so a single-process run dies with onnxruntime `bad allocation` and the
failures land on whichever tests ran late. Memory exhaustion, not a defect.

## Resolved failure

`test_candidate_freeze_manifest_is_deterministic_and_nonvolatile` — **now passing** as of `a0ae47e`
(1 Aug 2026). The suite is green: **337 passed, 2 skipped**, chunked.

`eval/results/official_cms1500_freeze_manifest_candidate.json` was mixed-provenance: of its 14
entries, 11 held LF digests and 3 held CRLF digests (`configs/field_policy.yaml`,
`configs/pipeline.yaml`, `engine/governor.py`), so no checkout on any platform satisfied it. Adding
`.gitattributes` (`eol=lf`) took it from 3/14 correct to 11/14 without editing a committed hash; the
remaining three were corrected to their canonical LF values under explicit owner approval.

This was a **digest transcription correction, not a re-freeze**: the artifact declares
`candidate_only_not_frozen`, is read only by tests, gates no holdout and underwrites no scored
result, and the hashed content was provably unchanged (Git blobs identical to `8db227a`). No code,
config, threshold, split, benchmark or receipt changed, and the test itself was not modified. Full
provenance record: `docs/evaluation/official_cms1500_freeze_readiness.md`.

## Security proof

- **No real provider call has ever been made. Measured API spend: $0.**
- **Disabled by default.** With `enabled: false` no provider object is constructed, so a present key
  or a bad endpoint cannot cause a call either. Live bridges raise at construction rather than
  silently no-op'ing.
- **No network during tests.** A pytest plugin severs `socket.connect`, `connect_ex`,
  `create_connection`, `getaddrinfo` and `ssl.SSLContext.wrap_socket`; the suite then passes 135/135
  with 2 skips. The guard is verified directly rather than assumed: with it installed, each severed
  entry point is confirmed to be the blocking stub and to raise before reaching the OS, against
  reserved non-routable targets (RFC 5737 / RFC 6761). A pytest-wrapped version of that control
  hangs on Windows even with the guard installed — not root-caused, a probe harness rather than
  repository code, and nothing above depends on it.
- **Request policy, proven with the adapter deliberately ENABLED:** a full page and a half page are
  refused by `engine/cropper.py` before a request object can be constructed; a crop with no recorded
  source-page size is refused `UNSUPPORTED_IMAGE`; a non-synthetic request is refused
  `CONFIGURATION_ERROR`. Only a genuine small field crop reaches the provider path.
- **Nothing sensitive is persisted.** Raw responses are hashed and dropped; audit records report
  shape, not content; rejection reasons are reduced to audit-safe codes. The cache stores
  identifiers, hashes, token counts and the parsed answer — never crop bytes, raw bodies, or prompts.
- **Keys come from the environment only.** Config names an env var and never holds a value.
- Tracked diff contains no credentials, no PHI, no organiser source IDs, no extracted values, no
  crops. `.env` and the multimodal cache file are gitignored.
- **No frozen input changed** — no official holdout, Tier C input, receipt, denominator policy,
  benchmark result, governor threshold, or frozen synthetic artifact was read or modified.

## Provider status

Disabled by default; `synthetic_data_only` is set. Every transport path is verified against injected
openers, so authentication, real rate limits and real envelopes remain **unproven**. Whether
`gpt-5-nano` can read a 1-bit legacy CMS-1500 field crop at all is **unmeasured**. Accuracy on
escalated fields is **NOT MEASURED** and requires organiser-data governance to be resolved first.

## Prohibited actions

Do not do any of these without a new, explicit task from the repository owner:

1. Make a **real (paid) provider call**, or enable the provider by default.
2. Open, render, register, crop, OCR, or score **any official holdout** — Tier A or Tier C. The Tier
   C holdout ran once, is consumed, and **must never be rerun**.
3. Edit any frozen artifact: freeze manifests, holdout receipts, the Tier C denominator policy,
   official benchmark results, governor thresholds, or the frozen synthetic benchmark.
4. Push to `upstream/main`, or push local `main` directly.
5. Merge this branch.
6. Weaken a test threshold, or tune a threshold after a freeze, to turn a failure green.
7. Commit PHI, organiser values, extracted values, source filenames, TIFFs, crops, overlays, OCR
   output, credentials, or generated datasets.
8. Substitute the frozen synthetic 99.716% headline for any real-claims, real-provider,
   production-scale, or official-dataset claim.

## Exact next task

**Open the PR for `integrate/multimodal-final` into `upstream/main`.** The freeze-manifest decision
is closed (see "Resolved failure" above) and the suite is green, so nothing else blocks the PR.
Push to `origin` only and let the PR carry the branch upstream; never push `upstream/main`.

## Commands to run on arrival

```bash
# 1. Confirm where you are. Expect a clean tree on integrate/multimodal-final.
git status
git remote -v
git branch -vv
git log --oneline --decorate -10

# 2. Build the environment. Python 3.12 is required, not preferred.
uv venv --python 3.12
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
uv pip install --python .venv/Scripts/python.exe pytest

# 3. Confirm the native OCR binary. Not on PATH by design — importing the adapter is what
#    resolves it, so check it through the adapter rather than calling pytesseract raw.
.\.venv\Scripts\python.exe -c "import engine.ocr.tesseract_engine as t, pytesseract; print(t._BINARY, pytesseract.get_tesseract_version())"

# 4. Focused multimodal tests — no network, no key, no spend. Expect 135 passed.
#    NOTE: PowerShell does not glob for native commands. Expand the paths first:
#    $f = (Get-ChildItem tests\test_multimodal_*.py | ForEach-Object { $_.FullName })
#    .\.venv\Scripts\python.exe -m pytest @f -q
.\.venv\Scripts\python.exe -m pytest tests/test_multimodal_bridge.py tests/test_multimodal_cache.py tests/test_multimodal_client.py tests/test_multimodal_contract.py tests/test_multimodal_gemini.py tests/test_multimodal_provider.py -q

# 5. Full suite, CHUNKED. Running it in one process exhausts memory on 16 GB.
.\.venv\Scripts\python.exe -m pytest tests/test_day1.py tests/test_day2.py tests/test_day3.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_day5.py tests/test_day6.py tests/test_day7.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_day8.py tests/test_day9.py tests/test_day10.py tests/test_day11.py tests/test_day11_ui.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_official_cms1500_five_field_proof.py tests/test_official_cms1500_full_template.py tests/test_official_cms1500_registration.py tests/test_official_dataset.py tests/test_official_ocr_optimization.py tests/test_official_ub04_registration.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_cms1500_field_map.py tests/test_ub04_field_map.py tests/test_ub04_freeze_review.py -q
```

Always run from the repository root — several modules `open("configs/*.yaml")` with relative paths
at import time.

## Expected recovery report format

Report back with exactly these, and nothing invented:

```
Branch:                  <branch, and whether the tree was clean>
HEAD commit:             <sha> (matches / does not match this document)
upstream/main:           <sha> (unchanged / CHANGED — investigate)
Python version:          <version>
Tesseract version:       <version, or NOT INSTALLED>
Focused multimodal:      <passed / failed / skipped>
Full suite (chunked):    <passed / failed / skipped, per chunk and total>
Known failure present:   <yes/no — freeze manifest>
New failures:            <list, or NONE>
Real provider calls:     <count — expected 0>
Measured API spend:      <USD — expected $0>
Frozen inputs changed:   <yes/no — expected no>
Holdouts accessed:       <yes/no — expected no>
Next action taken:       <what you did, or BLOCKED and why>
```

If any of the four expected values above is violated — a real call, a changed frozen input, a
touched holdout, or non-zero spend — **stop and report it rather than continuing**.
