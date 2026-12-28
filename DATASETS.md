# Datasets, Synthetic Generators, and Attribution

PatramGuard evaluates only public benchmarks and 100% fictional synthetic documents generated deterministically from code. No real Aadhaar, PAN, banking, medical, or personal capture records are included in this release. Raw public receipt images and unredacted model traces are never committed to the repository and remain strictly local (`local_traces/`, gitignored).

## 1. Public Benchmarks (Fetched at Pinned Revisions)

| Suite | Count | Source & Pinned Revision | Attribution & Licence | Usage & Transformations |
|---|---:|---|---|---|
| `invoices` | 100 | `hyperbots-inc/synthetic-invoice-totals` @ `bc8c4904063f27b4853d1b72fab98e939760a1cc` (`test`) | Hyperbots Inc. · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | All 100 test pages evaluated under strict pixel-only projection (`invoice_payable`). |
| `invoices_blur` | 100 | Paired view of `hyperbots-inc/synthetic-invoice-totals` @ `bc8c4904063f27b4853d1b72fab98e939760a1cc` | Hyperbots Inc. · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Deterministic `PIL.ImageFilter.GaussianBlur(radius=1.2)` applied to sanitized RGB pixels without resizing; reported separately from clean invoices. |
| `receipts` | 100 | `jsdnrs/ICDAR2019-SROIE` @ `bffe40c26759f3376ec2b3ae9031dbba54cd587c` (`test`) | Huang et al., [ICDAR 2019 SROIE](https://arxiv.org/abs/2103.10213); converted by jsdnrs · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Transfer task (`receipt_total`), exact numeric sale total only. Uses the fixed ordered 100 dataset key IDs in `data/manifests/receipt_keys.json` (SHA-256 `6cd5bad8...`). Evaluation stops if any pinned key is missing or ineligible. No raw receipt images or text are stored in this repository. |

## 2. Project-Generated Fictional Synthetic Benchmarks

| Suite | Count | Generator & Pin | Description |
|---|---:|---|---|
| `stress` | 240 | `patramguard/stress.py` (`generate_stress_specs(seed=24122026)` + `render_invoice`) | 100% fictional Indian GST invoices across 6 scenarios (advances, tax/discounts, round-off, conflicts, missing/obscured balances, emphasis distractors) and multiple synthetic layouts. |
| `roles` | 80 | `patramguard/challenges.py` (`render_role_swap_pair`) + `data/manifests/roles.json` (SHA-256 `15f67ea2...`) | 40 swapped-label invoice pairs (80 shuffled pages) with byte-identical numeric and background pixels outside the two swapped label rectangles (`Advance paid` / `Balance due`). Missing PNGs are reconstructed deterministically on demand and verified against pinned per-image SHA-256 hashes. |

## 3. Fictional Example Images (`examples/`)

`examples/t01.png` through `examples/t05.png` are deterministic synthetic invoices rendered from `patramguard.stress.build_smoke_specs()` with zero EXIF/embedded metadata (`PIL.Image.info == {}`). They use 100% fictional supplier/buyer names and fictional GSTINs.

## 4. Bundled Open-Source Fonts (`patramguard/assets/fonts/`)

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and the bundled licence files (`OFL-Noto.txt`, `OFL-Indic.txt`, `LICENSE-DejaVu.txt`). Exact pixel digests for synthetic suites (`stress` and `roles`) depend on Pillow (`11.3.0`) and system FreeType/HarfBuzz shaping versions; `submission_eval.py` fails closed on pixel-hash drift.
