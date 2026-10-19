"""Générateurs de rapports PDF et Markdown pour la veille technologique."""

from __future__ import annotations

from datetime import datetime
from html import escape
from pathlib import Path
from typing import Iterable, Mapping

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from article_contract import normaliser_articles


def _texte_paragraphe(valeur: object, defaut: str = "") -> str:
    """Échappe le contenu dynamique avant de l'insérer dans un Paragraph."""
    texte = str(valeur or defaut).strip()
    return escape(texte).replace("\n", "<br/>")


def _horodatage(date_generation: datetime | None = None) -> str:
    return (date_generation or datetime.now()).strftime("%d/%m/%Y à %H:%M")


def _pied_de_page(canvas, document):
    canvas.saveState()
    largeur, _ = A4
    canvas.setFont("Helvetica", 6.5)
    canvas.setFillColor(colors.HexColor("#666666"))
    canvas.drawCentredString(
        largeur / 2,
        1.10 * cm,
        "Le score de pertinence est une estimation du système : il ne garantit ni la qualité,",
    )
    canvas.drawCentredString(
        largeur / 2,
        0.82 * cm,
        "ni l'exactitude, ni l'importance de l'information.",
    )
    canvas.setFont("Helvetica", 7)
    canvas.drawCentredString(largeur / 2, 0.45 * cm, f"Page {canvas.getPageNumber()}")
    canvas.restoreState()


def _styles():
    base = getSampleStyleSheet()
    return {
        "titre": ParagraphStyle(
            "RapportTitle", parent=base["Title"], fontSize=20, leading=24,
            textColor=colors.HexColor("#17365D"), alignment=TA_CENTER, spaceAfter=12,
        ),
        "theme": ParagraphStyle(
            "Theme", parent=base["Heading2"], fontSize=13, leading=16,
            textColor=colors.HexColor("#17365D"), spaceAfter=8,
        ),
        "article": ParagraphStyle(
            "ArticleTitle", parent=base["Heading2"], fontSize=13, leading=16,
            textColor=colors.HexColor("#17365D"), spaceAfter=7,
        ),
        "normal": ParagraphStyle(
            "ReportNormal", parent=base["BodyText"], fontSize=9.5, leading=14,
        ),
        "resume": ParagraphStyle(
            "Resume", parent=base["BodyText"], fontSize=10, leading=14,
            spaceAfter=3,
        ),
        "small": ParagraphStyle(
            "ReportSmall", parent=base["BodyText"], fontSize=8.5, leading=11,
        ),
    }


def generer_pdf(
    articles: Iterable[Mapping[str, object]] | None,
    theme: object,
    chemin: str | Path,
    date_generation: datetime | None = None,
) -> str:
    """Crée un PDF lisible depuis des articles normalisés ou des données RSS.

    Les entrées sont normalisées ici aussi : PDF et Markdown affichent donc le
    même contenu essentiel, y compris lorsque certains champs sont absents.
    """
    articles_normalises = normaliser_articles(articles)
    chemin = Path(chemin)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    styles = _styles()
    document = SimpleDocTemplate(
        str(chemin), pagesize=A4, rightMargin=1.8 * cm, leftMargin=1.8 * cm,
        topMargin=1.8 * cm, bottomMargin=2.0 * cm,
        title="Rapport de veille technologique",
        author="Tech-Gardian",
    )

    theme_texte = _texte_paragraphe(theme, "Thème non précisé")
    metadonnees = Table(
        [
            [Paragraph("<b>Thème</b>", styles["small"]), Paragraph(theme_texte, styles["small"])],
            [Paragraph("<b>Généré le</b>", styles["small"]), Paragraph(_horodatage(date_generation), styles["small"])],
            [Paragraph("<b>Articles inclus</b>", styles["small"]), Paragraph(str(len(articles_normalises)), styles["small"])],
        ],
        colWidths=[3.2 * cm, 13.2 * cm],
    )
    metadonnees.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#EAF1F8")),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#C9D6E3")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    elements = [
        Paragraph("Rapport de veille technologique", styles["titre"]),
        metadonnees,
        Spacer(1, 16),
    ]

    for position, article in enumerate(articles_normalises, start=1):
        score = article["score"]
        score_texte = f"{score}/100" if score is not None else "Non disponible"
        source = _texte_paragraphe(article["source"], "Source inconnue")
        date = _texte_paragraphe(article["date"], "Date inconnue")
        resume = _texte_paragraphe(article["resume"], "Aucun résumé disponible.")
        note_verification = _texte_paragraphe(article.get("note_verification_pdf"))
        titre = _texte_paragraphe(article["titre"], "Sans titre")
        url = article["url"]
        ligne_lien = (
            Paragraph(f'<link href="{escape(url, quote=True)}" color="#1A5FB4">Accéder à la publication originale</link>', styles["small"])
            if url else Paragraph("Lien vers la publication : non disponible", styles["small"])
        )
        meta_article = Table(
            [[Paragraph(f"<b>Date</b> : {date}", styles["small"]), Paragraph(f"<b>Source</b> : {source}", styles["small"])],
             [Paragraph(f"<b>Pertinence</b> : {score_texte}", styles["small"]), ""]],
            colWidths=[8.2 * cm, 8.2 * cm],
        )
        meta_article.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F6F8FA")),
            ("BOX", (0, 0), (-1, -1), 0.25, colors.HexColor("#D0D7DE")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        bloc = [
            Paragraph(f"{position}. {titre}", styles["article"]),
        ]
        titre_orig = article.get("titre_original")
        if titre_orig and str(titre_orig).strip() != str(article.get("titre")).strip():
            bloc.append(Paragraph(f"<i>Titre original : {_texte_paragraphe(titre_orig)}</i>", styles["small"]))
            bloc.append(Spacer(1, 4))

        bloc.extend([
            meta_article, Spacer(1, 7),
            Paragraph("<b>Résumé</b>", styles["normal"]), Paragraph(resume, styles["resume"]),
        ])

        points_cles = article.get("points_cles")
        if isinstance(points_cles, list) and points_cles:
            points_html = "<br/>".join(f"• {_texte_paragraphe(p)}" for p in points_cles[:4])
            bloc.extend([
                Spacer(1, 3),
                Paragraph("<b>Points clés</b>", styles["normal"]),
                Paragraph(points_html, styles["resume"]),
            ])

        bloc.append(ligne_lien)
        if note_verification:
            bloc.extend([
                Spacer(1, 4),
                Paragraph("<b>Note de vérification</b>", styles["normal"]),
                Paragraph(note_verification, styles["resume"]),
            ])
        elements.extend([KeepTogether(bloc), Spacer(1, 14)])

    if not articles_normalises:
        elements.append(Paragraph("Aucun article trouvé.", styles["normal"]))

    document.build(elements, onFirstPage=_pied_de_page, onLaterPages=_pied_de_page)
    return str(chemin)


def generer_markdown(
    articles: Iterable[Mapping[str, object]] | None,
    theme: object,
    chemin: str | Path,
    date_generation: datetime | None = None,
) -> str:
    """Génère un rapport Markdown à partir du même contrat que le PDF."""
    articles_normalises = normaliser_articles(articles)
    chemin = Path(chemin)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    theme_texte = str(theme or "Thème non précisé").strip()
    lignes = [
        "# Rapport de veille technologique", "", f"**Thème :** {theme_texte}",
        f"**Généré le :** {_horodatage(date_generation)}", f"**Articles inclus :** {len(articles_normalises)}", "",
    ]
    if not articles_normalises:
        lignes.append("Aucun article trouvé.")
    for position, article in enumerate(articles_normalises, start=1):
        score = f"{article['score']}/100" if article["score"] is not None else "Non disponible"
        lignes.extend([
            f"## {position}. {article['titre']}", "",
        ])
        titre_orig = article.get("titre_original")
        if titre_orig and str(titre_orig).strip() != str(article.get("titre")).strip():
            lignes.extend([f"*(Titre original : {titre_orig})*", ""])
        lignes.extend([
            f"- **Date :** {article['date'] or 'Date inconnue'}",
            f"- **Source :** {article['source'] or 'Source inconnue'}",
            f"- **Score de pertinence :** {score}", "",
            "### Résumé", "", article["resume"] or "Aucun résumé disponible.", "",
        ])
        points_cles = article.get("points_cles")
        if isinstance(points_cles, list) and points_cles:
            lignes.extend(["### Points clés", ""])
            for p in points_cles[:4]:
                lignes.append(f"- {p}")
            lignes.append("")
        note_verification = str(article.get("note_verification_pdf") or "").strip()
        if note_verification:
            lignes.extend(["### Note de vérification", "", note_verification, ""])
        if article["url"]:
            lignes.extend([f"[Accéder à la publication originale]({article['url']})", ""])
        else:
            lignes.extend(["Lien vers la publication : non disponible", ""])
    lignes.extend([
        "---", "*Le score de pertinence est une estimation du système : il ne garantit ni la qualité, ni l'exactitude, ni l'importance de l'information.*", "",
    ])
    chemin.write_text("\n".join(lignes), encoding="utf-8")
    return str(chemin)
