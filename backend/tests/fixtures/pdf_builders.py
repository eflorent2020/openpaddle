"""PDF fixtures generated in code (PROMPT §10): reportlab text-layer PDFs + Pillow scans.

reportlab is BSD (ARCHITECTURE R3); fpdf2 is LGPL and deliberately not used.
"""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors
from reportlab.lib.colors import black
from reportlab.lib.pagesizes import A4
from reportlab.lib.pdfencrypt import StandardEncryption
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Table, TableStyle

PAGE_W, PAGE_H = A4
_FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")
_TTF_REGISTERED = False


def _register_ttf() -> str:
    """Embedded TTF with proper ToUnicode (standard-14 fonts leave bullets unmapped)."""
    global _TTF_REGISTERED
    if not _TTF_REGISTERED:
        pdfmetrics.registerFont(TTFont("DejaVuSans", str(_FONT_DIR / "DejaVuSans.ttf")))
        _TTF_REGISTERED = True
    return "DejaVuSans"


def _canvas(buf: io.BytesIO, encrypt: StandardEncryption | None = None) -> canvas.Canvas:
    return canvas.Canvas(buf, pagesize=A4, encrypt=encrypt)


def build_pdf_headings() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont("Helvetica-Bold", 24)
    c.drawString(72, 780, "Rapport financier")
    c.setFont("Helvetica-Bold", 16)
    c.drawString(72, 740, "1. Résumé")
    c.setFont("Helvetica", 11)
    c.drawString(72, 715, "Le chiffre d'affaires progresse de 12,4 % cette année.")
    c.drawString(72, 701, "La croissance vient du marché européen.")
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 670, "1.1 Détails")
    c.setFont("Helvetica", 11)
    c.drawString(72, 650, "Les coûts baissent de 15 %.")
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_lists() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont(_register_ttf(), 11)
    y = 780
    for item in ["• Premier point", "• Deuxième point", "• Troisième point"]:
        c.drawString(72, y, item)
        y -= 16
    y -= 10
    for item in ["1. Étape un", "2. Étape deux", "3. Étape trois"]:
        c.drawString(72, y, item)
        y -= 16
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_symbol_garbled() -> bytes:
    """Standard-14 font bullets: pdfminer yields (cid:NN) -> TEXT_LAYER_GARBLED warning."""
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont("Helvetica", 11)
    y = 780
    for item in ["• Premier point", "• Deuxième point", "• Troisième point"]:
        c.drawString(72, y, item)
        y -= 16
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_table() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont("Helvetica", 11)
    c.drawString(72, 780, "Résultats par région :")
    t = Table(
        [["Région", "Ventes"], ["Europe", "1510"], ["Asie", "1012"]],
        colWidths=[150, 100],
    )
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, black)]))
    t.wrapOn(c, 400, 400)
    t.drawOn(c, 72, 650)
    c.drawString(72, 600, "Total en milliers d'euros.")
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_two_columns() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont("Helvetica", 11)
    left = ["Colonne gauche ligne un", "colonne gauche ligne deux", "colonne gauche ligne trois"]
    right = ["Colonne droite ligne un", "colonne droite ligne deux", "colonne droite ligne trois"]
    y = 780
    for line in left:
        c.drawString(72, y, line)
        y -= 14
    y = 780
    for line in right:
        c.drawString(330, y, line)
        y -= 14
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_header_footer() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    for page in range(3):
        c.setFont("Helvetica", 9)
        c.drawString(72, 800, "Société Exemple - Confidentiel")
        c.drawString(72, 40, "Document interne")
        c.setFont("Helvetica", 11)
        c.drawString(72, 700, f"Contenu de la page {page + 1}.")
        c.drawString(72, 670, f"Ligne supplémentaire {page + 1}.")
        c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_hyphenation() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont("Helvetica", 11)
    c.drawString(72, 780, "Nous dévelop-")
    c.drawString(72, 766, "pons des outils")
    c.drawString(72, 752, "de conversion.")
    c.drawString(72, 710, "Texte normal qui continue")
    c.drawString(72, 696, "sur plusieurs lignes.")
    c.showPage()
    c.save()
    return buf.getvalue()


def scanned_page_image(lines: list[str]) -> bytes:
    img = Image.new("RGB", (1654, 2339), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype(str(_FONT_DIR / "DejaVuSans.ttf"), 30)
    except OSError:
        font = ImageFont.load_default()
    y = 140
    for line in lines:
        draw.text((140, y), line, font=font, fill="black")
        y += 44
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def build_pdf_scanned() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    png = scanned_page_image(["Page scannée sans couche texte.", "Deuxième ligne scannée."])
    c.drawImage(ImageReader(io.BytesIO(png)), 0, 0, width=PAGE_W, height=PAGE_H)
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_garbled() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont("Helvetica", 11)
    y = 780
    for _ in range(8):
        c.drawString(72, y, "(cid:123)(cid:456)(cid:789)(cid:101)")
        y -= 16
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_mixed() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont("Helvetica", 11)
    c.drawString(72, 780, "Page texte native.")
    c.drawString(72, 766, "Deuxième ligne native.")
    c.showPage()
    png = scanned_page_image(["Page scannée."])
    c.drawImage(ImageReader(io.BytesIO(png)), 0, 0, width=PAGE_W, height=PAGE_H)
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_image_caption() -> bytes:
    """Full-page image + ~170 chars of real text: exercises the C4 image-coverage rule."""
    buf = io.BytesIO()
    c = _canvas(buf)
    png = scanned_page_image(["Image"])
    c.drawImage(ImageReader(io.BytesIO(png)), 0, 0, width=PAGE_W, height=PAGE_H)
    c.setFont("Helvetica", 11)
    caption = (
        "Légende de la figure qui décrit le contenu visuel de la page avec suffisamment "
        "de caractères pour dépasser le seuil minimal de texte extractible."
    )
    c.drawString(72, 780, caption)
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_table_bold_header() -> bytes:
    """GRID table with a bold first row: the real is_header signal -> GFM pipe table."""
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont("Helvetica", 11)
    c.drawString(72, 780, "Ventes par région :")
    data = [["Région", "Ventes"], ["Europe", "1510"], ["Asie", "1012"]]
    t = Table(data, colWidths=[150, 100])
    t.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, black),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ]
        )
    )
    t.wrapOn(c, 400, 400)
    t.drawOn(c, 72, 650)
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_table_shaded_header() -> bytes:
    """GRID table with a shaded (non-bold) first row: the fill-rect is_header signal."""
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont("Helvetica", 11)
    c.drawString(72, 780, "Inventaire :")
    t = Table(
        [["Article", "Quantité"], ["Boulons", "1200"], ["Écrous", "800"]],
        colWidths=[150, 100],
    )
    t.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, black),
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
            ]
        )
    )
    t.wrapOn(c, 400, 400)
    t.drawOn(c, 72, 650)
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_blank() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_nested_lists() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont(_register_ttf(), 11)
    items = [
        (72, "• Point principal un"),
        (92, "• Sous-point un"),
        (92, "• Sous-point deux"),
        (72, "• Point principal deux"),
    ]
    y = 780
    for x, text in items:
        c.drawString(x, y, text)
        y -= 16
    c.showPage()
    c.save()
    return buf.getvalue()


def build_pdf_encrypted(user_password: str) -> bytes:
    buf = io.BytesIO()
    enc = StandardEncryption(userPassword=user_password, ownerPassword="owner", canPrint=1)
    c = _canvas(buf, encrypt=enc)
    c.setFont("Helvetica", 11)
    c.drawString(72, 780, "Contenu protégé.")
    c.showPage()
    c.save()
    return buf.getvalue()


NATIVE_BUILDERS = {
    "headings": build_pdf_headings,
    "lists": build_pdf_lists,
    "nested_lists": build_pdf_nested_lists,
    "table": build_pdf_table,
    "table_bold_header": build_pdf_table_bold_header,
    "table_shaded_header": build_pdf_table_shaded_header,
    "two_columns": build_pdf_two_columns,
    "header_footer": build_pdf_header_footer,
    "hyphenation": build_pdf_hyphenation,
    "mixed": build_pdf_mixed,
}
