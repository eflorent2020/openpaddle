"""Regressions from the Phase 4 review, on PDFs built in code (each failed before)."""

from __future__ import annotations

import io
import time

import pytest
from reportlab.lib.utils import ImageReader

from app.core.exceptions import AppError
from app.documents import ir
from app.documents.markdown.renderer import RenderOptions, render
from app.documents.pdf.tables import _join_cell_lines
from app.documents.pdf.text_extractor import extract_pdf
from tests.fixtures.pdf_builders import PAGE_H, _canvas, _register_ttf, scanned_page_image


def markdown_of(
    data: bytes, options: RenderOptions | None = None
) -> tuple[str, list[str], list[str]]:
    doc = extract_pdf(data).document
    result = render(doc, options)
    return result.markdown, [w.code for w in doc.warnings + result.warnings], result.asset_ids


def test_sparse_pages_with_numbered_footers() -> None:
    buf = io.BytesIO()
    c = _canvas(buf)
    font = _register_ttf()
    for n in range(1, 4):
        c.setFont(font, 9)
        c.drawString(72, PAGE_H - 30, "Société Exemple — Rapport 2026")
        c.drawString(72, 25, f"Page {n} / 3")
        c.setFont(font, 11)
        c.drawString(72, 700, f"Contenu de la page {n}, suffisamment long pour être du texte.")
        c.showPage()
    c.save()
    md, warnings, _ = markdown_of(buf.getvalue())
    assert md == (
        "Contenu de la page 1, suffisamment long pour être du texte.\n\n"
        "Contenu de la page 2, suffisamment long pour être du texte.\n\n"
        "Contenu de la page 3, suffisamment long pour être du texte.\n"
    )
    assert ir.HEADER_FOOTER_REMOVED in warnings


def test_monsieur_initial_is_not_a_list() -> None:
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont(_register_ttf(), 11)
    c.drawString(72, 700, "Le contrat a été préparé par le service juridique.")
    c.drawString(72, 670, "M. Dupont a signé le contrat le 12 mai 2026.")
    c.showPage()
    c.save()
    md, _, _ = markdown_of(buf.getvalue())
    assert (
        md
        == "Le contrat a été préparé par le service juridique.\n\nM. Dupont a signé le contrat le 12 mai 2026.\n"
    )


def test_full_width_title_over_two_columns() -> None:
    buf = io.BytesIO()
    c = _canvas(buf)
    font = _register_ttf()
    c.setFont(font, 20)
    c.drawString(72, 780, "Un titre pleine largeur traversant la gouttière")
    c.setFont(font, 10)
    for i in range(12):
        c.drawString(72, 740 - i * 14, f"Gauche ligne {i + 1} du texte de colonne.")
        c.drawString(320, 740 - i * 14, f"Droite ligne {i + 1} du texte de colonne.")
    c.showPage()
    c.save()
    md, warnings, _ = markdown_of(buf.getvalue())
    parts = md.split("\n\n")
    assert parts[0] == "# Un titre pleine largeur traversant la gouttière"
    assert parts[1].startswith("Gauche ligne 1") and parts[1].endswith(
        "Gauche ligne 12 du texte de colonne."
    )
    assert parts[2].startswith("Droite ligne 1") and parts[2].endswith(
        "Droite ligne 12 du texte de colonne.\n"
    )
    assert ir.LAYOUT_AMBIGUOUS not in warnings


def test_columns_interrupted_mid_page_are_flagged() -> None:
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont(_register_ttf(), 10)
    for block_top in (760, 500):
        for i in range(5):
            c.drawString(72, block_top - i * 14, f"Gauche {block_top} ligne {i + 1} texte.")
            c.drawString(320, block_top - i * 14, f"Droite {block_top} ligne {i + 1} texte.")
    c.drawString(
        72, 620, "Une ligne pleine largeur au milieu de la page, entre deux blocs de colonnes."
    )
    c.showPage()
    c.save()
    _, warnings, _ = markdown_of(buf.getvalue())
    assert ir.LAYOUT_AMBIGUOUS in warnings


def test_image_on_a_native_page_is_extracted_in_place() -> None:
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont(_register_ttf(), 11)
    c.drawString(
        72, 760, "Figure 1 ci-dessous montre la croissance du chiffre d'affaires par région."
    )
    c.drawImage(
        ImageReader(io.BytesIO(scanned_page_image(["graphique"]))), 72, 400, width=300, height=300
    )
    c.drawString(72, 380, "Fin du document après la figure, avec assez de texte pour rester natif.")
    c.showPage()
    c.save()
    md, warnings, assets = markdown_of(buf.getvalue())
    assert md.split("\n\n")[1] == "![](asset:img_001)"
    assert assets == ["img_001"]
    assert ir.LAYOUT_AMBIGUOUS not in warnings  # three lines are not a column layout
    doc = extract_pdf(buf.getvalue()).document
    assert doc.assets[0].format == "png" and doc.assets[0].data.startswith(b"\x89PNG")


def _cross_page_pdf() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    font = _register_ttf()
    c.setFont(font, 11)
    c.drawString(72, 100, "Cette phrase commence en bas de la première page et se")
    c.showPage()
    c.setFont(font, 11)
    c.drawString(72, 780, "poursuit en haut de la deuxième page sans interruption.")
    x = 72.0
    c.drawString(x, 740, "Le résultat est ")
    x += c.stringWidth("Le résultat est ", font, 11)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(x, 740, "excellent")
    x += c.stringWidth("excellent", "Helvetica-Bold", 11)
    c.setFont(font, 11)
    c.drawString(x, 740, " cette année.")
    c.showPage()
    c.save()
    return buf.getvalue()


def test_paragraph_joined_across_pages_and_inline_bold() -> None:
    md, _, _ = markdown_of(_cross_page_pdf())
    assert md == (
        "Cette phrase commence en bas de la première page et se poursuit en haut de la deuxième "
        "page sans interruption.\n\nLe résultat est **excellent** cette année.\n"
    )
    with_markers, _, _ = markdown_of(_cross_page_pdf(), RenderOptions(page_markers=True))
    assert "et se\n\n<!-- page: 2 -->\n\npoursuit" in with_markers


def test_deadline_stops_the_native_path() -> None:
    with pytest.raises(AppError) as exc_info:
        extract_pdf(_cross_page_pdf(), deadline=time.monotonic() - 1)
    assert exc_info.value.code == "OCR_TIMEOUT"


def test_wrapped_cell_text_is_one_paragraph() -> None:
    assert _join_cell_lines("Amérique du\nNord") == "Amérique du Nord"
    assert _join_cell_lines("dévelop-\npement") == "développement"
    assert _join_cell_lines("Total\n\n3 865") == "Total 3 865"
