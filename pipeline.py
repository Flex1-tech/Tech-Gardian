"""Pipeline central de Tech-Gardian : orchestration bout-en-bout de la veille technologique."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from article_contract import normaliser_articles
from editorial_contract import (
    EpisodePodcast,
    RepliquePodcast,
    SegmentPodcast,
    SourceUtilisee,
    SyntheseEditoriale,
    preparer_contexte_editorial,
)
from pdf_generator import generer_markdown, generer_pdf
from processor import finaliser, traiter
from resume_generator import generer_resumes, generer_synthese_globale
from rss_collector import collecter, enrichir
from scoring import normaliser_texte
from language_validator import assainir_article_pour_rapport

logger = logging.getLogger(__name__)

OUTPUT_DIR = Path("output")


def charger_config(chemin: str = "config.json") -> dict:
    """Charge et valide la configuration du projet."""
    with open(chemin, encoding="utf-8") as f:
        config = json.load(f)

    if "themes" not in config or "sites" not in config:
        raise ValueError("Configuration invalide : thèmes ou sites manquant")

    return config


async def _collecter_sites(sites: list) -> Tuple[list, dict]:
    """Collecte asynchrone des flux RSS et enrichissement."""
    return await collecter(sites)


def collecter_et_traiter(
    config: dict,
    limite: int = 15,
    theme_cle: str = "robotique_sante",
    progress_callback: Optional[Callable[[str, dict], None]] = None,
) -> Tuple[list, dict]:
    """Collecte les flux RSS, filtre et score via processor."""
    sites_list = config.get("sites", [])
    theme = config.get("themes", {}).get(theme_cle, {})
    sites_dict = {s.get("id") or s.get("source_id"): s for s in sites_list}

    if progress_callback:
        progress_callback("collecte_debut", {"nb_sources": len(sites_list)})

    try:
        articles_bruts, statuts = asyncio.run(_collecter_sites(sites_list))
    except Exception as e:
        logger.warning(f"Collecte RSS partielle ou échouée : {e}")
        articles_bruts, statuts = [], {}

    nb_actives = sum(1 for s in statuts.values() if s.get("active"))
    if progress_callback:
        progress_callback("collecte_fin", {
            "nb_articles": len(articles_bruts),
            "actives": nb_actives,
            "total": len(sites_list),
        })

    # Filtrage & scoring via processor
    retenus = traiter(articles_bruts, theme, limite=limite)

    # Enrichissement asynchrone des liens et auteurs retenus
    try:
        retenus = asyncio.run(enrichir(retenus))
    except Exception as e:
        logger.warning(f"Enrichissement partiel : {e}")

    # Calcul du score final
    articles_finaux = finaliser(retenus, theme, sites_dict)
    articles_finaux.sort(key=lambda a: (a.get("score") or 0), reverse=True)

    if progress_callback:
        progress_callback("scoring_fin", {
            "nb_retenus": len(articles_finaux),
        })

    return articles_finaux, statuts


def generer_reports(
    articles: list,
    theme_nom: str,
    date_gen: Optional[datetime] = None,
    output_dir: Optional[Path | str] = None,
) -> Tuple[str, str]:
    """Génère les rapports PDF et Markdown dans le répertoire spécifié ou OUTPUT_DIR."""
    if date_gen is None:
        date_gen = datetime.now()

    dossier = Path(output_dir) if output_dir else OUTPUT_DIR
    dossier.mkdir(parents=True, exist_ok=True)
    pdf_path = dossier / "rapport.pdf"
    md_path = dossier / "rapport.md"

    generer_pdf(articles, theme_nom, pdf_path, date_gen)
    generer_markdown(articles, theme_nom, md_path, date_gen)

    return str(pdf_path), str(md_path)


def preparer_podcast(
    articles: list,
    theme: dict | str,
    domaine: str = "robotique appliquée à la santé",
    fiches_editoriales: Optional[dict] = None,
) -> dict:
    """Prépare les données pour la génération du podcast."""
    articles_norm = normaliser_articles(articles)
    if not articles_norm:
        raise ValueError("Aucun article exploitable pour le podcast")

    articles_prepares, catalogue = preparer_contexte_editorial(articles_norm, fiches_editoriales)
    if not articles_prepares:
        raise ValueError("Aucun article exploitable pour le podcast")

    from ai_fallback import est_ia_disponible

    api_key_presente = est_ia_disponible()
    mode = "gemini" if api_key_presente else "degrade"

    synthese = None
    if api_key_presente:
        try:
            synthese = generer_synthese_globale(
                articles_norm,
                domaine=domaine,
                fiches_editoriales=fiches_editoriales,
                retourner_objet=True,
            )
        except Exception as e:
            logger.warning(f"Synthèse globale Gemini échouée, repli dégradé : {e}")
            mode = "degrade"

    if synthese is None:
        titres = [a.get("titre", "Sans titre") for a in articles_prepares[:3]]
        resume_fallback = f"Veille sur la robotique appliquée à la santé couvrant : {', '.join(titres)}."
        sources_ids = [cat.source_id for cat in catalogue[:3]]
        synthese = SyntheseEditoriale(
            resume_global=resume_fallback,
            sujets=[],
            tendances=[],
            liens_entre_actualites=[],
            incertitudes_pertinentes=[],
            sources_ids=sources_ids,
        )

    return {
        "mode": mode,
        "articles_prepares": articles_prepares,
        "catalogue": catalogue,
        "synthese": synthese,
        "fiches_editoriales": fiches_editoriales,
        "domaine": domaine,
    }


def generer_podcast_episode(prepared: dict, duree_cible_minutes: float = 3.0) -> Optional[dict]:
    """Génère l'épisode podcast soit en mode Gemini, soit en mode dégradé."""
    mode = prepared.get("mode", "degrade")
    articles_prepares = prepared.get("articles_prepares", [])
    catalogue = prepared.get("catalogue", [])
    synthese = prepared.get("synthese")
    fiches_editoriales = prepared.get("fiches_editoriales")
    domaine = prepared.get("domaine", "robotique appliquée à la santé")

    if not articles_prepares:
        return None

    if mode == "gemini":
        try:
            from podcast_generator import generer_podcast
            episode = generer_podcast(
                articles_prepares,
                fiches_editoriales=fiches_editoriales,
                domaine=domaine,
                duree_cible_minutes=duree_cible_minutes,
            )
            if episode:
                return {"mode": "gemini", "episode": episode}
        except Exception as e:
            logger.warning(f"Génération Gemini échouée, passage en mode dégradé : {e}")

    # Mode dégradé garanti conforme au contrat éditorial (sans phrases répétitives)
    segments = []
    nb_arts = len(articles_prepares)
    max_arts = min(nb_arts, 5)

    for i in range(max_arts):
        pos = i + 1
        source_id = f"article:article-local-{pos:05d}"
        art = assainir_article_pour_rapport(articles_prepares[i])
        titre = art.get("titre") or "Sujet"
        resume = art.get("resume") or "Avancée technologique dans le secteur de la santé."
        points = art.get("points_cles") or []
        chiffres = art.get("chiffres_importants") or []
        limites = art.get("limites") or ""
        source_nom = art.get("source") or "la source"

        # Varier les formulations d'accroche de Camille selon l'index
        if i == 0:
            phrase_camille = f"Bonjour à tous et bienvenue dans Tech-Gardian. Nous ouvrons ce point de veille avec une avancée notable : {titre}. {resume[:180]}."
        elif i == 1:
            phrase_camille = f"Poursuivons notre tour d'horizon avec une seconde actualité majeure : {titre}. Selon {source_nom}, {resume[:180]}."
        elif i == 2:
            phrase_camille = f"Autre développement technologique marquant : {titre}. {resume[:180]}."
        else:
            phrase_camille = f"Regardons également les travaux rapportés sur : {titre}. {resume[:180]}."

        # Construire une analyse technique ciblée pour Idriss basée sur les faits réels
        if chiffres:
            chiffres_str = ", ".join(chiffres[:3])
            phrase_idriss = f"Sur le volet technique, les indicateurs chiffrés sont particulièrement instructifs : {chiffres_str}. L'enjeu d'ingénierie réside maintenant dans la reproductibilité et l'intégration opérationnelle."
        elif points:
            point_cle = points[0]
            phrase_idriss = f"L'élément d'ingénierie le plus significatif ici concerne {point_cle}. Ce type de dispositif montre la maturation des architectures robotiques actuelles."
        elif limites and "insuffisante" not in limites.lower():
            phrase_idriss = f"D'un point de vue architectural, il convient de souligner : {limites}. Les validations en conditions réelles permettront de confirmer cette trajectoire."
        else:
            phrase_idriss = f"D'un point de vue technologique, cette démarche illustre bien l'essor des systèmes intelligents appliqués aux soins, avec un focus fort sur la précision du geste et la sécurité."

        seg = SegmentPodcast(
            type_segment="introduction" if i == 0 else "developpement",
            sujet=titre[:100],
            sources_ids=[source_id],
            repliques=[
                RepliquePodcast(
                    speaker_id="animateur_a",
                    speaker_name="Camille",
                    texte=phrase_camille,
                    sources_ids=[source_id],
                ),
                RepliquePodcast(
                    speaker_id="animateur_b",
                    speaker_name="Idriss",
                    texte=phrase_idriss,
                    sources_ids=[source_id],
                ),
            ],
        )
        segments.append(seg)

    # Récupérer les sources depuis le catalogue canonique
    sources_utilisees_ids = {s_id for seg in segments for s_id in seg.sources_ids}
    sources_episode = [s for s in catalogue if s.source_id in sources_utilisees_ids]
    if not sources_episode and catalogue:
        sources_episode = catalogue[:max_arts]

    tout_texte = " ".join(
        replique.texte for seg in segments for replique in seg.repliques
    )
    nb_mots = len(tout_texte.split())
    duree_estimee = round(nb_mots / 145, 2)

    episode = EpisodePodcast(
        titre_episode="Tech-Gardian : Robotique appliquée à la santé",
        sous_titre="Revue des innovations et avancées cliniques",
        resume_episode=synthese.resume_global if synthese else "Synthèse des innovations récentes en robotique médicale.",
        duree_estimee_minutes=max(duree_estimee, 0.5),
        debit_mots_par_minute=145,
        sujets_principaux=["Robotique médicale", "Santé", "Chirurgie de précision"],
        segments=segments,
        sources=sources_episode,
        conclusion="Merci de nous avoir suivis, et à très bientôt pour notre prochain rendez-vous de veille technologique.",
    )

    return {"mode": "degrade", "episode": episode}


def sauvegarder_podcast_script(
    episode: EpisodePodcast,
    chemin: Optional[Path | str] = None,
    output_dir: Optional[Path | str] = None,
) -> Path:
    """Exporte l'épisode au format JSON exploitable pour la synthèse vocale."""
    if chemin is None:
        dossier = Path(output_dir) if output_dir else OUTPUT_DIR
        chemin = dossier / "podcast_script.json"
    chemin = Path(chemin)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    donnees = {
        "titre_episode": episode.titre_episode,
        "sous_titre": episode.sous_titre,
        "resume_episode": episode.resume_episode,
        "duree_estimee_minutes": episode.duree_estimee_minutes,
        "debit_mots_par_minute": episode.debit_mots_par_minute,
        "sujets_principaux": episode.sujets_principaux,
        "conclusion": episode.conclusion,
        "sources": [s.model_dump() for s in episode.sources],
        "segments": [
            {
                "type_segment": seg.type_segment,
                "sujet": seg.sujet,
                "sources_ids": seg.sources_ids,
                "repliques": [
                    {
                        "speaker_id": r.speaker_id,
                        "speaker_name": r.speaker_name,
                        "texte": r.texte,
                        "sources_ids": r.sources_ids,
                    }
                    for r in seg.repliques
                ],
            }
            for seg in episode.segments
        ],
    }
    with open(chemin, "w", encoding="utf-8") as f:
        json.dump(donnees, f, ensure_ascii=False, indent=2)
    return chemin


def run_pipeline(
    limite: int = 15,
    theme: str = "robotique_sante",
    domaine_podcast: str = "robotique appliquée à la santé",
    generer_audio: bool = False,
    progress_callback: Optional[Callable[[str, dict], None]] = None,
    duree_podcast_minutes: float = 3.0,
    generer_podcast: bool = True,
    generer_rapport: bool = True,
    output_dir: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Exécute le pipeline de Tech-Gardian avec sauvegarde des métadonnées."""
    dossier_sortie = Path(output_dir) if output_dir else OUTPUT_DIR
    dossier_sortie.mkdir(parents=True, exist_ok=True)
    result = {
        "success": False,
        "articles_count": 0,
        "articles": [],
        "statuts_sources": {},
        "pdf_path": None,
        "md_path": None,
        "podcast_episode": None,
        "podcast_script_path": None,
        "podcast_audio_path": None,
        "podcast_mode": None,
        "ia_resumes_disponibles": False,
        "meta_path": None,
        "errors": [],
    }

    try:
        config = charger_config()
        if progress_callback:
            progress_callback("config_ok", {})

        articles_trates, statuts = collecter_et_traiter(
            config,
            limite=limite,
            theme_cle=theme,
            progress_callback=progress_callback,
        )
        result["articles_count"] = len(articles_trates)
        result["articles"] = articles_trates
        result["statuts_sources"] = statuts

        if not articles_trates:
            result["errors"].append("Aucun article exploitable trouvé après collecte et filtrage")
            return result

        # Écriture de resultats_veille.json
        res_veille_path = dossier_sortie / "resultats_veille.json"
        with open(res_veille_path, "w", encoding="utf-8") as f:
            json.dump({
                "date_execution": datetime.now(timezone.utc).isoformat(),
                "statuts_sources": statuts,
                "articles": articles_trates,
            }, f, ensure_ascii=False, indent=2, default=str)

        # Génération des résumés Gemini avec repli gracieux
        fiches_editoriales = {}
        from ai_fallback import est_ia_disponible

        if est_ia_disponible():
            try:
                if progress_callback:
                    progress_callback("resumes_gemini_debut", {"nb_articles": len(articles_trates)})
                arts_resumes, fiches = generer_resumes(articles_trates, taille_lot=5)
                articles_pour_rapport = arts_resumes
                fiches_editoriales = fiches
                result["ia_resumes_disponibles"] = True
                if progress_callback:
                    progress_callback("resumes_gemini_fin", {})
            except Exception as e:
                logger.warning(f"Résumés Gemini échoués, repli résumés sécurisés français : {e}")
                result["ia_resumes_disponibles"] = False
                articles_pour_rapport = [assainir_article_pour_rapport(a) for a in articles_trates]
                if progress_callback:
                    progress_callback("resumes_gemini_fallback", {"erreur": str(e)})
        else:
            articles_pour_rapport = [assainir_article_pour_rapport(a) for a in articles_trates]
            if progress_callback:
                progress_callback("resumes_gemini_skip", {})

        # Assainissement défensif global pour garantir un contenu 100% français
        articles_pour_rapport = [assainir_article_pour_rapport(a) for a in articles_pour_rapport]

        theme_obj = config["themes"].get(theme, {})
        theme_nom = theme_obj.get("nom", "Robotique appliquée à la santé")

        # Génération des rapports PDF & Markdown
        if generer_rapport:
            if progress_callback:
                progress_callback("rapports_debut", {})
            pdf_path, md_path = generer_reports(articles_pour_rapport, theme_nom, output_dir=dossier_sortie)
            result["pdf_path"] = pdf_path
            result["md_path"] = md_path
            if progress_callback:
                progress_callback("rapports_fin", {"pdf": pdf_path, "md": md_path})

        # Préparation & génération du podcast
        if generer_podcast:
            if progress_callback:
                progress_callback("podcast_debut", {})
            try:
                prepared = preparer_podcast(
                    articles_pour_rapport,
                    theme=theme_obj,
                    domaine=domaine_podcast,
                    fiches_editoriales=fiches_editoriales,
                )
                podcast_res = generer_podcast_episode(prepared, duree_cible_minutes=duree_podcast_minutes)
                if podcast_res and podcast_res.get("episode"):
                    ep = podcast_res["episode"]
                    result["podcast_episode"] = ep
                    result["podcast_mode"] = podcast_res.get("mode")
                    script_path = sauvegarder_podcast_script(ep, output_dir=dossier_sortie)
                    result["podcast_script_path"] = str(script_path)

                    if generer_audio:
                        try:
                            from podcast_generator import generer_audio_podcast
                            audio_path = generer_audio_podcast(ep, dossier_sortie / "podcast.mp3")
                            result["podcast_audio_path"] = str(audio_path)
                        except Exception as err_audio:
                            logger.warning(f"Audio Kokoro-82M indisponible : {err_audio}")
                            result["errors"].append(f"Audio Kokoro-82M : {err_audio}")
                else:
                    result["errors"].append("Génération de l'épisode podcast retournée vide")
            except Exception as e:
                logger.warning(f"Podcast non généré : {e}")
                result["errors"].append(f"Podcast : {e}")

            if progress_callback:
                progress_callback("podcast_fin", {
                    "script": result["podcast_script_path"],
                    "audio": result["podcast_audio_path"],
                    "mode": result["podcast_mode"],
                })

        # Sauvegarde de meta.json
        meta_path = dossier_sortie / "meta.json"
        now_utc = datetime.now(timezone.utc)
        meta_data = {
            "schema_version": "2.0-fr",
            "generated_at": now_utc.isoformat(),
            "timestamp": now_utc.timestamp(),
            "articles_count": len(articles_trates),
            "sources_actives": sum(1 for s in statuts.values() if s.get("active")),
            "sources_total": len(statuts),
            "ia_resumes_disponibles": result["ia_resumes_disponibles"],
        }
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta_data, f, ensure_ascii=False, indent=2)
        result["meta_path"] = str(meta_path)

        result["success"] = True

    except Exception as e:
        logger.exception("Erreur pipeline")
        result["errors"].append(str(e))

    return result