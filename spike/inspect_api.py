"""Phase 0 spike: introspect the INSTALLED paddleocr/paddlex API (no inference).

Dumps: versions, PPStructureV3 constructor + predict signatures, wrapper source
location, the lang->model mapping found in code, and the model-cache env var.
Run: .venv/bin/python spike/inspect_api.py
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path


def main() -> None:
    import paddle
    import paddleocr
    import paddlex

    print("== versions ==")
    print("paddleocr:", paddleocr.__version__, paddleocr.__file__)
    print("paddlepaddle:", paddle.__version__)
    print("paddlex:", paddlex.__version__, paddlex.__file__)
    import numpy

    print("numpy:", numpy.__version__)
    try:
        import cv2

        print("opencv:", cv2.__version__)
    except ImportError:
        print("opencv: NOT INSTALLED")

    from paddleocr import PPStructureV3

    print("\n== PPStructureV3 ==")
    print("source file:", inspect.getsourcefile(PPStructureV3))
    print("__init__ signature:")
    print(inspect.signature(PPStructureV3.__init__))
    print("\npredict signature:")
    print(inspect.signature(PPStructureV3.predict))

    # Where does the wrapper map `lang` to recognition models?
    pkg_dir = Path(paddleocr.__file__).parent
    print("\n== lang mapping search in", pkg_dir, "==")
    pat = re.compile(r"(latin|eslav|cyrillic|_LANG|lang.*model|PP-OCRv5.*rec)", re.I)
    for py in sorted(pkg_dir.rglob("*.py")):
        text = py.read_text(encoding="utf-8", errors="replace")
        if "lang" in text and ("latin" in text or "rec_model" in text or "LANG" in text):
            print(f"\n--- {py.relative_to(pkg_dir)} ---")
            for i, line in enumerate(text.splitlines(), 1):
                if pat.search(line) and len(line) < 200:
                    print(f"{i}: {line}")

    # Model cache env var in paddlex
    pdx_dir = Path(paddlex.__file__).parent
    print("\n== cache env var search in paddlex ==")
    for py in pdx_dir.rglob("*.py"):
        try:
            text = py.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "PADDLE_PDX_CACHE_HOME" in text:
            print(f"--- {py.relative_to(pdx_dir)} ---")
            for i, line in enumerate(text.splitlines(), 1):
                if "CACHE_HOME" in line or "official_models" in line:
                    print(f"{i}: {line.strip()}")
            break


if __name__ == "__main__":
    main()
