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
from typing import Any, Dict, Iterable, List, Optional, Set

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

# TTL du verrou inflight : 25 min (> durée max job GitHub Actions)
INFLIGHT_TTL_SEC = 1500
# TTL du cache partagé des résultats : 6 heures
CACHE_TTL_SEC = 21600
# TTL d'une entrée de requête : 24 heures (1h si terminée)
REQ_TTL_SEC = 86400
# Nombre maximum de tentatives par demande
MAX_TENTATIVES = 2
# URL de déclenchement GitHub Actions
GITHUB_API_URL = "https://api.github.com"


def calculer_cache_key(
    mode: str,
    limite: int = 15,
    duree: float = 3.0,
    theme: str = "robotique_sante",
    version: str = "v1",
) -> str:
    """Calcule une clé de cache canonique selon tous les paramètres affectant le contenu."""
    try:
        limite = max(1, min(30, int(limite)))
    except (ValueError, TypeError):
        limite = 15

    if mode in ("report", "veille"):
        return f"veille:{version}:th={theme}:lim={limite}"
    elif mode in ("podcast",):
        try:
            duree = max(3.0, min(20.0, float(duree)))
        except (ValueError, TypeError):
            duree = 3.0
        return f"podcast:{version}:th={theme}:dur={int(duree)}"
    else:  # both / schedule
        try:
            duree = max(3.0, min(20.0, float(duree)))
        except (ValueError, TypeError):
            duree = 3.0
        return f"both:{version}:th={theme}:lim={limite}:dur={int(duree)}"


class CloudflareKV:
    """Gestionnaire de persistance KV via l'API REST Cloudflare (Architecture A).

    Schéma des clés utilisées :
      sub:<chat_id>                     → abonné JSON
      cd:<chat_id>:<commande>           → cooldown (timestamp d'expiration)
      req:<cache_key>:<ts>-<uuid>       → demande individuelle JSON (état, params, chat_id)
      inflight:<cache_key>              → calcul en cours JSON (run_ts, job_id, TTL 25 min)
      result:<cache_key>                → résultat prêt JSON (file_ids, recap, TTL 6h)
      running                           → verrou global (rétrocompatibilité)
    """

    def __init__(
        self,
        account_id: Optional[str] = None,
        namespace_id: Optional[str] = None,
        api_token: Optional[str] = None,
        github_repository: Optional[str] = None,
        github_token: Optional[str] = None,
    ):
        self.account_id = account_id or os.getenv("CF_ACCOUNT_ID")
        self.namespace_id = namespace_id or os.getenv("CF_KV_NAMESPACE_ID")
        self.api_token = api_token or os.getenv("CF_API_TOKEN")
        self.github_token = github_token or os.getenv("GITHUB_TOKEN")
        self.github_repository = github_repository or os.getenv("GITHUB_REPOSITORY", "Flex1-tech/Tech-Gardian")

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

    def lister_cles(self, prefix: str = "") -> List[str]:
        """Liste les clés KV correspondant à un préfixe donné."""
        if not self.est_configure:
            return []
        cles = []
        try:
            url = f"{self.base_url}/keys"
            cursor = ""
            while True:
                params = {"limit": 1000}
                if prefix:
                    params["prefix"] = prefix
                if cursor:
                    params["cursor"] = cursor
                r = requests.get(url, headers=self.headers, params=params, timeout=10)
                if r.status_code != 200:
                    break
                data = r.json()
                keys = data.get("result", [])
                for k in keys:
                    nom = k.get("name", "")
                    if nom:
                        cles.append(nom)
                cursor = data.get("result_info", {}).get("cursor")
                if not cursor:
                    break
        except Exception as e:
            logger.warning(f"KV lister_cles(prefix={prefix}) échoué : {e}")
        return cles

    def lister_abonnes(self) -> List[str]:
        """Récupère la liste de tous les chat_ids abonnés (clés sub:<chat_id>)."""
        cles = self.lister_cles(prefix="sub:")
        return list(set(k[4:] for k in cles if k.startswith("sub:")))

    def supprimer_abonne(self, chat_id: str) -> bool:
        """Retire un abonné suite à un blocage 403."""
        self.supprimer_cle(f"sub:{chat_id}")
        return self.supprimer_cle(str(chat_id))

    # ------------------------------------------------------------------
    # GESTION DES DEMANDES INDIVIDUELLES (Architecture A)
    # ------------------------------------------------------------------

    def lister_demandes_pour_calcul(self, cache_key: str) -> List[Dict[str, Any]]:
        """Récupère toutes les demandes associées à ce calcul spécifique (clé req:<cache_key>:*)."""
        prefix = f"req:{cache_key}:"
        cles = self.lister_cles(prefix=prefix)
        demandes = []
        for cle in cles:
            val = self.lire_cle(cle)
            if not val:
                continue
            try:
                data = json.loads(val)
                st = data.get("status") or data.get("etat")
                if st in ("queued", "running", "delivery_pending"):
                    demandes.append({"key": cle, "data": data})
            except Exception:
                pass
        return demandes

    def mettre_a_jour_demande(self, req_key: str, updates: dict) -> bool:
        """Met à jour un enregistrement de demande individuel en préservant ses champs existants."""
        if not self.est_configure:
            return False
        val = self.lire_cle(req_key)
        data = {}
        if val:
            try:
                data = json.loads(val)
            except Exception:
                data = {}
        data.update(updates)
        data["updated_at"] = int(time.time() * 1000)
        st = data.get("status") or data.get("etat")
        ttl = 3600 if st == "completed" else REQ_TTL_SEC
        return self.ecrire_cle(req_key, json.dumps(data), ttl_secondes=ttl)

    def marquer_demande_terminee(self, req_key: str, delivery_info: dict) -> bool:
        """Marque une demande comme livrée avec succès et conserve l'enregistrement 1h pour audit."""
        return self.mettre_a_jour_demande(
            req_key,
            {
                "status": "completed",
                "etat": "completed",
                "delivery": delivery_info,
                "delivery_info": delivery_info,
                "error": None,
            },
        )

    def marquer_demande_echec(self, req_key: str, erreur: str) -> bool:
        """Incrémente les tentatives ou marque en échec définitif si max atteint."""
        val = self.lire_cle(req_key)
        data = json.loads(val) if val else {}
        tentatives = int(data.get("attempts") or data.get("tentatives", 0)) + 1
        nouvel_etat = "failed" if tentatives >= MAX_TENTATIVES else "queued"
        return self.mettre_a_jour_demande(
            req_key,
            {
                "status": nouvel_etat,
                "etat": nouvel_etat,
                "attempts": tentatives,
                "tentatives": tentatives,
                "error": erreur,
            },
        )

    def enregistrer_resultat_cache(self, cache_key: str, data: dict, ttl_secondes: int = CACHE_TTL_SEC) -> bool:
        """Enregistre un résultat de veille ou podcast dans le cache partagé KV (6h)."""
        data["cache_key"] = cache_key
        data["ttl_secondes"] = ttl_secondes
        return self.ecrire_cle(f"result:{cache_key}", json.dumps(data), ttl_secondes=ttl_secondes)

    def lire_resultat_cache(self, cache_key: str) -> Optional[dict]:
        """Lit un résultat valide depuis le cache partagé KV."""
        val = self.lire_cle(f"result:{cache_key}")
        if not val:
            return None
        try:
            data = json.loads(val)
            gen_at = data.get("generated_at", 0)
            ttl_sec = data.get("ttl_secondes", CACHE_TTL_SEC)
            if (time.time() * 1000 - gen_at) / 1000.0 < ttl_sec:
                return data
        except Exception:
            pass
        return None

    def poser_inflight(self, cache_key: str, job_id: str = "") -> bool:
        """Marque un calcul comme en cours avec TTL d'auto-expiration (25 min)."""
        val = json.dumps({"cache_key": cache_key, "run_ts": int(time.time() * 1000), "job_id": job_id})
        return self.ecrire_cle(f"inflight:{cache_key}", val, ttl_secondes=INFLIGHT_TTL_SEC)

    def liberer_inflight(self, cache_key: str) -> bool:
        """Libère le verrou de calcul en cours pour cette clé."""
        return self.supprimer_cle(f"inflight:{cache_key}")

    def verifier_inflight(self, cache_key: str) -> Optional[dict]:
        """Vérifie si un calcul identique est actuellement en cours."""
        val = self.lire_cle(f"inflight:{cache_key}")
        if not val:
            return None
        try:
            data = json.loads(val)
            if (time.time() * 1000 - data.get("run_ts", 0)) / 1000.0 < INFLIGHT_TTL_SEC:
                return data
        except Exception:
            pass
        return None

    def lister_toutes_demandes_en_attente(self) -> List[Dict[str, Any]]:
        """Liste toutes les demandes en attente (etat=queued) toutes clés confondues."""
        cles = self.lister_cles(prefix="req:")
        en_attente = []
        for cle in cles:
            val = self.lire_cle(cle)
            if not val:
                continue
            try:
                data = json.loads(val)
                if data.get("etat") == "queued":
                    en_attente.append({"key": cle, "data": data})
            except Exception:
                pass
        return en_attente

    def declencher_dispatch_github(self, payload_dispatch: Dict[str, Any]) -> bool:
        """Envoie un repository_dispatch GitHub pour une commande donnée."""
        if not self.github_token:
            logger.warning("GITHUB_TOKEN absent : impossible de déclencher le dispatch GitHub.")
            return False
        commande = payload_dispatch.get("command") or payload_dispatch.get("commande", "")
        event_map = {"veille": "generate_report", "report": "generate_report", "podcast": "generate_podcast"}
        event_type = event_map.get(commande)
        if not event_type:
            logger.warning(f"Commande inconnue pour dispatch : {commande}")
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
                    "client_payload": payload_dispatch,
                },
                timeout=15,
            )
            if r.status_code == 204:
                logger.info(f"Dispatch GitHub réussi ({event_type}).")
                return True
            logger.warning(f"Dispatch GitHub échoué : HTTP {r.status_code} — {r.text[:200]}")
            return False
        except Exception as e:
            logger.warning(f"Erreur dispatch GitHub : {e}")
            return False

    # ------------------------------------------------------------------
    # MÉTHODES DE RÉTROCOMPATIBILITÉ
    # ------------------------------------------------------------------

    def liberer_verrou_running(self) -> None:
        """Efface la clé 'running' (rétrocompatibilité)."""
        self.supprimer_cle("running")

    def poser_verrou_running(self, queue_id: str = "") -> bool:
        """Pose la clé 'running' (rétrocompatibilité)."""
        valeur = json.dumps({"queue_id": queue_id, "ts": int(time.time() * 1000)})
        return self.ecrire_cle("running", valeur, ttl_secondes=INFLIGHT_TTL_SEC)

    def supprimer_demande_file(self, queue_id: str) -> None:
        """Supprime une clé queue:<uuid> (rétrocompatibilité)."""
        self.supprimer_cle(f"queue:{queue_id}")

    def consommer_file_attente(self) -> List[str]:
        """Retourne les chat_ids des demandes en file (rétrocompatibilité tests)."""
        cles = self.lister_cles(prefix="req:")
        chats = []
        for cle in cles:
            val = self.lire_cle(cle)
            if val:
                try:
                    d = json.loads(val)
                    if d.get("chat_id"):
                        chats.append(str(d["chat_id"]))
                except Exception:
                    pass
        return list(dict.fromkeys(chats))



# ==============================================================================
# GESTION AUDIO KOKORO-82M
# ==============================================================================

def generer_audio_si_active(
    podcast_script_path: Optional[Path],
    output_dir: Optional[Path | str] = None,
) -> Optional[Path]:
    """Déclenche la synthèse audio réelle via le moteur hexgrad/Kokoro-82M."""
    enable_audio = os.getenv("ENABLE_AUDIO", "1").strip().lower() in ("1", "true", "yes")
    if not enable_audio or not podcast_script_path or not Path(podcast_script_path).is_file():
        return None

    try:
        from kokoro_tts import generer_audio_podcast
        with open(podcast_script_path, "r", encoding="utf-8") as f:
            script_data = json.load(f)

        dossier = Path(output_dir) if output_dir else OUTPUT_DIR
        dossier.mkdir(parents=True, exist_ok=True)
        audio_dest = dossier / "podcast.mp3"

        audio_file = generer_audio_podcast(script_data, audio_dest, autoriser_secours=True)
        if audio_file and audio_file.is_file() and audio_file.stat().st_size > 1024:
            logger.info(f"Podcast audio Kokoro-82M prêt : {audio_file} ({audio_file.stat().st_size} octets)")
            return audio_file
    except Exception as e:
        logger.warning(f"Synthèse audio Kokoro-82M indisponible ou en échec : {e}")

    return None


# ==============================================================================
# VÉRIFICATION DU CACHE (< 6 HEURES)
# ==============================================================================

def verifier_cache_existant(
    age_max_heures: float = 6.0,
    cache_key: Optional[str] = None,
    mode: str = "report",
    output_dir: Optional[Path | str] = None,
) -> Optional[dict]:
    """Vérifie si un rapport récent existe dans le dossier de sortie et est âgé de moins de 6h."""
    dossier = Path(output_dir) if output_dir else OUTPUT_DIR
    pdf_path = dossier / "rapport.pdf"
    audio_path = dossier / "podcast.mp3"
    meta_path = dossier / "meta.json"

    if not meta_path.is_file():
        return None

    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)

        # Invalidation si version de schéma antérieure ou non francisée (garantie anti-anglais)
        if meta.get("schema_version") != "2.0-fr":
            logger.info("Cache ignoré : version de schéma antérieure ou non francisée (schema_version != '2.0-fr').")
            return None

        if cache_key and meta.get("cache_key") and meta.get("cache_key") != cache_key:
            return None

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

        if age_heures >= age_max_heures:
            return None

        # Vérification du fichier principal requis selon le mode
        if mode in ("report", "veille") and not pdf_path.is_file():
            return None
        if mode == "podcast" and not audio_path.is_file():
            return None

        return {
            "age_heures": round(age_heures, 1),
            "pdf_path": pdf_path if pdf_path.is_file() else None,
            "md_path": dossier / "rapport.md",
            "script_path": dossier / "podcast_script.json",
            "audio_path": audio_path if audio_path.is_file() else None,
            "meta": meta,
        }
    except Exception as e:
        logger.warning(f"Erreur vérification cache : {e}")

    return None


# ==============================================================================
# GESTION DES DESTINATAIRES ET DIFFUSION MULTI-UTILISATEURS
# ==============================================================================

def assainir_destinataires(destinataires: Iterable[Any]) -> List[str]:
    """Valide, normalise et déduplique les identifiants de chat destinataires."""
    import re
    valides: List[str] = []
    vus: Set[str] = set()
    for d in destinataires:
        if d is None:
            continue
        s = str(d).strip()
        if not s or s in vus:
            continue
        # Accepte les entiers Telegram (-100..., 123456)
        # ainsi que les identifiants alphanumériques pour tests et canaux (ex: "CHAT_1", "@canal", "DEST_A")
        if re.match(r"^(@?[A-Za-z0-9_-]{1,64}|-?\d+)$", s):
            vus.add(s)
            valides.append(s)
        else:
            logger.warning(f"Identifiant destinataire suspect ou invalide rejeté : {s}")
    return valides


def determiner_destinataires_eligibles(
    chat_principal: Optional[str] = None,
    demandes_calcul: Optional[List[dict]] = None,
    source: str = "manual",
    mode: str = "report",
    kv: Optional[CloudflareKV] = None,
) -> List[str]:
    """Détermine et déduplique la liste ordonnée des destinataires éligibles.

    - Commandes individuelles (source='telegram' ou utilisateur individuel) :
      L'utilisateur émetteur (chat_principal ou chat_id de la demande) est destinataire
      direct sans exiger d'abonnement préalable. Tout utilisateur lambda ayant soumis une
      requête groupée sur ce même calcul (demandes_calcul) est inclus.
    - Diffusion collective planifiée (source='schedule' ou mode='schedule') :
      Tous les abonnés enregistrés dans Cloudflare KV sont inclus.
    """
    destinataires: List[str] = []

    # 1. Demandeur principal direct (utilisateur lambda ou admin)
    if chat_principal:
        destinataires.append(str(chat_principal).strip())

    # 2. Utilisateurs lambda ou abonnés ayant émis une demande en attente pour ce calcul
    if demandes_calcul:
        for d in demandes_calcul:
            data = d.get("data", {}) if isinstance(d, dict) else {}
            cid = data.get("chat_id")
            if cid is not None:
                destinataires.append(str(cid).strip())

    # 3. Diffusion collective planifiée (abonnés KV)
    if source == "schedule" or mode == "schedule":
        if kv and kv.est_configure:
            try:
                abonnes = kv.lister_abonnes()
                logger.info(f"Diffusion collective planifiée : {len(abonnes)} abonnés récupérés depuis KV.")
                destinataires.extend(str(a).strip() for a in abonnes if a)
            except Exception as e:
                logger.error(f"Erreur lors de la récupération des abonnés KV : {e}")

    return assainir_destinataires(destinataires)


def diffuser_resultats(
    notifier: Notifier,
    destinataires: List[str],
    fichiers: Dict[str, Any],
    recap_data: dict,
    kv: CloudflareKV,
    mention_cache: Optional[str] = None,
    mode: str = "report",
) -> Dict[str, bool]:
    """Envoie les artefacts autorisés selon le mode à chaque destinataire éligible.

    Garantit l'isolation stricte des erreurs : l'échec d'un destinataire n'interrompt pas
    la livraison aux autres. Met en place un repli vers le fichier local si l'envoi par
    file_id échoue.
    """
    destinataires_propres = assainir_destinataires(destinataires)
    statuts_livraison: Dict[str, bool] = {}

    bilan = {
        "total_eligibles": len(destinataires_propres),
        "succes": 0,
        "echecs": 0,
        "details": {},
    }
    recap_data["bilan_diffusion"] = bilan

    if not notifier.est_actif or not destinataires_propres:
        logger.info(
            f"Diffusion non exécutée : notifier actif={notifier.est_actif}, "
            f"destinataires={len(destinataires_propres)}."
        )
        return statuts_livraison

    cached_file_ids: Dict[str, str] = {}
    delai_entre_envois = 1.0 / 25.0  # Respect de la limite Telegram 25 msg/s

    pdf_file = fichiers.get("pdf")
    audio_file = fichiers.get("audio")
    pdf_path_obj = Path(pdf_file) if pdf_file and Path(pdf_file).is_file() else None
    audio_path_obj = Path(audio_file) if audio_file and Path(audio_file).is_file() else None

    logger.info(f"Début diffusion ({mode}) vers {len(destinataires_propres)} destinataire(s)...")

    for i, chat_id in enumerate(destinataires_propres):
        livre = False
        try:
            if mention_cache:
                notifier.send(
                    f"♻️ <b>Veille technologique disponible :</b>\n<i>{mention_cache}</i>",
                    chat_id=chat_id,
                )

            # MODE REPORT / VEILLE : Uniquement le PDF final + récapitulatif
            if mode in ("report", "veille"):
                if pdf_file:
                    source_pdf = cached_file_ids.get("pdf", pdf_file)
                    fid = notifier.send_document(
                        source_pdf,
                        caption="📄 <b>Rapport PDF : Robotique appliquée à la santé</b>",
                        chat_id=chat_id,
                    )
                    # Repli sur fichier local si l'envoi par file_id échoue
                    if not fid and isinstance(source_pdf, str) and pdf_path_obj:
                        logger.warning(f"Repli sur fichier PDF local pour le chat {chat_id}...")
                        fid = notifier.send_document(
                            pdf_path_obj,
                            caption="📄 <b>Rapport PDF : Robotique appliquée à la santé</b>",
                            chat_id=chat_id,
                        )
                    if fid:
                        cached_file_ids["pdf"] = fid
                        livre = True
                        notifier.envoyer_recapitulatif(
                            nb_articles=recap_data.get("nb_articles", 0),
                            top_articles=recap_data.get("top_articles", []),
                            sources_inactives=recap_data.get("sources_inactives", []),
                            duree_secondes=recap_data.get("duree_secondes", 0.0),
                            ia_active=recap_data.get("ia_active", False),
                            chat_id=chat_id,
                        )

            # MODE PODCAST : Uniquement le fichier MP3 + court résumé texte
            elif mode == "podcast":
                if audio_file:
                    source_audio = cached_file_ids.get("audio", audio_file)
                    resume_court = recap_data.get("resume_podcast", "")
                    if not resume_court and recap_data.get("top_articles"):
                        titres = [f"• {a.get('titre', '')[:60]}" for a in recap_data.get("top_articles", [])[:3]]
                        resume_court = "<b>Thèmes de l'épisode :</b>\n" + "\n".join(titres)

                    caption_audio = f"🎧 <b>Podcast : Robotique appliquée à la santé</b>\n\n{resume_court}"[:1024]
                    fid = notifier.send_audio(
                        source_audio,
                        caption=caption_audio,
                        chat_id=chat_id,
                    )
                    # Repli sur fichier local si l'envoi par file_id échoue
                    if not fid and isinstance(source_audio, str) and audio_path_obj:
                        logger.warning(f"Repli sur fichier audio local pour le chat {chat_id}...")
                        fid = notifier.send_audio(
                            audio_path_obj,
                            caption=caption_audio,
                            chat_id=chat_id,
                        )
                    if fid:
                        cached_file_ids["audio"] = fid
                        livre = True
                else:
                    # Échec explicite pour le podcast : NE PAS envoyer de PDF
                    notifier.send(
                        "❌ <b>Échec de génération du podcast :</b> L'épisode audio MP3 n'a pas pu être produit. Veuillez réessayer ultérieurement.",
                        chat_id=chat_id,
                    )
                    livre = False

            # MODE BOTH / SCHEDULE : PDF + Audio MP3 (aux abonnés)
            else:
                livre_pdf = False
                if pdf_file:
                    source_pdf = cached_file_ids.get("pdf", pdf_file)
                    fid = notifier.send_document(
                        source_pdf,
                        caption="📄 <b>Rapport PDF : Robotique appliquée à la santé</b>",
                        chat_id=chat_id,
                    )
                    if not fid and isinstance(source_pdf, str) and pdf_path_obj:
                        logger.warning(f"Repli sur PDF local (mode {mode}) pour {chat_id}...")
                        fid = notifier.send_document(
                            pdf_path_obj,
                            caption="📄 <b>Rapport PDF : Robotique appliquée à la santé</b>",
                            chat_id=chat_id,
                        )
                    if fid:
                        cached_file_ids["pdf"] = fid
                        livre_pdf = True

                livre_audio = False
                if audio_file:
                    source_audio = cached_file_ids.get("audio", audio_file)
                    fid = notifier.send_audio(
                        source_audio,
                        caption="🎧 <b>Épisode audio : Veille robotique et santé</b>",
                        chat_id=chat_id,
                    )
                    if not fid and isinstance(source_audio, str) and audio_path_obj:
                        logger.warning(f"Repli sur audio local (mode {mode}) pour {chat_id}...")
                        fid = notifier.send_audio(
                            audio_path_obj,
                            caption="🎧 <b>Épisode audio : Veille robotique et santé</b>",
                            chat_id=chat_id,
                        )
                    if fid:
                        cached_file_ids["audio"] = fid
                        livre_audio = True

                notifier.envoyer_recapitulatif(
                    nb_articles=recap_data.get("nb_articles", 0),
                    top_articles=recap_data.get("top_articles", []),
                    sources_inactives=recap_data.get("sources_inactives", []),
                    duree_secondes=recap_data.get("duree_secondes", 0.0),
                    ia_active=recap_data.get("ia_active", False),
                    chat_id=chat_id,
                )
                livre = livre_pdf or livre_audio

            # Détection 403 via code de retour HTTP de Notifier
            dernier_code = getattr(notifier, "dernier_code_erreur", None)
            derniere_desc = getattr(notifier, "derniere_description_erreur", "")
            if (dernier_code == 403 or "403" in derniere_desc or "bot was blocked" in derniere_desc.lower()) and not livre:
                logger.info(f"Chat {chat_id} a bloqué le bot (HTTP 403) : retrait immédiat des abonnés.")
                if kv and hasattr(kv, "supprimer_abonne"):
                    try:
                        kv.supprimer_abonne(chat_id)
                    except Exception as ex_sup:
                        logger.warning(f"Impossible de supprimer l'abonné {chat_id} : {ex_sup}")

            # Décompte du bilan
            if livre:
                bilan["succes"] += 1
                bilan["details"][chat_id] = "succes"
            else:
                bilan["echecs"] += 1
                bilan["details"][chat_id] = "echec"

            if i < len(destinataires_propres) - 1:
                time.sleep(delai_entre_envois)

        except Exception as e:
            msg_err = str(e)
            logger.warning(f"Erreur diffusion pour le chat {chat_id} : {msg_err}")
            livre = False
            bilan["echecs"] += 1
            bilan["details"][chat_id] = f"erreur: {msg_err}"
            if "403" in msg_err or "bot was blocked" in msg_err.lower():
                logger.info(f"Chat {chat_id} a bloqué le bot : retrait des abonnés.")
                if kv and hasattr(kv, "supprimer_abonne"):
                    try:
                        kv.supprimer_abonne(chat_id)
                    except Exception as ex_sup:
                        logger.warning(f"Impossible de supprimer l'abonné {chat_id} : {ex_sup}")

        statuts_livraison[chat_id] = livre

    logger.info(
        f"Bilan diffusion terminé ({mode}) : {bilan['succes']}/{bilan['total_eligibles']} réussis, "
        f"{bilan['echecs']} échecs."
    )
    recap_data["cached_file_ids"] = cached_file_ids
    return statuts_livraison


# ==============================================================================
# ORCHESTRATION GLOBALE DU RUNNER
# ==============================================================================

WORKFLOW_EVENTS = {"veille": "generate_report", "podcast": "generate_podcast"}


def orchestrer_run(
    mode: str = "both",
    chat_id: Optional[str] = None,
    limite: int = 15,
    duree: float = 3.0,
    source: str = "manual",
    force: bool = False,
    queue_id: Optional[str] = None,
    cache_key: Optional[str] = None,
    kv: Optional[CloudflareKV] = None,
    output_dir: Optional[Path | str] = None,
    execution_id: Optional[str] = None,
) -> int:
    """Orchestre un run complet avec Architecture A (clés indépendantes et cache 6h)."""
    # Dossier de sortie isolé par exécution pour éviter tout chevauchement en concurrence
    if output_dir:
        dossier_sortie = Path(output_dir)
    elif execution_id:
        dossier_sortie = OUTPUT_DIR / f"run_{execution_id}"
    else:
        dossier_sortie = OUTPUT_DIR
    dossier_sortie.mkdir(parents=True, exist_ok=True)

    # Validation et bornage strict des paramètres
    try:
        limite = max(1, min(30, int(limite)))
    except (ValueError, TypeError):
        limite = 15

    try:
        duree = max(3.0, min(20.0, float(duree)))
    except (ValueError, TypeError):
        duree = 3.0

    import re
    if chat_id and not re.match(r"^(@?[A-Za-z0-9_-]{1,64}|-?\d+)$", str(chat_id).strip()):
        logger.warning(f"Identifiant chat_id invalide ignoré : {chat_id}")
        chat_id = None

    debut_ts = time.time()
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_par_defaut = os.getenv("TELEGRAM_CHAT_ID")
    chat_principal = chat_id or chat_par_defaut

    notifier = Notifier(token, chat_principal)
    if kv is None:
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
        mode = "both"
        source = "schedule"
        force = True

    # Clé de cache canonique
    if not cache_key:
        cache_key = calculer_cache_key(mode=mode, limite=limite, duree=duree)

    # Récupération des demandes enregistrées pour ce calcul dans KV
    demandes_calcul = []
    if kv.est_configure and source != "schedule":
        demandes_calcul = kv.lister_demandes_pour_calcul(cache_key)
        for d in demandes_calcul:
            kv.mettre_a_jour_demande(d["key"], {"etat": "running", "job_id": os.getenv("GITHUB_RUN_ID")})
        logger.info(f"{len(demandes_calcul)} demande(s) rattachée(s) au calcul {cache_key}.")

    def _nettoyer_apres_job(succes: bool) -> None:
        """Libère le verrou inflight et déclenche le prochain calcul si présent."""
        try:
            if kv.est_configure:
                kv.liberer_inflight(cache_key)
                kv.liberer_verrou_running()
                if queue_id:
                    kv.supprimer_demande_file(queue_id)
        except Exception as e:
            logger.warning(f"Erreur nettoyage après job : {e}")

        # Déclencher le prochain calcul distinct en attente si disponible
        if kv.est_configure and source != "schedule":
            try:
                en_attente = kv.lister_toutes_demandes_en_attente()
                if en_attente:
                    prochaine = en_attente[0]["data"]
                    prochaine_key = prochaine.get("cache_key")
                    if prochaine_key and not kv.verifier_inflight(prochaine_key):
                        payload_next = {
                            "command": prochaine.get("type", "veille"),
                            "cache_key": prochaine_key,
                            "limite": prochaine.get("params", {}).get("limite", 15),
                            "duree": prochaine.get("params", {}).get("duree", 3),
                            "chat_id": prochaine.get("chat_id", ""),
                            "req_id": prochaine.get("id", ""),
                        }
                        kv.poser_inflight(prochaine_key, job_id="chain")
                        ok = kv.declencher_dispatch_github(payload_next)
                        if ok:
                            logger.info(f"Prochain calcul déclenché : {prochaine_key}")
                        else:
                            kv.liberer_inflight(prochaine_key)
            except Exception as e:
                logger.warning(f"Erreur déclenchement calcul suivant : {e}")

    # 1. Vérification du cache partagé KV (< 6h) si non forcé
    if not force and kv.est_configure:
        res_cache = kv.lire_resultat_cache(cache_key)
        if res_cache:
            fid_pdf = res_cache.get("pdf_file_id")
            fid_audio = res_cache.get("audio_file_id")
            if (mode in ("report", "veille") and fid_pdf) or (mode == "podcast" and fid_audio):
                logger.info(f"Résultat valide en cache partagé KV ({cache_key}). Envoi direct.")
                fichiers_cache = {}
                if fid_pdf:
                    fichiers_cache["pdf"] = fid_pdf
                if fid_audio:
                    fichiers_cache["audio"] = fid_audio

                destinataires_cache = determiner_destinataires_eligibles(
                    chat_principal=chat_principal,
                    demandes_calcul=demandes_calcul,
                    source=source,
                    mode=mode,
                    kv=kv,
                )

                recap_cache = {
                    "nb_articles": res_cache.get("articles_count", 0),
                    "resume_podcast": res_cache.get("recap", ""),
                    "top_articles": [],
                    "sources_inactives": [],
                    "duree_secondes": 0.5,
                    "ia_active": True,
                }
                statuts_c = diffuser_resultats(
                    notifier,
                    destinataires_cache,
                    fichiers_cache,
                    recap_cache,
                    kv,
                    mention_cache="Résultat récent réutilisé depuis le cache (6 h).",
                    mode=mode,
                )
                for d in demandes_calcul:
                    cid = d["data"].get("chat_id")
                    if statuts_c.get(str(cid)) or statuts_c.get(cid):
                        kv.marquer_demande_terminee(d["key"], {"chat_id": cid, "cache": True})
                _nettoyer_apres_job(succes=True)
                return 0

    # 2. Vérification du cache local (< 6h) si non forcé
    if not force and mode != "podcast":
        cache_info = verifier_cache_existant(age_max_heures=6.0, cache_key=cache_key, mode=mode, output_dir=dossier_sortie)
        cache_complet = cache_info and cache_info.get("pdf_path") and cache_info["pdf_path"].is_file()
        if cache_complet:
            logger.info(f"Cache local valide trouvé ({cache_info['age_heures']}h). Envoi direct.")
            destinataires_cache = determiner_destinataires_eligibles(
                chat_principal=chat_principal,
                demandes_calcul=demandes_calcul,
                source=source,
                mode=mode,
                kv=kv,
            )

            fichiers_cache = {"pdf": cache_info["pdf_path"]}
            recap_cache = {
                "nb_articles": cache_info["meta"].get("articles_count", 0),
                "top_articles": [],
                "sources_inactives": [],
                "duree_secondes": 0.5,
                "ia_active": cache_info["meta"].get("ia_resumes_disponibles", False),
            }
            statuts_c = diffuser_resultats(
                notifier,
                destinataires_cache,
                fichiers_cache,
                recap_cache,
                kv,
                mention_cache=f"Rapport déjà généré il y a {cache_info['age_heures']} h.",
                mode=mode,
            )
            for d in demandes_calcul:
                cid = d["data"].get("chat_id")
                if statuts_c.get(str(cid)) or statuts_c.get(cid):
                    kv.marquer_demande_terminee(d["key"], {"chat_id": cid, "cache_local": True})
            _nettoyer_apres_job(succes=True)
            return 0

    # 3. Callback de progression en direct (sur le chat_principal)
    def progression_cb(etape: str, data: dict):
        texte = formater_message_progression(etape, data)
        notifier.mettre_a_jour_progression(texte)

    progression_cb("config", {})
    code_retour = 0
    succes_job = False

    try:
        # 4. Exécution ciblée du pipeline (pas de podcast en mode report, pas de rapport en mode podcast)
        try:
            pipeline_res = run_pipeline(
                limite=limite,
                theme="robotique_sante",
                domaine_podcast="robotique appliquée à la santé",
                progress_callback=progression_cb,
                duree_podcast_minutes=duree,
                generer_rapport=(mode in ("report", "both")),
                generer_podcast=(mode in ("podcast", "both")),
                generer_audio=(mode in ("podcast", "both")),
                output_dir=dossier_sortie,
            )
        except Exception as e:
            logger.exception("Échec critique du pipeline")
            notifier.notifier_erreur("Pipeline principal", str(e))
            for d in demandes_calcul:
                kv.marquer_demande_echec(d["key"], str(e))
            return 1

        # Vérification des résultats obligatoires
        succes_rapport = bool(pipeline_res.get("pdf_path") and Path(pipeline_res["pdf_path"]).is_file())
        succes_podcast = bool(pipeline_res.get("podcast_script_path") and Path(pipeline_res["podcast_script_path"]).is_file())

        if mode == "report" and not succes_rapport:
            notifier.notifier_erreur("Génération du rapport", "Aucun PDF produit")
            for d in demandes_calcul:
                kv.marquer_demande_echec(d["key"], "Aucun PDF produit")
            return 1

        if mode == "podcast" and not succes_podcast:
            notifier.notifier_erreur("Génération du podcast", "Aucun script produit")
            for d in demandes_calcul:
                kv.marquer_demande_echec(d["key"], "Aucun script produit")
            return 1

        if mode == "both" and not (succes_rapport or succes_podcast):
            notifier.notifier_erreur("Veille complète", "Ni rapport ni podcast n'ont pu être générés")
            for d in demandes_calcul:
                kv.marquer_demande_echec(d["key"], "Échec veille complète")
            return 1

        # 5. Audio Kokoro-82M
        audio_path = None
        if succes_podcast:
            if pipeline_res.get("podcast_audio_path") and Path(pipeline_res["podcast_audio_path"]).is_file():
                audio_path = Path(pipeline_res["podcast_audio_path"])
            else:
                audio_path = generer_audio_si_active(Path(pipeline_res["podcast_script_path"]), output_dir=dossier_sortie)

        # En mode podcast strict : si l'audio MP3 a échoué, déclarer l'échec et ne pas envoyer de PDF
        if mode == "podcast" and not audio_path:
            logger.error("Mode podcast : fichier audio MP3 introuvable ou en échec.")
            msg_err_audio = "L'épisode audio MP3 n'a pas pu être produit par Kokoro-82M."
            notifier.send(f"❌ <b>Échec de génération du podcast :</b> {msg_err_audio}")
            for d in demandes_calcul:
                kv.marquer_demande_echec(d["key"], msg_err_audio)
            return 1

        progression_cb("envoi_debut", {})

        # 6. Détermination stricte des destinataires
        destinataires = determiner_destinataires_eligibles(
            chat_principal=chat_principal,
            demandes_calcul=demandes_calcul,
            source=source,
            mode=mode,
            kv=kv,
        )

        sources_inactives = [
            sid for sid, st in pipeline_res.get("statuts_sources", {}).items()
            if not st.get("active") or st.get("erreur")
        ]

        fichiers = {}
        if mode == "report":
            if succes_rapport:
                fichiers["pdf"] = Path(pipeline_res["pdf_path"])
        elif mode == "podcast":
            if audio_path:
                fichiers["audio"] = audio_path
        else:  # both / schedule
            if succes_rapport:
                fichiers["pdf"] = Path(pipeline_res["pdf_path"])
                if pipeline_res.get("md_path") and Path(pipeline_res["md_path"]).is_file():
                    fichiers["md"] = Path(pipeline_res["md_path"])
            if succes_podcast:
                if pipeline_res.get("podcast_script_path") and Path(pipeline_res["podcast_script_path"]).is_file():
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

        # 7. Diffusion et vérification des livraisons
        statuts_livraison = diffuser_resultats(notifier, destinataires, fichiers, recap_data, kv, mode=mode)
        progression_cb("termine", {})

        # 8. Mise à jour de l'état des demandes KV selon la livraison effective
        cached_ids = recap_data.get("cached_file_ids", {})
        for d in demandes_calcul:
            cid = d["data"].get("chat_id")
            if statuts_livraison.get(str(cid)) or statuts_livraison.get(cid):
                kv.marquer_demande_terminee(
                    d["key"],
                    delivery_info={
                        "chat_id": cid,
                        "file_id": cached_ids.get("pdf") or cached_ids.get("audio"),
                        "ts": int(time.time() * 1000),
                    },
                )
                logger.info(f"Demande {d['key']} livrée avec succès et marquée completed.")
            else:
                kv.marquer_demande_echec(d["key"], erreur="Échec de confirmation de livraison Telegram")
                logger.warning(f"Demande {d['key']} : échec de confirmation de livraison.")

        # 9. Enregistrement du résultat dans le cache partagé KV (6h)
        # Condition stricte : seul un résultat dont le livrable obligatoire a été confirmé peut être mis en cache
        livrable_valide = False
        if mode in ("report", "veille") and cached_ids.get("pdf"):
            livrable_valide = True
        elif mode == "podcast" and cached_ids.get("audio"):
            livrable_valide = True
        elif mode in ("both", "schedule") and (cached_ids.get("pdf") or cached_ids.get("audio")):
            livrable_valide = True

        if kv.est_configure and livrable_valide and any(statuts_livraison.values()):
            cache_payload = {
                "cache_key": cache_key,
                "type": mode,
                "generated_at": int(time.time() * 1000),
                "pdf_file_id": cached_ids.get("pdf"),
                "audio_file_id": cached_ids.get("audio"),
                "articles_count": pipeline_res.get("articles_count", 0),
            }
            kv.enregistrer_resultat_cache(cache_key, cache_payload, ttl_secondes=CACHE_TTL_SEC)
            logger.info(f"Résultat pour {cache_key} mis en cache partagé KV (TTL {CACHE_TTL_SEC}s).")

        # Échec partiel : rapport OK mais podcast indisponible (uniquement en mode both)
        if mode == "both" and not succes_podcast and succes_rapport:
            logger.warning("Échec partiel : rapport OK mais podcast indisponible.")
            notifier.send("⚠️ <i>Note : Le rapport est disponible mais le podcast n'a pas pu être généré lors de cette session.</i>")

        succes_job = True
        code_retour = 0

    finally:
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
    parser.add_argument("--duree", type=float, default=3.0, help="Durée cible du podcast en minutes")
    parser.add_argument(
        "--source",
        choices=["manual", "schedule", "telegram"],
        default="manual",
        help="Origine du déclenchement",
    )
    parser.add_argument("--force", action="store_true", help="Ignorer le cache et forcer la régénération")
    parser.add_argument("--queue-id", type=str, default=None, help="UUID de la demande dans la file KV")
    parser.add_argument("--cache-key", type=str, default=None, help="Clé de cache canonique du calcul")
    parser.add_argument("--output-dir", type=str, default=None, help="Dossier de sortie dédié pour ce run")
    parser.add_argument("--execution-id", type=str, default=None, help="Identifiant d'exécution unique pour isoler les sorties")

    args = parser.parse_args()

    code_retour = orchestrer_run(
        mode=args.mode,
        chat_id=args.chat_id,
        limite=args.limite,
        duree=args.duree,
        source=args.source,
        force=args.force,
        queue_id=args.queue_id,
        cache_key=args.cache_key,
        output_dir=args.output_dir,
        execution_id=args.execution_id,
    )
    sys.exit(code_retour)


if __name__ == "__main__":
    main()
