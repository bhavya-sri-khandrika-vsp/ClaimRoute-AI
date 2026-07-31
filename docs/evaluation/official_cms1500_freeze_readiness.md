# Official CMS-1500 freeze readiness

## Decision

**DO NOT FREEZE.** OCR optimization materially improved development performance, but 31/77
populated fields remain unresolved and six checkbox values remain confidently misclassified.

## Ready

- 41/41 eligible official names have normalized coordinates.
- 123/123 development crop instances are geometrically correct.
- Official and synthetic template paths remain separate.
- The evaluated service-line cap is explicitly three; lines 4-6 are absent.
- Ambiguous, unsupported, unscored, and no-expected-output fields are absent.
- Retry evidence now re-enters fusion, validation, and the governor.
- Candidate SHA-256 generation is deterministic.
- Holdout access remains zero.
- Field-family retry profiles, shared page OCR, typed candidate ranking, and validated early stop
  are deterministic and covered by synthetic tests.
- Development normalized accuracy improved from 32/77 to 46/77; critical accuracy improved from
  17/41 to 26/41.
- Latency fell from 119,186.826 to 63,523.322 ms/page and local cost fell from $0.001655373 to
  $0.000882268/page.

## Blocking freeze

- Normalized development accuracy is 46/77 (59.7403%).
- Critical-field accuracy is 26/41 (63.4146%).
- Retry resolves 37/60 attempts (61.6667%).
- 31 populated instances remain unresolved.
- Full local processing still takes 63.523 seconds/page and $0.000882/page.
- Checkbox marks, diagnosis codes, insured IDs, dates, and label-heavy text remain blockers.
- Two correctly normalized retry cases remain below the unchanged Balanced accept threshold;
  retain them as calibration questions until extraction confidence is improved.

## Candidate freeze inputs

`eval/results/official_cms1500_freeze_manifest_candidate.json` records deterministic SHA-256
hashes for the template, registration, extraction, normalization, field map, OCR/governor policy,
validators, evaluator, prices, and split manifest. It is explicitly `candidate_only_not_frozen`.
The hashes define what would be reviewed later; they do not authorize or execute holdout scoring.

## Digest provenance — CRLF correction

Three of the fourteen candidate digests were generated on a CRLF checkout and were corrected to
their canonical LF values. This was a **digest transcription correction, not a re-freeze**: the
artifact remains `candidate_only_not_frozen`, authorizes no holdout execution, and the decision
above remains **DO NOT FREEZE**.

| Path | Superseded (CRLF-era) | Canonical (LF) |
|---|---|---|
| `configs/field_policy.yaml` | `f08543f7f07c97a46c1c171960578d46e4f87d98114ad224353beb94c86244bd` | `4a5536cafa9a6042347006bb2b6ed10ac1cd0e6d16e5ca7a18b1cb01ab904478` |
| `configs/pipeline.yaml` | `dfb8afaef089ee08720d96d37b6c92717874320d184a9c90d67957058ddb4811` | `e0a262d574a5542554af83f36da59ea030a1e4bf43e00071de82a0c5b872076d` |
| `engine/governor.py` | `04ad46057364f79beadcccea9423f50bfa578ad3655c3b2296a02c6edd52e1b2` | `07628490a92539a8039d8afdba7f512b7863ea94554d2e2ae9487b5c4797a5a2` |

**The hashed content never changed.** Each superseded digest is byte-exactly the CRLF rendering of
the same file content, and the Git blob for each input is unchanged since the manifest was last
written at `8db227a`:

```
configs/field_policy.yaml  36b839a21e86a12864d8579d5de3592058df150c
configs/pipeline.yaml      e6667177885deee2d31620eff049b44d4e6fdc86
engine/governor.py         b589d316a4d4ca787815fe9f2dca00366d667035
```

Cause: `eval/official/freeze_readiness.py` hashes raw bytes with no newline normalization, and the
manifest was refreshed incrementally — each refresh rewrote digests only for files that commit had
edited, which land on disk as LF. These three retained CRLF-era digests precisely because official
CMS-1500 work never modified governor thresholds or field/pipeline policy. Adding `.gitattributes`
(`eol=lf`) took the manifest from 3/14 to 11/14 satisfiable without editing a hash; it could not
close the remaining three, whose digests were never LF digests to begin with. The manifest now
verifies 14/14 on any platform.

No code, configuration, threshold, template, field map, validator, evaluator, split, denominator
policy, benchmark result or receipt was changed, and no holdout document was opened. The Tier C
frozen manifest is independent of this artifact and continues to verify 18/18. `Tier C` hashing
(`eval/official/ub04_freeze_review.py::stable_sha256`) normalizes newlines before hashing and is
structurally immune to this class of defect; adopting the same for the CMS-1500 candidate would be
a code change and is deliberately out of scope here.

## Required next gate

Review the remaining development clusters and the refreshed candidate hashes before any separate
freeze decision. Do not open the holdout until a freeze commit is explicitly approved.
