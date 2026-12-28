# PatramGuard — Which amount is actually due?

**BharatGen Patram Innovision 2026 · Track 3: Zero Silent Errors**  
**Approved operating modes:** **High-assurance (`B4`, default)** · **Balanced (`B3_v21 FULL`)**  
**Evaluated policy pins:** Base `33201c14df3de9466a6aa40c3fb29621326a21cfb785a287ba8b35750d45caeb` · `B3_v21` `6d9f5ab9a93b04f8e221ad03670ef60d5561309bdcf84107e0baa5ccadabf8e8`

## 1. Problem & Overview

Supplier invoices frequently print multiple monetary totals on the same page — subtotals, taxes, invoice totals, advances paid, credit notes, and a smaller remaining **balance due**. A single-pass vision-language model can read the wrong printed amount or fabricate an obscured figure with no warning.

**PatramGuard** pairs open-weight **BharatGen Patram 1.5 7B** document reading with deterministic financial verification and explicit tri-state routing:

| Status | Meaning & Operator Action |
|---|---|
| `accept` | Verified draft figure matching the requested task (`invoice_payable` or `receipt_total`). Reconcile with supplier ledgers before accounting entry. PatramGuard never initiates payment. |
| `review` | Conflict, incomplete evidence, unsupported equation, or technical read failure. No amount is approved; inspect the source document and reason codes manually. |
| `abstain` | Required target figure is missing, illegible, or cut off on the page. Obtain a legible, complete document; PatramGuard never back-calculates a missing printed amount. |

## 2. System Architecture

```text
Sanitized RGB Page (pixel-only allowlist; EXIF/metadata stripped; no labels/IDs)
        │
        ├──► Pass A (Direct JSON read, Patram 1.5 7B) ──────────────────────────► B0 (Direct baseline)
        │
        └──► Pass B (Independent summary-rows JSON transcript, Patram 1.5 7B)
                     │
                     ▼
             Deterministic Financial Verifier (patramguard/verify.py)
             • Role & currency alignment   • Prompt-injection guard
             • Exact decimal arithmetic    • Cutoff / illegibility checks
                     │
                     ├──► B3 (Original two-pass verifier comparison)
                     │
                     ├──► B4 (Default · High-assurance mode: requires passing equation)
                     │
                     └──► B3_v21 FULL (Balanced mode: bounded monotone recovery on
                          eligible B3 reviews — schema normalization/retry, independent
                          third read, high-res detail read, and veto-only summary crop)
```

- **Strict isolation:** Pass A, Pass B, and any recovery probe execute as independent single-turn prompts on sanitized RGB pixels (`patramguard.data.project_pixel_only`). No metadata, filenames, ground truth, or cross-pass chat history enters the model.
- **Fixed mode per request:** The operator selects **High-assurance (`B4`)** or **Balanced (`B3_v21`)** *before* the read, and that mode stays fixed for the entire request. PatramGuard never mixes policies by document type, never falls back from a failed strict check to a looser policy, and never selects among competing answers using benchmark outcomes.
- **Monotone safety invariant:** `B3_v21` recovery never modifies an existing `B3` acceptance or abstention, never lifts an arithmetic/currency/cutoff veto, and requires any replacement transcript to preserve all previously observed lines.

## 3. Policies Evaluated

| Mode / Policy | Role | Calls / Page | Behavior |
|---|---|---:|---|
| `B0` | Direct Patram baseline | `1.00` | Accepts Pass A direct JSON output directly; abstains only on explicit missing/unclear reads. |
| `B3` | Base verifier comparison | `2.00` | Requires Pass A and Pass B to agree on amount, role, and currency, with no arithmetic conflict, cutoff, or illegibility. |
| **High-assurance (`B4`)** | **Approved default mode** | `2.00` | Original frozen `patramguard.verify.decide(..., "B4")` on identical bound Pass A/B reads; requires B3 checks **plus** an applicable passing arithmetic equation (`checks.arithmetic == "pass"`), routing unsupported single-line totals to `review` (`NO_APPLICABLE_EQUATION`). |
| **Balanced (`B3_v21 FULL`)** | **Approved balanced mode** | `2.00–5.00` | Exact `recovery21.FULL` decision key; adds bounded monotone schema repair/retry, independent third read, 2,304 px detail read, and veto-only summary crop on eligible `B3` soft reviews. Never substitutes ordinary `B3` or `B3_v21_paired` (`STRETCH`). |
| `V25_FULL` | Experimental negative ablation | `2.00–5.00` | Not selected for deployment; retained in the comparison table below for transparency. |

## 4. Hardware Requirements

- **Live evaluation (`submission_eval.py`) and live web reviewer (`--operation-mode live`):** BF16-capable NVIDIA CUDA GPU. Tested reference hardware: **NVIDIA A100-SXM4-40GB** (CUDA 13.0, driver 580.82.07, Python 3.13), with measured peak memory **30.20 GiB allocated / 33.43 GiB reserved** at `--batch-size 8`. Lower-VRAM GPUs (minimum ~20–24 GB BF16 floor) should reduce `--batch-size` (e.g., `--batch-size 1` or `2`).
- **Offline verification, fixture demo & unit tests:** Standard CPU, Python 3.11+, ~2 GB RAM, no GPU or network required.

## 5. Model Access

PatramGuard uses open-weight **BharatGen Patram 1.5 7B** pinned to an exact 40-character Hugging Face commit SHA:

- **Model ID:** `bharatgenai/Patram1.5-7B`
- **Pinned Revision:** `02bef1fe7f87ee19288aacca852a7314567e3d96`
- **Decoding:** Greedy (`do_sample=False`), `bfloat16`, seed `24122026`

Model weights are **not** bundled in this repository. Each user must:
1. Request and receive authorized access on the [Patram 1.5 7B Hugging Face model card](https://huggingface.co/bharatgenai/Patram1.5-7B) (Apache 2.0 gated access).
2. Review the pinned revision's custom model code (`trust_remote_code=True`).
3. Supply their own Hugging Face read token via the environment (`export HF_TOKEN=...`). Never pass tokens as CLI arguments or commit them to files.

## 6. Installation (`uv`)

### GPU Environment (Live Patram Inference & Full 620-Request Benchmark)

```bash
uv venv --python 3.13 .venv-gpu
uv pip install --python .venv-gpu/bin/python \
  --index-url https://download.pytorch.org/whl/cu130 \
  torch==2.14.1+cu130 torchvision==0.29.1+cu130
uv pip install --python .venv-gpu/bin/python \
  --constraint requirements-gpu.txt -e ".[gpu,risk,dev]"
uv pip check --python .venv-gpu/bin/python
```

### CPU-Only Environment (Offline Reviewer Demo, Preflight Checks & Unit Tests)

```bash
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -r requirements.lock
uv pip install --python .venv/bin/python --no-deps -e .
```

## 7. Application Launch

PatramGuard ships a standalone Starlette + Uvicorn reviewer web application (`submission.application`) supporting **High-assurance (`B4`, default)** and **Balanced (`B3_v21`)** modes with strict live-vs-fixture separation, server-side image sanitization, withheld-evidence redaction, and live-only Draft JSON export gating.

### Live Patram 1.5 Mode (BF16 CUDA GPU + authorized `HF_TOKEN`)

```bash
export HF_TOKEN="hf_..."
uv run --no-project --python .venv-gpu/bin/python -m submission.application \
  --host 127.0.0.1 --port 8502 --operation-mode live
```

### Offline Fixture Demo Mode (CPU — Simulated Readings Only)

```bash
uv run --no-project --python .venv/bin/python -m submission.application \
  --host 127.0.0.1 --port 8502
```

Open `http://127.0.0.1:8502` in your browser. Choose a task (**Invoice payable** or **Receipt sale total**), confirm the operating mode (**High-assurance · B4** or **Balanced · B3_v21**; optionally set `--default-mode balanced` at startup), and upload a permitted single-frame image (PNG, JPEG, WebP, TIFF, or BMP; max 25 MiB / 64 MP) or inspect fictional examples (`examples/t01.png`–`t05.png`) in Fixture mode. Live mode never silently falls back to simulated fixture outputs.

## 8. Single-Command Evaluation

### Live 620-Request Public Benchmark (GPU + `HF_TOKEN`)

```bash
export HF_TOKEN="hf_..."
uv run --no-project --python .venv-gpu/bin/python submission_eval.py
```

This single command:
1. Verifies exact SHA-256 hashes of all frozen `patramguard/` runtime modules, `prompts/`, `recovery21/` files, fonts, and public manifests (`data/manifests/receipt_keys.json` and `data/manifests/roles.json`).
2. Reconstructs all 5 ordered suites (**620 requests total**) and verifies every suite's exact `(case_id, image_sha256, task)` digest against `recovery21/config.json`.
3. Executes fresh Patram 1.5 inference (no cached predictions reused as fresh runs), sharing bound Pass A / Pass B reads fairly across `B0`, `B3`, `B4`, and `B3_v21`.
4. Prints readable per-suite and combined strict + amount-only tables, paired comparisons, and shared vs. standalone cost accounting.
5. Writes an immutable archive under `paper_artifacts/runs/<run_id>/` and local traces under `local_traces/<run_id>/` per `AGENTS.md`.

### Additional Verification Commands (CPU-Safe)

```bash
# 1. Verify frozen hashes, pins, and deterministic stress (240) + roles (80) reconstruction:
uv run --no-project --python .venv/bin/python submission_eval.py --check-only --reconstruct-local

# 2. Offline T01-T05 software smoke test (simulated fixture reader — NOT Patram evidence):
uv run --no-project --python .venv/bin/python submission_eval.py --mode fixture

# 3. Verify integrity and completeness of any archived run (complete, partial, or failed):
uv run --no-project --python .venv/bin/python submission_eval.py --verify-run <RUN_ID_OR_PATH>

# 4. Run offline CPU release & application verification tests:
uv run --no-project --python .venv/bin/python -m pytest -v
```

## 9. Reviewed Exploratory Benchmark Results (Patram 1.5 7B, `N = 620`)

All rows below come from the reviewed aggregate comparison (`20261228_144618_audit_track3_receipts` / `20261228_143455_audit_r253_public620_cpu_closeout_analysis`) over the same **620 ordered requests** evaluated with `bharatgenai/Patram1.5-7B` (`02bef1fe7f87ee19288aacca852a7314567e3d96`, BF16, greedy) on an **NVIDIA A100-SXM4-40GB** (batch size 8).

### Combined 620-Request Comparison (Strict Invoices + Numeric Receipts)

| Mode | Correct (`C`) | Wrong (`W`) | Accepted (`A`) | Review (`R`) | Tech in `R` | Abstain (`U`) | Accuracy (`C/A`) | Coverage (`A/N`) | Review (`R/N`) | Follow-up (`(R+U)/N`) | Silent / 100 | 95% UB Err |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Direct Patram · `B0` | 432 | 68 | 500 | 80 | 0 | 40 | 86.40% | 80.65% | 12.90% | 19.35% | 10.97 | 16.38% |
| Base verifier · `B3` | 248 | 1 | 249 | 331 | 136 | 40 | 99.60% | 40.16% | 53.39% | 59.84% | 0.16 | 1.89% |
| **High-assurance · `B4` (default)** | **240** | **0** | **240** | **340** | **136** | **40** | **100.00%** | **38.71%** | **54.84%** | **61.29%** | **0.00** | **1.24%** |
| **Balanced · `B3_v21` (`FULL`)** | **303** | **1** | **304** | **276** | **81** | **40** | **99.67%** | **49.03%** | **44.52%** | **50.97%** | **0.16** | **1.55%** |
| Experimental · `V25_FULL` *(negative ablation)* | 228 | 0 | 228 | 352 | 81 | 40 | 100.00% | 36.77% | 56.77% | 63.23% | 0.00 | 1.31% |

- **`B4` vs. `B3_v21` trade-off:** `B4` made **240 approvals with 0 observed errors** and routed 380 requests to human follow-up (`54.84%` review, `6.45%` abstain). `B3_v21` made **304 approvals with 1 incorrect receipt total** — yielding **+63 correct drafts** and **+1 wrong approval** relative to `B4`, while cutting technical failures inside review from 136 to 81. Descriptive one-sided 95% exact upper error bounds are **1.24%** (`B4`) and **1.55%** (`B3_v21`).
- **Why `V25_FULL` was rejected (negative ablation):** `V25_FULL` failed its original 341-approval and zero-lost-correct engineering goals. Relative to `B3_v21`, it withheld the 1 wrong receipt approval **and** 75 correct approvals (`p = 1.0` exact two-sided McNemar on wrong approvals), recovered 0 cases, and triggered 0 settlement probes — ending with lower overall coverage (`36.77%`) than existing two-pass `B4` (`38.71%`).

### Public Benchmarks vs. Team-Created Stress & Role-Swap Split

| Subset | `N` | `B4` (`C / A`, Cov%) | `B3_v21` (`C / A`, Cov%) | `V25_FULL` (`C / A`, Cov%) |
|---|---:|---:|---:|---:|
| Public benchmark views (100 clean + 100 blurred invoices + 100 receipts) | 300 | **49 / 49** (`16.33%`) | **95 / 96** (`32.00%`) | 52 / 52 (`17.33%`) |
| Team-created stress (240) + role-swap pairs (80) | 320 | **191 / 191** (`59.69%`) | **208 / 208** (`65.00%`) | 176 / 176 (`55.00%`) |

- Public benchmark coverage is reported explicitly alongside combined totals (**16.33%** for `B4`, **32.00%** for `B3_v21`). `V25_FULL` approved 3 more public requests than `B4` (`52/300` vs. `49/300`), so `B4` does not dominate every subset.
- On the 40 swapped-label role pairs, `B4` got both pages correct on **39/40** pairs and `B3_v21` on **40/40** pairs.

## 10. Dataset Reconstruction & Attribution

The 620 ordered benchmark requests combine two pinned public Hugging Face datasets and two deterministic fictional synthetic suites (see [DATASETS.md](DATASETS.md) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)):

| Order | Suite | `N` | Source & Pin |
|---:|---|---:|---|
| 1 | `invoices` | 100 | `hyperbots-inc/synthetic-invoice-totals` @ `bc8c4904063f27b4853d1b72fab98e939760a1cc` (CC BY 4.0) |
| 2 | `invoices_blur` | 100 | Paired RGB `GaussianBlur(radius=1.2)` copy of `invoices` |
| 3 | `receipts` | 100 | `jsdnrs/ICDAR2019-SROIE` @ `bffe40c26759f3376ec2b3ae9031dbba54cd587c` (CC BY 4.0; Huang et al., arXiv:2103.10213), ordered 100 keys in `data/manifests/receipt_keys.json` |
| 4 | `stress` | 240 | Deterministic fictional GST invoices (`patramguard.stress`, seed `24122026`) |
| 5 | `roles` | 80 | Deterministic 40 swapped-label pairs (`patramguard.challenges` + `data/manifests/roles.json`) |

## 11. Expected Output Schema

Each invocation of `submission_eval.py` prints per-suite and combined metrics to stdout and writes an immutable directory `paper_artifacts/runs/<YYYYMMDD_HHMMSS>_<stage>_<tag>/`:

- `run_meta.json` — provenance envelope (identity, source/prompt/policy hashes, model & dataset pins, hardware & VRAM telemetry, shared/standalone call & token stats, `output_manifest` SHA-256s).
- `command.txt`, `console.log` — exact CLI invocation and secret-scrubbed stdout/stderr.
- `metrics.json`, `artifacts/results.json` — complete counts (`N, C, W, A, R, U, technical_failures`), strict & amount-only rates (`null` when `A == 0`), per-suite slices, paired McNemar & cluster-bootstrap CIs, and shared vs. standalone cost accounting.
- `artifacts/scores.csv` — flat machine-readable summary table (`N/A` when `A == 0`).
- `artifacts/design.json`, `artifacts/sealed.json`, `artifacts/errors.json`, `artifacts/progress.jsonl` — redacted execution design, sealed decision digests, error taxonomy, and incremental progress log.
- `local_traces/<run_id>/` (gitignored, local-only) — raw model responses, per-case traces, and resumable checkpoints.

## 12. Known Limitations & Scientific Disclosures

- **Exploratory post-hoc comparison (no independent validation):** Operating modes were selected after inspecting public 620 results. No independent `VAL25` held-out validation was performed, and the 620 requests are not independent documents (they include clean + blurred views of the same 100 invoices and repeated synthetic templates).
- **No zero-error guarantee:** "Zero Silent Errors" is the Track 3 challenge name, not a guarantee. Descriptive one-sided exact 95% upper error bounds (`1.24%` for `B4`, `1.55%` for `B3_v21`) do not establish deployment safety. Both Pass A and Pass B can still make the same mistake on a degraded or misleading page.
- **Execution lineage disclosure:** The source A100 evaluation (`20261228_134122_benchmark_r253_public620_direct_colab_resumed`) reused **68** scored prefix requests from `20261228_123828_benchmark_r253_public620_direct_colab_v2` and executed **552** fresh requests (`44.6 min` is resumed inference time only). The earlier progress file contained 68 matching prediction keys and 67 matching score acknowledgments (its final acknowledgment and original run metadata were missing), while CPU closeout separately confirmed all 68 scored rows matched. Execution used in-process scoring and chunk-level Drive sync (deviating from per-case Drive mirroring); external runtime release, total billing cost, and reserve waiver remain independently unconfirmed. Aggregate approval count equality between fresh `B3_v21` (`304`) and earlier historical v2.1 runs (`20261226_211728` / `20261226_221148`) does not establish bitwise equality of raw model outputs.
- **Coverage vs. review burden:** `B4` has `16.33%` coverage on the 300 public benchmark views (`136` technical reviews overall, largely Pass B JSON schema errors). `B3_v21` doubles public coverage to `32.00%` (`81` technical reviews) at the cost of 1 wrong receipt approval and extra recovery passes.
- **Disabled extensions:** `B0C` (no documented per-value confidence interface on pinned Patram 1.5), `B3E`/`B3ER` (0/10 localisation pilot reliability), and `B3R` (insufficient B3-accepted error examples) remain explicitly disabled and unavailable.
- **Renderer determinism:** Synthetic suite pixel hashes depend on Pillow (`11.3.0`) and system FreeType/HarfBuzz libraries; `submission_eval.py` fails closed on pixel drift.

## 13. Privacy & Licensing

- **Privacy:** Never upload real Aadhaar, PAN, banking, medical, or confidential documents. Keep `local_traces/`, `hf_cache/`, and `HF_TOKEN` strictly private; `.gitignore` excludes all local trace and cache directories.
- **Third-party notices:** See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for BharatGen Patram 1.5, Hyperbots, ICDAR 2019 SROIE, and bundled font licences (`patramguard/assets/fonts/`).
- PatramGuard source code is licensed under the [Apache License 2.0](LICENSE). Model, dataset and font terms are listed separately in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
