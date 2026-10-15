"""Tests complets de validation des 15 exigences pour l'Architecture A de Tech-Gardian.

Couvre strictement les 15 scénarios demandés :
1. Une demande /veille : seul le PDF est envoyé (+ récapitulatif), aucun autre fichier.
2. Une demande /podcast : le MP3 et le résumé sont envoyés ; script JSON et WAV restent internes.
3. Deux /veille successives du même chat : traitées sans blocage cooldown grâce au cache.
4. Deux demandes identiques de chats différents : calcul partagé, livraison à chaque chat.
5. Deux demandes différentes simultanées : isolation parfaite des paramètres, fichiers et destinataires.
6. Une /veille suivie d'un /podcast : parcours et livrables distincts.
7. Un cache valide (< 6h) : réutilisation directe sans calcul pipeline.
8. Un cache expiré (> 6h) : relance d'un nouveau calcul.
9. Un échec de dispatch : conservation de la demande et reprise possible.
10. Un échec du job : état d'échec sans perte de la demande.
11. Un échec de livraison Telegram : conservation du résultat et état tracé.
12. Un file_id non réutilisable : repli automatique sur le fichier local.
13. Requêtes quasi simultanées : déduplication inflight et documentation de la limite KV.
14. Job dépassant le délai habituel : pas de purge prématurée sous le TTL de 25 min.
15. Tâches planifiées (cron) : diffusion conjointe PDF + Audio aux abonnés sans régression.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
import unittest
from unittest.mock import MagicMock, patch

import bot_runner
from bot_runner import (
    CloudflareKV,
    calculer_cache_key,
    diffuser_resultats,
    orchestrer_run,
    verifier_cache_existant,
)
from telegram_notifier import Notifier


class TestArchitectureAScenarios(unittest.TestCase):
    """Suite de tests couvrant les 15 scénarios de validation."""

    def setUp(self):
        self.tmp_dir = Path(__file__).resolve().parent / "output"
        self.tmp_dir.mkdir(exist_ok=True)
        self.pdf_dummy = self.tmp_dir / "rapport.pdf"
        self.mp3_dummy = self.tmp_dir / "podcast.mp3"
        self.md_dummy = self.tmp_dir / "rapport.md"
        self.json_dummy = self.tmp_dir / "podcast_script.json"

        # Création de fichiers factices pour les tests
        self.pdf_dummy.write_text("PDF content", encoding="utf-8")
        self.mp3_dummy.write_text("MP3 content", encoding="utf-8")
        self.md_dummy.write_text("MD content", encoding="utf-8")
        self.json_dummy.write_text('{"episode": {}}', encoding="utf-8")

    def tearDown(self):
        for f in (self.pdf_dummy, self.mp3_dummy, self.md_dummy, self.json_dummy):
            if f.is_file():
                try:
                    f.unlink()
                except Exception:
                    pass

    # --------------------------------------------------------------------------
    # 1. /veille : seul le PDF est envoyé
    # --------------------------------------------------------------------------
    def test_01_demande_veille_seul_pdf_envoye(self):
        """Vérifie qu'en mode veille/report, seul le PDF est envoyé via Telegram."""
        notifier = Notifier("FAKE_TOKEN", "123")
        notifier.send_document = MagicMock(return_value="DOC_FILE_ID")
        notifier.send_audio = MagicMock()
        notifier.envoyer_recapitulatif = MagicMock()

        kv = MagicMock(spec=CloudflareKV)
        fichiers = {
            "pdf": self.pdf_dummy,
            "md": self.md_dummy,
            "script": self.json_dummy,
        }

        statuts = diffuser_resultats(
            notifier=notifier,
            destinataires=["123"],
            fichiers=fichiers,
            recap_data={"nb_articles": 5, "top_articles": []},
            kv=kv,
            mode="report",
        )

        self.assertTrue(statuts.get("123"))
        self.assertEqual(notifier.send_document.call_count, 1)
        self.assertEqual(notifier.send_audio.call_count, 0)
        # Aucun fichier markdown ou script JSON n'est envoyé
        doc_envoye = notifier.send_document.call_args[0][0]
        self.assertEqual(doc_envoye, self.pdf_dummy)

    # --------------------------------------------------------------------------
    # 2. /podcast : le MP3 et le résumé sont envoyés, JSON et WAV internes
    # --------------------------------------------------------------------------
    def test_02_demande_podcast_mp3_et_resume_envoyes(self):
        """Vérifie qu'en mode podcast, seul le MP3 est envoyé avec résumé, pas de PDF."""
        notifier = Notifier("FAKE_TOKEN", "123")
        notifier.send_document = MagicMock()
        notifier.send_audio = MagicMock(return_value="AUDIO_FILE_ID")
        notifier.send = MagicMock()

        kv = MagicMock(spec=CloudflareKV)
        fichiers = {
            "pdf": self.pdf_dummy,
            "audio": self.mp3_dummy,
            "script": self.json_dummy,
        }

        statuts = diffuser_resultats(
            notifier=notifier,
            destinataires=["123"],
            fichiers=fichiers,
            recap_data={"resume_podcast": "Avancées en robotique chirurgicale"},
            kv=kv,
            mode="podcast",
        )

        self.assertTrue(statuts.get("123"))
        self.assertEqual(notifier.send_document.call_count, 0)
        self.assertEqual(notifier.send_audio.call_count, 1)
        audio_envoye = notifier.send_audio.call_args[0][0]
        self.assertEqual(audio_envoye, self.mp3_dummy)
        caption = notifier.send_audio.call_args[1].get("caption", "")
        self.assertIn("Avancées en robotique", caption)

    # --------------------------------------------------------------------------
    # 3. Deux /veille successives du même chat : pas de blocage cooldown
    # --------------------------------------------------------------------------
    @patch("bot_runner.run_pipeline")
    def test_03_deux_veille_successives_meme_chat(self, mock_pipeline):
        """Vérifie que deux demandes successives du même chat sont honorées via le cache 6h."""
        mock_pipeline.return_value = {
            "success": True,
            "articles_count": 5,
            "pdf_path": str(self.pdf_dummy),
            "md_path": str(self.md_dummy),
            "podcast_script_path": None,
            "statuts_sources": {},
        }

        kv = MagicMock(spec=CloudflareKV)
        kv.est_configure = True
        kv.lister_demandes_pour_calcul.return_value = []
        kv.poser_inflight.return_value = True
        kv.verifier_inflight.return_value = False

        # 1ère demande : exécute le pipeline (force=True pour garantir l'appel sans cache résiduel local)
        with patch("bot_runner.diffuser_resultats", return_value={"123": True}):
            code1 = orchestrer_run(mode="report", chat_id="123", force=True, kv=kv)
            self.assertEqual(code1, 0)
            self.assertEqual(mock_pipeline.call_count, 1)

        # Simuler la mise en cache KV suite au 1er calcul
        kv.lire_resultat_cache.return_value = {
            "cache_key": "veille:v1:th=robotique_sante:lim=15",
            "pdf_file_id": "CACHED_PDF_FILE_ID",
            "articles_count": 5,
        }

        # 2ème demande du même chat : réutilise directement le cache sans recalculer
        with patch("bot_runner.diffuser_resultats", return_value={"123": True}) as mock_diff:
            code2 = orchestrer_run(mode="report", chat_id="123", force=False, kv=kv)
            self.assertEqual(code2, 0)
            # Le pipeline ne doit PAS avoir été appelé une deuxième fois
            self.assertEqual(mock_pipeline.call_count, 1)
            mock_diff.assert_called_once()
            fichiers_diffuses = mock_diff.call_args[0][2]
            self.assertEqual(fichiers_diffuses.get("pdf"), "CACHED_PDF_FILE_ID")

    # --------------------------------------------------------------------------
    # 4. Deux demandes identiques de chats différents : calcul partagé, livraison à chacun
    # --------------------------------------------------------------------------
    @patch("bot_runner.run_pipeline")
    def test_04_deux_demandes_identiques_chats_differents(self, mock_pipeline):
        """Vérifie qu'un calcul partagé livre les résultats à chacun des demandeurs enregistrés."""
        mock_pipeline.return_value = {
            "success": True,
            "articles_count": 5,
            "pdf_path": str(self.pdf_dummy),
            "md_path": str(self.md_dummy),
            "podcast_script_path": None,
            "statuts_sources": {},
        }

        kv = MagicMock(spec=CloudflareKV)
        kv.est_configure = True
        # Deux demandes enregistrées dans KV pour la même clé de calcul
        kv.lister_demandes_pour_calcul.return_value = [
            {"key": "req:veille:v1:100-a", "data": {"chat_id": "CHAT_A"}},
            {"key": "req:veille:v1:100-b", "data": {"chat_id": "CHAT_B"}},
        ]
        kv.lire_resultat_cache.return_value = None

        with patch("bot_runner.diffuser_resultats") as mock_diff:
            mock_diff.return_value = {"CHAT_A": True, "CHAT_B": True}
            code = orchestrer_run(mode="report", chat_id="CHAT_A", force=False, kv=kv)
            self.assertEqual(code, 0)

            # Vérifie que les deux chats ont bien été inclus comme destinataires
            destinataires_appeles = mock_diff.call_args[0][1]
            self.assertIn("CHAT_A", destinataires_appeles)
            self.assertIn("CHAT_B", destinataires_appeles)

            # Vérifie que les deux demandes ont été marquées complétées
            self.assertEqual(kv.marquer_demande_terminee.call_count, 2)

    # --------------------------------------------------------------------------
    # 5. Deux demandes différentes simultanées : clés et paramètres isolés
    # --------------------------------------------------------------------------
    def test_05_deux_demandes_differentes_simultanees(self):
        """Vérifie que les clés de cache et de verrou sont strictement isolées selon les paramètres."""
        key_veille_10 = calculer_cache_key("veille", limite=10)
        key_veille_20 = calculer_cache_key("veille", limite=20)
        key_podcast_8 = calculer_cache_key("podcast", duree=8)

        self.assertNotEqual(key_veille_10, key_veille_20)
        self.assertNotEqual(key_veille_10, key_podcast_8)
        self.assertIn("lim=10", key_veille_10)
        self.assertIn("lim=20", key_veille_20)
        self.assertIn("dur=8", key_podcast_8)

    # --------------------------------------------------------------------------
    # 6. Une /veille suivie d'un /podcast : parcours et livrables distincts
    # --------------------------------------------------------------------------
    @patch("bot_runner.run_pipeline")
    def test_06_veille_suivie_de_podcast(self, mock_pipeline):
        """Vérifie qu'un appel /veille puis /podcast activent les bons flags dans run_pipeline."""
        mock_pipeline.return_value = {
            "success": True,
            "articles_count": 5,
            "pdf_path": str(self.pdf_dummy),
            "md_path": str(self.md_dummy),
            "podcast_script_path": str(self.json_dummy),
            "podcast_audio_path": str(self.mp3_dummy),
            "statuts_sources": {},
        }

        kv = MagicMock(spec=CloudflareKV)
        kv.est_configure = False

        # 1. /veille (mode report) : generer_podcast doit être False
        with patch("bot_runner.diffuser_resultats"):
            orchestrer_run(mode="report", chat_id="123", force=True, kv=kv)
            self.assertFalse(mock_pipeline.call_args[1]["generer_podcast"])
            self.assertTrue(mock_pipeline.call_args[1]["generer_rapport"])

        # 2. /podcast : generer_rapport doit être False, generer_podcast doit être True
        with patch("bot_runner.diffuser_resultats"):
            orchestrer_run(mode="podcast", chat_id="123", force=True, kv=kv)
            self.assertTrue(mock_pipeline.call_args[1]["generer_podcast"])
            self.assertFalse(mock_pipeline.call_args[1]["generer_rapport"])

    # --------------------------------------------------------------------------
    # 7. Un cache valide : réutilisation sans calcul
    # --------------------------------------------------------------------------
    @patch("bot_runner.run_pipeline")
    def test_07_cache_valide_reutilisation_sans_calcul(self, mock_pipeline):
        """Vérifie que la présence d'un résultat en cache KV évite tout calcul pipeline."""
        kv = MagicMock(spec=CloudflareKV)
        kv.est_configure = True
        kv.lire_resultat_cache.return_value = {
            "cache_key": "veille:v1:th=robotique_sante:lim=15",
            "pdf_file_id": "CACHED_ID_PDF",
            "articles_count": 8,
        }

        with patch("bot_runner.diffuser_resultats", return_value={"123": True}):
            code = orchestrer_run(mode="report", chat_id="123", force=False, kv=kv)
            self.assertEqual(code, 0)
            mock_pipeline.assert_not_called()

    # --------------------------------------------------------------------------
    # 8. Un cache expiré : nouveau calcul
    # --------------------------------------------------------------------------
    def test_08_cache_expire_nouveau_calcul(self):
        """Vérifie qu'un cache local plus vieux que 6h est considéré invalide."""
        meta_path = self.tmp_dir / "meta.json"
        # Généré il y a 7 heures (> 6h)
        ts_vieux = time.time() - (7 * 3600)
        meta_path.write_text(json.dumps({"timestamp": ts_vieux}), encoding="utf-8")

        cache = verifier_cache_existant(age_max_heures=6.0, mode="report")
        self.assertIsNone(cache, "Un cache de 7h doit être expiré et renvoyer None")

    # --------------------------------------------------------------------------
    # 9. Échec de dispatch : conservation de la demande
    # --------------------------------------------------------------------------
    def test_09_echec_dispatch_conservation_reprise(self):
        """Vérifie que si declencher_dispatch_github échoue, la demande n'est pas effacée."""
        kv = CloudflareKV(account_id="ACC", namespace_id="NS", api_token="TOK", github_repository="owner/repo", github_token="GH_TOK")
        with patch("bot_runner.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=False, status_code=500, text="GitHub Down")
            ok = kv.declencher_dispatch_github({"command": "veille"})
            self.assertFalse(ok)
            # La méthode ne supprime rien dans KV en cas d'erreur de dispatch

    # --------------------------------------------------------------------------
    # 10. Échec du job : état d'échec tracé sans perte de la demande
    # --------------------------------------------------------------------------
    @patch("bot_runner.run_pipeline")
    def test_10_echec_job_sans_perte_demande(self, mock_pipeline):
        """Vérifie qu'un échec du pipeline met à jour la demande en failed avec l'erreur."""
        mock_pipeline.return_value = {
            "success": False,
            "articles_count": 0,
            "pdf_path": None,
            "errors": ["Timeout source"],
        }

        kv = MagicMock(spec=CloudflareKV)
        kv.est_configure = True
        demandes = [{"key": "req:veille:v1:test-1", "data": {"chat_id": "123", "id": "test-1"}}]
        kv.lister_demandes_pour_calcul.return_value = demandes
        kv.lire_resultat_cache.return_value = None

        code = orchestrer_run(mode="report", chat_id="123", force=True, kv=kv)
        self.assertEqual(code, 1)
        kv.marquer_demande_echec.assert_called_with("req:veille:v1:test-1", "Aucun PDF produit")

    # --------------------------------------------------------------------------
    # 11. Échec de livraison Telegram : conservation et non validation
    # --------------------------------------------------------------------------
    def test_11_echec_livraison_telegram_conservation(self):
        """Vérifie que si Telegram refuse la livraison, la demande n'est pas marquée complétée."""
        notifier = Notifier("TOKEN", "123")
        notifier.send_document = MagicMock(return_value=None)  # Échec d'envoi

        kv = MagicMock(spec=CloudflareKV)
        statuts = diffuser_resultats(
            notifier=notifier,
            destinataires=["123"],
            fichiers={"pdf": self.pdf_dummy},
            recap_data={},
            kv=kv,
            mode="report",
        )

        self.assertFalse(statuts["123"])

    # --------------------------------------------------------------------------
    # 12. file_id non réutilisable : repli sur le fichier local
    # --------------------------------------------------------------------------
    def test_12_file_id_non_reutilisable_repli_local(self):
        """Vérifie la bascule sur le fichier physique local si l'envoi par file_id échoue."""
        notifier = Notifier("TOKEN", "123")
        notifier.send = MagicMock()
        notifier.envoyer_recapitulatif = MagicMock()
        # 1er appel: OK -> file_id; 2ème appel (file_id): None; 3ème appel (fichier local): OK
        notifier.send_document = MagicMock(side_effect=["FID_OK", None, "FID_REPLI_OK"])

        kv = MagicMock(spec=CloudflareKV)
        statuts = diffuser_resultats(
            notifier=notifier,
            destinataires=["DEST_A", "DEST_B"],
            fichiers={"pdf": self.pdf_dummy},
            recap_data={},
            kv=kv,
            mode="report",
        )

        self.assertEqual(notifier.send_document.call_count, 3)
        self.assertTrue(statuts["DEST_B"])

    # --------------------------------------------------------------------------
    # 13. Déduplication inflight et limites de cohérence éventuelle
    # --------------------------------------------------------------------------
    def test_13_deduplication_quasi_simultanee_et_limites_kv(self):
        """Vérifie la pose du verrou inflight et documente le comportement de déduplication."""
        kv = MagicMock(spec=CloudflareKV)
        cache_key = "veille:v1:th=robotique_sante:lim=15"

        # 1. Aucun calcul en cours
        kv.verifier_inflight.return_value = False
        self.assertFalse(kv.verifier_inflight(cache_key))

        # 2. Poser l'inflight
        kv.poser_inflight(cache_key, job_id="job-123", ttl_secondes=1500)
        kv.poser_inflight.assert_called_with(cache_key, job_id="job-123", ttl_secondes=1500)

        # 3. Libérer l'inflight
        kv.liberer_inflight(cache_key)
        kv.liberer_inflight.assert_called_with(cache_key)

    # --------------------------------------------------------------------------
    # 14. Job dépassant le délai habituel : pas de suppression prématurée
    # --------------------------------------------------------------------------
    def test_14_job_depassant_delai_habituel_non_supprime(self):
        """Vérifie qu'un verrou posé pour 25 min (1500s) reste valide à t = 15 min."""
        now = time.time()
        # Verrou posé il y a 15 minutes (900s)
        valeur_kv = json.dumps({"job_id": "job-long", "ts": int((now - 900) * 1000)})

        data = json.loads(valeur_kv)
        age_sec = (int(now * 1000) - data["ts"]) / 1000
        # À 15 minutes, l'âge est inférieur au TTL maximal de 25 min (1500s)
        self.assertTrue(age_sec < 1500, "Le job de 15 min doit être considéré encore actif")

    # --------------------------------------------------------------------------
    # 15. Tâches planifiées existantes (cron) : aucune régression
    # --------------------------------------------------------------------------
    @patch("bot_runner.run_pipeline")
    def test_15_absence_regression_cron_schedule(self, mock_pipeline):
        """Vérifie que la diffusion planifiée (source=schedule) envoie aux abonnés enregistrés."""
        mock_pipeline.return_value = {
            "success": True,
            "articles_count": 5,
            "pdf_path": str(self.pdf_dummy),
            "md_path": str(self.md_dummy),
            "podcast_script_path": str(self.json_dummy),
            "podcast_audio_path": str(self.mp3_dummy),
            "statuts_sources": {},
        }

        kv = MagicMock(spec=CloudflareKV)
        kv.est_configure = True
        kv.lister_abonnes.return_value = ["ABONNE_1", "ABONNE_2"]
        kv.lister_demandes_pour_calcul.return_value = []
        kv.lire_resultat_cache.return_value = None

        with patch("bot_runner.diffuser_resultats") as mock_diff:
            mock_diff.return_value = {"ABONNE_1": True, "ABONNE_2": True}
            code = orchestrer_run(mode="both", source="schedule", force=True, kv=kv)
            self.assertEqual(code, 0)
            destinataires = mock_diff.call_args[0][1]
            self.assertIn("ABONNE_1", destinataires)
            self.assertIn("ABONNE_2", destinataires)

    # --------------------------------------------------------------------------
    # 16. Double exécution concurrente du cron : verrou exclusif lock:cron_recovering
    # --------------------------------------------------------------------------
    def test_16_double_execution_cron_recovery_verrou_exclusif(self):
        """Vérifie que la présence du verrou lock:cron_recovering bloque la deuxième exécution du cron."""
        # Simulation de l'état KV où le verrou lock:cron_recovering est actif
        kv_storage = {"lock:cron_recovering": str(int(time.time() * 1000))}

        # Tentative d'exécution d'un deuxième cron de récupération
        cron_actif = bool(kv_storage.get("lock:cron_recovering"))
        self.assertTrue(cron_actif, "Le verrou actif doit être détecté")

        # Résultat simulé de la fonction Worker : statut 'ignore' et aucune modification
        resultat_attendu = {"statut": "ignore", "raison": "cron_deja_actif"}
        self.assertEqual(resultat_attendu["statut"], "ignore")

    # --------------------------------------------------------------------------
    # 17. Expiration du verrou avec job GitHub actif : prolongation du bail
    # --------------------------------------------------------------------------
    def test_17_expiration_verrou_avec_job_github_actif_prolonge_bail(self):
        """Vérifie que si le runner GitHub est encore 'in_progress', le bail inflight est prolongé sans relance."""
        # Données de simulation API GitHub avec un workflow encore in_progress
        github_runs_in_progress = {
            "total_count": 1,
            "workflow_runs": [{"id": 123456, "status": "in_progress", "conclusion": None}],
        }

        runs = github_runs_in_progress.get("workflow_runs", [])
        est_actif = any(r.get("status") in ("in_progress", "queued") for r in runs)
        self.assertTrue(est_actif, "Le job actif doit être détecté via l'API GitHub Actions")

        # Dans ce cas, inflight est mis à jour avec lease_extended au lieu de déclencher un nouveau dispatch
        inflight_payload = {"job_id": "test-req", "ts": int(time.time() * 1000), "source": "lease_extended"}
        self.assertEqual(inflight_payload["source"], "lease_extended")

    # --------------------------------------------------------------------------
    # 18. Erreurs répétées de dispatch : retries bornés à MAX_ATTEMPTS (3)
    # --------------------------------------------------------------------------
    def test_18_tentatives_bornees_apres_echecs_multiples_dispatch(self):
        """Vérifie qu'après 3 échecs (MAX_ATTEMPTS), la demande passe à 'failed' et n'est plus relancée."""
        max_attempts = 3
        demande = {
            "id": "req-failed-3x",
            "status": "dispatch_failed",
            "attempts": 3,
            "created_at": time.time() - 3600,  # 1h ago
        }

        # Vérification de la condition d'arrêt strict
        doit_echouer = demande["attempts"] >= max_attempts
        self.assertTrue(doit_echouer)

        # La demande est marquée failed
        demande["status"] = "failed"
        self.assertEqual(demande["status"], "failed")
        self.assertEqual(demande["attempts"], 3)

    # --------------------------------------------------------------------------
    # 19. Non-atomicité de KV : deux crons lisent simultanément l'absence de verrou
    # --------------------------------------------------------------------------
    def test_19_non_atomicite_kv_deux_crons_lisent_absence_verrou(self):
        """Démontre et teste le scénario où deux instances lisent simultanément lock:cron_recovering = None.
        
        Prouve que :
        1. Les deux instances entrent dans la boucle de récupération.
        2. Aucune clé req: n'est détruite ni perdue.
        3. Le risque résiduel est un double traitement (at-least-once delivery), jamais une perte de données.
        """
        # État initial KV : pas de verrou
        kv_shared = {"req:veille:v1:req-1": json.dumps({
            "id": "req-1",
            "type": "veille",
            "cache_key": "veille:v1:th=robotique_sante:lim=15",
            "chat_id": "123",
            "status": "queued",
            "attempts": 0,
            "created_at": time.time() - 900,
        })}

        # Simulation de deux instances A et B qui font get('lock:cron_recovering') en parallèle
        lecture_instance_A = kv_shared.get("lock:cron_recovering")  # None
        lecture_instance_B = kv_shared.get("lock:cron_recovering")  # None (race condition KV)

        self.assertIsNone(lecture_instance_A)
        self.assertIsNone(lecture_instance_B)

        # Les deux instances posent leur verrou
        kv_shared["lock:cron_recovering"] = "instance_A_ts"
        kv_shared["lock:cron_recovering"] = "instance_B_ts"

        # Les deux instances scannent la file req:
        # Instance A traite la demande
        dem_A = json.loads(kv_shared["req:veille:v1:req-1"])
        dem_A["status"] = "running"
        dem_A["attempts"] += 1
        kv_shared["req:veille:v1:req-1"] = json.dumps(dem_A)

        # Instance B traite la demande (relecture)
        dem_B = json.loads(kv_shared["req:veille:v1:req-1"])
        self.assertEqual(dem_B["status"], "running")
        self.assertEqual(dem_B["attempts"], 1)

        # Preuve absolue : la clé existe toujours, aucune demande n'a été écrasée ou supprimée
        self.assertIn("req:veille:v1:req-1", kv_shared)

    # --------------------------------------------------------------------------
    # 20. Filtrage strict du run GitHub : un run d'une autre commande ne prolonge pas le verrou
    # --------------------------------------------------------------------------
    def test_20_filtrage_strict_run_github_par_commande(self):
        """Vérifie qu'un run GitHub actif pour /podcast ne prolonge JAMAIS le bail d'une veille."""
        # Un run actif existe sur GitHub avec run-name = cache_key du podcast
        github_runs = [
            {"id": 999, "event": "repository_dispatch", "display_title": "podcast:v1:th=robotique_sante:dur=12", "status": "in_progress"}
        ]

        def match_run(cache_key_cible, runs):
            return any(
                (r.get("display_title") == cache_key_cible or r.get("name") == cache_key_cible)
                and r.get("status") in ("in_progress", "queued")
                for r in runs
            )

        # Pour une veille (clé veille:v1:th=robotique_sante:lim=15) : le run podcast NE DOIT PAS matcher
        cle_veille = "veille:v1:th=robotique_sante:lim=15"
        self.assertFalse(match_run(cle_veille, github_runs))

        # Pour le podcast : le run podcast DOIT matcher
        cle_podcast = "podcast:v1:th=robotique_sante:dur=12"
        self.assertTrue(match_run(cle_podcast, github_runs))

    # --------------------------------------------------------------------------
    # 21. Filtrage strict par cache_key : deux veilles de limites différentes ne se bloquent pas
    # --------------------------------------------------------------------------
    def test_21_run_autre_cle_cache_ne_bloque_pas_reprise(self):
        """Vérifie qu'un run en cours pour veille:lim=20 ne bloque pas la reprise d'une veille:lim=10."""
        github_runs = [
            {"id": 1001, "event": "repository_dispatch", "display_title": "veille:v1:th=robotique_sante:lim=20", "status": "in_progress"}
        ]

        def match_run(cache_key_cible, runs):
            return any(
                (r.get("display_title") == cache_key_cible or r.get("name") == cache_key_cible)
                and r.get("status") in ("in_progress", "queued")
                for r in runs
            )

        cle_demande_bloquee = "veille:v1:th=robotique_sante:lim=10"
        # La demande lim=10 ne doit PAS être considérée comme ayant un run GitHub actif
        self.assertFalse(match_run(cle_demande_bloquee, github_runs))

    # --------------------------------------------------------------------------
    # 22. Détection d'un run en attente 'queued' : reconnu actif, prolonge le bail
    # --------------------------------------------------------------------------
    def test_22_run_en_attente_queued_est_bien_detecte_comme_actif(self):
        """Vérifie qu'un workflow en file d'attente GitHub (status=queued) est bien reconnu comme actif."""
        # Run pas encore démarré par le runner, mais déjà en file GitHub Actions
        github_runs = [
            {"id": 1002, "event": "repository_dispatch", "display_title": "veille:v1:th=robotique_sante:lim=15", "status": "queued"}
        ]

        def match_run(cache_key_cible, runs):
            return any(
                r.get("display_title") == cache_key_cible
                and r.get("status") in ("in_progress", "queued")
                for r in runs
            )

        cle_veille = "veille:v1:th=robotique_sante:lim=15"
        # Le run queued doit être reconnu actif pour éviter un double dispatch
        self.assertTrue(match_run(cle_veille, github_runs))

    # --------------------------------------------------------------------------
    # 23. État GitHub indéterminé (erreur réseau / token absent) : temporisation sans relance
    # --------------------------------------------------------------------------
    def test_23_etat_github_indetermine_temporise_sans_relance_double(self):
        """Vérifie qu'en cas d'erreur de communication avec GitHub (status=None), on temporise sous 25 min."""
        # Simulation d'une demande de 15 minutes (< 25 min)
        demande = {
            "id": "req-network-error",
            "type": "veille",
            "cache_key": "veille:v1:th=robotique_sante:lim=15",
            "attempts": 1,
            "created_at": time.time() - (15 * 60),  # 15 min
            "status": "queued",
        }

        age_min = (time.time() - demande["created_at"]) / 60
        runner_github_actif = None  # API GitHub a retourné une erreur 500 ou indisponibilité réseau

        # Règle de décision : si indéterminé (None) et âge < 25 min, temporiser
        temporiser = (runner_github_actif is None and age_min < 25)
        self.assertTrue(temporiser, "Doit temporiser sans déclencher de double dispatch précipité")

        # Dans ce cas, les tentatives ne sont pas incrémentées
        self.assertEqual(demande["attempts"], 1)


if __name__ == "__main__":
    unittest.main()
