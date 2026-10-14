"""Contrats éditoriaux internes pour la synthèse et le podcast.

Ces modèles ne font pas partie du contrat public des exports PDF/Markdown.
Ils servent uniquement à transformer des articles déjà normalisés et leurs
fiches éditoriales en produits éditoriaux traçables.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Mapping

from pydantic import BaseModel, Field, model_validator


@dataclass(frozen=True)
class ProfilAnimateur:
    speaker_id: str
    nom_public: str
    role_editorial: str
    voice_id: str | None = None


ANIMATEURS: dict[str, ProfilAnimateur] = {
    "animateur_a": ProfilAnimateur(
        speaker_id="animateur_a",
        nom_public="Camille",
        role_editorial=(
            "Curieuse, spontanée et intelligente : elle pose les questions qu'un "
            "auditeur se poserait, demande des exemples et relève les conséquences concrètes."
        ),
    ),
    "animateur_b": ProfilAnimateur(
        speaker_id="animateur_b",
        nom_public="Idriss",
        role_editorial=(
            "Connaisseur, pédagogue et nuancé : il explique, contextualise et "
            "distingue les faits établis des annonces et des hypothèses."
        ),
    ),
}


class SourceUtilisee(BaseModel):
    source_id: str
    article_id: str
    titre: str = ""
    url: str = ""
    date_publication: str | None = None
    affirmations_soutenues: list[str] = Field(default_factory=list)
    type_source: Literal["article", "web"] = "article"


class SujetEditorial(BaseModel):
    titre: str
    importance: Literal["principale", "secondaire"] = "principale"
    angle: str
    article_ids: list[str] = Field(default_factory=list)
    sources_ids: list[str] = Field(default_factory=list)


class SyntheseEditoriale(BaseModel):
    resume_global: str
    sujets: list[SujetEditorial] = Field(default_factory=list)
    tendances: list[str] = Field(default_factory=list)
    liens_entre_actualites: list[str] = Field(default_factory=list)
    incertitudes_pertinentes: list[str] = Field(default_factory=list)
    sources_ids: list[str] = Field(default_factory=list)


class IndicationAudio(BaseModel):
    type: Literal["pause", "musique", "transition", "prononciation"]
    instruction: str


class RepliquePodcast(BaseModel):
    speaker_id: Literal["animateur_a", "animateur_b"]
    speaker_name: str
    texte: str = Field(min_length=1)
    indications_audio: list[IndicationAudio] = Field(default_factory=list)
    sources_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def verifier_nom_animateur(self):
        if self.speaker_name != ANIMATEURS[self.speaker_id].nom_public:
            raise ValueError("speaker_name ne correspond pas à l'identifiant stable du locuteur")
        return self


class SegmentPodcast(BaseModel):
    type_segment: Literal["introduction", "developpement", "perspective", "conclusion"]
    sujet: str
    repliques: list[RepliquePodcast] = Field(min_length=1)
    sources_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def verifier_alternance(self):
        precedant = None
        for replique in self.repliques:
            if replique.speaker_id == precedant:
                raise ValueError("Les répliques d'un segment doivent alterner entre les animateurs")
            precedant = replique.speaker_id
        return self


class EpisodePodcast(BaseModel):
    titre_episode: str
    sous_titre: str = ""
    resume_episode: str
    duree_estimee_minutes: float = Field(description="Durée estimée en minutes, calculée depuis le texte prononcé")
    debit_mots_par_minute: int = Field(description="Débit de parole utilisé pour estimer la durée")
    sujets_principaux: list[str] = Field(default_factory=list)
    segments: list[SegmentPodcast] = Field(min_length=1)
    sources: list[SourceUtilisee] = Field(min_length=1)
    conclusion: str

    @model_validator(mode="after")
    def verifier_duree_positive(self):
        if self.duree_estimee_minutes <= 0 or self.debit_mots_par_minute <= 0:
            raise ValueError("La durée estimée et le débit doivent être strictement positifs")
        return self

    @model_validator(mode="after")
    def verifier_deux_animateurs(self):
        locuteurs = {
            replique.speaker_id
            for segment in self.segments
            for replique in segment.repliques
        }
        if locuteurs != set(ANIMATEURS):
            raise ValueError("Un épisode doit faire intervenir les deux animateurs configurés")
        return self


def _texte(value: Any) -> str:
    return str(value or "").strip()


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        return value.model_dump()
    return dict(value) if isinstance(value, Mapping) else {}


def _fiche_pour_article(
    article_id: str, url: str, fiches_editoriales: Mapping[str, Any] | None
) -> dict[str, Any]:
    fiches_editoriales = fiches_editoriales or {}
    for cle in (article_id, url):
        fiche = fiches_editoriales.get(cle) if cle else None
        if fiche is not None:
            return _mapping(fiche)
    for fiche in fiches_editoriales.values():
        fiche_mappee = _mapping(fiche)
        if _texte(fiche_mappee.get("id")) == article_id:
            return fiche_mappee
    return {}


def preparer_contexte_editorial(
    articles: list[Mapping[str, Any]] | None,
    fiches_editoriales: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[SourceUtilisee]]:
    """Associe toléramment le contrat public aux fiches internes fournies.

    Un identifiant de travail déterministe est créé seulement lorsqu'il manque;
    il n'est jamais présenté comme un identifiant RSS authentique.
    """
    articles_prepares: list[dict[str, Any]] = []
    catalogue: list[SourceUtilisee] = []
    identifiants: set[str] = set()

    for position, entree in enumerate(articles or [], start=1):
        if not isinstance(entree, Mapping):
            continue
        article = dict(entree)
        article_id = _texte(article.get("id")) or f"article-local-{position:05d}"
        if article_id in identifiants:
            raise ValueError(f"Identifiant d'article dupliqué : {article_id}")
        identifiants.add(article_id)
        url = _texte(article.get("url") or article.get("link"))
        fiche = _fiche_pour_article(article_id, url, fiches_editoriales)
        article_prepare = {
            "id": article_id,
            "titre": _texte(article.get("titre") or article.get("title"),) or "Sans titre",
            "resume": _texte(article.get("resume") or article.get("summary")),
            "source": _texte(article.get("source")),
            "date": _texte(article.get("date")),
            "url": url,
            "fiche": fiche,
        }
        articles_prepares.append(article_prepare)
        catalogue.append(SourceUtilisee(
            source_id=f"article:{article_id}", article_id=article_id,
            titre=article_prepare["titre"], url=url,
            date_publication=article_prepare["date"] or None,
            affirmations_soutenues=[article_prepare["resume"]] if article_prepare["resume"] else [],
        ))
        for source_position, source_brute in enumerate(fiche.get("sources_web") or [], start=1):
            source = _mapping(source_brute)
            catalogue.append(SourceUtilisee(
                source_id=f"web:{article_id}:{source_position}", article_id=article_id,
                titre=_texte(source.get("titre") or source.get("title")),
                url=_texte(source.get("url") or source.get("uri")),
                date_publication=_texte(source.get("date_publication") or source.get("date")) or None,
                affirmations_soutenues=list(source.get("faits_soutenus") or source.get("affirmations_soutenues") or []),
                type_source="web",
            ))
    return articles_prepares, catalogue


def verifier_references_sources(
    source_ids: list[str], catalogue: list[SourceUtilisee]
) -> None:
    connus = {source.source_id for source in catalogue}
    inconnus = set(source_ids) - connus
    if inconnus:
        raise ValueError(f"Références de sources inconnues : {sorted(inconnus)}")
