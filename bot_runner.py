"""Point d'entrée unique pour la CI et l'exécution locale de Tech-Gardian.

Orchestre :
- L'analyse des arguments CLI (argparse)
- La vérification du cache de moins de 6 heures
- L'exécution du pipeline avec callbacks de progression en direct
- La gestion des quotas Gemini et repli gracieux
- La synthèse audio optionnelle (edge-tts)
- L'envoi multi-destinataires (demandeur, file d'attente KV, abonnés KV)
- Le déblocage de la file globale Cloudflare KV
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sys
import time
from typing import Any, Dict, List, Optional, Set

from dotenv import load_dotenv
import requests

from pipeline import run_pipeline
from telegram_notifier import Notifier, echapper_html, formater_message_progression

load_dotenv()

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("bot_runner")

OUTPUT_DIR = Path("output")


# ==============================================================================
# GESTION CLOUDFLARE KV (ABONNÉS, VERROU, FILE DE DEMANDES ROBUSTE)
# ==============================================================================

# TTL du verrou running : 22 min (> durée max job GitHub Actions)
RUNNING_TTL_SEC = 1320
# TTL d'une entrée de file d'attente : 2 heures
QUEUE_TTL_SEC = 7200
# Nombre maximum de tentatives par demande
MAX_TENTATIVES = 2
# URL de déclenchement GitHub Actions
GITHUB_API_URL = "https://api.github.com"


class CloudflareKV:
    """Gestionnaire de persistance KV via l'API REST Cloudflare.

    Schéma des clés utilisées :
      sub:<chat_id>            → abonné JSON
      cd:<chat_id>:<commande>  → cooldown (timestamp d'expiration)
      running                  → JSON {queue_id, ts} du job actif (TTL 22 min)
      queue:<uuid>             → demande JSON {id, chat_id, commande, limite, duree, ts, tentatives}
      queue_index              → tableau JSON FIFO des UUIDs en attente
    """

    def __init__(self):
        self.account_id = os.getenv("CF_ACCOUNT_ID")
        self.namespace_id = os.getenv("CF_KV_NAMESPACE_ID")
        self.api_token = os.getenv("CF_API_TOKEN")
        self.github_token = os.getenv("GITHUB_TOKEN")
        self.github_repository = os.getenv("GITHUB_REPOSITORY", "Flex1-tech/Tech-Gardian")

    @property
    def est_configure(self) -> bool:
        return bool(self.account_id and self.namespace_id and self.api_token)

    @property
    def base_url(self) -> str:
        return (
            f"https://api.cloudflare.com/client/v4/accounts/{self.account_id}"
            f"/storage/kv/namespaces/{self.namespace_id}"
        )

    @property
    def headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
        }

    def lire_cle(self, cle: str) -> Optional[str]:
        """Lit la valeur d'une clé dans KV."""
        if not self.est_configure:
            return None
        try:
            r = requests.get(f"{self.base_url}/values/{cle}", headers=self.headers, timeout=10)
            if r.status_code == 200:
                return r.text
        except Exception as e:
            logger.warning(f"KV lire_cle({cle}) échoué : {e}")
        return None

    def ecrire_cle(self, cle: str, valeur: str, ttl_secondes: Optional[int] = None) -> bool:
        """Écrit une clé dans KV avec TTL optionnel."""
        if not self.est_configure:
            return False
        try:
            url = f"{self.base_url}/values/{cle}"
            params = {"expiration_ttl": ttl_secondes} if ttl_secondes else None
            r = requests.put(url, headers=self.headers, data=valeur.encode("utf-8"), params=params, timeout=10)
            return r.status_code == 200
        except Exception as e:
            logger.warning(f"KV ecrire_cle({cle}) échoué : {e}")
            return False

    def supprimer_cle(self, cle: str) -> bool:
        """Supprime une clé de KV."""
        if not self.est_configure:
            return False
        try:
            r = requests.delete(f"{self.base_url}/values/{cle}", headers=self.headers, timeout=10)
            return r.status_code in (200, 404)
        except Exception as e:
            logger.warning(f"KV supprimer_cle({cle}) échoué : {e}")
            return False

    def lister_abonnes(self) -> List[str]:
        """Récupère la liste de tous les chat_ids abonnés (clés sub:<chat_id>)."""
        if not self.est_configure:
            return []
        abonnes = []
        try:
            url = f"{self.base_url}/keys"
            cursor = ""
            while True:
                params = {"limit": 1000}
                if cursor:
                    params["cursor"] = cursor
                r = requests.get(url, headers=self.headers, params=params, timeout=10)
                if r.status_code != 200:
                    break
                data = r.json()
                keys = data.get("result", [])
                for k in keys:
                    nom = k.get("name", "")
                    if nom.startswith("sub:"):
                        abonnes.append(nom[4:])
                cursor = data.get("result_info", {}).get("cursor")
                if not cursor:
                    break
        except Exception as e:
            logger.warning(f"KV lister_abonnes échoué : {e}")
        return list(set(abonnes))

    def supprimer_abonne(self, chat_id: str) -> bool:
        """Retire un abonné suite à un blocage 403."""
        self.supprimer_cle(f"sub:{chat_id}")
        return self.supprimer_cle(str(chat_id))

    # ------------------------------------------------------------------
    # FILE DE DEMANDES ROBUSTE (queue:<uuid> + queue_index)
    # ------------------------------------------------------------------

    def lire_prochaine_demande_file(self) -> Optional[Dict[str, Any]]:
        """Lit et retire la prochaine demande de la file FIFO.

        Retourne un dict {id, chat_id, commande, limite, duree, ts, tentatives}
        ou None si la file est vide ou toutes les entrées sont invalides.
        """
        if not self.est_configure:
            return None
        try:
            index_raw = self.lire_cle("queue_index")
            if not index_raw:
                return None
            index: list = json.loads(index_raw)
        except Exception:
            return None

        while index:
            queue_id = index.pop(0)
            # Mettre à jour l'index avant de lire la demande (robustesse)
            if index:
                self.ecrire_cle("queue_index", json.dumps(index), ttl_secondes=QUEUE_TTL_SEC)
            else:
                self.supprimer_cle("queue_index")

            demande_raw = self.lire_cle(f"queue:{queue_id}")
            if not demande_raw:
                # Entrée expirée ou supprimée — on passe à la suivante
                logger.warning(f"Demande {queue_id} introuvable en KV (expirée ?), ignorée.")
                continue

            try:
                demande: Dict[str, Any] = json.loads(demande_raw)
            except Exception:
                self.supprimer_cle(f"queue:{queue_id}")
                continue

            tentatives = int(demande.get("tentatives", 0))
            if tentatives >= MAX_TENTATIVES:
                logger.warning(f"Demande {queue_id} dépassé MAX_TENTATIVES={MAX_TENTATIVES}, abandonnée.")
                self.supprimer_cle(f"queue:{queue_id}")
                continue

            return demande

        return None

    def supprimer_demande_file(self, queue_id: str) -> None:
        """Supprime définitivement une demande traitée ou abandonnée."""
        self.supprimer_cle(f"queue:{queue_id}")

    def incrementer_tentatives(self, queue_id: str) -> int:
        """Incrémente le compteur de tentatives d'une demande et la remet en tête de file.

        Retourne le nouveau nombre de tentatives (-1 si MAX atteint → demande supprimée).
        """
        demande_raw = self.lire_cle(f"queue:{queue_id}")
        if not demande_raw:
            return -1
        try:
            demande: Dict[str, Any] = json.loads(demande_raw)
        except Exception:
            self.supprimer_cle(f"queue:{queue_id}")
            return -1

        demande["tentatives"] = int(demande.get("tentatives", 0)) + 1
        if demande["tentatives"] >= MAX_TENTATIVES:
            self.supprimer_cle(f"queue:{queue_id}")
            return -1

        # Remettre en tête de file pour la prochaine exécution
        self.ecrire_cle(f"queue:{queue_id}", json.dumps(demande), ttl_secondes=QUEUE_TTL_SEC)
        try:
            index_raw = self.lire_cle("queue_index")
            index = json.loads(index_raw) if index_raw else []
        except Exception:
            index = []
        if queue_id not in index:
            index.insert(0, queue_id)  # Tête de file
        self.ecrire_cle("queue_index", json.dumps(index), ttl_secondes=QUEUE_TTL_SEC)
        return demande["tentatives"]

    def declencher_dispatch_github(self, demande: Dict[str, Any]) -> bool:
        """Envoie un repository_dispatch GitHub pour la demande donnée.

        Retourne True si le dispatch a été accepté (HTTP 204).
        """
        if not self.github_token:
            logger.warning("GITHUB_TOKEN absent : impossible de déclencher la demande suivante.")
            return False
        event_map = {"veille": "generate_report", "podcast": "generate_podcast"}
        event_type = event_map.get(demande.get("commande", ""))
        if not event_type:
            logger.warning(f"Commande inconnue dans demande file : {demande.get('commande')}")
            return False
        try:
            r = requests.post(
                f"{GITHUB_API_URL}/repos/{self.github_repository}/dispatches",
                headers={
                    "Authorization": f"Bearer {self.github_token}",
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "tech-gardian-bot-runner",
                    "Content-Type": "application/json",
                },
                json={
                    "event_type": event_type,
                    "client_payload": {
                        "chat_id": demande.get("chat_id", ""),
                        "command": demande.get("commande", ""),
                        "limite": demande.get("limite", 15),
                        "duree": demande.get("duree", 12),
                        "queue_id": demande.get("id", ""),
                    },
                },
                timeout=15,
            )
            if r.status_code == 204:
                logger.info(f"Dispatch GitHub réussi pour demande {demande.get('id')} (commande={demande.get('commande')}).")
                return True
            logger.warning(f"Dispatch GitHub échoué : HTTP {r.status_code} — {r.text[:200]}")
            return False
        except Exception as e:
            logger.warning(f"Erreur dispatch GitHub pour demande {demande.get('id')} : {e}")
            return False

    # ------------------------------------------------------------------
    # VERROU RUNNING
    # ------------------------------------------------------------------

    def liberer_verrou_running(self) -> None:
        """Efface la clé 'running' (verrou global)."""
        self.supprimer_cle("running")

    def poser_verrou_running(self, queue_id: str = "") -> bool:
        """Pose la clé 'running' (verrou global) avec TTL."""
        valeur = json.dumps({"queue_id": queue_id, "ts": int(time.time() * 1000)})
        return self.ecrire_cle("running", valeur, ttl_secondes=RUNNING_TTL_SEC)

    # Alias de compatibilité pour les tests existants qui appellent consommer_file_attente()
    def consommer_file_attente(self) -> List[str]:
        """Compatibilité ascendante : retourne les chat_ids des demandes en file.

        .. deprecated::
            Utiliser lire_prochaine_demande_file() pour le traitement complet.
        """
        val = self.lire_cle("queue_index")
        if not val:
            return []
        try:
            ids = json.loads(val)
        except Exception:
            return []
        chats = []
        for qid in ids:
            d_raw = self.lire_cle(f"queue:{qid}")
            if d_raw:
                try:
                    d = json.loads(d_raw)
                    if d.get("chat_id"):
                        chats.append(str(d["chat_id"]))
                except Exception:
                    pass
        return list(dict.fromkeys(chats))


# ==============================================================================
# GESTION AUDIO KOKORO-82M
# ==============================================================================

def generer_audio_si_active(podcast_script_path: Optional[Path]) -> Optional[Path]:
    """Déclenche la synthèse audio réelle via le moteur hexgrad/Kokoro-82M."""
    enable_audio = os.getenv("ENABLE_AUDIO", "1").strip().lower() in ("1", "true", "yes")
    if not enable_audio or not podcast_script_path or not podcast_script_path.is_file():
        return None

    try:
        from kokoro_tts import generer_audio_podcast
        with open(podcast_script_path, "r", encoding="utf-8") as f:
            script_data = json.load(f)

        audio_file = generer_audio_podcast(script_data, OUTPUT_DIR / "podcast.mp3")
        if audio_file and audio_file.is_file() and audio_file.stat().st_size > 1024:
            logger.info(f"Podcast audio Kokoro-82M prêt : {audio_file} ({audio_file.stat().st_size} octets)")
            return audio_file
    except Exception as e:
        logger.warning(f"Synthèse audio Kokoro-82M indisponible ou en échec : {e}")

    return None


# ==============================================================================
# VÉRIFICATION DU CACHE (< 6 HEURES)
# ==============================================================================

def verifier_cache_existant(age_max_heures: float = 6.0) -> Optional[dict]:
    """Vérifie si un rapport récent existe dans output/ et est âgé de moins de 6h."""
    pdf_path = OUTPUT_DIR / "rapport.pdf"
    meta_path = OUTPUT_DIR / "meta.json"

    if not (pdf_path.is_file() and meta_path.is_file()):
        return None

    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)

        ts = meta.get("timestamp")
        if not ts:
            gen_at = meta.get("generated_at")
            if gen_at:
                dt = datetime.fromisoformat(gen_at.replace("Z", "+00:00"))
                ts = dt.timestamp()

        if not ts:
            return None

        age_secondes = time.time() - ts
        age_heures = age_secondes / 3600.0

        if age_heures < age_max_heures:
            return {
                "age_heures": round(age_heures, 1),
                "pdf_path": pdf_path,
                "md_path": OUTPUT_DIR / "rapport.md",
                "script_path": OUTPUT_DIR / "podcast_script.json",
                "meta": meta,
            }
    except Exception as e:
        logger.warning(f"Erreur vérification cache : {e}")

    return None


# ==============================================================================
# ENVOI MULTI-DESTINATAIRES AVEC GESTION DU DÉBIT ET FILE_ID
# ==============================================================================

def diffuser_resultats(
    notifier: Notifier,
    destinataires: List[str],
    fichiers: Dict[str, Path],
    recap_data: dict,
    kv: CloudflareKV,
    mention_cache: Optional[str] = None,
) -> None:
    """Envoie les artefacts et le récapitulatif à tous les destinataires."""
    if not notifier.est_actif or not destinataires:
        return

    cached_file_ids: Dict[str, str] = {}
    delai_entre_envois = 1.0 / 25.0  # Respect de la limite Telegram 25 msg/s

    pdf_file = fichiers.get("pdf")
    md_file = fichiers.get("md")
    script_file = fichiers.get("script")
    audio_file = fichiers.get("audio")

    for i, chat_id in enumerate(destinataires):
        if not chat_id:
            continue

        try:
            if mention_cache:
                notifier.send(
                    f"♻️ <b>Veille technologique disponible :</b>\n<i>{mention_cache}</i>",
                    chat_id=chat_id,
                )

            # Envoi du PDF
            if pdf_file and pdf_file.is_file():
                source_pdf = cached_file_ids.get("pdf", pdf_file)
                fid = notifier.send_document(
                    source_pdf,
                    caption="📄 <b>Rapport PDF : Robotique appliquée à la santé</b>",
                    chat_id=chat_id,
                )
                if fid and "pdf" not in cached_file_ids:
                    cached_file_ids["pdf"] = fid
                time.sleep(delai_entre_envois)

            # Envoi du Markdown
            if md_file and md_file.is_file():
                source_md = cached_file_ids.get("md", md_file)
                fid = notifier.send_document(
                    source_md,
                    caption="🖋️ <b>Rapport Markdown complet</b>",
                    chat_id=chat_id,
                )
                if fid and "md" not in cached_file_ids:
                    cached_file_ids["md"] = fid
                time.sleep(delai_entre_envois)

            # Envoi du script podcast
            if script_file and script_file.is_file():
                source_script = cached_file_ids.get("script", script_file)
                fid = notifier.send_document(
                    source_script,
                    caption="🎙️ <b>Script de l'épisode podcast (Camille & Idriss)</b>",
                    chat_id=chat_id,
                )
                if fid and "script" not in cached_file_ids:
                    cached_file_ids["script"] = fid
                time.sleep(delai_entre_envois)

            # Envoi de l'audio si présent
            if audio_file and audio_file.is_file():
                source_audio = cached_file_ids.get("audio", audio_file)
                fid = notifier.send_audio(
                    source_audio,
                    caption="🎧 <b>Épisode audio : Veille robotique et santé</b>",
                    chat_id=chat_id,
                )
                if fid and "audio" not in cached_file_ids:
                    cached_file_ids["audio"] = fid
                time.sleep(delai_entre_envois)

            # Récapitulatif
            notifier.envoyer_recapitulatif(
                nb_articles=recap_data.get("nb_articles", 0),
                top_articles=recap_data.get("top_articles", []),
                sources_inactives=recap_data.get("sources_inactives", []),
                duree_secondes=recap_data.get("duree_secondes", 0.0),
                ia_active=recap_data.get("ia_active", False),
                chat_id=chat_id,
            )
            time.sleep(delai_entre_envois)

        except Exception as e:
            msg_err = str(e)
            logger.warning(f"Erreur diffusion pour le chat {chat_id} : {msg_err}")
            if "403" in msg_err or "bot was blocked" in msg_err.lower():
                logger.info(f"Chat {chat_id} a bloqué le bot : retrait des abonnés.")
                kv.supprimer_abonne(chat_id)


# ==============================================================================
# ORCHESTRATION GLOBALE DU RUNNER
# ==============================================================================

WORKFLOW_EVENTS = {"veille": "generate_report", "podcast": "generate_podcast"}


def orchestrer_run(
    mode: str = "both",
    chat_id: Optional[str] = None,
    limite: int = 15,
    duree: float = 12.0,
    source: str = "manual",
    force: bool = False,
    queue_id: Optional[str] = None,
) -> int:
    """Orchestre un run complet avec libération garantie du verrou KV dans un finally."""
    # Validation et bornage strict des paramètres
    try:
        limite = max(1, min(30, int(limite)))
    except (ValueError, TypeError):
        limite = 15

    try:
        duree = max(3.0, min(20.0, float(duree)))
    except (ValueError, TypeError):
        duree = 12.0

    import re
    if chat_id and not re.match(r"^-?\d+$", str(chat_id).strip()):
        logger.warning(f"Identifiant chat_id invalide ignoré : {chat_id}")
        chat_id = None

    debut_ts = time.time()
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_par_defaut = os.getenv("TELEGRAM_CHAT_ID")
    # Le chat_principal est UNIQUEMENT celui qui a déclenché la commande.
    # La diffusion aux abonnés est gérée séparément pour isoler les destinataires.
    chat_principal = chat_id or chat_par_defaut

    notifier = Notifier(token, chat_principal)
    kv = CloudflareKV()

    # Gestion des modes d'aide et statut locaux
    if mode == "themes":
        from telegram_handler import get_themes_message
        msg = get_themes_message()
        if notifier.est_actif:
            notifier.send(msg)
        else:
            print(msg)
        return 0

    if mode == "schedule":
        # Mode schedule : both avec force et source schedule
        mode = "both"
        source = "schedule"
        force = True

    # Nettoyage de la demande en file si elle est en cours de traitement
    # (appelé à la fin dans le finally)
    def _nettoyer_apres_job(succes: bool) -> None:
        """Libère le verrou, supprime la demande et déclenche la suivante."""
        try:
            if queue_id and kv.est_configure:
                if succes:
                    kv.supprimer_demande_file(queue_id)
                    logger.info(f"Demande {queue_id} terminée avec succès, supprimée de la file.")
                else:
                    nb = kv.incrementer_tentatives(queue_id)
                    if nb < 0:
                        logger.warning(f"Demande {queue_id} abandonnée après {MAX_TENTATIVES} tentatives.")
                    else:
                        logger.info(f"Demande {queue_id} remise en file (tentative {nb}/{MAX_TENTATIVES}).")
        except Exception as e:
            logger.warning(f"Erreur nettoyage demande {queue_id} : {e}")

        # Libération du verrou (toujours)
        try:
            kv.liberer_verrou_running()
        except Exception as e:
            logger.warning(f"Erreur libération verrou running : {e}")

        # Déclencher la prochaine demande en file si disponible
        if kv.est_configure and source != "schedule":
            try:
                prochaine = kv.lire_prochaine_demande_file()
                if prochaine:
                    ok = kv.declencher_dispatch_github(prochaine)
                    if ok:
                        kv.poser_verrou_running(prochaine.get("id", ""))
                        logger.info(
                            f"Prochaine demande déclenchée et verrou posé : "
                            f"{prochaine.get('id')} ({prochaine.get('commande')}) → chat {prochaine.get('chat_id')}"
                        )
                    else:
                        logger.warning(f"Échec dispatch de la prochaine demande {prochaine.get('id')}.")
                        kv.incrementer_tentatives(prochaine["id"])
            except Exception as e:
                logger.warning(f"Erreur déclenchement demande suivante : {e}")

    # 1. Vérification du cache (< 6h) si non forcé
    if not force and mode != "podcast":
        cache_info = verifier_cache_existant(age_max_heures=6.0)
        cache_complet = cache_info and (mode == "report" or (cache_info.get("script_path") and cache_info["script_path"].is_file()))
        if cache_complet:
            logger.info(f"Cache valide trouvé ({cache_info['age_heures']}h). Envoi direct.")
            # Envoi uniquement au demandeur actuel (isolation des résultats)
            destinataires_cache = [chat_principal] if chat_principal else []
            destinataires_cache = list(dict.fromkeys(destinataires_cache))

            fichiers_cache = {
                "pdf": cache_info["pdf_path"],
                "md": cache_info["md_path"],
                "script": cache_info["script_path"],
            }
            recap_cache = {
                "nb_articles": cache_info["meta"].get("articles_count", 0),
                "top_articles": [],
                "sources_inactives": [],
                "duree_secondes": 0.5,
                "ia_active": cache_info["meta"].get("ia_resumes_disponibles", False),
            }
            diffuser_resultats(
                notifier,
                destinataires_cache,
                fichiers_cache,
                recap_cache,
                kv,
                mention_cache=f"Rapport déjà généré il y a {cache_info['age_heures']} h.",
            )
            _nettoyer_apres_job(succes=True)
            return 0

    # 2. Callback de progression en direct (uniquement sur le chat_principal)
    def progression_cb(etape: str, data: dict):
        texte = formater_message_progression(etape, data)
        notifier.mettre_a_jour_progression(texte)

    progression_cb("config", {})
    code_retour = 0
    succes_job = False

    try:
        # 3. Exécution du pipeline
        try:
            pipeline_res = run_pipeline(
                limite=limite,
                theme="robotique_sante",
                domaine_podcast="robotique appliquée à la santé",
                progress_callback=progression_cb,
                duree_podcast_minutes=duree,
                generer_audio=(mode in ("podcast", "both")),
            )
        except Exception as e:
            logger.exception("Échec critique du pipeline")
            notifier.notifier_erreur("Pipeline principal", str(e))
            return 1

        # Vérification des résultats
        succes_rapport = bool(pipeline_res.get("pdf_path") and Path(pipeline_res["pdf_path"]).is_file())
        succes_podcast = bool(pipeline_res.get("podcast_script_path") and Path(pipeline_res["podcast_script_path"]).is_file())

        if mode == "report" and not succes_rapport:
            notifier.notifier_erreur("Génération du rapport", "Aucun PDF produit")
            return 1

        if mode == "podcast" and not succes_podcast:
            notifier.notifier_erreur("Génération du podcast", "Aucun script produit")
            return 1

        if mode == "both" and not (succes_rapport or succes_podcast):
            notifier.notifier_erreur("Veille complète", "Ni rapport ni podcast n'ont pu être générés")
            return 1

        # 4. Audio Kokoro-82M
        audio_path = None
        if succes_podcast:
            if pipeline_res.get("podcast_audio_path") and Path(pipeline_res["podcast_audio_path"]).is_file():
                audio_path = Path(pipeline_res["podcast_audio_path"])
            else:
                audio_path = generer_audio_si_active(Path(pipeline_res["podcast_script_path"]))

        progression_cb("envoi_debut", {})

        # 5. Détermination stricte des destinataires :
        #    - Le demandeur principal (chat_principal) uniquement pour cette demande individuelle.
        #    - Les abonnés uniquement pour les exécutions planifiées (source=schedule).
        #    - Les demandes en file sont traitées séparément (chaînage après ce job).
        destinataires: List[str] = []
        if chat_principal:
            destinataires.append(chat_principal)

        if kv.est_configure and source == "schedule":
            abonnes = kv.lister_abonnes()
            logger.info(f"Diffusion programmée vers {len(abonnes)} abonnés.")
            destinataires.extend(abonnes)

        # Dédoublonnage strict
        destinataires = list(dict.fromkeys(d for d in destinataires if d))

        # Sources inactives
        sources_inactives = [
            sid for sid, st in pipeline_res.get("statuts_sources", {}).items()
            if not st.get("active") or st.get("erreur")
        ]

        fichiers = {}
        if mode in ("report", "both") and succes_rapport:
            fichiers["pdf"] = Path(pipeline_res["pdf_path"])
            fichiers["md"] = Path(pipeline_res["md_path"])
        if mode in ("podcast", "both") and succes_podcast:
            fichiers["script"] = Path(pipeline_res["podcast_script_path"])
            if audio_path:
                fichiers["audio"] = audio_path

        recap_data = {
            "nb_articles": pipeline_res.get("articles_count", 0),
            "top_articles": pipeline_res.get("articles", [])[:3],
            "sources_inactives": sources_inactives,
            "duree_secondes": time.time() - debut_ts,
            "ia_active": pipeline_res.get("ia_resumes_disponibles", False),
        }

        # 6. Diffusion
        diffuser_resultats(notifier, destinataires, fichiers, recap_data, kv)
        progression_cb("termine", {})

        # Échec partiel : rapport OK mais podcast indisponible
        if mode == "both" and not succes_podcast and succes_rapport:
            logger.warning("Échec partiel : rapport OK mais podcast indisponible.")
            notifier.send("⚠️ <i>Note : Le rapport est disponible mais le podcast n'a pas pu être généré lors de cette session.</i>")

        succes_job = True
        code_retour = 0

    finally:
        # Libération garantie du verrou + chaînage de la demande suivante
        _nettoyer_apres_job(succes=succes_job)

    return code_retour


def main():
    parser = argparse.ArgumentParser(description="Bot Runner universel pour Tech-Gardian.")
    parser.add_argument(
        "--mode",
        choices=["report", "podcast", "both", "themes", "schedule"],
        default="both",
        help="Mode de traitement",
    )
    parser.add_argument("--chat-id", type=str, default=None, help="Chat ID Telegram du destinataire")
    parser.add_argument("--limite", type=int, default=15, help="Nombre max d'articles retenus")
    parser.add_argument("--duree", type=float, default=12.0, help="Durée cible du podcast en minutes")
    parser.add_argument(
        "--source",
        choices=["manual", "schedule", "telegram"],
        default="manual",
        help="Origine du déclenchement",
    )
    parser.add_argument("--force", action="store_true", help="Ignorer le cache et forcer la régénération")
    parser.add_argument("--queue-id", type=str, default=None, help="UUID de la demande dans la file KV")

    args = parser.parse_args()

    code_retour = orchestrer_run(
        mode=args.mode,
        chat_id=args.chat_id,
        limite=args.limite,
        duree=args.duree,
        source=args.source,
        force=args.force,
        queue_id=args.queue_id,
    )
    sys.exit(code_retour)


if __name__ == "__main__":
    main()
