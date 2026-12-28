# Third-Party Notices, Model Terms, and Font Licences

> PatramGuard source code is licensed under the [Apache License 2.0](LICENSE). The following terms apply separately to third-party models, datasets and fonts.

## 1. Document Reading Model

- **BharatGen Patram 1.5 7B** (`bharatgenai/Patram1.5-7B`)
  - **Pinned revision:** `02bef1fe7f87ee19288aacca852a7314567e3d96`
  - **Source:** https://huggingface.co/bharatgenai/Patram1.5-7B
  - **Model card licence metadata:** Apache 2.0 with gated repository access and custom remote code (`trust_remote_code=True`).
  - **Distribution:** Model weights are **not** redistributed in this repository. Each user must request authorized access directly on Hugging Face, review the pinned revision's code, and supply their own read token (`HF_TOKEN`).

## 2. Public Benchmark Datasets

Both public benchmark datasets are retrieved directly from Hugging Face at their pinned commit SHAs during live evaluation. No raw benchmark images or raw receipt text are redistributed in this repository.

1. **Hyperbots Synthetic Invoice Totals**
   - **Source:** https://huggingface.co/datasets/hyperbots-inc/synthetic-invoice-totals
   - **Pinned revision:** `bc8c4904063f27b4853d1b72fab98e939760a1cc` (`test` split, 100 pages)
   - **Attribution:** Hyperbots Inc.
   - **Published licence:** CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)
   - **Modifications:** Evaluated on clean RGB pixels (`invoices`, 100 pages) and on a deterministic paired RGB Gaussian blur copy (`Pillow.ImageFilter.GaussianBlur(radius=1.2)`, no pre-blur resize; `invoices_blur`, 100 pages).

2. **ICDAR 2019 SROIE (jsdnrs edition)**
   - **Source:** https://huggingface.co/datasets/jsdnrs/ICDAR2019-SROIE
   - **Pinned revision:** `bffe40c26759f3376ec2b3ae9031dbba54cd587c` (`test` split)
   - **Original dataset citation:** Zheng Huang et al., *ICDAR2019 Competition on Scanned Receipt OCR and Information Extraction*, ICDAR 2019 (https://arxiv.org/abs/2103.10213).
   - **Published conversion licence:** CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)
   - **Modifications:** Deterministic 100-receipt subset identified solely by dataset key IDs in `data/manifests/receipt_keys.json` (no raw receipt images or text stored), screened for parseable sale totals and prohibited PII terms prior to inference.

## 3. Bundled Open-Source Fonts (`patramguard/assets/fonts/`)

The synthetic invoice and role-swap renderers require deterministic typography. The following nine font files and their complete licence texts are included unmodified under `patramguard/assets/fonts/`:

| Font files | Attribution & Licence | Licence file |
|---|---|---|
| `NotoSans-Regular.ttf`, `NotoSans-Bold.ttf`, `NotoSans-Italic.ttf`, `NotoSerif-Regular.ttf`, `NotoSerif-Bold.ttf` | The Noto Project Authors — SIL Open Font License 1.1 | `patramguard/assets/fonts/OFL-Noto.txt` |
| `NotoSansDevanagari-Regular.ttf`, `NotoSansMalayalam-Regular.ttf` | The Noto Project Authors — SIL Open Font License 1.1 | `patramguard/assets/fonts/OFL-Indic.txt` |
| `DejaVuSansMono.ttf`, `DejaVuSansMono-Bold.ttf` | Bitstream Vera / DejaVu Fonts Free License | `patramguard/assets/fonts/LICENSE-DejaVu.txt` |
