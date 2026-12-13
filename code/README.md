# Campaign agent

## Reproducing the submitted decision file

Extract code.zip directly into code/ beside the unchanged dataset/ folder. Use Python 3.14 with the pinned dependencies below. On Windows use the installed system OCR language pack. In a fresh checkout run these commands from its root.

```powershell
python -m pip install -r code/requirements.txt
python code/reproduce.py
```

Reproduction reads the scored traces under evaluation/traces, validates observations and evidence, retrieves each case, repeats the deterministic solver and independent checks, then writes a new output.csv only if the CSV hash matches. It requires a complete production archive and an unused destination. It uses the original recorded model outputs. No additional API charges occur on replay. A new live run can differ from the captured outputs due to Gemini sampling, OCR and codec versions.

Production uses production.py with the unbilled Gemini Developer API profile. Only identical interpretation inputs and visual batches may share responses. The semantic selector sees brief, current approval text, assignment design and original frame observations. It selects restrictions and one proposed change. Each case independently resolves monetary values, evidence dates, comparisons and constraints. Simpler unambiguous requests use the deterministic route. The evaluator checks retrieval, commercial authority, feasible amounts, comparison arms, placement witnesses and timing independently. REVIEW preserves unresolved judgment and FAIL blocks packaging. The production usage report includes actual model calls, cache reuse, tokens, unknown usage and cost. Offline rehearsal has no live inference and cannot create submission files.

## Development history and optional diagnostics

The earlier pilot and alternative provider commands below are development references only. Use the reproduction command above for the supplied run.

Python 3.14 was used for development. Run from the checkout root with the supplied `dataset/` next to `code/`. The program never needs write access to the input directory. A clean installation in an environment outside the submission is recommended.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r code/requirements.txt
.\.venv\Scripts\python.exe code/main.py --split baseline --evaluate
.\.venv\Scripts\python.exe code/main.py --split development --evaluate
$env:PYTHONPATH = "code"
.\.venv\Scripts\python.exe -m unittest discover -s code/tests -v
```

On other platforms use the environment's Python and set PYTHONPATH to code for unit tests. Windows OCR uses Python WinRT and a local recognizer language. On other systems the optional Tesseract command on PATH provides text detection. OCR availability, language packs and version differences can affect observations.

## Workflows

- The default baseline runs the first sample. Development uses 28 samples. The nine reserved samples are 03, 13, 17, 25, 26, 27, 32, 636 and 637. Use `--split reserved` only after freezing development. They were inspected in Phase 1 and are not blind. No prediction code reads worked answers.
- The public function `campaign.agent.decide(store, request, provider)` returns a validated plan and trace. The batch runner creates a fresh CSV from these results in input order. Use `--dataset` for an alternate source directory and `--work` for an independent reproduction. The API uses a single worker for predictable accounting. Matching fingerprints resume completed traces. A separate work directory forces fresh execution.
- Offline mode performs retrieval, numerical decisions and selected OCR and copy checks. It is explicitly a development baseline. It cannot establish full semantic or visual correctness. Offline generation of a scored submission is disabled.
- The runner prints the run directory under `.phase-work/runs/<split>/<fingerprint>/`. It contains per-case JSON traces, a manifest with output hash, a usage report, sample CSV and optional verdicts and evaluation report. The Gemini pilot uses a separate SQLite usage ledger. An interrupted call with missing telemetry blocks automatic resumption. Never stage local working files wholesale.
- For an independent rerun of just the audit, set PYTHONPATH to code and run `python -m evaluation.main RUN_DIRECTORY`. A FAIL returns a nonzero exit. REVIEW requires adjudication even when machine checks passed. Comparison and creative count agreement are structural checks only.

## Model configuration

Phase 4A permits the Gemini Developer API on a confirmed unbilled project only. The old paid launch path is disabled. Use the [Gemini Stage A procedure](#gemini-stage-a) and the checked-in code/gemini.free.json template. There is no key in this file. The application does not turn on billing, check cloud account entitlements or switch models on quota exhaustion. No scored or reserved run is part of this procedure.

## Implementation map

| File | Responsibility |
|---|---|
| main.py | Command-line selection and explicit inference and scored-run gates |
| campaign/schema.py | Strict Pydantic requests, metrics, comparisons, placements, evidence and output |
| campaign/store.py | Parameterized read-only SQLite access, brief discovery, source IDs and publication filters |
| campaign/terms.py | Contract for signed prices, shared limits, additional audits, inventory, reservations and visual conditions |
| campaign/evidence.py | Effective limits, snapshots, qualification, pooling, rates, bounds and candidate exclusions |
| campaign/optimize.py | Cent-based branch search, linear marginal allocation, fixed blocks and incompatible packages |
| campaign/comparisons.py | Reconstruct recorded arms, inspect changed dimensions, compute proposed costs, inventory and readout dates |
| campaign/media.py | Ordered image decoding, original video timestamps, bounded windows, hashes and local OCR |
| campaign/provider.py | Prompts, configurable transport, visual and semantic contracts, citation checks, cache and metering |
| campaign/briefing.py | Offline source-based supporting calculations and copy-test selection |
| campaign/agent.py | Per-request orchestration, decisions, references, rationale and traces |
| campaign/runner.py | CSV writer, fingerprinting, resume, usage aggregation and manifest |
| evaluation/audit.py | Independent archive reads, evidence reconstruction, numerical consistency, independent optimization and corruption checks |
| evaluation/special.py | Independent proposal fee, inventory and timing checks for recognized terms |
| evaluation/oracle.py | Exact independent simplex, integer branching, whole-option enumeration, guard and margin reconstruction |
| evaluation/claims.py | Scope and citation checks, presentation time, source frames and experiment rules |
| campaign/authority.py | Restrict model-proposed commercial, visual and audit terms to supporting sources |
| campaign/billing.py | Durable preflight reservations and usage settlement |
| campaign/facts.py | Resolve numerical rationale slots against the selected placement and evidence |
| pilot.py | Eight development requests and two synthetic inputs |
| benchmark.py | Instrument fresh development runs without enabling inference |
| evaluation/sample.py | Frozen sample partition and semantic numeric comparison with worked plans |
| evaluation/main.py | File integrity, per-case verdicts and report formatting |
| tests/test_engine.py | Synthetic arithmetic, uncertainty, constraints, contract validation and comparison tests |
| tests/test_integration.py | Actual media, SQLite cutoff, API, safety gates and evaluator mutation tests |

## Phase 3 checks

Run the offline pilot with `python code/main.py --split pilot --evaluate`. The pilot has eight worked examples and two synthetic inputs. Only the eight worked cases have sample comparison results. The synthetic cases go through a separate read of their input fixture in the auditor. Use `python code/benchmark.py code .phase-work/fresh-benchmark` from the repository root with a **new** destination for each timing run. The second argument identifies the source tree and the third is the work directory. It collects wall time including evaluation, peak traced Python memory and character counts for two reconstructed text payloads. It never invokes inference.

## Gemini Stage A

Only use an AI Studio key tied to a **Free Tier project with no linked billing account**. Check the project's billing tier, organization policies, remaining quotas and suitability of the campaign data for Google's unpaid service terms in AI Studio. Never use a paid-project key. A model identifier alone cannot enforce free pricing. For earlier work, the legacy paid launcher and direct hosted runner are disabled.

From the checkout root in a fresh interactive Windows PowerShell console, use the isolated SDK installation prepared on this computer. No script execution policy change is needed.

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONPATH = '.phase-work/phase4a/sdk;.phase-work/decoder;.phase-work/ocr;code'
python code/gemini_pilot.py prepare
if ($LASTEXITCODE -ne 0) { throw 'Offline preparation failed' }
python code/gemini_pilot.py status
if ($LASTEXITCODE -ne 0) { throw 'Check the quota journal' }
```

For a fresh installation instead, use the venv instructions at the top of this page, set PYTHONPATH to code only and use the venv Python executable in all commands.

After a code change, run prepare again because the baseline fingerprint includes source files. A historical rejection remains visible in last_http_error even after a later success. A null diagnostic means the old journal recorded only the HTTP code. New errors include an allowlisted provider status, reason and diagnostic category when available. Only recognized safe messages are retained. The category is a local interpretation. No raw exceptions or headers are needed. An identical rejected request stays blocked. A corrected schema produces a different request hash while preserving cumulative attempt counts.

The next command **sends real requests**. Use it only after verifying project status and authorizing the free Stage A pilot. Do not run it in an unattended terminal. The process refuses inherited GEMINI_API_KEY and redirected input. Enter the key only when the hidden prompt appears. It is placed briefly in the Python process environment under GEMINI_API_KEY and removed immediately after client construction. It never needs to be typed at a PowerShell prompt. Do not use setx, write a key to a file, paste it into chat, or print environment variables.

```powershell
python code/gemini_pilot.py stage-a --enable-free-inference --confirm-unbilled-free-project
if ($LASTEXITCODE -ne 0) { throw 'Stop. Check quota status before retrying.' }
```

### Offline replay after the explanation has completed

With the environment configured above, use these commands if every Gemini call is already in the journal.

```powershell
python code/gemini_pilot.py prepare
if ($LASTEXITCODE -ne 0) { throw 'Offline preparation failed' }
python code/gemini_pilot.py replay
if ($LASTEXITCODE -ne 0) { throw 'Offline replay stopped. Preserve the journal.' }
```

Replay opens the journal read-only, never constructs a Gemini client and stops on a cache miss. It verifies the original responses separately from the deterministic explanation and emits the Stage A artifacts with their original call IDs. A previous completed trace for the same fingerprint is rechecked. Check measurements.json and verdicts.json for the validation result. The replay command finishing does not imply a PASS. A pending model question or incomplete human review still blocks validation. Never relaunch inference to resolve a local review requirement.

### Resume after a completed Gemini contract

In the same configured PowerShell session, run the offline preparation above after any code change. Check the existing response without inference or a key.

```powershell
python code/gemini_pilot.py check-contract
if ($LASTEXITCODE -ne 0) { throw 'Stop. Check the existing semantic checkpoint.' }
```

Only when authorized to send the remaining requests to an unbilled project, use this command **instead of** the initial launch.

```powershell
python code/gemini_pilot.py stage-a --require-cached-contract --enable-free-inference --confirm-unbilled-free-project
if ($LASTEXITCODE -ne 0) { throw 'Stop. Inspect the local diagnostic and status.' }
```

The resume flag prevents a new contract request on a cache miss. It permits subsequent vision and explanation requests. The original response stays in the journal. The trace records which observations were excluded from the rules and any explicit client obligations missed by the model. Review these against original evidence. The response digest and the effective decision contract are checked separately. A structurally valid response may still contain semantic errors.

Inspect measurements.json, evaluation.md, usage_report.md, traces/case_01.json and the original media. In the generated review.json leave binding unchanged. Use JSON true, false or null per criterion, with independent evidence_notes identifying the sources and timestamps. Set reviewed_all_reasons to true only when every issue has been assessed. Re-evaluate locally with the following commands.

```powershell
python code/gemini_pilot.py status
python code/gemini_pilot.py review
```

The independent REVIEW verdict is preserved. There is no automatic next stage. After an interruption run status first. Preserve .phase-work/phase4a/quota.sqlite and all traces. Completed, validated calls are reused by request identity. An uncertain send blocks further calls pending reconciliation. Do not delete the ledger or rotate keys to reset quotas. HTTP 429 delays respect server guidance and daily cooldowns. The journal counts attempts in this checkout, not unrelated project traffic.

| New module | Responsibility |
|---|---|
| gemini_pilot.py | Offline preparation, free-only Stage A, live verification and status |
| campaign/gemini.py | Official SDK requests, strict local parsing, observations and explicit retries |
| campaign/gemini_quota.py | Transactional application ledger, cache and Pacific-day limits |
| campaign/gemini_pair.py and gemini_inventory.py | Offline pairing inventory and individual-equivalence gate only |

## Interpretation limits

A model can misread a quoted rule or omit an important condition. A supported number can still be attached to the wrong claim. The evaluator checks source membership, arithmetic and multiple concrete corruption classes, and routes unresolved semantic, visual, cohort and complex optimality questions to review. It does not certify free-form prose or prove every special-case optimum. For confounded experiments compare full variants. Pool only compatible arms. Pending and measured zero remain distinct. A proposed experiment never reduces the reported residual. The forecast uses the requested rounding for full quotes. Divisible capacity assumes the historical qualifying rate when no embedded allowance is stipulated. No audio transcription is performed. Images and sampled video frames cannot establish that a cue was absent from every instant.
