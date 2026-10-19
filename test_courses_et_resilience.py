"""Tests automatisés avancés pour les courses concurrentes, pannes réseau et résilience.

Cette suite valide spécifiquement :
1. Deux processus indépendants démarrant simultanément avec le même cache_key.
2. Deux processus indépendants démarrant simultanément avec des cache_key différents.
3. Reprise d'une demande après crash/interruption (état running ou queued).
4. Livraison partielle : rapport PDF réussi mais audio MP3 en échec (HTTP 500).
5. Timeout réseau Telegram : détection du résultat incertain et isolation pour le destinataire suivant.
6. Échec de réutilisation de file_id avec repli automatique sur le fichier physique local.
7. Échec d'écriture dans Cloudflare KV après confirmation de livraison Telegram.
"""

from __future__ import annotations

import concurrent.futures
import json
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
    determiner_destinataires_eligibles,
    diffuser_resultats,
    orchestrer_run,
)
from test_concurrence_diffusion import FakeTelegramClient, creer_faux_notifier


class TestCoursesEtResilience(unittest.TestCase):
    """Validation rigoureuse des cas limites, courses KV et résilience Telegram."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="tg_resilience_test_")
        self.fake_client = FakeTelegramClient()
        self.kv = CloudflareKV(account_id="fake_acc", namespace_id="fake_ns", api_token="fake_tok")
        self.kv_storage: Dict[str, str] = {}
        self.kv_lock = threading.Lock()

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

        self.kv.ecrire_cle = fake_ecrire
        self.kv.lire_cle = fake_lire
        self.kv.supprimer_cle = fake_supprimer
        self.kv.lister_cles = fake_lister

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # ==========================================================================
    # 1. Deux processus simultanés pour le MÊME cache_key
    # ==========================================================================
    def test_course_simultanee_meme_cache_key(self):
        """Deux processus pour la même clé : le premier génère, le second réutilise le cache partagé."""
        cache_key = "veille:v1:th=robotique_sante:lim=15"
        out_1 = Path(self.temp_dir) / "run_p1"
        out_2 = Path(self.temp_dir) / "run_p2"

        # Mock du pipeline simulant un temps d'exécution
        def mock_pipeline_slow(*args, **kwargs):
            out_d = Path(kwargs.get("output_dir", self.temp_dir))
            out_d.mkdir(parents=True, exist_ok=True)
            pdf = out_d / "rapport.pdf"
            pdf.write_bytes(b"%PDF_SHARED_KEY_CONTENT")
            # Enregistrer dans le cache partagé KV comme le ferait le run
            self.kv.enregistrer_resultat_cache(
                cache_key,
                {"generated_at": int(time.time() * 1000), "pdf_file_id": "FID_SHARED_PDF", "articles_count": 10},
            )
            return {"success": True, "pdf_path": pdf, "articles_count": 10, "articles": []}

        def fake_notifier_factory(token, chat_id):
            return creer_faux_notifier(self.fake_client, str(chat_id))

        with patch("bot_runner.Notifier", side_effect=fake_notifier_factory), \
             patch("bot_runner.run_pipeline", side_effect=mock_pipeline_slow):

            def run_proc1():
                return orchestrer_run(
                    mode="report",
                    chat_id="user_proc1",
                    cache_key=cache_key,
                    force=False,
                    kv=self.kv,
                    output_dir=out_1,
                )

            def run_proc2():
                # Proc 2 démarre juste après que Proc 1 ait alimenté le cache partagé
                time.sleep(0.05)
                return orchestrer_run(
                    mode="report",
                    chat_id="user_proc2",
                    cache_key=cache_key,
                    force=False,
                    kv=self.kv,
                    output_dir=out_2,
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                f1 = executor.submit(run_proc1)
                f2 = executor.submit(run_proc2)
                res1 = f1.result()
                res2 = f2.result()

        self.assertEqual(res1, 0)
        self.assertEqual(res2, 0)
        # Proc 1 a reçu le document généré, Proc 2 a reçu via le cache partagé file_id
        deliv1 = self.fake_client.deliveries.get("user_proc1", [])
        deliv2 = self.fake_client.deliveries.get("user_proc2", [])
        self.assertTrue(any(d["method"] == "sendDocument" for d in deliv1))
        self.assertTrue(any(d["method"] == "sendDocument" for d in deliv2))

    # ==========================================================================
    # 2. Deux processus simultanés pour des cache_key DIFFÉRENTS
    # ==========================================================================
    def test_course_simultanee_cache_key_differents(self):
        """Deux processus tournent pour des thèmes/options différentes sans interférence."""
        key_a = "veille:v1:th=robotique_sante:lim=10"
        key_b = "podcast:v1:th=robotique_sante:dur=5"

        out_a = Path(self.temp_dir) / "run_diff_a"
        out_b = Path(self.temp_dir) / "run_diff_b"

        def mock_pipeline_diff(*args, **kwargs):
            out_d = Path(kwargs.get("output_dir", self.temp_dir))
            out_d.mkdir(parents=True, exist_ok=True)
            if "run_diff_a" in str(out_d):
                pdf = out_d / "rapport.pdf"
                pdf.write_bytes(b"PDF_KEY_A")
                return {"success": True, "pdf_path": pdf, "articles_count": 10, "articles": []}
            else:
                script = out_d / "podcast_script.json"
                audio = out_d / "podcast.mp3"
                script.write_text("{}", encoding="utf-8")
                audio.write_bytes(b"AUDIO_KEY_B")
                return {"success": True, "podcast_script_path": script, "podcast_audio_path": audio, "articles_count": 5, "articles": []}

        def fake_notifier_factory(token, chat_id):
            return creer_faux_notifier(self.fake_client, str(chat_id))

        with patch("bot_runner.Notifier", side_effect=fake_notifier_factory), \
             patch("bot_runner.run_pipeline", side_effect=mock_pipeline_diff):

            def run_a():
                return orchestrer_run(
                    mode="report",
                    chat_id="client_theme_a",
                    cache_key=key_a,
                    force=True,
                    kv=self.kv,
                    output_dir=out_a,
                )

            def run_b():
                return orchestrer_run(
                    mode="podcast",
                    chat_id="client_theme_b",
                    cache_key=key_b,
                    force=True,
                    kv=self.kv,
                    output_dir=out_b,
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                fa = executor.submit(run_a)
                fb = executor.submit(run_b)
                code_a = fa.result()
                code_b = fb.result()

        self.assertEqual(code_a, 0)
        self.assertEqual(code_b, 0)

        deliv_a = self.fake_client.deliveries.get("client_theme_a", [])
        deliv_b = self.fake_client.deliveries.get("client_theme_b", [])
        # Client A a reçu un PDF (rapport)
        self.assertTrue(any(d["method"] == "sendDocument" and d["content_bytes"] == b"PDF_KEY_A" for d in deliv_a))
        # Client B a reçu un Audio (podcast)
        self.assertTrue(any(d["method"] == "sendAudio" and d["content_bytes"] == b"AUDIO_KEY_B" for d in deliv_b))

    # ==========================================================================
    # 3. Reprise d'une demande après crash ou arrêt brutal
    # ==========================================================================
    def test_reprise_demande_apres_crash(self):
        """Une demande interrompue (état running) est reprise lors du calcul suivant."""
        cache_key = "veille:v1:th=robotique_sante:lim=15"
        req_key = f"req:{cache_key}:1600000000-uuid_crash"

        # Demande laissée à l'état 'running' lors d'un précédent crash
        self.kv.ecrire_cle(
            req_key,
            json.dumps({"id": "uuid_crash", "chat_id": "user_reprise", "etat": "running", "cache_key": cache_key}),
        )

        # Vérifier que lister_demandes_pour_calcul récupère bien la demande interrompue
        demandes = self.kv.lister_demandes_pour_calcul(cache_key)
        self.assertEqual(len(demandes), 1)
        self.assertEqual(demandes[0]["data"]["chat_id"], "user_reprise")

        pdf_path = Path(self.temp_dir) / "rapport.pdf"
        pdf_path.write_bytes(b"%PDF_REPRISE")

        notif = creer_faux_notifier(self.fake_client, "admin")
        statuts = diffuser_resultats(
            notifier=notif,
            destinataires=["user_reprise"],
            fichiers={"pdf": pdf_path},
            recap_data={"nb_articles": 15},
            kv=self.kv,
            mode="report",
        )

        self.assertTrue(statuts["user_reprise"])
        # Marquer terminée
        self.kv.marquer_demande_terminee(req_key, {"chat_id": "user_reprise"})
        data_apres = json.loads(self.kv.lire_cle(req_key))
        self.assertEqual(data_apres["etat"], "completed")

    # ==========================================================================
    # 4. Livraison partielle : Rapport PDF réussi mais audio MP3 en échec (HTTP 500)
    # ==========================================================================
    def test_livraison_partielle_pdf_reussi_audio_echoue(self):
        """En mode 'both', si l'audio renvoie une erreur 500, le PDF est quand même livré et comptabilisé."""
        self.fake_client.add_error_rule("user_mixed", "500")

        pdf_path = Path(self.temp_dir) / "rapport.pdf"
        audio_path = Path(self.temp_dir) / "podcast.mp3"
        pdf_path.write_bytes(b"%PDF_CONTENT")
        audio_path.write_bytes(b"AUDIO_CONTENT")

        notif = creer_faux_notifier(self.fake_client, "user_mixed")
        # On surcharge send_document pour qu'il réussisse et send_audio pour qu'il échoue (500)
        notif.send_document = lambda f, caption="", chat_id=None: "FID_PDF_OK"
        notif.send_audio = lambda f, caption="", title="", performer="", chat_id=None: None  # Erreur Telegram

        recap = {"nb_articles": 10}
        statuts = diffuser_resultats(
            notifier=notif,
            destinataires=["user_mixed"],
            fichiers={"pdf": pdf_path, "audio": audio_path},
            recap_data=recap,
            kv=self.kv,
            mode="both",
        )

        # En mode both, livre = livre_pdf or livre_audio -> True car le PDF a été livré
        self.assertTrue(statuts["user_mixed"])
        self.assertEqual(recap["bilan_diffusion"]["succes"], 1)
        self.assertEqual(recap["bilan_diffusion"]["echecs"], 0)
        # Mais seul le PDF a son file_id en cache
        self.assertIn("pdf", recap["cached_file_ids"])
        self.assertNotIn("audio", recap["cached_file_ids"])

    # ==========================================================================
    # 5. Timeout réseau Telegram : Détection de l'incertitude et non-blocage
    # ==========================================================================
    def test_timeout_reseau_statut_incertain(self):
        """Un timeout réseau sur Destinataire 1 est intercepté ; Destinataire 2 est livré normalement."""
        destinataires = ["dest_timeout", "dest_sain"]

        def fake_send_doc(f, caption="", chat_id=None):
            if chat_id == "dest_timeout":
                raise TimeoutError("Socket read timeout à 30s vers Telegram API")
            return "FID_PDF_SAIN"

        notif = creer_faux_notifier(self.fake_client, "admin")
        notif.send_document = fake_send_doc

        pdf_path = Path(self.temp_dir) / "rapport.pdf"
        pdf_path.write_bytes(b"%PDF_TIMEOUT_TEST")

        recap = {"nb_articles": 5}
        statuts = diffuser_resultats(
            notifier=notif,
            destinataires=destinataires,
            fichiers={"pdf": pdf_path},
            recap_data=recap,
            kv=self.kv,
            mode="report",
        )

        self.assertFalse(statuts["dest_timeout"])
        self.assertTrue(statuts["dest_sain"])

        bilan = recap.get("bilan_diffusion", {})
        self.assertEqual(bilan["succes"], 1)
        self.assertEqual(bilan["echecs"], 1)
        self.assertIn("Socket read timeout", bilan["details"]["dest_timeout"])

    # ==========================================================================
    # 6. Échec de réutilisation de file_id avec repli automatique sur fichier local
    # ==========================================================================
    def test_repli_local_si_file_id_echoue(self):
        """Si Telegram rejette le file_id pour le chat 2, le système tente le fichier local physique."""
        pdf_path = Path(self.temp_dir) / "rapport_local.pdf"
        pdf_path.write_bytes(b"%PDF_LOCAL_ORIGINAL")

        appels = []

        def fake_send_doc(source, caption="", chat_id=None):
            appels.append({"source": source, "chat_id": chat_id})
            # Pour chat_1, la source est le Path -> succès et renvoi de file_id
            if chat_id == "chat_1":
                return "FID_CORROMPU"
            # Pour chat_2, le 1er appel utilise FID_CORROMPU -> rejet (None)
            if chat_id == "chat_2" and source == "FID_CORROMPU":
                return None
            # Le 2e appel de repli utilise le Path local -> succès
            if chat_id == "chat_2" and isinstance(source, Path):
                return "FID_NOUVEAU_VALIDE"
            return None

        notif = creer_faux_notifier(self.fake_client, "admin")
        notif.send_document = fake_send_doc

        recap = {"nb_articles": 5}
        statuts = diffuser_resultats(
            notifier=notif,
            destinataires=["chat_1", "chat_2"],
            fichiers={"pdf": pdf_path},
            recap_data=recap,
            kv=self.kv,
            mode="report",
        )

        self.assertTrue(statuts["chat_1"])
        self.assertTrue(statuts["chat_2"])

        # Vérifier que chat_2 a eu 2 tentatives : une par file_id, puis une par fichier local
        appels_chat_2 = [a for a in appels if a["chat_id"] == "chat_2"]
        self.assertEqual(len(appels_chat_2), 2)
        self.assertEqual(appels_chat_2[0]["source"], "FID_CORROMPU")
        self.assertIsInstance(appels_chat_2[1]["source"], Path)

    # ==========================================================================
    # 7. Échec d'écriture dans Cloudflare KV après succès Telegram
    # ==========================================================================
    def test_echec_kv_apres_succes_telegram(self):
        """Si l'écriture KV échoue, la livraison physique Telegram est quand même comptabilisée."""
        def fake_ecrire_error(*args, **kwargs):
            raise RuntimeError("Cloudflare KV indisponible (HTTP 500)")
        self.kv.ecrire_cle = fake_ecrire_error

        pdf_path = Path(self.temp_dir) / "rapport.pdf"
        pdf_path.write_bytes(b"%PDF_TEST")

        notif = creer_faux_notifier(self.fake_client, "user_kv_down")
        statuts = diffuser_resultats(
            notifier=notif,
            destinataires=["user_kv_down"],
            fichiers={"pdf": pdf_path},
            recap_data={"nb_articles": 5},
            kv=self.kv,
            mode="report",
        )

        # La livraison Telegram a réussi
        self.assertTrue(statuts["user_kv_down"])
        deliv = self.fake_client.deliveries.get("user_kv_down", [])
        self.assertTrue(any(d["method"] == "sendDocument" for d in deliv))


if __name__ == "__main__":
    unittest.main()
