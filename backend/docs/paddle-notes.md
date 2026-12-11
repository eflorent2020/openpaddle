# PaddleOCR / PP-StructureV3 — Phase 0 spike notes

> Date: 2026-12-10 · Machine: Debian 13 (trixie) x86_64, 16 cores, 5.7 GiB RAM, **no GPU** ·
> Python 3.13.5 (system). Per PROMPT.md §3.3, the Phase 5 adapter **must be coded from this
> note**, not from memory. Everything below was verified against the *installed* packages
> (source inspection) or measured by running them, except where marked *docs*.
> Artifacts: `spike/` (scripts, samples, outputs, `requirements-spike.txt`), `models/` (cache).
> **`spike/` was removed from the tree before the alpha deployment**; every `spike/…` path
> below refers to commit `69c034d` (restore with `git checkout 69c034d -- spike/`, e.g. to
> re-run the spike before a paddle upgrade). The recorded samples and results the tests use
> live in `tests/fixtures/paddle/` (`sample_{en_table,fr}.png`, `sample_{en_table,fr}_res.json`).

---

## 1. Verified versions & licenses (PyPI + Paddle wheel index, 2026-12-10)

| Package | Latest stable | License | Python | Notes |
|---|---|---|---|---|
| `paddleocr` | **3.8.0** | Apache-2.0 | ≥3.9 | Depends on `paddlex[ocr-core]>=3.8.0,<3.9.0`. PP-StructureV3 needs the `ocr` extra of paddlex (officially via `paddleocr[doc-parser]`, which also pulls `genai-client`/openai — only needed for LLM pipelines, not PP-StructureV3). |
| `paddlepaddle` (CPU) | **3.3.1** latest, but **pin 3.2.2** | Apache-2.0 | cp39–**cp313** wheels on PyPI (`manylinux1_x86_64`) | 3.3.0/3.3.1 have a oneDNN PIR regression breaking PP-StructureV3 (§8). **3.2.2 installed & verified** in this spike on Python 3.13.5. |
| `paddlepaddle-gpu` | **3.3.1** (cu118/cu126), **3.4.0** (cu129/cu130) | Apache-2.0 | cp313 linux wheels exist | **Not on PyPI for 3.x** (PyPI stuck at 2.6.2). Install from `https://www.paddlepaddle.org.cn/packages/stable/cu118/` (or `cu126`, `cu129`, `cu130`). ⚠ GPU index has 3.4.0 while PyPI CPU latest is 3.3.1 — pin both deliberately. |
| `python-docx` | **1.2.0** | MIT | ≥3.9 | Also a dependency of `paddlex[ocr]` (same version). |
| `pdfplumber` | **0.11.11** | MIT | ≥3.8 | On `pdfminer.six`. Not installed in spike (not needed for Phase 0). |
| `pypdfium2` | **5.15.2** | BSD-3-Clause / Apache-2.0 (pdfium: BSD) | ≥3.6 | Also a dependency of `paddlex[ocr-core]` (`>=4`) — same version resolved. |
| `fastapi` | **0.167.0** | MIT | **≥3.11** | Not installed in spike. |

GPU runtime requirements (*docs*, PaddleOCR `paddlepaddle_installation.en.md`):
- `cu118`: CUDA 11.8, cuDNN 8.9, TensorRT 8.6 — NVIDIA driver ≥ **450.80.02** (Linux).
- `cu126`: CUDA 12.6, cuDNN 9.5, TensorRT 10.5 — driver ≥ **550.54.14** (Linux).
- The pip wheels **bundle the CUDA runtime/cuDNN**; only the host *driver* version matters.
  Docker GPU target can therefore be a slim `nvidia/cuda:12.6.*-cudnn-runtime` base (or even plain
  python + wheel) with the NVIDIA Container Toolkit; official Paddle images also exist
  (`paddle:3.0.0-gpu-cuda12.6-cudnn9.5-trt10.5`). GPU runtime **not verified here (no GPU on this machine)**.

### Installed transitive stack (spike venv)

`paddlex 3.8.0` (Apache-2.0), `numpy 2.3.5` (BSD-3), `opencv-contrib-python 4.10.0.84`
(Apache-2.0, **pinned ==** by paddlex), `pandas 3.1.2` (BSD-3), `pydantic 2.14.4` (MIT),
`scipy 1.18.1`, `scikit-learn 1.10.0`, `lxml 6.2.1`, `beautifulsoup4 4.15.0`, `Pillow 13.0.0`
(MIT-CMU), `sentencepiece 0.2.2`, `tokenizers 0.23.3`, `tiktoken 0.14.0`, `modelscope 1.40.3`,
`huggingface-hub 2.7.0`, `aistudio-sdk 0.3.9` (model download backends).

**D12 license flags (no AGPL/GPL found):**
- `python-bidi 0.6.12` — **LGPL** (used for Arabic/Hebrew bidi reordering). LGPL is acceptable
  per D12 only if dynamically used + justified: it is imported as a normal Python module
  (dynamic linking equivalent), unmodified, replaceable. Justify in README license table.
- `crc32c 2.9.post0` — **LGPL-2.1-or-later** (checksums in download stack). Same treatment.
- `cssutils 2.15.0` and `encutils 1.0.0` — **LGPL-3.0-or-later** (pulled in by `premailer`, a
  paddlex `ocr` extra used for HTML/Word export helpers we don't call). Same dynamic-use
  treatment as python-bidi; listed in ARCHITECTURE §12. (Missed in the first audit.)
- `certifi` — MPL-2.0 (file-level copyleft, CA bundle; fine for SaaS, note it).
- `tqdm` — MPL-2.0 AND MIT (dual; choose MIT).
- **Native libraries bundled inside `opencv-contrib-python` 4.10.0.84** (the wheel's
  `opencv_contrib_python.libs/`, inspected): FFmpeg (`libavcodec/avformat/avutil/swscale/
  swresample`, LGPL-2.1+ builds), Qt5 (`libQt5Core/Gui/Widgets/Test/XcbQpa`, LGPL-3.0),
  `libxcb-*`/`libX11-xcb`, `libvpx` (BSD), OpenBLAS (BSD), libpng, `libgfortran` (GPL-3.0 **with
  the GCC Runtime Library Exception** — not copyleft for linked programs), `libquadmath`
  (LGPL-2.1), and **OpenSSL 1.1** (`libssl.so.1.1`/`libcrypto.so.1.1`, end-of-life since
  2023-09; `readelf -d`: a direct dependency only of the bundled FFmpeg `libavformat`, which
  `cv2.abi3.so` links). All are shared objects loaded dynamically and shipped unmodified, so the LGPL
  terms are met by documenting them and keeping them replaceable.
- **The headless wheel is not an option (tested, §11):** `opencv-contrib-python-headless`
  drops Qt5 and the X11 libraries but still bundles FFmpeg, OpenSSL 1.1, libgfortran and
  libquadmath — and **PaddleX refuses to start with it**: `paddlex/utils/deps.py` checks the
  `ocr` extra by looking up the distribution name `opencv-contrib-python` via
  `importlib.metadata`, so PP-StructureV3 raises `DependencyError` at construction even
  though `cv2` imports fine and `pip check` is clean. Keep the non-headless wheel.
- **Docker consequence:** the non-headless `cv2.abi3.so` links against system `libGL.so.1`,
  `libglib-2.0.so.0`, `libX11`, `libxcb` (ldd). `python:3.13-slim` (Debian trixie) has none of
  them → `import cv2` fails. The CPU image installs `libgl1 libglib2.0-0t64` (trixie names).
  Verified in a throwaway `python:3.13-slim` image with only the pinned wheel: without the
  packages `ImportError: libGL.so.1: cannot open shared object file`; with them `cv2 OK 4.10.0`.
- **paddlepaddle itself needs `libgomp1`** (OpenMP runtime), also absent from slim images:
  in the first full CPU image (built 2026-12-10, before these fixes) `import paddle` failed
  with `libgomp.so.1: cannot open shared object file`. Installing `libgomp1` fixed it, then
  `cv2` failed on `libGL.so.1` until `libgl1 libglib2.0-0t64` were added; with all three,
  `from paddleocr import PPStructureV3` imports cleanly (paddle 3.2.2, paddleocr 3.8.0,
  cv2 4.10.0). The CPU image installs all three when `WITH_PADDLE=true`.
- Full audit of the pinned dependency tree: README license table (Phase 8).

## 2. Environment & install (reproduction)

```bash
python3 -m venv .venv                     # Python 3.13.5 — satisfies "3.12+"; cp313 wheels exist
# ⚠ paddlepaddle 3.3.1 (latest PyPI) is BROKEN for PP-StructureV3 on CPU — see §8. Pin 3.2.2:
.venv/bin/pip install paddlepaddle==3.2.2 paddleocr==3.8.0
.venv/bin/pip install "paddlex[ocr]==3.8.0"   # bs4/lxml/scipy/sentencepiece… needed by PP-StructureV3
# GPU alternative (not run here):
# .venv/bin/pip install paddlepaddle-gpu==3.2.2 -i https://www.paddlepaddle.org.cn/packages/stable/cu126/
```

- Spike venv footprint: **1.9 GB** installed (`paddle` package alone 756 MB, incl. MKL-DNN/OpenVINO libs).
  Docker CPU image size will be dominated by this — relevant for Phase 8 "as small as practical".
- Python 3.12 was **not** required: 3.13.5 works end-to-end (this spike proves it). If a future
  dependency lacks cp313 wheels, fall back to a uv-managed 3.12.
- Samples: `spike/make_samples.py` renders two fake scanned A4 pages @200 DPI (1654×2339) with
  Pillow + DejaVu fonts: `sample_en_table.png` (EN report **with a wired table**, headings, bullets)
  and `sample_fr.png` (FR report with accents, numbered list). No text layer — pixels only.

## 3. `PPStructureV3` constructor (verified via `inspect.signature`, paddleocr 3.8.0)

Source: `paddleocr/_pipelines/pp_structurev3.py`. Full signature:

```text
PPStructureV3(
  layout_detection_model_name=None, layout_detection_model_dir=None,
  layout_threshold=None, layout_nms=None, layout_unclip_ratio=None, layout_merge_bboxes_mode=None,
  chart_recognition_model_name=None, chart_recognition_model_dir=None, chart_recognition_batch_size=None,
  region_detection_model_name=None, region_detection_model_dir=None,
  doc_orientation_classify_model_name=None, doc_orientation_classify_model_dir=None,
  doc_unwarping_model_name=None, doc_unwarping_model_dir=None,
  text_detection_model_name=None, text_detection_model_dir=None,
  text_det_limit_side_len=None, text_det_limit_type=None, text_det_thresh=None,
  text_det_box_thresh=None, text_det_unclip_ratio=None,
  textline_orientation_model_name=None, textline_orientation_model_dir=None, textline_orientation_batch_size=None,
  text_recognition_model_name=None, text_recognition_model_dir=None,
  text_recognition_batch_size=None, text_rec_score_thresh=None,
  table_classification_model_name=None, table_classification_model_dir=None,
  wired_table_structure_recognition_model_name=None, wired_table_structure_recognition_model_dir=None,
  wireless_table_structure_recognition_model_name=None, wireless_table_structure_recognition_model_dir=None,
  wired_table_cells_detection_model_name=None, wired_table_cells_detection_model_dir=None,
  wireless_table_cells_detection_model_name=None, wireless_table_cells_detection_model_dir=None,
  table_orientation_classify_model_name=None, table_orientation_classify_model_dir=None,
  seal_text_detection_model_name=None, seal_text_detection_model_dir=None,
  seal_det_limit_side_len=None, seal_det_limit_type=None, seal_det_thresh=None,
  seal_det_box_thresh=None, seal_det_unclip_ratio=None,
  seal_text_recognition_model_name=None, seal_text_recognition_model_dir=None,
  seal_text_recognition_batch_size=None, seal_rec_score_thresh=None,
  formula_recognition_model_name=None, formula_recognition_model_dir=None, formula_recognition_batch_size=None,
  use_doc_orientation_classify=None, use_doc_unwarping=None, use_textline_orientation=None,
  use_seal_recognition=None, use_table_recognition=None, use_formula_recognition=None,
  use_chart_recognition=None, use_region_detection=None,
  format_block_content=None, markdown_ignore_labels=None,
  lang=None, ocr_version=None, **kwargs)
```

- `**kwargs` forwards to `paddlex.create_pipeline`: notably `device` (`"cpu"`, `"gpu"`, `"gpu:0"`),
  `cpu_threads` (default 10), `enable_mkldnn` (default True), `mkldnn_cache_capacity` (10),
  `precision`, `enable_hpi`, `use_tensorrt`, `paddlex_config`.
- `None` means "use the pipeline YAML default" (`paddlex/configs/pipelines/PP-StructureV3.yaml`).
  **Effective defaults (from the installed YAML):**

| Flag | Default | Models involved |
|---|---|---|
| `use_doc_preprocessor` (gates orientation+unwarping) | **False** | PP-LCNet_x1_0_doc_ori (7 MB), UVDoc (30 MB) |
| `use_doc_orientation_classify` / `use_doc_unwarping` | None → gated by above (sub-pipeline YAML says True, but preprocessor off) | |
| `use_textline_orientation` | None → **True** in GeneralOCR YAML | PP-LCNet_x1_0_textline_ori |
| `use_seal_recognition` | **False** | PP-OCRv4_server_seal_det + PP-OCRv5_server_rec |
| `use_table_recognition` | **True** | see below |
| `use_formula_recognition` | **True** ⚠ heavy | PP-FormulaNet_plus-L |
| `use_chart_recognition` | **False** | PP-Chart2Table |
| `use_region_detection` | **True** | PP-DocBlockLayout (124 MB) |
| `format_block_content` | **False** | (True → image blocks embed `<img src=…>` in block_content) |
| `markdown_ignore_labels` | `[number, footnote, header, header_image, footer, footer_image, aside_text]` | |
| `lang` | None → treated as `"ch"` | |
| `ocr_version` | None → auto: PP-OCRv5 for supported langs, else PP-OCRv3 (see §7) | |

- Default models: layout **PP-DocLayout_plus-L** (20 classes; per-class score thresholds, e.g.
  paragraph_title 0.3, text 0.4, formula 0.3, seal 0.45, rest 0.5; `layout_nms=True`,
  per-class `layout_merge_bboxes_mode` large/union), region **PP-DocBlockLayout**,
  text det **PP-OCRv5_server_det** (`limit_side_len=736`, `limit_type=min`, `max_side_limit=4000`,
  `thresh=0.3`, `box_thresh=0.6`, `unclip_ratio=1.5`), text rec **PP-OCRv5_server_rec**
  (batch 8, `score_thresh=0.0`), table cls **PP-LCNet_x1_0_table_cls**, wired structure
  **SLANeXt_wired**, wireless structure **SLANet_plus** (⚠ *not* SLANeXt_wireless as the docs'
  model table suggests — YAML is authoritative), cell det **RT-DETR-L_wired_table_cell_det** /
  **RT-DETR-L_wireless_table_cell_det**, table orientation **PP-LCNet_x1_0_doc_ori**,
  formula **PP-FormulaNet_plus-L**.
- Layout label set (PP-DocLayout_plus-L, 20): `paragraph_title, image, text, number, abstract,
  content, figure_table_chart_title, formula, table, reference, doc_title, footnote, header,
  algorithm, footer, seal, chart, formula_number, aside_text, reference_content` (cls_id 0–19).

## 4. `predict()` (verified signature)

```text
predict(input, *, use_doc_orientation_classify=None, use_doc_unwarping=None,
  use_textline_orientation=None, use_seal_recognition=None, use_table_recognition=None,
  use_formula_recognition=None, use_chart_recognition=None, use_region_detection=None,
  format_block_content=None, layout_threshold=None, layout_nms=None, layout_unclip_ratio=None,
  layout_merge_bboxes_mode=None, text_det_limit_side_len=None, text_det_limit_type=None,
  text_det_thresh=None, text_det_box_thresh=None, text_det_unclip_ratio=None,
  text_rec_score_thresh=None, seal_det_*=None, seal_rec_score_thresh=None,
  use_wired_table_cells_trans_to_html=False, use_wireless_table_cells_trans_to_html=False,
  use_table_orientation_classify=True, use_ocr_results_with_table_cells=True,
  use_e2e_wired_table_rec_model=False, use_e2e_wireless_table_rec_model=True,
  markdown_ignore_labels=None, **kwargs)
```

- `input`: image path / URL / directory / PDF path, `numpy.ndarray` (HWC), or a list of these.
  PDFs are processed page-by-page (one result per page, `page_index` set).
- Returns a **generator** of result objects (one per page/image).
- Per-call `use_*` overrides exist — but our server policy (§3.3) gates sub-modules at init;
  the adapter must reject requests enabling init-disabled modules (`INVALID_OPTIONS`), not rely
  on predict-time overrides.
- Result helpers (verified in docs + run): `res.print()`, `res.save_to_json(save_path)`,
  `res.save_to_img`, `res.save_to_markdown(save_path)`, `res.save_to_html` (tables),
  `res.save_to_xlsx`, `res.save_to_word`; property `res.markdown` →
  `{"markdown_texts": str, "markdown_images": {path: PIL.Image}}`;
  `pipeline.concatenate_markdown_pages(markdown_list)` merges multi-page PDF markdown.
  We will **not** use Paddle's markdown for the product (own renderer per PROMPT §2.2), but it
  is a useful cross-check.

## 5. Real result structure (measured — artifacts in `spike/output/{en,fr}/`)

`predict()` yields one result object per page (type **`LayoutParsingResultV2`** — the class
name printed by every run; an earlier draft of this note said `PPStructureV3Result`, which was
wrong — a dict-like `paddlex` Result). `save_to_json` writes `<input_stem>_res.json` with the result dict at the
**top level** (no `res` wrapper in the file; `res.print()` shows a `{'res': …}` wrapper).

**Top-level keys observed** (EN page, formula/seal/chart off):

```text
input_path, page_index (None for images), page_count (None for images),
width, height (original image pixels, e.g. 1654×2339),
model_settings, doc_preprocessor_res, layout_det_res,
parsing_res_list, table_res_list, overall_ocr_res
# formula_res_list / seal_res_list appear when those sub-lines are enabled
```

- `model_settings` (effective): `{use_doc_preprocessor, use_seal_recognition,
  use_table_recognition, use_formula_recognition, use_chart_recognition, use_region_detection,
  format_block_content, markdown_ignore_labels}`.
  ⚠ `use_doc_preprocessor` showed **true** even with orientation+unwarping False — it marks the
  sub-pipeline ran; the *effective* flags are in `doc_preprocessor_res.model_settings`
  (`{use_doc_orientation_classify: false, use_doc_unwarping: false, angle: -1}`).
- **`parsing_res_list`** — the primary adapter input. List of dicts **in reading order**:
  - `block_label` (str): observed `paragraph_title`, `text`, `table`, `figure_title`, `footer`
    (full label set = the 20 PP-DocLayout_plus-L classes, §3).
  - `block_content` (str): plain text for text blocks; **`<html><body><table>…` HTML for tables**.
  - `block_bbox`: `np.ndarray` in memory → `[x1, y1, x2, y2]` list in JSON (ints).
  - `block_id` (int): index; `block_order` (int|**None**): reading-order rank for text-flow
    blocks only — **None for table/figure_title/footer**. ⇒ iterate the list order, don't sort
    by `block_order`.
  - Observed EN page: title classified `paragraph_title` (not `doc_title`); subtitle `text`;
    section headings `paragraph_title`; table caption `figure_title`; bullets stay `text`
    with literal `- ` prefixes (list detection is **our** job, same heuristics as PDF path).
- **`table_res_list[i]`**: `{pred_html (str, <html><body><table>… with <td>, no <th>),
  cell_box_list (list of [x1,y1,x2,y2] floats), table_ocr_pred: {rec_texts, rec_scores,
  rec_polys, rec_boxes}}` — cell-level OCR **with real scores** (confidence source for tables).
  Observed: 5×4 table reconstructed exactly (headers + 4 rows, all numbers correct).
- **`overall_ocr_res`**: `{dt_polys (np.int16 (N,4,2)), rec_texts (list[str]),
  rec_scores (np.float32 (N,)), rec_polys, rec_boxes (np.int16 (N,4)),
  textline_orientation_angles (list[int], real angles when enabled),
  text_det_params {limit_side_len:736, limit_type:'min', max_side_limit:4000,
  thresh:0.3, box_thresh:0.6, unclip_ratio:1.5}, text_rec_score_thresh, text_type:'general',
  return_word_box, model_settings {use_doc_preprocessor, use_textline_orientation}, …}`.
  EN: n=33 lines, scores min 0.936 / mean 0.987. FR: n=15, min 0.982 / mean 0.992.
- `layout_det_res`: `{boxes: [{cls_id, label, score, coordinate[4]}], …}` — raw detections
  (12 boxes on EN page) before merging/reading-order; useful for debugging, not for mapping.
- `res.markdown` → `{markdown_texts: str, markdown_images: {'imgs/img_in_table_box_…jpg': PIL.Image}}`.
  **Paddle's markdown is NOT product-quality**: title → `##`, section titles → `###` (relative
  levels), tables wrapped in `<div style="text-align: center;">` + raw HTML, captions centered
  divs, footers dropped via `markdown_ignore_labels`. Confirms PROMPT §2.2: map blocks to our
  own IR and render ourselves.
- Quality notes (clean synthetic pages — see §11 for degraded/borderless/multi-page): near-perfect text; recurring `API`→`APl` (I/l) confusion; FR line-join lost a
  space once ("progresséde"). Adapter should keep line text as recognized (no invented fixes).
  **Correction (Phase 8 gate):** not "once" — `block_content` joins wrapped lines with *no*
  separator, systematically (the clean-install gate's scanned page came back as
  "…texte.Deuxième…"). `overall_ocr_res.rec_texts` keeps each line intact, so the adapter
  re-joins a block from its own recognized lines (space at a wrap, none for CJK, PDF-path
  de-hyphenation) — only when those lines reproduce `block_content` exactly up to whitespace;
  otherwise Paddle's text is kept. Recognized characters are never changed.

### 5.1 Text-box height vs font size (calibration for heading ranking)

`overall_ocr_res.rec_boxes` heights compared with the known render sizes in
`spike/make_samples.py` (clean EN + FR pages, 25 lines whose size is unambiguous):

| font px | n | box height / font size (median, min–max) |
|---|---|---|
| 24 | 2 | 1.19 (1.13–1.25) |
| 30 | 13 | 1.10 (1.00–1.17) |
| 32 | 2 | 1.14 (1.13–1.16) |
| 38 | 6 | 1.16 (1.00–1.21) |
| 52 | 2 | 1.14 (1.12–1.17) |
| **all** | 25 | **1.13 (1.00–1.25)** |

The ratio does not drift with size (24–52 px), so OCR font size ≈ box height / 1.13, ±11 %
(lines with/without ascenders/descenders). ARCHITECTURE §3 uses this to put OCR and native
PDF headings on one scale (`OCR_BOX_TO_FONT_RATIO`), with a 15 % cluster tolerance.
Caveat: one font family (DejaVu Sans); re-check on the Phase 5 real samples.

## 6. Model cache & environment variables (verified in `paddlex/utils/cache.py`, `flags.py`, `official_models.py`)

- `PADDLE_PDX_CACHE_HOME` — cache root. **Default: `~/.paddlex`**. Verified working: this spike
  sets it to `<project>/models`.
- Models live in `<cache>/official_models/<ModelName>/` (`inference.json`, `inference.pdiparams`,
  `inference.yml`, …). Locks in `<cache>/locks/official_models/`, temp in `<cache>/temp/`.
- `PADDLE_PDX_MODEL_SOURCE` — download backend, **default `huggingface`** in paddlex 3.8.0.
  Supported: `huggingface`, `bos` (Baidu BCE), `modelscope`, `aistudio`; health-check + fallback
  logic built in. `PADDLE_PDX_HUGGING_FACE_ENDPOINT` (default `https://huggingface.co`) for mirrors.
- Other useful flags: `PADDLE_PDX_ENABLE_MKLDNN_BYDEFAULT` (True), `PADDLE_PDX_DISABLE_DEVICE_FALLBACK`,
  `PADDLE_PDX_INFER_BENCHMARK` / `PIPELINE_BENCHMARK` (built-in benchmarking), `PADDLE_PDX_PDF_RENDER_SCALE` (2.0).
### 6.1 Download behaviour (verified in `paddlex/inference/utils/official_models.py`)

- **There is no offline switch.** `_ModelManager._get_model_local_path()` uses a model iff
  `<cache>/official_models/<name>/` **exists** (existence only — no checksum or completeness
  check). On a miss it takes a file lock, builds the hoster list (connectivity `HEAD` probes
  to HuggingFace, AIStudio, ModelScope, BOS unless `PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK`),
  and downloads; with no reachable hoster it raises `Exception("No available model hosting
  platforms detected…")`. A full cache hit performs **no network access** (hosters are built
  lazily).
- Downloads go to a `tempfile.TemporaryDirectory()` and are then `shutil.move`d into the
  cache. Across filesystems (container `/tmp` → models volume) `move` copies file by file,
  so an interrupted copy leaves a partial directory that the existence check later treats as
  complete. Mitigation: point `TMPDIR` at a directory on the cache's filesystem during
  `download-models` (the move becomes an atomic rename).
- Consequence for the product (ARCHITECTURE §6.2): workers must never trigger downloads.
  `download-models` writes a manifest of the model directories; workers verify it before
  importing paddle and fail fast otherwise.

- For the product: `OCR_MODEL_DIR` should map to `PADDLE_PDX_CACHE_HOME` (set **before** importing
  paddlex — flags are read at import time), and `download-models` CLI can pre-fetch via
  `paddlex.inference.utils.official_models` or a dummy pipeline init.
- Downloaded model inventory (spike config: tables on, formula/seal/orientation/unwarping off;
  `models/official_models/`, **1.1 GB total**):

| Model | Size (MB) | Used for |
|---|---|---|
| SLANeXt_wired | 350 | wired table structure |
| RT-DETR-L_wired_table_cell_det | 125 | wired table cells |
| RT-DETR-L_wireless_table_cell_det | 125 | wireless table cells |
| PP-DocLayout_plus-L | 125 | layout detection (20 classes) |
| PP-DocBlockLayout | 125 | region detection (reading order) |
| PP-OCRv5_server_det | 85 | text detection |
| PP-OCRv5_server_rec | 82 | rec for ch/cht/en/japan |
| latin_PP-OCRv5_mobile_rec | 9 | rec for fr/de/es/… (Latin) |
| SLANet_plus | 8 | wireless table structure |
| PP-LCNet_x1_0_textline_ori | 7 | textline orientation |
| PP-LCNet_x1_0_table_cls | 7 | wired/wireless table classification |
| PP-LCNet_x1_0_doc_ori | 7 | table orientation |

  (+ `PP-FormulaNet_plus-L` when formula enabled: **728 MB** pdiparams — see §8.)

## 7. Language → model mapping (verified in installed code, `_get_ocr_model_names`, pp_structurev3.py:530–690)

**Auto `ocr_version` selection** (when `ocr_version=None`; source read top to bottom — the
branches are an ordered `if / elif / else`, so the first match wins):

1. `lang is None` → treated as `"ch"`.
2. **PP-OCRv5** if `lang` ∈ {`ch`, `chinese_cht`, `en`, `japan`, `korean`, `th`, `el`} ∪ LATIN_LANGS ∪
   ESLAV_LANGS {`ru`, `be`, `uk`}.
3. **else PP-OCRv3** if `lang` ∈ LATIN_LANGS ∪ ARABIC {`ar`, `fa`, `ug`, `ur`} ∪ CYRILLIC
   {`ru`, `rs_cyrillic`, `be`, `bg`, `uk`, `mn`, `abq`, `ady`, `kbd`, `ava`, `dar`, `inh`, `che`,
   `lbe`, `lez`, `tab`} ∪ DEVANAGARI {`hi`, `mr`, `ne`, `bh`, `mai`, `ang`, `bho`, `mah`, `sck`,
   `new`, `gom`, `sa`, `bgc`} ∪ {`ch`, `en`, `korean`, `japan`, `chinese_cht`, `te`, `ka`, `ta`}.
   Because step 2 already caught Latin, ESLAV and the CJK/en codes, **only these actually
   reach v3**: Arabic-script, non-ESLAV Cyrillic, Devanagari, and `te`/`ka`/`ta`.
4. **else** (unknown code) → `(None, None)` → the constructor raises `ValueError("No models are
   available for the language …")`.

**PP-OCRv5 branch** (det always `PP-OCRv5_server_det`):

| `lang` | rec model |
|---|---|
| `ch`, `chinese_cht`, `en`, `japan` (also None→ch) | `PP-OCRv5_server_rec` (one CJK+EN model) |
| LATIN_LANGS: af az bs cs cy da **de** es et **fr** ga hr hu id is it ku la lt lv mi ms mt nl no oc pi pl pt ro rs_latin sk sl sq sv sw tl tr uz vi (+aliases `french`, `german`) | `latin_PP-OCRv5_mobile_rec` (**shared** by all Latin-script langs) |
| `ru`, `be`, `uk` (ESLAV) | `eslav_PP-OCRv5_mobile_rec` |
| `korean` / `th` / `el` | `korean_PP-OCRv5_mobile_rec` / `th_PP-OCRv5_mobile_rec` / `el_PP-OCRv5_mobile_rec` |

**PP-OCRv3 fallback** (det `PP-OCRv3_mobile_det`): `arabic_PP-OCRv3_mobile_rec` (ar/fa/ug/ur),
`cyrillic_PP-OCRv3_mobile_rec` (bg/mn/…), `devanagari_PP-OCRv3_mobile_rec` (hi/mr/ne/…),
`latin_PP-OCRv3_mobile_rec`, `te/ka/ta/korean/japan/chinese_cht_PP-OCRv3_mobile_rec`, `ch`→`PP-OCRv3_mobile_rec`.
**PP-OCRv4** (only if forced): ch / en only.

**Consequences for D9 / the adapter's language registry:**
1. Paddle codes are **not ISO**: our public API should accept ISO-ish codes and map them:
   `ja→japan`, `zh→ch`, `zh-Hant→chinese_cht`, `ko→korean`, `el→el`, `fr/de/es/…→same latin model`.
2. **One request = one language** (one pipeline instance per language; per-worker LRU cache).
3. Mixed FR/EN documents: `fr` (latin model) also reads English; `en` selects the CJK+EN server
   model whose charset may miss French accents → for mixed Latin docs prefer any Latin code.
4. `ar` (and other non-ESLAV Cyrillic, Devanagari) silently fall back to **PP-OCRv3 mobile**
   models — lower accuracy; document this in `/v1/capabilities` and README.
5. `OCR_LANGUAGES` allowlist should be built from the union of supported codes (verify each
   against `_get_ocr_model_names` at startup, not from memory).

## 8. CPU timing & RAM measurements

### ⚠ Critical finding: paddlepaddle 3.3.0/3.3.1 CPU regression — pin 3.2.2

First spike run with **paddlepaddle 3.3.1** (latest PyPI) failed at the first inference:

```text
NotImplementedError: (Unimplemented) ConvertPirAttribute2RuntimeAttribute not support
[pir::ArrayAttribute<pir::DoubleAttribute>]
  (at paddle/fluid/framework/new_executor/instruction/onednn/onednn_instruction.cc:116)
```

- Known upstream regression, **worked in 3.2.x**: Paddle issues
  [#77340](https://github.com/PaddlePaddle/Paddle/issues/77340) (3.3.0, oneDNN PIR conversion),
  [#79749](https://github.com/PaddlePaddle/Paddle/issues/79749) (3.3.1),
  [#79926](https://github.com/PaddlePaddle/Paddle/issues/79926) (PPStructureV3 crash);
  fix PR [#79916](https://github.com/PaddlePaddle/Paddle/pull/79916) still **open/unmerged** (checked 2026-12-10).
- Triggered by MKL-DNN/oneDNN (default ON for CPU) on PIR-format models (PP-DocLayout_plus-L here).
- **Evidence:** the original 3.3.1 crash log was overwritten by the 3.2.2 re-run; the crash was
  **reproduced** in the follow-up (§11) with the 3.3.1 wheel shadowing the venv via `PYTHONPATH`
  (models cached): init 9.9 s, then the identical `NotImplementedError` at
  `onednn_instruction.cc:116` → `spike/output/en_paddle331.log`. The MKLDNN-off attempt is in
  `spike/output/en_nomkldnn.log`.
- Disabling MKLDNN (`enable_mkldnn=False`) is **not a viable workaround on 3.3.1**: layout detection
  then passes, but PP-OCRv5_server_det attempts a **20 GB allocation**
  (`ResourceExhaustedError: Fail to alloc memory of 20150747136 size`) — measured in this spike.
- **Resolution: `paddlepaddle==3.2.2`** (cp313 manylinux wheel, 189 MB; also the version the official
  PaddleOCR installation docs recommend). paddlex/paddleocr do not pin paddlepaddle (existence check
  only), so the downgrade is dependency-safe. Re-run measurements below use 3.2.2 + MKLDNN.
- **Phase 2 action: pin `paddlepaddle==3.2.2`** (CPU and GPU) until upstream merges the fix;
  add a startup smoke inference to catch regressions. GPU 3.2.2 wheels exist on cu118/cu126 indexes.

### Measurements (paddlepaddle 3.2.2, CPU, `cpu_threads=8`, MKLDNN on)

Machine: 16-core x86_64, 5.7 GiB RAM (~1.5 GiB available at start, desktop running), swap used.
Pages: A4 @ 200 DPI (1654×2339). Config: tables ON, formula/seal/orientation/unwarping OFF,
region detection ON, textline orientation ON (default). Runs memory-capped via
`systemd-run --user --scope -p MemoryMax=4G -p MemorySwapMax=3G`.

| Run | init (warm cache) | predict (1st page) | peak RSS (VmHWM) | notes |
|---|---|---|---|---|
| EN page **with table** (`lang=en`) | 9.5 s | **39.4 s** | **3.78 GB** (+0.5 GB swap) | table sub-pipeline dominates cost |
| FR page, no table (`lang=fr`) | 20.5 s (incl. 9 MB latin-rec download) | **15.2 s** | **3.62 GB** (+0.6 GB swap) | all table models still loaded at init |
| EN, 3.3.1, MKLDNN on | 701 s cold (≈660 s model downloads) | crash | 1.24 GB after init | oneDNN PIR bug (§8.1) |
| EN, 3.3.1, MKLDNN off | 4.7 s | crash | 3.9 GB reached | 20 GB alloc attempt in text det |
| EN, formula ON (`--formula`) | 770 s (incl. 728 MB PP-FormulaNet_plus-L download) | **33.7 s** | **3.95 GB** (+1.3 GB swap) | init peak 1.73 GB (+0.28 GB vs formula-off); no formulas on page → model idle-loaded; fits 4.5 GB cap |
| EN, warm 2nd page (`--repeat 2`) | 9.5 s | 1st: 27.1 s · **2nd (warm): 27.1 s** | **3.84 GB** (+1.0 GB swap) | no one-time warmup penalty; 27 vs 39 s spread = system load/swap state, not JIT |

Cold-start download: ~1.1 GB of models took ~11 min from HuggingFace (~1.5 MB/s here).
Import time (`import paddle, paddleocr, paddlex`): 3.6–4.4 s.

**Caveat — these memory figures are lower bounds.** Every run swapped (VmSwap 0.5–1.3 GB at
the end), and `VmHWM` only counts pages resident at the peak: pages evicted to swap at that
moment are not included, so the true working set is somewhere between `VmHWM` and
`VmHWM + VmSwap` (≈ 3.6–5.2 GB here). Re-measure on a host with ≥ 8 GB free (no swapping) in
Phase 5/8 before sizing production.

**Sizing implications:** one worker ≈ **3.6–4.0 GB peak RSS, as a lower bound** with tables
enabled (formula ON adds ~0.2 GB) → `OCR_WORKERS=1` on ≤8 GB machines; recommend ≥8 GB RAM per worker + headroom.
Per-page CPU time on this (RAM-starved, swapping) machine: ~15 s plain text page, ~27–40 s with a
table (stable across repeated calls — the spread tracks system load, not warmup); a proper server
should be several× faster — re-measure in Phase 5/8 on target hardware.
`CONVERT_TIMEOUT_SECONDS=120` default is adequate for a few OCR pages on this machine, but
worst case 10 table-heavy pages ≈ 300–400 s here ⇒ the timeout applies per request and must be
configurable (it is), and `MAX_PAGES_OCR=10` may need lowering on slow CPUs.

## 9. Implications for the Phase 5 adapter & deviations from the prompt

- Map from **`parsing_res_list`** (reading-ordered blocks: `block_label`, `block_content`,
  `block_bbox`, `block_order`), not from raw layout boxes; use `table_res_list[].pred_html`
  for tables, `formula_res_list` for formulas. Unknown labels → paragraph + log (PROMPT §3.3).
- Confidence: `overall_ocr_res.rec_scores` are **per text line**; block/page confidence must be
  aggregated from the lines inside each block bbox — never invented (rule 6).
- Convert NumPy scalars/arrays to Python types inside the adapter; never leak Paddle objects.
- **Image input convention: BGR** (`ReadImage(format="BGR")` in the layout-parsing pipeline;
  file readers and the multi-page-TIFF reader convert to BGR). When passing `np.ndarray`
  (HWC, uint8) from our pypdfium2 rasterizer (RGB), convert RGB→BGR first — or pass PNG
  bytes/paths and let PaddleX read them. PaddleX also reads multi-page TIFF natively (D6).
- Deviation (rule 8): wireless table structure default is `SLANet_plus`, not SLANeXt_wireless;
  text-det defaults inside PP-StructureV3 are `736/min/unclip 1.5`, not the generic OCR `960/max/2.0`.
- `use_formula_recognition=True` by default loads PP-FormulaNet_plus-L — make it opt-in via
  `OCR_ENABLE_FORMULA` (default TBD from RAM measurements below).
- Each worker process holds a full model set → size `OCR_WORKERS` from measured per-process RSS.

## 10. Reproduction commands (spike)

```bash
python3 spike/make_samples.py
PADDLE_PDX_CACHE_HOME=$PWD/models .venv/bin/python spike/run_ppstruct.py \
    spike/samples/sample_en_table.png --lang en --out spike/output/en --cpu-threads 8
PADDLE_PDX_CACHE_HOME=$PWD/models .venv/bin/python spike/run_ppstruct.py \
    spike/samples/sample_fr.png --lang fr --out spike/output/fr --cpu-threads 8
# variants used for the measurements:
#   --formula            (enable PP-FormulaNet_plus-L)
#   --repeat 2           (warm second-page timing)
#   --no-mkldnn          (3.3.1 workaround attempt — fails, see §8)
.venv/bin/python spike/inspect_api.py     # signatures + lang mapping + cache env var
# follow-up runs (§11): samples first, then one run each, memory-capped
.venv/bin/python spike/make_samples.py
#   fr_as_en       sample_fr.png             --lang en
#   en_borderless  sample_en_borderless.png  --lang en
#   fr_scan        sample_fr_scan.jpg        --lang fr
#   multipage      sample_multipage.tiff     --lang fr
#   en_paddle331   sample_en_table.png       --lang en   with PYTHONPATH=<extracted 3.3.1 wheel>
# each: systemd-run --user --scope -p MemoryMax=4G -p MemorySwapMax=3G \
#         .venv/bin/python spike/run_ppstruct.py <image> --lang <l> --out spike/output/<name>
```

## 11. Follow-up runs (Phase 0/1 review, 2026-12-10)

Same machine and conditions as §8 (paddlepaddle 3.2.2, CPU, 8 threads, MKLDNN on, tables
on, memory-capped, swapping — memory numbers are lower bounds, §8).

| Run | Sample | init | predict | VmHWM | Result |
|---|---|---|---|---|---|
| `fr_as_en` | clean FR page, `lang=en` | 10.5 s | 20.2 s | 3.72 GB | 34/35 accented chars right; one miss (`grâce` → `grace`); otherwise identical to `lang=fr` |
| `en_borderless` | EN page, **borderless** table | 10.0 s | 21.5 s | 3.43 GB | 6×4 table reconstructed **exactly** (wireless path); `<tbody>`, still no `<th>` |
| `fr_scan` | FR page degraded (skew 0.8°, blur, noise, grey, JPEG q55) | 8.5 s | 16.2 s | 3.64 GB | recognized text **identical** to the clean page (15/15 lines, mean score 0.991); **footer labelled `image`** instead of `footer` (text in `block_content`) |
| `multipage` | 2-page TIFF (FR + EN borderless) | — | 30.0 s | 3.60 GB | **2 results**, `page_index` 0/1, `page_count` 2, full layouts on both → PaddleX reads multi-page TIFF natively (D6 verified) |
| `en_paddle331` | EN table page, paddlepaddle **3.3.1** | 9.9 s | crash | 1.60 GB | oneDNN `NotImplementedError` reproduced (§8) |

Conclusions:
1. **R6 (`fr` default) confirmed by measurement**: `en` (CJK+EN server model) drops some French
   accents; `fr` (Latin mobile model) read every accent on both clean and degraded pages. The
   9 MB mobile model is *not* the weak link on these samples.
2. **Degradation tolerance is good** at office-scanner quality; the visible failure is a
   *layout* error (footer → `image`), not a recognition error. The adapter must therefore keep
   an `image` block's text (`ocr_text`), and cross-page repeated-line detection (ARCHITECTURE
   §5.2) should also run on OCR pages to recover headers/footers.
3. **Borderless tables work** on a clean layout; header rows are still never marked (`<th>`),
   consistent with R12.
4. Multi-page TIFF needs no Pillow frame splitting for OCR; Pillow is still used to count
   frames and enforce the per-frame pixel budget *before* inference (ARCHITECTURE §8).
5. **OpenCV headless swap tested and rejected** (§1): PaddleX raises `DependencyError` at
   construction (`PP-StructureV3 requires additional dependencies`) because its extra check
   looks up `opencv-contrib-python` by distribution name. Spike venv restored to the
   non-headless wheel afterwards.
6. Still synthetic: all samples are rendered with one font family. Real-world scans
   (`tests/fixtures/real/`, Phase 5) remain the acceptance test.

## 12. Phase 5 implementation findings (live API, 2026-12-11)

Verified by probing the installed engine (adapter coded against these facts):

- The `predict()` result is `LayoutParsingResultV2`, a **dict subclass** (`res["parsing_res_list"]`
  works), but its items are **`LayoutBlock` objects**, not dicts: attributes `.label`, `.content`,
  `.bbox` (list), `.index`, `.order_index`, and a **`.to_dict()`** method. The adapter normalizes
  live results and recorded JSON through the same plain-dict path (`_as_plain`).
- `table_res_list` items are dict subclasses (`SingleTableRecognitionResult`) with keys
  `cell_box_list`, `pred_html`, `table_ocr_pred`, `table_region_id`, `neighbor_texts`.
- `overall_ocr_res.rec_scores` is a plain **list**; `rec_boxes` is an **ndarray (N, 4)**.
- `res.markdown` also carries `page_continuation_flags` and `page_index` (multi-page PDFs).
- `lxml.etree.HTMLParser` does **not** accept `resolve_entities` (XMLParser-only); the adapter
  uses `HTMLParser(no_network=True, recover=True, huge_tree=False, encoding="utf-8")` and
  `itertext()` for cell text. **`encoding="utf-8"` is mandatory** (found on a real livret de
  famille): without it libxml2 decodes the bytes as ISO-8859-1 and every accent in a table
  becomes mojibake ("Prénoms" → "PrÃ©noms"). The spike fixtures had no accented table.
- Live `LayoutBlock.bbox` can differ from the saved JSON `block_bbox` (merged/expanded boxes);
  the adapter consistently uses `block_bbox` from `to_dict()`/JSON for confidence and crops.
- Worker processes verify `manifest.json` (fingerprint + model dirs) **before importing paddle**
  and fail fast (`startup_error`) when models are missing/stale — no runtime downloads
  (§6.1 design implemented in `app/engines/paddle/models.py` + `worker.py`).
- Pool implementation note: ARCHITECTURE §6.2 describes asyncio futures; the implementation uses
  threading + `concurrent.futures` because `ConversionService.convert()` is synchronous
  (PROMPT §2) and runs off-loop — same lease/kill/respawn guarantees, no loop bridging.
- `doc_preprocessor_res` is always present in the result; without preprocessing its
  `output_img` is the input array itself. With orientation/unwarping
  (`model_settings.use_doc_preprocessor`), every box refers to the *preprocessed* image
  (`pipeline_v2.py` feeds `doc_preprocessor_images` to layout/OCR), same channel order as the
  input (BGR): the adapter crops from it (`preprocessed_png`).
- Pipeline eviction does not return paddle's native memory (RSS kept growing when one worker
  switched languages in the paddle tests). Consequences: the per-worker cache is keyed by model
  set (`fr`/`de`/… share the Latin pipeline, `ru`/`uk` the eslav one), and a worker that
  evicted is recycled by the supervisor at the end of its lease.
