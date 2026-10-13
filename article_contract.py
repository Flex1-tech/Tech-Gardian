"""Contrat commun entre les générateurs de résumés et les rapports."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlparse


ARTICLE_FIELDS = ("date", "source", "titre", "resume", "score", "url")


def texte(valeur: Any, defaut: str = "") -> str:
    """Convertit une valeur en texte nettoyé sans transformer ``None`` en 'None'."""
    if valeur is None:
        return defaut
    valeur = str(valeur).strip()
    return valeur or defaut


def url_valide(valeur: Any) -> str:
    """Ne conserve que les liens HTTP(S) exploitables dans les rapports."""
    url = texte(valeur)
    analyse = urlparse(url)
    return url if analyse.scheme in {"http", "https"} and analyse.netloc else ""


def score_pertinence(valeur: Any) -> int | None:
    """Normalise un score sur 100 ou renvoie ``None`` lorsqu'il est absent/invalide."""
    if valeur is None or isinstance(valeur, bool):
        return None
    try:
        score = float(valeur)
    except (TypeError, ValueError):
        return None
    if not 0 <= score <= 100:
        return None
    return round(score)


def normaliser_article(article: Mapping[str, Any] | None) -> dict[str, Any]:
    """Retourne le contrat de rapport, en acceptant les alias RSS usuels.

    Les champs additionnels sont préservés afin de ne pas perdre les données
    éditoriales produites par les générateurs.
    """
    article = dict(article or {})
    normalise = dict(article)
    normalise.update(
        {
            "date": texte(article.get("date") or article.get("published") or article.get("updated")),
            "source": texte(article.get("source") or article.get("feed_source")),
            "titre": texte(article.get("titre") or article.get("title"), "Sans titre"),
            "resume": texte(article.get("resume") or article.get("summary")),
            "score": score_pertinence(article.get("score", article.get("relevance_score"))),
            "url": url_valide(article.get("url") or article.get("link")),
        }
    )
    return normalise


def normaliser_articles(articles: Iterable[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Normalise les articles fournis; une entrée non dictionnaire est ignorée."""
    if articles is None:
        return []
    return [normaliser_article(article) for article in articles if isinstance(article, Mapping)]
