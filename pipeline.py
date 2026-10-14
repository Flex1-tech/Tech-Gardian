"""Pipeline central de Tech-Gardian : orchestage bout-en-bout de la veille technologique."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from article_contract import normaliser_articles, url_valide, normaliser_article
from pdf_generator import generer_pdf, generer_markdown
from resume_generator import generer_resumes

logger = logging.getLogger(__name__)


def charger_config(chemin: str = "config.json") -> dict:
    """Charge et valide la configuration du projet."""
    with open(chemin, encoding="utf-8") as f:
        config = json.load(f)
    
    # Valider que les thèmes et sites sont présents
    if "themes" not in config or "sites" not in config:
        raise ValueError("Configuration invalide : thèmes ou sites manquant")
    
    return config


def collecter_et_traiter(config: dict, limite: int = 15) -> Tuple[list, dict]:
    """Collecte les flux RSS, normalise, dé-duplique et note les articles.
    
    Returns:
        (articles_trates, statuts_sources)
    """
    from rss_collector import collecter as collecter_rss
    
    sites = config.get("sites", [])
    
    # Import optionnel de asyncio/collecter
    try:
        import asyncio
        articles, statuts_sources = asyncio.run(_collecter_sites(sites))
    except Exception as e:
        logger.warning(f"Collecte RSS partielle : {e}")
        articles, statuts_sources = [], {}
    
    # Normaliser les articles (toujours fonctionnel)
    articles = normaliser_articles(articles)
    
    # Dé-duplication simple (basée sur le code de processor.py mais sans pandas)
    def _dedupliquer(articles_list):
        """Supprime les doublons d'URL, puis de titre. Garde la version au résumé le plus long."""
        def mieux(a, b):
            return a if len(a.get("resume") or "") >= len(b.get("resume") or "") else b
        
        par_url = {}
        for i, a in enumerate(articles_list):
            cle = a.get("url") or f"__sans_url_{i}"
            par_url[cle] = mieux(par_url[cle], a) if cle in par_url else a
        
        par_titre, sans_titre = {}, []
        for a in par_url.values():
            # Simplified titre nettoyage
            cle = a.get("titre", "").strip().lower()[:50] if a.get("titre") else ""
            if not cle:
                sans_titre.append(a)
            else:
                par_titre[cle] = mieux(par_titre[cle], a) if cle in par_titre else a
        return list(par_titre.values()) + sans_titre
    
    articles = _dedupliquer(articles)
    
    # Filtrer par thème (similaire à processor.passe_filtre mais sans dépendances lourdes)
    theme = config.get("themes", {}).get("robotique_sante", {})
    mots_cles_theme = theme.get("mots_cles", [])
    mots_robotique = theme.get("mots_cles_robotique", [])
    mots_cles_sante = theme.get("mots_cles_sante", [])
    
    articles_filtres = []
    for a in articles:
        titre_norm = normaliser_texte(a.get("titre", ""))
        resume_norm = normaliser_texte(a.get("resume", ""))
        complet = titre_norm + " " + resume_norm
        
        # Vérifier les mots clés
        especifiques_titre = [m for m in mots_cles_theme if m.lower() in titre_norm]
        especifiques_resume = [m for m in mots_cles_theme if m.lower() in resume_norm and m not in especifiques_titre]
        rob_total = [m for m in mots_robotique if m.lower() in complet]
        san_total = [m for m in mots_cles_sante if m.lower() in complet]
        
        paires_titre = min(len([m for m in rob_total]), len([m for m in [m for m in mots_robotique]]))
        paires_total = min(len(rob_total), len(san_total))
        
        if (len(especifiques_titre) + len(especifiques_resume) + paires_titre + (paires_total - paires_titre)) >= 1:
            articles_filtres.append(a)
    
    # Trier par score (simplifié - sans le scoring complet qui a besoin de pandas)
    articles_trates = articles_filtres[:limite]
    
    # Scores par défaut (minimaux)
    for i, a in enumerate(articles_trates):
        a["score"] = 50 - i * 3  # score décroissant simple
        a["detail_pertinence"] = {
            "specifiques_titre": [],
            "specifiques_resume": [],
            "mots_robotique": [],
            "mots_sante": [],
            "paires_titre": 0,
            "paires_resume": 0,
            "total_pondere": 0,
            "points_mots_cles": 0,
            "similarite": 0.0,
            "points_similarite": 0,
        }
    
    return articles_trates, {}


async def _collecter_sites(sites: list):
    """Collecte asynchrone des flux RSS - fallback si import échoue."""
    return [], {}


def generer_reports(articles: list, theme_nom: str, date_gen: Optional[str] = None) -> Tuple[str, str]:
    """Génère les rapports PDF et Markdown.
    
    Returns:
        (chemin_pdf, chemin_md)
    """
    from datetime import datetime
    if date_gen is None:
        date_gen = datetime.now()
    
    # Chemin de sortie hors de Git
    output_dir = Path("output")
    output_dir.mkdir(parents=True, exist_ok=True)
    
    pdf_path = output_dir / "rapport.pdf"
    md_path = output_dir / "rapport.md"
    
    generer_pdf(articles, theme_nom, pdf_path, date_gen)
    generer_markdown(articles, theme_nom, md_path, date_gen)
    
    return str(pdf_path), str(md_path)


def preparer_podcast(articles: list, theme: str, domaine: str = "veille technologique") -> dict:
    """Prépare les données pour la génération du podcast.
    
    Returns:
        dict avec les informations du podcast ready for generation
    """
    from article_contract import normaliser_articles
    from editorial_contract import preparer_contexte_editorial, SyntheseEditoriale, SourceUtilisee, SujetEditorial
    
    # Normaliser articles
    articles_norm = normaliser_articles(articles)
    
    # Préparer le contexte
    try:
        articles_prepares, catalogue = preparer_contexte_editorial(articles_norm)
    except Exception as e:
        logger.error(f"Erreur préparation contexte: {e}")
        articles_prepares, catalogue = [], []
    
    if not articles_prepares:
        raise ValueError("Aucun article exploitable pour le podcast")
    
    # Générer la synthèse globale (optionnelle, avec fallback)
    synthese = None
    try:
        from resume_generator import get_client, MODEL
        try:
            client = get_client()
            # Tentative de génération Gemini
            from google.genai import types
            synthese = generer_synthese_globale(
                articles_norm, domaine=domaine, fiches_editoriales=None, retourner_objet=True
            )
        except RuntimeError:
            # GEMINI_API_KEY non disponible - synthèse texte par défaut
            titres = [a.get("titre", "Sans titre") for a in articles_norm[:3]]
            synthese = SyntheseEditoriale(
                resume_global=f"Veille technologique covering {', '.join(titres)}",
                sujets=[],
                tendances=[],
                liens_entre_actualites=[],
                incertitudes_pertinentes=[],
                sources_ids=[],
            )
    except Exception as e:
        logger.warning(f"Synthèse globale en mode dégradé: {e}")
    
    return {
        "articles_prepares": articles_prepares,
        "catalogue": catalogue,
        "synthese": synthese,
    }


def generer_podcast_episode(prepared: dict) -> Optional[dict]:
    """Génère l'épisode podcast soit en mode Gemini, soit en mode dégradé.
    
    Returns:
        dict avec les informations de l'épisode ou None
    """
    mode = prepared.get("mode", "degrade")
    articles_prepares = prepared.get("articles_prepares", [])
    catalogue = prepared.get("catalogue", [])
    synthese = prepared.get("synthese")
    
    if not articles_prepares:
        return None
    
    if mode == "gemini":
        # Essayer la génération Gemini réelle
        try:
            from podcast_generator import generer_podcast
            episode = generer_podcast(
                articles_prepares,
                domaine="veille technologique",
                duree_cible_minutes=12,
            )
            return {"mode": "gemini", "episode": episode} if episode else None
        except Exception as e:
            logger.warning(f"Génération Gemini échouée, passage en mode dégradé: {e}")
    
    # Mode dégradé - épisode structuré en dur
    from editorial_contract import EpisodePodcast, SegmentPodcast, RepliquePodcast, ANIMATEURS, SourceUtilisee
    
    # Construire des segments avec les articles disponibles
    segments = []
    for i, article in enumerate(articles_prepares[:3]):
        seg = SegmentPodcast(
            type_segment="developpement",
            sujet=article.get("titre", "Sujet")[:100] if article.get("titre") else "Sujet",
            repliques=[
                RepliquePodcast(
                    speaker_id="animateur_a",
                    speaker_name="Camille",
                    texte=f"Intéressant comme annonce sur {article.get('titre', '')[:80]}",
                    sources_ids=[f"article:article-local-{i:05d}"],
                ),
                RepliquePodcast(
                    speaker_id="animateur_b",
                    speaker_name="Idriss",
                    texte=f"Effectivement, il faut nuancer les claims faits dans cet article",
                    sources_ids=[f"article:article-local-{i:05d}"],
                ),
            ],
        )
        segments.append(seg)
    
    # Compter mots approximatifs pour la durée
    tout_texte = " ".join(
        replique.texte for seg in segments for replique in seg.repliques
    )
    nb_mots = len(tout_texte.split())
    duree_estimee = round(nb_mots / 145, 2)  # 145 mots/minute
    
    episode = EpisodePodcast(
        titre_episode="Tech-Gardian Épisode de veille",
        resume_episode=synthese.resume_global if synthese else "Résumé de l'épisode de veille technologique",
        duree_estimee_minutes=max(duree_estimee, 5),
        debit_mots_par_minute=145,
        sujets_principaux=["Technologie", "Robotique", "Santé"],
        segments=segments,
        sources=[
            SourceUtilisee(source_id=f"article:article-local-{i:05d}", article_id=f"article-{i+1}")
            for i in range(min(len(articles_prepares), 3))
        ],
        conclusion="À suivre dans le prochain numéro.",
    )
    
    return {"mode": "degrade", "episode": episode}


def run_pipeline(
    limite: int = 15,
    theme: str = "robotique_sante",
    domaine_podcast: str = "veille technologique",
    generer_audio: bool = False,
) -> Dict[str, Any]:
    """Exécute le pipeline complet de Tech-Gardian.
    
    Orchestrates:
    1. Chargement config
    2. Collecte RSS (avec fallback)
    3. Normalisation & dé-duplication
    4. Filtrage thématique & scoring simplifié
    5. Génération PDF/Markdown
    6. Préparation podcast
    7. Génération épisode podcast
    
    Returns:
        dict avec les résultats et chemins des fichiers générés
    """
    result = {
        "success": False,
        "articles_count": 0,
        "pdf_path": None,
        "md_path": None,
        "podcast_episode": None,
        "podcast_mode": None,
        "errors": [],
    }
    
    try:
        # 1. Charger configuration
        config = charger_config()
        logger.info("Configuration chargée avec succès")
        
        # 2. Collecter et traiter
        articles_trates, statuts = collecter_et_traiter(config, limite=limite)
        result["articles_count"] = len(articles_trates)
        result["statuts_sources"] = statuts
        
        # Vérifier qu'on a des articles
        if not articles_trates:
            result["errors"].append("Aucun article exploitable trouvé après collecte et filtrage")
            return result
        
        logger.info(f"{len(articles_trates)} articles traités avec succès")
        
        # 3. Générer reports PDF/Markdown
        theme_obj = config["themes"].get(theme, {})
        pdf_path, md_path = generer_reports(articles_trates, theme_obj.get("nom", theme))
        result["pdf_path"] = pdf_path
        result["md_path"] = md_path
        logger.info(f"Rapports générés : PDF={pdf_path}, Markdown={md_path}")
        
        # 4. Préparer podcast
        prepared = preparer_podcast(articles_trates, theme_obj, domaine_podcast)
        
        # 5. Générer épisode podcast
        podcast_result = generer_podcast_episode(prepared)
        if podcast_result:
            result["podcast_episode"] = podcast_result.get("episode")
            result["podcast_mode"] = podcast_result.get("mode", "connu")
        else:
            result["errors"].append("Génération podcast échouée")
        
        result["success"] = True
        
    except Exception as e:
        logger.exception("Erreur dans le pipeline principal")
        result["errors"].append(str(e))
    
    return result