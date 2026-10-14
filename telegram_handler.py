"""Handler Telegram pour Tech-Gardian : messages, commandes et exécution locale."""

from __future__ import annotations

import html
import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# Chemin des artefacts générés
OUTPUT_DIR = Path("output")

# Source de vérité unique des commandes (utilisée par Python, worker.js et test_consistency.py)
COMMANDES = {
    "/start": "Accueil et présentation de Tech-Gardian",
    "/help": "Afficher les commandes disponibles",
    "/themes": "Thème surveillé : robotique appliquée à la santé",
    "/veille": "Générer et envoyer le rapport de veille (PDF + Markdown)",
    "/podcast": "Générer le podcast (script + audio) et envoyer les fichiers",
    "/planifier": "Calendrier automatique : lundi et jeudi à 08h00 (Bénin)",
    "/abonner": "Recevoir automatiquement les rapports du lundi et jeudi",
    "/desabonner": "Se désabonner des envois automatiques",
}


def echapper_html(texte: str) -> str:
    """Échappe les caractères réservés HTML pour l'API Telegram."""
    return html.escape(str(texte or ""))


def get_welcome_message() -> str:
    """Retourne le message d'accueil /start au format HTML."""
    return (
        "<b>Bienvenue sur Tech-Gardian</b> 🤖🏥\n\n"
        "Assistant de veille technologique spécialisé dans la <b>robotique appliquée à la santé</b>.\n\n"
        "Je surveille les avancées en chirurgie robotique, rééducation, prothèses intelligentes "
        "et robots de soins, puis je génère des synthèses PDF/Markdown et des podcasts à deux voix.\n\n"
        "Tapez /help pour afficher les commandes disponibles."
    )


def get_help_message() -> str:
    """Retourne le message d'aide /help au format HTML."""
    lignes = ["<b>Commandes disponibles sur Tech-Gardian :</b>\n"]
    for cmd, desc in COMMANDES.items():
        lignes.append(f"<code>{echapper_html(cmd)}</code> : {echapper_html(desc)}")

    lignes.append("\n<b>Paramètres optionnels :</b>")
    lignes.append("• <code>/veille [1-30]</code> : Nombre d'articles retenus (ex: <code>/veille 10</code>)")
    lignes.append("• <code>/podcast [3-20]</code> : Durée cible en minutes (ex: <code>/podcast 8</code>)")
    lignes.append("\n<i>Note relative à la vie privée : aucun profil personnel n'est collecté. Seul le chat_id est conservé pour les abonnements.</i>")
    return "\n".join(lignes)


def get_themes_message(config_path: str = "config.json") -> str:
    """Retourne la présentation détaillée du thème surveillé au format HTML."""
    try:
        with open(config_path, encoding="utf-8") as f:
            config = json.load(f)
        theme_sante = config.get("themes", {}).get("robotique_sante", {})
        nom = theme_sante.get("nom", "Robotique appliquée à la santé")
        desc = theme_sante.get("description", "")
        sites = [s.get("nom") for s in config.get("sites", []) if s.get("nom")]

        lignes = [
            f"🎯 <b>Thème principal :</b> {echapper_html(nom)}",
            f"<i>{echapper_html(desc)}</i>\n",
            f"<b>Sources surveillées ({len(sites)}) :</b>",
            f"{echapper_html(', '.join(sites[:8]))}...",
        ]
        return "\n".join(lignes)
    except Exception as e:
        logger.warning(f"Impossible de charger les thèmes : {e}")
        return "🎯 <b>Thème :</b> Robotique appliquée à la santé (chirurgie assistée, rééducation, cobots médicaux)."


def get_planifier_message() -> str:
    """Retourne le message informatif /planifier."""
    return (
        "📅 <b>Planification automatique :</b>\n\n"
        "Le rapport complet et le podcast sur la <b>robotique appliquée à la santé</b> sont générés "
        "chaque <b>lundi et jeudi à 08h00 (heure du Bénin, 07:00 UTC)</b>.\n\n"
        "Abonnez-vous avec <code>/abonner</code> pour les recevoir automatiquement dès leur parution. "
        "Vous pouvez aussi lancer <code>/veille</code> ou <code>/podcast</code> à tout moment."
    )


def _chemin_artefact(nom: str) -> Optional[Path]:
    """Retourne le chemin d'un artefact s'il existe."""
    p = OUTPUT_DIR / nom
    return p if p.exists() else None


def get_pdf_artefact() -> Optional[Path]:
    """Retourne le chemin du dernier rapport PDF s'il existe."""
    return _chemin_artefact("rapport.pdf")


def get_md_artefact() -> Optional[Path]:
    """Retourne le chemin du dernier rapport Markdown s'il existe."""
    return _chemin_artefact("rapport.md")


def get_podcast_script_artefact() -> Optional[Path]:
    """Retourne le script du podcast s'il existe."""
    p = OUTPUT_DIR / "podcast_script.json"
    if p.exists():
        return p
    if OUTPUT_DIR.exists():
        for item in OUTPUT_DIR.iterdir():
            if item.suffix in (".json", ".md", ".txt") and "podcast" in item.name.lower():
                return item
    return None


def get_podcast_audio_artefact() -> Optional[Path]:
    """Retourne le fichier audio du podcast s'il existe."""
    if OUTPUT_DIR.exists():
        for p in OUTPUT_DIR.iterdir():
            if p.suffix in (".mp3", ".wav", ".m4a"):
                return p
    return None


def executer_veille(config_path: str = "config.json", limite: int = 15) -> Dict[str, Any]:
    """Exécute la génération d'un rapport de veille complet."""
    from pipeline import run_pipeline

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    result = {"succes": False, "messages": [], "artefacts": {}}

    try:
        pipeline_result = run_pipeline(limite=limite, theme="robotique_sante")

        if pipeline_result.get("success") and pipeline_result.get("pdf_path"):
            pdf_path = pipeline_result["pdf_path"]
            md_path = pipeline_result["md_path"]
            nb_arts = pipeline_result.get("articles_count", 0)

            result["artefacts"]["pdf"] = pdf_path
            result["artefacts"]["markdown"] = md_path
            result["succes"] = True

            result["messages"].append(
                f"📯 Rapport de veille robotique et santé généré : <b>{nb_arts}</b> articles retenus"
            )
            result["messages"].append(f"📄 PDF : <code>{Path(pdf_path).name}</code>")
            result["messages"].append(f"🖋️ Markdown : <code>{Path(md_path).name}</code>")
        else:
            err = pipeline_result.get("errors", ["Aucun article retenu"])[0]
            result["messages"].append(f"⚠️ Génération limitée : {echapper_html(err)}")
            if pipeline_result.get("articles_count", 0) > 0:
                result["succes"] = True
                result["messages"].append(
                    f"✅ {pipeline_result['articles_count']} articles analysés"
                )

    except Exception as e:
        logger.exception("Erreur executer_veille")
        result["messages"].append(f"❌ Erreur lors de la génération : {echapper_html(str(e))}")

    return result


def executer_podcast(
    config_path: str = "config.json",
    limite: int = 15,
    duree_minutes: float = 12.0,
) -> Dict[str, Any]:
    """Exécute la génération complète du podcast en s'appuyant sur le pipeline réel."""
    from pipeline import run_pipeline

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    result = {"succes": False, "messages": [], "artefacts": {}}

    try:
        pipeline_result = run_pipeline(
            limite=limite,
            theme="robotique_sante",
            duree_podcast_minutes=duree_minutes,
        )

        ep = pipeline_result.get("podcast_episode")
        script_path = pipeline_result.get("podcast_script_path") or (OUTPUT_DIR / "podcast_script.json")

        if ep:
            result["succes"] = True
            result["podcast_mode"] = pipeline_result.get("podcast_mode")
            if Path(script_path).exists():
                result["artefacts"]["script"] = str(script_path)

            result["messages"].append(
                f"🎙️ <b>Podcast généré :</b> {echapper_html(ep.titre_episode)}"
            )
            result["messages"].append(
                f"⏱️ <b>Durée estimée :</b> {ep.duree_estimee_minutes} min"
            )
            nb_repliques = sum(len(seg.repliques) for seg in ep.segments)
            result["messages"].append(
                f"💬 <b>Échanges :</b> {nb_repliques} répliques (Camille & Idriss)"
            )
        else:
            err = pipeline_result.get("errors", ["Aucun épisode généré"])
            result["messages"].append(f"⚠️ Génération podcast : {echapper_html(str(err))}")

    except Exception as e:
        logger.exception("Erreur executer_podcast")
        result["messages"].append(f"❌ Erreur podcast : {echapper_html(str(e))}")

    return result