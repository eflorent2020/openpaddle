"""Phase 0 spike: render fake 'scanned' A4 pages (200 DPI) with Pillow (+ NumPy for noise).

- sample_en_table.png      EN report WITH a wired (ruled) table.
- sample_fr.png            FR report (accents, headings, numbered list).
- sample_en_borderless.png EN report with a borderless ("wireless") table: aligned columns,
                           no rules, no shading (follow-up run, Phase 0/1 review).
- sample_fr_scan.jpg       sample_fr degraded like a cheap office scan: grayscale, 0.8 deg
                           skew, blur, deterministic Gaussian noise, JPEG q=55.
- sample_multipage.tiff    2-page TIFF (FR clean + EN borderless), to verify that PaddleX
                           reads multi-page TIFF natively (D6).

The first two files are unchanged from the original spike (same code, same bytes).
Run with the spike venv (needs NumPy):
    .venv/bin/python spike/make_samples.py
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
OUT = HERE / "samples"
FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")

# A4 at 200 DPI
W, H = 1654, 2339
MARGIN = 140
BODY = 30  # ~11pt at 200dpi
LINE_GAP = 14


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    return ImageFont.truetype(str(FONT_DIR / name), size)


class Page:
    def __init__(self) -> None:
        self.img = Image.new("RGB", (W, H), "white")
        self.d = ImageDraw.Draw(self.img)
        self.y = MARGIN

    def text(
        self,
        s: str,
        size: int = BODY,
        bold: bool = False,
        gap_after: int = LINE_GAP,
        indent: int = 0,
        max_width: int | None = None,
    ) -> None:
        f = font(size, bold)
        width = max_width or (W - 2 * MARGIN - indent)
        # simple word wrap
        words = s.split(" ")
        line = ""
        lines: list[str] = []
        for w in words:
            trial = f"{line} {w}".strip()
            if self.d.textlength(trial, font=f) <= width:
                line = trial
            else:
                lines.append(line)
                line = w
        if line:
            lines.append(line)
        for ln in lines:
            self.d.text((MARGIN + indent, self.y), ln, font=f, fill="black")
            self.y += size + 8
        self.y += gap_after

    def table(self, headers: list[str], rows: list[list[str]], col_w: list[int]) -> None:
        f = font(BODY - 2)
        fb = font(BODY - 2, bold=True)
        row_h = 56
        x0 = MARGIN
        total_w = sum(col_w)
        n_rows = len(rows) + 1
        # header shading
        self.d.rectangle([x0, self.y, x0 + total_w, self.y + row_h], fill="#e8e8e8")
        all_rows = [headers] + rows
        for r, row in enumerate(all_rows):
            y = self.y + r * row_h
            x = x0
            for c, cell in enumerate(row):
                self.d.text((x + 14, y + 12), cell, font=fb if r == 0 else f, fill="black")
                x += col_w[c]
        # grid
        for r in range(n_rows + 1):
            y = self.y + r * row_h
            self.d.line([x0, y, x0 + total_w, y], fill="black", width=2)
        x = x0
        for c in range(len(col_w) + 1):
            self.d.line([x, self.y, x, self.y + n_rows * row_h], fill="black", width=2)
            if c < len(col_w):
                x += col_w[c]
        self.y += n_rows * row_h + 28

    def borderless_table(self, rows: list[list[str]], col_w: list[int]) -> None:
        """Columns aligned by position only: no rules, no shading; header row bold."""
        f = font(BODY - 2)
        fb = font(BODY - 2, bold=True)
        row_h = 50
        for r, row in enumerate(rows):
            x = MARGIN
            for c, cell in enumerate(row):
                self.d.text((x, self.y + r * row_h), cell, font=fb if r == 0 else f, fill="black")
                x += col_w[c]
        self.y += len(rows) * row_h + 28

    def save(self, name: str) -> Path:
        p = OUT / name
        self.img.save(p, dpi=(200, 200))
        return p


def make_en() -> Path:
    p = Page()
    p.text("Quarterly Financial Report", size=52, bold=True, gap_after=10)
    p.text("Acme Corporation - Fiscal Year 2026", size=32, gap_after=36)
    p.text("1. Executive Summary", size=38, bold=True, gap_after=16)
    p.text(
        "Acme Corporation delivered strong results in the third quarter of 2026. "
        "Revenue increased by 12.4% compared with the same period last year, driven "
        "by growth in the European market and improved customer retention.",
        gap_after=30,
    )
    p.text("2. Revenue by Region", size=38, bold=True, gap_after=16)
    p.text("Revenue in thousands of dollars (k$):", gap_after=16)
    p.table(
        ["Region", "Q3 2025", "Q3 2026", "Growth"],
        [
            ["Europe", "1,240", "1,510", "+21.8%"],
            ["North America", "2,180", "2,355", "+8.0%"],
            ["Asia-Pacific", "890", "1,012", "+13.7%"],
            ["Total", "4,310", "4,877", "+13.2%"],
        ],
        [420, 300, 300, 300],
    )
    p.text("3. Outlook", size=38, bold=True, gap_after=16)
    for item in [
        "Expand the partner network in the DACH region.",
        "Launch the new document conversion API in Q1 2027.",
        "Reduce infrastructure costs by 15%.",
    ]:
        p.text("-  " + item, indent=20, gap_after=8)
    p.y = H - MARGIN - 40
    p.text("Acme Corporation - Confidential - Page 1", size=24, gap_after=0)
    return p.save("sample_en_table.png")


def make_fr() -> Path:
    p = Page()
    p.text("Rapport d'activité annuel", size=52, bold=True, gap_after=10)
    p.text("Société Exemple - Exercice 2026", size=32, gap_after=36)
    p.text("1. Résumé", size=38, bold=True, gap_after=16)
    p.text(
        "La société Exemple a connu une année 2026 remarquable : le chiffre "
        "d'affaires a progressé de 12,4 % grâce à la croissance du marché européen "
        "et à l'amélioration de la fidélité des clients. Les équipes ont également "
        "réduit les coûts d'infrastructure de 15 %.",
        gap_after=30,
    )
    p.text("2. Priorités pour 2027", size=38, bold=True, gap_after=16)
    for i, item in enumerate(
        [
            "Développer le réseau de partenaires en Europe.",
            "Lancer la nouvelle API de conversion de documents.",
            "Améliorer la qualité de service et la disponibilité.",
        ],
        start=1,
    ):
        p.text(f"{i}.  " + item, indent=20, gap_after=8)
    p.y += 22
    p.text("3. Conclusion", size=38, bold=True, gap_after=16)
    p.text(
        "Ces résultats confirment la solidité de notre stratégie. Nous remercions "
        "nos clients et nos partenaires pour leur confiance. Le conseil "
        "d'administration proposera un dividende en hausse lors de l'assemblée "
        "générale de mai 2027.",
        gap_after=30,
    )
    p.y = H - MARGIN - 40
    p.text("Société Exemple - Confidentiel - Page 1", size=24, gap_after=0)
    return p.save("sample_fr.png")


def make_en_borderless() -> Path:
    p = Page()
    p.text("Operations Dashboard", size=52, bold=True, gap_after=10)
    p.text("Northwind Logistics - November 2026", size=32, gap_after=36)
    p.text("1. Shipments by Warehouse", size=38, bold=True, gap_after=16)
    p.text("Volumes in pallets; on-time rate in percent.", gap_after=20)
    p.borderless_table(
        [
            ["Warehouse", "Inbound", "Outbound", "On-time"],
            ["Rotterdam", "3,420", "3,118", "97.2%"],
            ["Hamburg", "2,875", "2,904", "95.8%"],
            ["Antwerp", "1,960", "2,011", "98.4%"],
            ["Le Havre", "1,204", "1,187", "93.1%"],
            ["Total", "9,459", "9,220", "96.5%"],
        ],
        [420, 300, 300, 300],
    )
    p.text("2. Notes", size=38, bold=True, gap_after=16)
    p.text(
        "Le Havre was affected by a two-day strike. Hamburg volumes include the "
        "transfer of the Bremen overflow stock.",
        gap_after=30,
    )
    p.y = H - MARGIN - 40
    p.text("Northwind Logistics - Internal - Page 1", size=24, gap_after=0)
    return p.save("sample_en_borderless.png")


def make_fr_scan(clean: Path) -> Path:
    """Degrade the clean FR page deterministically (seeded noise)."""
    img = Image.open(clean).convert("L")
    img = img.rotate(0.8, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=255)
    img = img.filter(ImageFilter.GaussianBlur(radius=1.1))
    rng = np.random.default_rng(20261210)
    arr = np.asarray(img, dtype=np.float32) + rng.normal(0.0, 18.0, (img.height, img.width))
    arr = np.clip(arr * 0.92 + 12, 0, 255).astype(np.uint8)  # slight grey background
    p = OUT / "sample_fr_scan.jpg"
    Image.fromarray(arr).save(p, quality=55, dpi=(200, 200))
    return p


def make_multipage_tiff(first: Path, second: Path) -> Path:
    pages = [Image.open(first).convert("RGB"), Image.open(second).convert("RGB")]
    p = OUT / "sample_multipage.tiff"
    pages[0].save(
        p, save_all=True, append_images=pages[1:], compression="tiff_deflate", dpi=(200, 200)
    )
    return p


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    en, fr, borderless = make_en(), make_fr(), make_en_borderless()
    paths = [en, fr, borderless, make_fr_scan(fr), make_multipage_tiff(fr, borderless)]
    for path in paths:
        print(f"wrote {path} ({path.stat().st_size} bytes)")
