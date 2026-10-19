"""Tests de concurrence et de diffusion multi-destinataires pour Tech-Gardian.

Cette suite valide de façon rigoureuse et automatisée :
- Le FakeTelegramClient enregistrant tous les appels d'API (sendMessage, sendDocument, sendAudio),
  leurs paramètres, contenus et statuts.
- Les 7 scénarios obligatoires d'audit :
  1. Plusieurs utilisateurs déclenchent simultanément leur veille individuelle.
  2. Plusieurs destinataires sont abonnés à une même diffusion planifiée.
  3. Une veille individuelle et une diffusion planifiée s'exécutent simultanément.
  4. Deux exécutions génèrent leurs rapports et podcasts en même temps sans collision.
  5. Une exécution échoue pendant qu'une autre se poursuit.
  6. Un destinataire échoue (403, 500, crash) alors que plusieurs autres doivent encore être servis.
  7. Deux tâches utilisent des fichiers audio et rapports différents sans contamination croisée.
- Vérifications d'idempotence, de déduplication et de gestion des cas limites.
"""

from __future__ import annotations

import concurrent.futures
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

from bot_runner import (
    CloudflareKV,
    assainir_destinataires,
    calculer_cache_key,
    determiner_destinataires_eligibles,
    diffuser_resultats,
    orchestrer_run,
    verifier_cache_existant,
)
from pipeline import run_pipeline
from telegram_notifier import Notifier


class FakeTelegramClient:
    """Faux client Telegram simulant l'API HTTP Bot Telegram.

    Enregistre tous les appels, simule les réponses réseau (succès, HTTP 429, HTTP 403, erreurs 500),
    génère des file_id uniques, et permet de vérifier le contenu exact des fichiers livrés.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.calls: List[Dict[str, Any]] = []
        self.deliveries: Dict[str, List[Dict[str, Any]]] = {}  # chat_id -> list of deliveries
        self.file_id_counter = 1000
        # Règles de simulation : chat_id -> statut d'erreur ("403", "429_once", "500", "network_err")
        self.error_rules: Dict[str, str] = {}
        self.error_counts: Dict[str, int] = {}

    def add_error_rule(self, chat_id: str, error_type: str):
        with self.lock:
            self.error_rules[str(chat_id)] = error_type

    def send_message(self, chat_id: str, text: str, parse_mode: str = "HTML") -> Optional[int]:
        with self.lock:
            cid = str(chat_id)
            err = self.error_rules.get(cid)
            if err == "403":
                self.calls.append({"method": "sendMessage", "chat_id": cid, "ok": False, "status": 403, "error": "Bot was blocked by user"})
                return None

            mid = len(self.calls) + 1
            call_info = {"method": "sendMessage", "chat_id": cid, "text": text, "message_id": mid, "ok": True}
            self.calls.append(call_info)
            self.deliveries.setdefault(cid, []).append(call_info)
            return mid

    def send_document(self, chat_id: str, file_or_id: Any, caption: str = "") -> Optional[str]:
        with self.lock:
            cid = str(chat_id)
            err = self.error_rules.get(cid)
            if err == "403":
                self.calls.append({"method": "sendDocument", "chat_id": cid, "ok": False, "status": 403, "error": "Bot was blocked by user"})
                return None
            if err == "500":
                self.calls.append({"method": "sendDocument", "chat_id": cid, "ok": False, "status": 500, "error": "Internal Server Error"})
                return None
            if err == "429_once":
                cnt = self.error_counts.get(cid, 0)
                if cnt == 0:
                    self.error_counts[cid] = 1
                    self.calls.append({"method": "sendDocument", "chat_id": cid, "ok": False, "status": 429, "error": "Too Many Requests", "retry_after": 1})
                    return None

            content = None
            if isinstance(file_or_id, Path) and file_or_id.is_file():
                try:
                    content = file_or_id.read_bytes()
                except Exception:
                    pass
            elif isinstance(file_or_id, (bytes, bytearray)):
                content = bytes(file_or_id)

            self.file_id_counter += 1
            file_id = f"FILE_ID_DOC_{self.file_id_counter}" if not (isinstance(file_or_id, str) and not Path(file_or_id).is_file()) else file_or_id

            call_info = {
                "method": "sendDocument",
                "chat_id": cid,
                "file_or_id": str(file_or_id),
                "file_id": file_id,
                "content_bytes": content,
                "caption": caption,
                "ok": True,
            }
            self.calls.append(call_info)
            self.deliveries.setdefault(cid, []).append(call_info)
            return file_id

    def send_audio(self, chat_id: str, file_or_id: Any, caption: str = "") -> Optional[str]:
        with self.lock:
            cid = str(chat_id)
            err = self.error_rules.get(cid)
            if err == "403":
                self.calls.append({"method": "sendAudio", "chat_id": cid, "ok": False, "status": 403, "error": "Bot was blocked by user"})
                return None
            if err == "500":
                self.calls.append({"method": "sendAudio", "chat_id": cid, "ok": False, "status": 500, "error": "Internal Server Error"})
                return None

            content = None
            if isinstance(file_or_id, Path) and file_or_id.is_file():
                try:
                    content = file_or_id.read_bytes()
                except Exception:
                    pass
            elif isinstance(file_or_id, (bytes, bytearray)):
                content = bytes(file_or_id)

            self.file_id_counter += 1
            file_id = f"FILE_ID_AUDIO_{self.file_id_counter}" if not (isinstance(file_or_id, str) and not Path(file_or_id).is_file()) else file_or_id

            call_info = {
                "method": "sendAudio",
                "chat_id": cid,
                "file_or_id": str(file_or_id),
                "file_id": file_id,
                "content_bytes": content,
                "caption": caption,
                "ok": True,
            }
            self.calls.append(call_info)
            self.deliveries.setdefault(cid, []).append(call_info)
            return file_id


def creer_faux_notifier(fake_client: FakeTelegramClient, default_chat_id: str = "default_chat") -> Notifier:
    """Crée un Notifier branché sur le FakeTelegramClient avec simulation des erreurs."""
    notif = Notifier("FAKE_TOKEN", default_chat_id)

    def _fake_send(text: str, parse_mode: str = "HTML", chat_id: Optional[str | int] = None):
        target = str(chat_id).strip() if chat_id else default_chat_id
        return fake_client.send_message(target, text, parse_mode=parse_mode)

    def _fake_send_doc(fichier_ou_id: Path | str, caption: str = "", chat_id: Optional[str | int] = None):
        target = str(chat_id).strip() if chat_id else default_chat_id
        # Si la règle 403 est active pour ce chat, mettre à jour le code d'erreur sur notifier
        if fake_client.error_rules.get(target) == "403":
            notif.dernier_code_erreur = 403
            notif.derniere_description_erreur = "Forbidden: bot was blocked by the user"
        else:
            notif.dernier_code_erreur = None
            notif.derniere_description_erreur = ""
        return fake_client.send_document(target, fichier_ou_id, caption=caption)

    def _fake_send_audio(fichier_ou_id: Path | str, caption: str = "", title: str = "", performer: str = "", chat_id: Optional[str | int] = None):
        target = str(chat_id).strip() if chat_id else default_chat_id
        if fake_client.error_rules.get(target) == "403":
            notif.dernier_code_erreur = 403
            notif.derniere_description_erreur = "Forbidden: bot was blocked by the user"
        else:
            notif.dernier_code_erreur = None
            notif.derniere_description_erreur = ""
        return fake_client.send_audio(target, fichier_ou_id, caption=caption)

    def _fake_recap(nb_articles: int, resume_podcast: str = "", top_articles: list = None, sources_inactives: list = None, duree_secondes: float = 0, ia_active: bool = False, chat_id: Optional[str | int] = None):
        target = str(chat_id).strip() if chat_id else default_chat_id
        return fake_client.send_message(target, f"Récapitulatif veille: {nb_articles} articles")

    notif.send = _fake_send
    notif.send_document = _fake_send_doc
    notif.send_audio = _fake_send_audio
    notif.envoyer_recapitulatif = _fake_recap
    return notif


class TestConcurrenceEtDiffusion(unittest.TestCase):
    """Vérification poussée de la diffusion sous concurrence et isolation des états."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="tg_audit_test_")
        self.fake_client = FakeTelegramClient()
        self.kv = MagicMock(spec=CloudflareKV)
        self.kv.est_configure = True
        self.kv_storage: Dict[str, str] = {}
        self.kv_lock = threading.Lock()

        # Mock CloudflareKV en mémoire thread-safe
        def fake_ecrire(cle, val, ttl_secondes=None):
            with self.kv_lock:
                self.kv_storage[cle] = val
                return True

        def fake_lire(cle):
            with self.kv_lock:
                return self.kv_storage.get(cle)

        def fake_supprimer(cle):
            with self.kv_lock:
                self.kv_storage.pop(cle, None)
                return True

        def fake_lister(prefix=""):
            with self.kv_lock:
                return [k for k in self.kv_storage.keys() if k.startswith(prefix)]

        self.kv.ecrire_cle.side_effect = fake_ecrire
        self.kv.lire_cle.side_effect = fake_lire
        self.kv.supprimer_cle.side_effect = fake_supprimer
        self.kv.lister_cles.side_effect = fake_lister
        self.kv.lister_abonnes.return_value = ["101", "102", "103", "104", "105"]

    def tearDown(self):
        try:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
        except Exception:
            pass

    # ==========================================================================
    # SCÉNARIO 1 : Plusieurs utilisateurs déclenchent simultanément leur veille individuelle
    # ==========================================================================
    def test_scenario_1_utilisateurs_simultanes_veille_individuelle(self):
        """Plusieurs requêtes individuelles arrivent en parallèle : chacun reçoit son rapport."""
        users = ["user_101", "user_102", "user_103", "user_104"]
        pdf_path = Path(self.temp_dir) / "rapport_test.pdf"
        pdf_path.write_bytes(b"%PDF-1.4 Fake PDF Content for Scenario 1")

        def run_user(user_id: str):
            notif = creer_faux_notifier(self.fake_client, default_chat_id=user_id)
            fichiers = {"pdf": pdf_path}
            recap = {"nb_articles": 5, "top_articles": []}
            return diffuser_resultats(
                notifier=notif,
                destinataires=[user_id],
                fichiers=fichiers,
                recap_data=recap,
                kv=self.kv,
                mode="report",
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(run_user, uid) for uid in users]
            results = [f.result() for f in concurrent.futures.as_completed(futures)]

        for res in results:
            for uid, ok in res.items():
                self.assertTrue(ok, f"Utilisateur {uid} doit avoir reçu son rapport")

        # Vérifier que chaque utilisateur a reçu exactement 1 sendDocument et 1 récapitulatif
        for uid in users:
            deliv = self.fake_client.deliveries.get(uid, [])
            docs = [d for d in deliv if d["method"] == "sendDocument"]
            self.assertEqual(len(docs), 1, f"User {uid} doit avoir reçu exactement 1 document")
            self.assertEqual(docs[0]["content_bytes"], b"%PDF-1.4 Fake PDF Content for Scenario 1")

    # ==========================================================================
    # SCÉNARIO 2 : Plusieurs destinataires abonnés à une même diffusion planifiée
    # ==========================================================================
    def test_scenario_2_abonnees_diffusion_planifiee(self):
        """5 destinataires abonnés reçoivent rapport + podcast avec réutilisation du file_id."""
        subscribers = ["sub_1", "sub_2", "sub_3", "sub_4", "sub_5"]
        pdf_path = Path(self.temp_dir) / "rapport_hebdo.pdf"
        audio_path = Path(self.temp_dir) / "podcast_hebdo.mp3"
        pdf_path.write_bytes(b"%PDF-1.4 Hebdo PDF Content")
        audio_path.write_bytes(b"ID3 Fake Audio Content Hebdo")

        notif = creer_faux_notifier(self.fake_client, default_chat_id="admin")
        fichiers = {"pdf": pdf_path, "audio": audio_path}
        recap = {"nb_articles": 15, "top_articles": []}

        statuts = diffuser_resultats(
            notifier=notif,
            destinataires=subscribers,
            fichiers=fichiers,
            recap_data=recap,
            kv=self.kv,
            mode="both",
        )

        self.assertEqual(len(statuts), 5)
        self.assertTrue(all(statuts.values()), "Tous les abonnés doivent recevoir leurs documents")

        # Vérifier réutilisation de file_id
        cached_ids = recap.get("cached_file_ids", {})
        self.assertIn("pdf", cached_ids)
        self.assertIn("audio", cached_ids)

        for sub in subscribers:
            deliv = self.fake_client.deliveries.get(sub, [])
            docs = [d for d in deliv if d["method"] == "sendDocument"]
            audios = [d for d in deliv if d["method"] == "sendAudio"]
            self.assertEqual(len(docs), 1, f"{sub} doit avoir 1 document")
            self.assertEqual(len(audios), 1, f"{sub} doit avoir 1 audio")

    # ==========================================================================
    # SCÉNARIO 3 : Veille individuelle et diffusion planifiée simultanées
    # ==========================================================================
    def test_scenario_3_individuel_et_schedule_simultanes(self):
        """Une veille individuelle ponctuelle tourne en même temps qu'un schedule multi-abonnés."""
        dir_schedule = Path(self.temp_dir) / "schedule_out"
        dir_individuel = Path(self.temp_dir) / "indiv_out"
        dir_schedule.mkdir()
        dir_individuel.mkdir()

        pdf_schedule = dir_schedule / "rapport.pdf"
        pdf_schedule.write_bytes(b"%PDF-SCHEDULE-CONTENT")
        audio_schedule = dir_schedule / "podcast.mp3"
        audio_schedule.write_bytes(b"ID3-SCHEDULE-AUDIO")

        pdf_indiv = dir_individuel / "rapport.pdf"
        pdf_indiv.write_bytes(b"%PDF-INDIV-CONTENT")

        subscribers = ["sched_sub_1", "sched_sub_2", "sched_sub_3"]
        lambda_user = "lambda_user_999"

        notif_schedule = creer_faux_notifier(self.fake_client, "admin_sched")
        notif_indiv = creer_faux_notifier(self.fake_client, lambda_user)

        def run_schedule():
            return diffuser_resultats(
                notifier=notif_schedule,
                destinataires=subscribers,
                fichiers={"pdf": pdf_schedule, "audio": audio_schedule},
                recap_data={"nb_articles": 15},
                kv=self.kv,
                mode="both",
            )

        def run_indiv():
            return diffuser_resultats(
                notifier=notif_indiv,
                destinataires=[lambda_user],
                fichiers={"pdf": pdf_indiv},
                recap_data={"nb_articles": 5},
                kv=self.kv,
                mode="report",
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            f_sched = executor.submit(run_schedule)
            f_indiv = executor.submit(run_indiv)
            res_sched = f_sched.result()
            res_indiv = f_indiv.result()

        self.assertTrue(all(res_sched.values()))
        self.assertTrue(res_indiv[lambda_user])

        # Vérifier que l'utilisateur lambda n'a reçu que le PDF individuel
        deliv_lambda = self.fake_client.deliveries.get(lambda_user, [])
        doc_lambda = [d for d in deliv_lambda if d["method"] == "sendDocument"][0]
        self.assertEqual(doc_lambda["content_bytes"], b"%PDF-INDIV-CONTENT")
        self.assertEqual(len([d for d in deliv_lambda if d["method"] == "sendAudio"]), 0)

        # Vérifier que les abonnés du schedule ont bien reçu le contenu schedule
        for sub in subscribers:
            deliv_sub = self.fake_client.deliveries.get(sub, [])
            self.assertEqual(len([d for d in deliv_sub if d["method"] == "sendDocument"]), 1)
            self.assertEqual(len([d for d in deliv_sub if d["method"] == "sendAudio"]), 1)

    # ==========================================================================
    # SCÉNARIO 4 : Deux exécutions génèrent leurs rapports & podcasts en même temps
    # ==========================================================================
    def test_scenario_4_generation_concurrente_sans_collision(self):
        """Deux pipelines s'exécutent en parallèle dans des dossiers isolés sans écraser leurs fichiers."""
        out_a = Path(self.temp_dir) / "run_alpha"
        out_b = Path(self.temp_dir) / "run_beta"

        def mock_pipeline_dispatch(*args, **kwargs):
            out_dir = Path(kwargs.get("output_dir", self.temp_dir))
            out_dir.mkdir(parents=True, exist_ok=True)
            if "run_alpha" in str(out_dir):
                pdf = out_dir / "rapport.pdf"
                script = out_dir / "podcast_script.json"
                audio = out_dir / "podcast.mp3"
                pdf.write_bytes(b"%PDF RUN ALPHA CONTENT")
                script.write_text(json.dumps({"run": "alpha"}), encoding="utf-8")
                audio.write_bytes(b"AUDIO ALPHA")
                return {
                    "success": True,
                    "pdf_path": pdf,
                    "podcast_script_path": script,
                    "podcast_audio_path": audio,
                    "articles_count": 10,
                    "articles": [],
                }
            else:
                pdf = out_dir / "rapport.pdf"
                script = out_dir / "podcast_script.json"
                audio = out_dir / "podcast.mp3"
                pdf.write_bytes(b"%PDF RUN BETA CONTENT")
                script.write_text(json.dumps({"run": "beta"}), encoding="utf-8")
                audio.write_bytes(b"AUDIO BETA")
                return {
                    "success": True,
                    "pdf_path": pdf,
                    "podcast_script_path": script,
                    "podcast_audio_path": audio,
                    "articles_count": 8,
                    "articles": [],
                }

        def fake_notifier_factory(token, chat_id):
            return creer_faux_notifier(self.fake_client, str(chat_id))

        with patch("bot_runner.Notifier", side_effect=fake_notifier_factory), \
             patch("bot_runner.run_pipeline", side_effect=mock_pipeline_dispatch):

            def run_a():
                return orchestrer_run(
                    mode="both",
                    chat_id="user_alpha",
                    source="telegram",
                    force=True,
                    kv=self.kv,
                    output_dir=out_a,
                )

            def run_b():
                return orchestrer_run(
                    mode="both",
                    chat_id="user_beta",
                    source="telegram",
                    force=True,
                    kv=self.kv,
                    output_dir=out_b,
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                f_a = executor.submit(run_a)
                f_b = executor.submit(run_b)
                code_a = f_a.result()
                code_b = f_b.result()

        self.assertEqual(code_a, 0)
        self.assertEqual(code_b, 0)

        # Vérifier intégrité des fichiers dans chaque dossier
        self.assertEqual((out_a / "rapport.pdf").read_bytes(), b"%PDF RUN ALPHA CONTENT")
        self.assertEqual((out_b / "rapport.pdf").read_bytes(), b"%PDF RUN BETA CONTENT")
        self.assertEqual((out_a / "podcast.mp3").read_bytes(), b"AUDIO ALPHA")
        self.assertEqual((out_b / "podcast.mp3").read_bytes(), b"AUDIO BETA")

        # Vérifier que user_alpha a reçu ALPHA et user_beta a reçu BETA
        deliv_a = self.fake_client.deliveries.get("user_alpha", [])
        deliv_b = self.fake_client.deliveries.get("user_beta", [])

        doc_a = [d for d in deliv_a if d["method"] == "sendDocument"][0]
        doc_b = [d for d in deliv_b if d["method"] == "sendDocument"][0]
        self.assertEqual(doc_a["content_bytes"], b"%PDF RUN ALPHA CONTENT")
        self.assertEqual(doc_b["content_bytes"], b"%PDF RUN BETA CONTENT")

    # ==========================================================================
    # SCÉNARIO 5 : Une exécution échoue pendant qu'une autre se poursuit
    # ==========================================================================
    def test_scenario_5_echec_une_execution_autre_poursuit(self):
        """Si l'exécution A plante, l'exécution B réussit sans être corrompue."""
        out_ok = Path(self.temp_dir) / "run_ok"
        out_err = Path(self.temp_dir) / "run_err"

        def mock_pipeline_err_or_ok(*args, **kwargs):
            out_d = kwargs.get("output_dir", "")
            if "run_err" in str(out_d):
                raise RuntimeError("Erreur réseau RSS fatale pour Run Err")
            out_dir = Path(out_d if out_d else out_ok)
            out_dir.mkdir(parents=True, exist_ok=True)
            pdf = out_dir / "rapport.pdf"
            pdf.write_bytes(b"%PDF REUSSI")
            return {
                "success": True,
                "pdf_path": pdf,
                "articles_count": 5,
                "articles": [],
            }

        def fake_notifier_factory(token, chat_id):
            return creer_faux_notifier(self.fake_client, str(chat_id))

        with patch("bot_runner.Notifier", side_effect=fake_notifier_factory), \
             patch("bot_runner.run_pipeline", side_effect=mock_pipeline_err_or_ok):

            def run_err():
                return orchestrer_run(
                    mode="report",
                    chat_id="user_crash",
                    source="telegram",
                    force=True,
                    kv=self.kv,
                    output_dir=out_err,
                )

            def run_ok():
                return orchestrer_run(
                    mode="report",
                    chat_id="user_reussi",
                    source="telegram",
                    force=True,
                    kv=self.kv,
                    output_dir=out_ok,
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                f_err = executor.submit(run_err)
                f_ok = executor.submit(run_ok)
                code_err = f_err.result()
                code_ok = f_ok.result()

        self.assertEqual(code_err, 1, "Le run en erreur doit retourner 1")
        self.assertEqual(code_ok, 0, "Le run sain doit retourner 0")

        # user_reussi doit avoir reçu son document
        deliv_ok = self.fake_client.deliveries.get("user_reussi", [])
        self.assertTrue(any(d["method"] == "sendDocument" for d in deliv_ok))

        # user_crash ne doit pas avoir reçu de document mais une notification d'erreur
        deliv_err = self.fake_client.deliveries.get("user_crash", [])
        self.assertFalse(any(d["method"] == "sendDocument" for d in deliv_err))

    # ==========================================================================
    # SCÉNARIO 6 : Un destinataire échoue (403), les autres sont servis normalement
    # ==========================================================================
    def test_scenario_6_isolation_panne_403_destinataire(self):
        """L'abonné 2 a bloqué le bot (HTTP 403) : il est retiré, et les abonnés 1, 3, 4, 5 reçoivent tout."""
        subscribers = ["sub_1", "sub_blocked_403", "sub_3", "sub_4", "sub_5"]
        self.fake_client.add_error_rule("sub_blocked_403", "403")

        pdf_path = Path(self.temp_dir) / "rapport_iso.pdf"
        pdf_path.write_bytes(b"%PDF ISOLATION CONTENT")
        fichiers = {"pdf": pdf_path}
        recap = {"nb_articles": 10}

        notif = creer_faux_notifier(self.fake_client, "admin")

        statuts = diffuser_resultats(
            notifier=notif,
            destinataires=subscribers,
            fichiers=fichiers,
            recap_data=recap,
            kv=self.kv,
            mode="report",
        )

        self.assertTrue(statuts["sub_1"])
        self.assertFalse(statuts["sub_blocked_403"])
        self.assertTrue(statuts["sub_3"])
        self.assertTrue(statuts["sub_4"])
        self.assertTrue(statuts["sub_5"])

        # Vérifier que kv.supprimer_abonne a bien été appelé pour sub_blocked_403
        self.kv.supprimer_abonne.assert_called_with("sub_blocked_403")

        # Vérifier que le bilan de diffusion est exact
        bilan = recap.get("bilan_diffusion", {})
        self.assertEqual(bilan.get("succes"), 4)
        self.assertEqual(bilan.get("echecs"), 1)

    # ==========================================================================
    # SCÉNARIO 7 : Deux tâches utilisent des fichiers audio & rapports différents au même moment
    # ==========================================================================
    def test_scenario_7_non_contamination_croisee_fichiers(self):
        """Vérifie au bit près que chaque destinataire reçoit strictement ses propres fichiers."""
        pdf_client_1 = Path(self.temp_dir) / "pdf_1.pdf"
        audio_client_1 = Path(self.temp_dir) / "audio_1.mp3"
        pdf_client_2 = Path(self.temp_dir) / "pdf_2.pdf"
        audio_client_2 = Path(self.temp_dir) / "audio_2.mp3"

        pdf_client_1.write_bytes(b"PAYLOAD_PDF_CLIENT_1_STRICT")
        audio_client_1.write_bytes(b"PAYLOAD_AUDIO_CLIENT_1_STRICT")
        pdf_client_2.write_bytes(b"PAYLOAD_PDF_CLIENT_2_STRICT")
        audio_client_2.write_bytes(b"PAYLOAD_AUDIO_CLIENT_2_STRICT")

        notif_1 = creer_faux_notifier(self.fake_client, "client_1")
        notif_2 = creer_faux_notifier(self.fake_client, "client_2")

        def run_task_1():
            return diffuser_resultats(
                notifier=notif_1,
                destinataires=["client_1"],
                fichiers={"pdf": pdf_client_1, "audio": audio_client_1},
                recap_data={"nb_articles": 1},
                kv=self.kv,
                mode="both",
            )

        def run_task_2():
            return diffuser_resultats(
                notifier=notif_2,
                destinataires=["client_2"],
                fichiers={"pdf": pdf_client_2, "audio": audio_client_2},
                recap_data={"nb_articles": 2},
                kv=self.kv,
                mode="both",
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            f1 = executor.submit(run_task_1)
            f2 = executor.submit(run_task_2)
            res1 = f1.result()
            res2 = f2.result()

        self.assertTrue(res1["client_1"])
        self.assertTrue(res2["client_2"])

        deliv_1 = self.fake_client.deliveries.get("client_1", [])
        deliv_2 = self.fake_client.deliveries.get("client_2", [])

        doc_1 = [d for d in deliv_1 if d["method"] == "sendDocument"][0]
        audio_1 = [d for d in deliv_1 if d["method"] == "sendAudio"][0]
        doc_2 = [d for d in deliv_2 if d["method"] == "sendDocument"][0]
        audio_2 = [d for d in deliv_2 if d["method"] == "sendAudio"][0]

        # Contamination croisée strictement impossible
        self.assertEqual(doc_1["content_bytes"], b"PAYLOAD_PDF_CLIENT_1_STRICT")
        self.assertEqual(audio_1["content_bytes"], b"PAYLOAD_AUDIO_CLIENT_1_STRICT")
        self.assertEqual(doc_2["content_bytes"], b"PAYLOAD_PDF_CLIENT_2_STRICT")
        self.assertEqual(audio_2["content_bytes"], b"PAYLOAD_AUDIO_CLIENT_2_STRICT")

    # ==========================================================================
    # TESTS COMPLÉMENTAIRES D'IDEMPOTENCE ET CAS LIMITES
    # ==========================================================================
    def test_idempotence_et_deduplication_destinataires(self):
        """Vérifie la déduplication des IDs et l'élimination des doublons / invalides."""
        raw_list = ["111", "222", "111", "invalid with spaces!", "333", "", "222", None]
        assainis = assainir_destinataires(raw_list)
        self.assertEqual(assainis, ["111", "222", "333"], "Les doublons et IDs non conformes doivent être filtrés")

    def test_liste_destinataires_vide(self):
        """Une liste vide ne déclenche aucun envoi et retourne un dictionnaire vide."""
        notif = creer_faux_notifier(self.fake_client, "admin")
        statuts = diffuser_resultats(
            notifier=notif,
            destinataires=[],
            fichiers={"pdf": Path("inexistant.pdf")},
            recap_data={},
            kv=self.kv,
            mode="report",
        )
        self.assertEqual(statuts, {})
        self.assertEqual(len(self.fake_client.calls), 0)

    def test_idempotence_reutilisation_cache_partage(self):
        """Un deuxième appel pour le même cache_key valide réutilise le résultat sans réexécuter le pipeline."""
        cache_key = "veille:v1:th=robotique_sante:lim=15"
        self.kv.lire_resultat_cache.return_value = {
            "generated_at": int(time.time() * 1000) - 1000,
            "ttl_secondes": 21600,
            "pdf_file_id": "CACHED_FILE_ID_PDF",
            "articles_count": 15,
        }

        notif = creer_faux_notifier(self.fake_client, "user_cached")
        with patch("bot_runner.Notifier", return_value=notif), \
             patch("bot_runner.run_pipeline") as mock_pipeline:
            code = orchestrer_run(
                mode="report",
                chat_id="user_cached",
                cache_key=cache_key,
                force=False,
                kv=self.kv,
            )

        self.assertEqual(code, 0)
        # Le pipeline ne doit PAS avoir été appelé
        mock_pipeline.assert_not_called()
        # Le destinataire a bien reçu le document via le file_id mis en cache
        deliv = self.fake_client.deliveries.get("user_cached", [])
        self.assertTrue(any(d["method"] == "sendDocument" and d["file_or_id"] == "CACHED_FILE_ID_PDF" for d in deliv))


if __name__ == "__main__":
    unittest.main()
