"""Phase 0 spike: run PP-StructureV3 on one sample page; measure time + RAM.

Exploratory spike runner — NOT the production adapter (that is Phase 5,
coded from docs/paddle-notes.md).

Run:
  .venv/bin/python spike/run_ppstruct.py spike/samples/sample_en_table.png --lang en --out spike/output/en
  .venv/bin/python spike/run_ppstruct.py spike/samples/sample_fr.png --lang fr --out spike/output/fr
"""

from __future__ import annotations

import argparse
import json
import resource
import time
from pathlib import Path


def proc_status() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(("VmRSS:", "VmHWM:", "VmSwap:")):
            k, v = line.split(":", 1)
            out[k] = v.strip()
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--lang", default=None)
    ap.add_argument("--out", required=True)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--cpu-threads", type=int, default=8)
    ap.add_argument("--formula", action="store_true", help="enable formula recognition")
    ap.add_argument("--orientation", action="store_true", help="enable doc orientation classify")
    ap.add_argument("--unwarping", action="store_true", help="enable doc unwarping")
    ap.add_argument("--no-region-detection", action="store_true", help="disable PP-DocBlockLayout")
    ap.add_argument("--no-mkldnn", action="store_true", help="disable MKL-DNN (paddle 3.3.1 oneDNN PIR bug)")
    ap.add_argument("--repeat", type=int, default=1, help="predict the same image N times (warm-page timing)")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    metrics: dict[str, object] = {"image": args.image, "lang": args.lang, "device": args.device}

    t0 = time.perf_counter()
    import paddle
    import paddleocr
    import paddlex

    metrics["import_s"] = round(time.perf_counter() - t0, 2)
    metrics["versions"] = {
        "paddleocr": paddleocr.__version__,
        "paddlepaddle": paddle.__version__,
        "paddlex": paddlex.__version__,
    }
    print("versions:", metrics["versions"], flush=True)

    from paddleocr import PPStructureV3

    kwargs: dict[str, object] = {
        "device": args.device,
        "cpu_threads": args.cpu_threads,
        "use_formula_recognition": args.formula,
        "use_doc_orientation_classify": args.orientation,
        "use_doc_unwarping": args.unwarping,
    }
    if args.lang:
        kwargs["lang"] = args.lang
    if args.no_region_detection:
        kwargs["use_region_detection"] = False
    if args.no_mkldnn:
        kwargs["enable_mkldnn"] = False
    print("constructor kwargs:", kwargs, flush=True)

    t0 = time.perf_counter()
    pipe = PPStructureV3(**kwargs)
    metrics["init_s"] = round(time.perf_counter() - t0, 2)
    metrics["rss_after_init"] = proc_status()
    print(f"init: {metrics['init_s']}s  {metrics['rss_after_init']}", flush=True)

    t0 = time.perf_counter()
    results = list(pipe.predict(args.image))
    metrics["predict_s"] = round(time.perf_counter() - t0, 2)
    if args.repeat > 1:
        warm: list[float] = []
        for _ in range(args.repeat - 1):
            t0 = time.perf_counter()
            results = list(pipe.predict(args.image))
            warm.append(round(time.perf_counter() - t0, 2))
        metrics["predict_warm_s"] = warm
    metrics["rss_after_predict"] = proc_status()
    metrics["ru_maxrss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    print(f"predict: {metrics['predict_s']}s  {metrics['rss_after_predict']}", flush=True)

    for i, res in enumerate(results):
        print(f"\n== result {i}: type={type(res).__name__} ==", flush=True)
        res.save_to_json(save_path=str(out))
        res.save_to_markdown(save_path=str(out))
        # markdown property (dict with markdown_texts / markdown_images)
        try:
            md = res.markdown
            texts = md.get("markdown_texts", "")
            (out / f"page{i}_markdown_texts.md").write_text(texts, encoding="utf-8")
            print("markdown_images keys:", list(md.get("markdown_images", {}).keys()))
            print("--- markdown_texts ---")
            print(texts)
        except Exception as e:  # noqa: BLE001 - spike: report, don't crash
            print("markdown property failed:", e)
        # introspect the JSON we just saved (authoritative structure)
        for jf in sorted(out.glob("*.json")):
            data = json.loads(jf.read_text(encoding="utf-8"))
            root = data.get("res", data)
            print(f"--- {jf.name}: top-level keys ---")
            print(sorted(root.keys()))
            print("model_settings:", json.dumps(root.get("model_settings", {})))
            print("width/height:", root.get("width"), root.get("height"))
            ldr = root.get("layout_det_res") or {}
            boxes = ldr.get("boxes") or []
            print(f"layout_det_res: {len(boxes)} boxes; labels:",
                  sorted({b.get("label") for b in boxes}))
            prl = root.get("parsing_res_list") or []
            print(f"parsing_res_list: {len(prl)} blocks")
            for b in prl:
                content = str(b.get("block_content", ""))
                print(
                    f"  [{b.get('block_id')}] label={b.get('block_label')!r} "
                    f"order={b.get('block_order')} bbox={b.get('block_bbox')} "
                    f"content={content[:120]!r}"
                )
            for t in root.get("table_res_list") or []:
                print("--- table_res keys:", sorted(t.keys()))
                html = t.get("pred_html", "")
                print("pred_html:", html[:600])
            ocr = root.get("overall_ocr_res") or {}
            if ocr:
                print("overall_ocr_res keys:", sorted(ocr.keys()))
                scores = ocr.get("rec_scores") or []
                if scores:
                    print(
                        f"rec_scores: n={len(scores)} min={min(scores):.4f} "
                        f"mean={sum(scores)/len(scores):.4f}"
                    )

    (out / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print("\nmetrics:", json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
