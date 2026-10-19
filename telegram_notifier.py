"""Module de notifications Telegram pour Tech-Gardian.

Fournit la classe Notifier pour l'envoi de messages de progression dynamiques,
de documents, de fichiers audio et de récapitulatifs, avec gestion de la réutilisation
de file_id et résilience absolue (ne lève jamais d'exception non interceptée).
"""

from __future__ import annotations

import html
import logging
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Tuple
import requests

logger = logging.getLogger(__name__)


def masquer_token(token: Optional[str]) -> str:
    """Masque un token Telegram pour les journaux."""
    if not token or len(token) < 10:
        return "***"
    return f"{token[:4]}...{token[-4:]}"


def echapper_html(texte: str) -> str:
    """Échappe les balises HTML réservées."""
    return html.escape(str(texte or ""))


class Notifier:
    """Client de notification Telegram résilient."""

    def __init__(self, token: Optional[str], chat_id: Optional[str | int]):
        self.token = (token or "").strip()
        self.chat_id = str(chat_id).strip() if chat_id else ""
        self.derniere_edition: float = 0.0
        self.message_progression_id: Optional[int] = None
        self.api_url = f"https://api.telegram.org/bot{self.token}"
        self.dernier_code_erreur: Optional[int] = None
        self.derniere_description_erreur: str = ""

    @property
    def est_actif(self) -> bool:
        return bool(self.token)

    def _post(
        self,
        endpoint: str,
        data: Optional[dict] = None,
        files: Optional[dict] = None,
        max_tentatives: int = 2,
    ) -> Optional[dict]:
        """Appel POST vers l'API Telegram avec gestion des retries transitoires et du 429."""
        if not self.est_actif:
            return None
        url = f"{self.api_url}/{endpoint}"
        target_chat = (data or {}).get("chat_id") or self.chat_id

        for tentative in range(1, max_tentatives + 1):
            try:
                # Repositionner les flux de fichiers s'ils ont déjà été lus
                if files:
                    for nom_champ, info_fichier in files.items():
                        flux = info_fichier[1] if isinstance(info_fichier, tuple) and len(info_fichier) > 1 else info_fichier
                        if hasattr(flux, "seek") and callable(flux.seek):
                            try:
                                flux.seek(0)
                            except Exception:
                                pass

                resp = requests.post(url, data=data, files=files, timeout=30)
                self.dernier_code_erreur = resp.status_code
                self.derniere_description_erreur = resp.text if not resp.ok else ""

                # Gestion du rate limit Telegram 429 (Too Many Requests)
                if resp.status_code == 429:
                    retry_after = 3.0
                    try:
                        retry_after = float(resp.json().get("parameters", {}).get("retry_after", 3.0))
                    except Exception:
                        pass
                    retry_after = min(10.0, max(1.0, retry_after))
                    logger.warning(
                        f"Telegram 429: attente de {retry_after}s avant nouvelle tentative..."
                    )
                    time.sleep(retry_after)
                    if tentative < max_tentatives:
                        continue
                    return None

                # Erreurs transitoires Telegram (500, 502, 503, 504)
                if resp.status_code in (500, 502, 503, 504) and tentative < max_tentatives:
                    logger.warning(
                        f"Erreur transitoire Telegram (HTTP {resp.status_code}) tentative {tentative}/{max_tentatives} pour chat {target_chat}."
                    )
                    time.sleep(1.0)
                    continue

                if not resp.ok:
                    logger.warning(
                        f"Erreur Telegram {endpoint} (HTTP {resp.status_code}) pour chat {target_chat}: {resp.text}"
                    )
                    return resp.json() if resp.text.startswith("{") else None

                return resp.json()

            except requests.exceptions.RequestException as e:
                self.dernier_code_erreur = None
                self.derniere_description_erreur = str(e)
                logger.warning(
                    f"Exception réseau Telegram ({endpoint}, tentative {tentative}/{max_tentatives}) : {e}"
                )
                if tentative < max_tentatives:
                    time.sleep(1.0)
                    continue
                return None
            except Exception as e:
                self.dernier_code_erreur = None
                self.derniere_description_erreur = str(e)
                logger.warning(f"Exception réseau Telegram ({endpoint}, token {masquer_token(self.token)}) : {e}")
                return None

        return None

    def send(self, text: str, parse_mode: str = "HTML", chat_id: Optional[str | int] = None) -> Optional[int]:
        """Envoie un message texte simple (tronqué à 4096 car.)."""
        target_chat = str(chat_id).strip() if chat_id else self.chat_id
        if not target_chat:
            return None

        # Tronquer à 4000 caractères pour laisser de la marge
        text_tronque = text[:4000]
        data = {
            "chat_id": target_chat,
            "text": text_tronque,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        res = self._post("sendMessage", data=data)
        if res and res.get("ok"):
            return res.get("result", {}).get("message_id")
        return None

    def edit(self, message_id: int, text: str, parse_mode: str = "HTML", chat_id: Optional[str | int] = None) -> bool:
        """Modifie un message existant avec limitation à 1 édition par seconde."""
        target_chat = str(chat_id).strip() if chat_id else self.chat_id
        if not target_chat or not message_id:
            return False

        # Contrôle du débit d'édition : max 1 par seconde
        temps_ecoule = time.time() - self.derniere_edition
        if temps_ecoule < 1.0:
            time.sleep(1.0 - temps_ecoule)

        text_tronque = text[:4000]
        data = {
            "chat_id": target_chat,
            "message_id": message_id,
            "text": text_tronque,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        res = self._post("editMessageText", data=data)
        self.derniere_edition = time.time()

        if res and res.get("ok"):
            return True
        return False

    def mettre_a_jour_progression(self, text: str) -> None:
        """Met à jour le message unique de progression, ou en envoie un nouveau si échec."""
        if not self.est_actif:
            return

        if self.message_progression_id:
            succes = self.edit(self.message_progression_id, text)
            if not succes:
                # Si l'édition a échoué (ex: message supprimé), on renvoie un nouveau message
                nouveau_id = self.send(text)
                if nouveau_id:
                    self.message_progression_id = nouveau_id
        else:
            self.message_progression_id = self.send(text)

    def send_document(
        self,
        fichier_ou_id: Path | str,
        caption: str = "",
        chat_id: Optional[str | int] = None,
    ) -> Optional[str]:
        """Envoie un document (fichier local ou file_id). Renvoie le file_id pour réutilisation."""
        target_chat = str(chat_id).strip() if chat_id else self.chat_id
        if not target_chat:
            return None

        data = {
            "chat_id": target_chat,
            "caption": caption[:1024],
            "parse_mode": "HTML",
        }

        # Si c'est déjà un file_id (chaîne qui n'est pas un chemin de fichier existant)
        if isinstance(fichier_ou_id, str) and not Path(fichier_ou_id).is_file():
            data["document"] = fichier_ou_id
            res = self._post("sendDocument", data=data)
            if res and res.get("ok"):
                return res.get("result", {}).get("document", {}).get("file_id")
            return None

        # C'est un chemin de fichier local
        chemin = Path(fichier_ou_id)
        if not chemin.is_file():
            logger.warning(f"Fichier inexistant : {chemin}")
            return None

        # Limite Telegram 50 Mo
        if chemin.stat().st_size > 50 * 1024 * 1024:
            logger.warning(f"Fichier trop lourd pour Telegram (> 50 Mo) : {chemin}")
            return None

        try:
            with open(chemin, "rb") as f:
                files = {"document": (chemin.name, f)}
                res = self._post("sendDocument", data=data, files=files)
                if res and res.get("ok"):
                    return res.get("result", {}).get("document", {}).get("file_id")
        except Exception as e:
            logger.warning(f"Erreur lecture fichier {chemin} : {e}")

        return None

    def send_audio(
        self,
        fichier_ou_id: Path | str,
        caption: str = "",
        title: str = "Podcast Robotique & Santé",
        performer: str = "Camille & Idriss",
        chat_id: Optional[str | int] = None,
    ) -> Optional[str]:
        """Envoie un fichier audio mp3. Renvoie le file_id pour réutilisation."""
        target_chat = str(chat_id).strip() if chat_id else self.chat_id
        if not target_chat:
            return None

        data = {
            "chat_id": target_chat,
            "caption": caption[:1024],
            "title": title[:100],
            "performer": performer[:100],
            "parse_mode": "HTML",
        }

        if isinstance(fichier_ou_id, str) and not Path(fichier_ou_id).is_file():
            data["audio"] = fichier_ou_id
            res = self._post("sendAudio", data=data)
            if res and res.get("ok"):
                return res.get("result", {}).get("audio", {}).get("file_id")
            return None

        chemin = Path(fichier_ou_id)
        if not chemin.is_file():
            return None

        try:
            with open(chemin, "rb") as f:
                files = {"audio": (chemin.name, f)}
                res = self._post("sendAudio", data=data, files=files)
                if res and res.get("ok"):
                    return res.get("result", {}).get("audio", {}).get("file_id")
        except Exception as e:
            logger.warning(f"Erreur envoi audio {chemin} : {e}")

        return None

    def envoyer_recapitulatif(
        self,
        nb_articles: int,
        top_articles: List[dict],
        sources_inactives: List[str],
        duree_secondes: float,
        ia_active: bool = True,
        chat_id: Optional[str | int] = None,
    ) -> None:
        """Envoie le message récapitulatif complet de fin de traitement."""
        server_url = os.getenv("GITHUB_SERVER_URL", "https://github.com")
        repo = os.getenv("GITHUB_REPOSITORY", "Flex1-tech/Tech-Gardian")
        run_id = os.getenv("GITHUB_RUN_ID")
        lien_run = f"{server_url}/{repo}/actions/runs/{run_id}" if run_id else None

        lignes = [
            "📊 <b>Synthèse de veille : Robotique appliquée à la santé</b>\n",
            f"• <b>Articles retenus :</b> {nb_articles}",
            f"• <b>Durée du traitement :</b> {round(duree_secondes, 1)}s",
            f"• <b>Résumés IA :</b> {'✅ Générés (Gemini)' if ia_active else '⚠️ Indisponibles pour le moment (résumés RSS d origine)'}",
        ]

        if top_articles:
            lignes.append("\n🏆 <b>Top 3 des innovations :</b>")
            for i, art in enumerate(top_articles[:3], start=1):
                titre = echapper_html(art.get("titre") or "Sans titre")
                score = art.get("score") or 0
                url = art.get("url")
                if url:
                    lignes.append(f"{i}. <a href=\"{url}\">{titre}</a> (Score : {score})")
                else:
                    lignes.append(f"{i}. {titre} (Score : {score})")

        if sources_inactives:
            inactives_txt = echapper_html(", ".join(sources_inactives[:5]))
            plus = f" (+{len(sources_inactives) - 5})" if len(sources_inactives) > 5 else ""
            lignes.append(f"\n⚠️ <b>Sources inactives ou en erreur ({len(sources_inactives)}) :</b> {inactives_txt}{plus}")

        if lien_run:
            lignes.append(f"\n🔗 <a href=\"{lien_run}\">Détails de l exécution GitHub Actions</a>")

        self.send("\n".join(lignes), chat_id=chat_id)

    def notifier_erreur(self, etape: str, cause: str, chat_id: Optional[str | int] = None) -> None:
        """Notifie d'une erreur lors du traitement."""
        server_url = os.getenv("GITHUB_SERVER_URL", "https://github.com")
        repo = os.getenv("GITHUB_REPOSITORY", "Flex1-tech/Tech-Gardian")
        run_id = os.getenv("GITHUB_RUN_ID")
        lien_run = f"{server_url}/{repo}/actions/runs/{run_id}" if run_id else None

        lignes = [
            "❌ <b>Échec lors de la veille robotique & santé</b>\n",
            f"• <b>Étape :</b> {echapper_html(etape)}",
            f"• <b>Cause :</b> <code>{echapper_html(cause[:200])}</code>",
        ]
        if lien_run:
            lignes.append(f"• <b>Logs CI :</b> <a href=\"{lien_run}\">Voir l exécution</a>")

        self.send("\n".join(lignes), chat_id=chat_id)


def formater_message_progression(
    etape_courante: str,
    details: Optional[dict] = None,
) -> str:
    """Génère le texte du message de progression à 7 étapes."""
    details = details or {}

    # États possibles des 7 étapes
    # 1. Configuration
    # 2. Collecte RSS
    # 3. Filtrage et scoring
    # 4. Résumés Gemini
    # 5. Rapports PDF/Markdown
    # 6. Podcast
    # 7. Envoi

    etapes_cles = [
        "config",
        "collecte",
        "scoring",
        "gemini",
        "rapports",
        "podcast",
        "envoi",
    ]

    statuts = {k: "⬜" for k in etapes_cles}
    labels = {
        "config": "Configuration",
        "collecte": "Collecte RSS",
        "scoring": "Filtrage et scoring",
        "gemini": "Résumés Gemini",
        "rapports": "Rapports PDF/Markdown",
        "podcast": "Podcast (script & audio)",
        "envoi": "Envoi des fichiers",
    }

    if etape_courante == "config":
        statuts["config"] = "🔄"
    elif etape_courante in ("collecte_debut", "collecte"):
        statuts["config"] = "✅"
        statuts["collecte"] = "🔄"
    elif etape_courante == "collecte_fin":
        statuts["config"] = "✅"
        actives = details.get("actives", 0)
        total = details.get("total", 0)
        arts = details.get("nb_articles", 0)
        labels["collecte"] = f"Collecte RSS ({actives}/{total} sources actives, {arts} articles)"
        statuts["collecte"] = "✅"
    elif etape_courante in ("scoring_debut", "scoring"):
        statuts["config"] = "✅"
        statuts["collecte"] = "✅"
        statuts["scoring"] = "🔄"
    elif etape_courante == "scoring_fin":
        statuts["config"] = "✅"
        statuts["collecte"] = "✅"
        nb_retenus = details.get("nb_retenus", 15)
        labels["scoring"] = f"Filtrage et scoring ({nb_retenus} retenus)"
        statuts["scoring"] = "✅"
    elif etape_courante in ("resumes_gemini_debut", "resumes_gemini"):
        statuts["config"] = "✅"
        statuts["collecte"] = "✅"
        statuts["scoring"] = "✅"
        lot = details.get("lot", "en cours")
        labels["gemini"] = f"Résumés Gemini ({lot})"
        statuts["gemini"] = "🔄"
    elif etape_courante in ("resumes_gemini_fin", "resumes_gemini_skip", "resumes_gemini_fallback"):
        statuts["config"] = "✅"
        statuts["collecte"] = "✅"
        statuts["scoring"] = "✅"
        labels["gemini"] = "Résumés IA (Gemini)" if etape_courante == "resumes_gemini_fin" else "Résumés RSS (IA indisponible)"
        statuts["gemini"] = "✅"
    elif etape_courante == "rapports_debut":
        statuts["config"] = "✅"
        statuts["collecte"] = "✅"
        statuts["scoring"] = "✅"
        statuts["gemini"] = "✅"
        statuts["rapports"] = "🔄"
    elif etape_courante == "rapports_fin":
        statuts["config"] = "✅"
        statuts["collecte"] = "✅"
        statuts["scoring"] = "✅"
        statuts["gemini"] = "✅"
        statuts["rapports"] = "✅"
    elif etape_courante == "podcast_debut":
        statuts["config"] = "✅"
        statuts["collecte"] = "✅"
        statuts["scoring"] = "✅"
        statuts["gemini"] = "✅"
        statuts["rapports"] = "✅"
        statuts["podcast"] = "🔄"
    elif etape_courante == "podcast_fin":
        statuts["config"] = "✅"
        statuts["collecte"] = "✅"
        statuts["scoring"] = "✅"
        statuts["gemini"] = "✅"
        statuts["rapports"] = "✅"
        statuts["podcast"] = "✅"
    elif etape_courante == "envoi_debut":
        for k in etapes_cles[:-1]:
            statuts[k] = "✅"
        statuts["envoi"] = "🔄"
    elif etape_courante == "termine":
        for k in etapes_cles:
            statuts[k] = "✅"

    lignes = [
        "⏳ <b>Veille robotique et santé en cours…</b>\n",
        f"{statuts['config']} {labels['config']}",
        f"{statuts['collecte']} {labels['collecte']}",
        f"{statuts['scoring']} {labels['scoring']}",
        f"{statuts['gemini']} {labels['gemini']}",
        f"{statuts['rapports']} {labels['rapports']}",
        f"{statuts['podcast']} {labels['podcast']}",
        f"{statuts['envoi']} {labels['envoi']}",
    ]

    return "\n".join(lignes)
