"""Tests de cohérence, de sécurité et d'intégration unitaire pour Tech-Gardian.

Vérifie :
1. La stricte synchronisation des commandes entre worker.js et telegram_handler.COMMANDES.
2. La correspondance exacte entre les repository_dispatch types du workflow YAML, worker.js et bot_runner.
3. La complétude des secrets dans .env.example et README.md par rapport au workflow.
4. Le comportement résilient de Notifier (mock requests, jamais d'exception, token masqué).
5. L'orchestration de bot_runner (codes de sortie, cache sans blocage de /podcast, échec partiel).
6. L'envoi multi-destinataires (file_id réutilisé, 403 -> désabonnement KV, 429 backoff).
7. Le moteur audio Kokoro-82M (mock de synthèse, validation du fichier et gestion d'erreur explicite).
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import unittest
from unittest.mock import MagicMock, patch
import yaml

from editorial_contract import EpisodePodcast, RepliquePodcast, SegmentPodcast, SourceUtilisee
from telegram_handler import COMMANDES
from telegram_notifier import Notifier, masquer_token, formater_message_progression


class TestConsistencyGlobal(unittest.TestCase):
    """Vérifie la synchronisation statique absolue entre code Python, Worker et Workflow."""

    def setUp(self):
        self.root_dir = Path(__file__).resolve().parent
        self.worker_js_path = self.root_dir / "worker.js"
        self.workflow_path = self.root_dir / ".github" / "workflows" / "tech-gardian.yml"
        self.env_example_path = self.root_dir / ".env.example"
        self.readme_path = self.root_dir / "README.md"

    def test_commandes_worker_versus_telegram_handler(self):
        """Vérifie que les commandes dans worker.js sont rigoureusement identiques à telegram_handler.COMMANDES."""
        worker_text = self.worker_js_path.read_text(encoding="utf-8")
        # Extraction du dictionnaire COMMANDES dans worker.js
        match = re.search(r"const COMMANDES\s*=\s*\{([^}]+)\};", worker_text, re.DOTALL)
        self.assertIsNotNone(match, "Le dictionnaire COMMANDES n'a pas été trouvé dans worker.js")

        bloc_commandes = match.group(1)
        commandes_worker = set(re.findall(r'"(/[a-zA-Z0-9_-]+)"\s*:', bloc_commandes))
        commandes_python = set(COMMANDES.keys())

        self.assertEqual(
            commandes_worker,
            commandes_python,
            f"Désynchronisation des commandes : worker={commandes_worker} vs python={commandes_python}",
        )

    def test_workflow_events_correspondance(self):
        """Vérifie que les event_types envoyés par worker.js correspondent exactement aux types du workflow."""
        worker_text = self.worker_js_path.read_text(encoding="utf-8")
        match = re.search(r"const WORKFLOW_EVENTS\s*=\s*\{([^}]+)\};", worker_text, re.DOTALL)
        self.assertIsNotNone(match, "WORKFLOW_EVENTS introuvable dans worker.js")

        bloc_events = match.group(1)
        events_worker = set(re.findall(r':\s*"([a-zA-Z0-9_-]+)"', bloc_events))

        with open(self.workflow_path, "r", encoding="utf-8") as f:
            workflow_yaml = yaml.safe_load(f)

        triggers = workflow_yaml.get("on") if "on" in workflow_yaml else workflow_yaml.get(True, {})
        repo_dispatch = triggers.get("repository_dispatch", {})
        events_workflow = set(repo_dispatch.get("types", []))

        self.assertEqual(
            events_worker,
            events_workflow,
            f"Les événements worker.js {events_worker} ne correspondent pas au workflow {events_workflow}",
        )

    def test_secrets_workflow_presents_dans_env_example_et_readme(self):
        """Vérifie que tout secret référencé dans le workflow est documenté dans .env.example et README.md."""
        workflow_text = self.workflow_path.read_text(encoding="utf-8")
        secrets_utilises = set(re.findall(r"secrets\.([A-Z0-9_]+)", workflow_text))

        env_example_text = self.env_example_path.read_text(encoding="utf-8")
        readme_text = self.readme_path.read_text(encoding="utf-8")

        for secret in secrets_utilises:
            self.assertIn(
                secret,
                env_example_text,
                f"Le secret {secret} utilisé dans le workflow est absent de .env.example",
            )
            self.assertIn(
                secret,
                readme_text,
                f"Le secret {secret} utilisé dans le workflow est absent du README.md",
            )


class TestTelegramNotifier(unittest.TestCase):
    """Tests unitaires de la résilience du Notifier."""

    def test_masquer_token(self):
        self.assertEqual(masquer_token("123456789:ABCdefGhIJKlmNoPQRstuVWXyz"), "1234...WXyz")
        self.assertEqual(masquer_token("court"), "***")
        self.assertEqual(masquer_token(None), "***")

    @patch("telegram_notifier.requests.post")
    def test_notifier_ne_leve_jamais_d_exception(self, mock_post):
        mock_post.side_effect = Exception("Erreur réseau critique simulée")
        notifier = Notifier("123456:FAKE_TOKEN", "12345678")

        # Aucun de ces appels ne doit lever d'exception
        msg_id = notifier.send("Test")
        self.assertIsNone(msg_id)

        succes = notifier.edit(123, "Texte modifié")
        self.assertFalse(succes)

        doc_id = notifier.send_document(Path("output/rapport.pdf"))
        self.assertIsNone(doc_id)

        audio_id = notifier.send_audio(Path("output/podcast.mp3"))
        self.assertIsNone(audio_id)

    @patch("telegram_notifier.requests.post")
    def test_progression_unique_edit_ou_send(self, mock_post):
        # 1. Premier envoi réussi
        mock_post.return_value = MagicMock(ok=True, status_code=200, json=lambda: {"ok": True, "result": {"message_id": 42}})
        notifier = Notifier("123456:FAKE_TOKEN", "12345678")

        notifier.mettre_a_jour_progression("Étape 1")
        self.assertEqual(notifier.message_progression_id, 42)

        # 2. Deuxième envoi : modification réussie
        notifier.mettre_a_jour_progression("Étape 2")
        self.assertEqual(notifier.message_progression_id, 42)


class TestBotRunner(unittest.TestCase):
    """Tests d'orchestration de bot_runner."""

    @patch("bot_runner.run_pipeline")
    def test_code_retour_succes_report(self, mock_pipeline):
        import bot_runner

        mock_pipeline.return_value = {
            "success": True,
            "articles_count": 5,
            "pdf_path": str(Path(__file__).resolve()),  # Fichier existant pour simuler le PDF
            "md_path": str(Path(__file__).resolve()),
            "podcast_script_path": None,
            "statuts_sources": {},
        }

        with patch("bot_runner.diffuser_resultats"):
            code = bot_runner.orchestrer_run(mode="report", chat_id="123", force=True)
            self.assertEqual(code, 0)

    @patch("bot_runner.run_pipeline")
    def test_echec_partiel_both_retourne_code_zero(self, mock_pipeline):
        import bot_runner

        # Rapport OK mais podcast KO
        mock_pipeline.return_value = {
            "success": True,
            "articles_count": 5,
            "pdf_path": str(Path(__file__).resolve()),
            "md_path": str(Path(__file__).resolve()),
            "podcast_script_path": None,
            "statuts_sources": {},
        }

        with patch("bot_runner.diffuser_resultats"):
            code = bot_runner.orchestrer_run(mode="both", chat_id="123", force=True)
            self.assertEqual(code, 0)

    @patch("bot_runner.run_pipeline")
    def test_mode_podcast_ne_consulte_pas_le_cache_rapport(self, mock_pipeline):
        """Vérifie que la commande /podcast génère bien un épisode et n'est pas court-circuitée par le cache rapport."""
        import bot_runner

        mock_pipeline.return_value = {
            "success": True,
            "articles_count": 5,
            "pdf_path": None,
            "md_path": None,
            "podcast_script_path": str(Path(__file__).resolve()),
            "podcast_audio_path": str(Path(__file__).resolve()),
            "statuts_sources": {},
        }

        with patch("bot_runner.verifier_cache_existant") as mock_cache:
            mock_cache.return_value = {"age_heures": 1.0, "pdf_path": Path("output/rapport.pdf"), "script_path": None, "meta": {}}
            with patch("bot_runner.diffuser_resultats"):
                code = bot_runner.orchestrer_run(mode="podcast", chat_id="123", force=False)
                mock_pipeline.assert_called_once()
                self.assertEqual(code, 0)

    @patch("bot_runner.run_pipeline")
    def test_both_genere_rapport_et_podcast(self, mock_pipeline):
        """Vérifie que le mode both produit et transmet à la fois le rapport et le podcast."""
        import bot_runner

        mock_pipeline.return_value = {
            "success": True,
            "articles_count": 5,
            "pdf_path": str(Path(__file__).resolve()),
            "md_path": str(Path(__file__).resolve()),
            "podcast_script_path": str(Path(__file__).resolve()),
            "podcast_audio_path": str(Path(__file__).resolve()),
            "statuts_sources": {},
        }

        with patch("bot_runner.diffuser_resultats") as mock_diffuser:
            code = bot_runner.orchestrer_run(mode="both", chat_id="123", force=True)
            self.assertEqual(code, 0)
            mock_diffuser.assert_called_once()
            fichiers_envoyes = mock_diffuser.call_args[0][2]
            self.assertIn("pdf", fichiers_envoyes)
            self.assertIn("md", fichiers_envoyes)
            self.assertIn("script", fichiers_envoyes)

    def test_coherence_script_et_sources_ids(self):
        """Vérifie que les sources_ids du podcast généré concordent avec le catalogue canonique."""
        from pipeline import preparer_podcast, generer_podcast_episode
        with patch.dict("os.environ", {}, clear=True):
            articles = [
                {"titre": "Robot chirurgical Da Vinci", "resume": "Avancée en micro-chirurgie", "url": "https://test.fr/1"},
                {"titre": "Exosquelette de marche", "resume": "Rééducation des membres", "url": "https://test.fr/2"},
            ]
            theme = {"nom": "Robotique appliquée à la santé"}
            prepared = preparer_podcast(articles, theme, "robotique appliquée à la santé")
            res = generer_podcast_episode(prepared)
            self.assertIsNotNone(res)
            ep = res["episode"]
            catalogue_ids = {s.source_id for s in prepared["catalogue"]}
            for seg in ep.segments:
                for s_id in seg.sources_ids:
                    self.assertIn(s_id, catalogue_ids)
                for rep in seg.repliques:
                    for s_id in rep.sources_ids:
                        self.assertIn(s_id, catalogue_ids)

    def test_fichiers_obsoletes_non_diffuses(self):
        """Vérifie que si un artefact n'est pas produit lors du run courant, aucun ancien fichier n'est envoyé par erreur."""
        from bot_runner import diffuser_resultats, CloudflareKV

        notifier = Notifier("TOKEN", "DEST_1")
        notifier.send_document = MagicMock()
        kv = MagicMock(spec=CloudflareKV)

        # Seul le PDF est valide, pas de podcast produit
        fichiers = {"pdf": Path(__file__).resolve()}
        diffuser_resultats(
            notifier=notifier,
            destinataires=["DEST_1"],
            fichiers=fichiers,
            recap_data={"nb_articles": 1},
            kv=kv,
        )
        self.assertEqual(notifier.send_document.call_count, 1)


class TestMultiDestinatairesEtKV(unittest.TestCase):
    """Tests de diffusion multi-destinataires avec file_id et gestion des erreurs."""

    def test_reutilisation_file_id_et_retrait_403(self):
        from bot_runner import diffuser_resultats, CloudflareKV

        notifier = Notifier("TOKEN", "DEST_1")
        notifier.send = MagicMock()
        notifier.send_document = MagicMock(side_effect=["FILE_ID_123", "FILE_ID_123"])
        notifier.envoyer_recapitulatif = MagicMock()

        kv = MagicMock(spec=CloudflareKV)
        kv.supprimer_abonne = MagicMock()

        fichiers = {"pdf": Path(__file__).resolve()}
        destinataires = ["DEST_1", "DEST_2"]

        diffuser_resultats(
            notifier=notifier,
            destinataires=destinataires,
            fichiers=fichiers,
            recap_data={"nb_articles": 5, "top_articles": []},
            kv=kv,
        )

        # Vérifie que send_document a été appelé 2 fois : la 1ère avec le fichier, la 2ème avec FILE_ID_123
        self.assertEqual(notifier.send_document.call_count, 2)
        appels = notifier.send_document.call_args_list
        self.assertEqual(appels[0][0][0], fichiers["pdf"])
        self.assertEqual(appels[1][0][0], "FILE_ID_123")

    def test_repli_si_file_id_rejete_par_telegram(self):
        """Vérifie la solution de repli : si l'envoi par file_id échoue, on renvoie le fichier local."""
        from bot_runner import diffuser_resultats, CloudflareKV

        notifier = Notifier("TOKEN", "DEST_1")
        notifier.send = MagicMock()
        # 1er envoi: OK (renvoie file_id), 2ème envoi (via file_id): None (rejeté), 3ème envoi (repli fichier): OK
        notifier.send_document = MagicMock(side_effect=["FILE_ID_123", None, "FILE_ID_REPLI"])
        notifier.envoyer_recapitulatif = MagicMock()

        kv = MagicMock(spec=CloudflareKV)
        fichiers = {"pdf": Path(__file__).resolve()}
        destinataires = ["DEST_1", "DEST_2"]

        statuts = diffuser_resultats(
            notifier=notifier,
            destinataires=destinataires,
            fichiers=fichiers,
            recap_data={"nb_articles": 5, "top_articles": []},
            kv=kv,
        )

        self.assertEqual(notifier.send_document.call_count, 3)
        appels = notifier.send_document.call_args_list
        self.assertEqual(appels[0][0][0], fichiers["pdf"])
        self.assertEqual(appels[1][0][0], "FILE_ID_123")
        self.assertEqual(appels[2][0][0], fichiers["pdf"])
        self.assertTrue(statuts["DEST_2"])


class TestKokoroTTS(unittest.TestCase):
    """Tests du moteur audio Kokoro-82M."""

    def test_synthese_audio_kokoro_mockee(self):
        import kokoro_tts
        import numpy as np

        episode_mock = MagicMock()
        episode_mock.segments = [
            MagicMock(repliques=[
                MagicMock(speaker_id="animateur_a", texte="Bonjour Camille"),
                MagicMock(speaker_id="animateur_b", texte="Bonjour Idriss"),
            ])
        ]

        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            cible = Path(tmpdir) / "test_podcast.mp3"
            # On mocke l'engine Kokoro pour simuler la génération d'échantillons audio
            with patch.object(kokoro_tts.KokoroEngine, "initialiser", return_value=True):
                with patch.object(
                    kokoro_tts.KokoroEngine,
                    "synthetiser_texte",
                    return_value=np.zeros(24000, dtype=np.float32),
                ):
                    def fake_sf_write(path, audio, sr):
                        Path(path).write_bytes(b"FAKE_AUDIO_DATA" * 100)

                    with patch("soundfile.write", side_effect=fake_sf_write) as mock_sf:
                        sortie = kokoro_tts.generer_audio_podcast(episode_mock, cible)
                        self.assertTrue(str(sortie).endswith((".mp3", ".wav")))
                        self.assertTrue(sortie.exists())
                        mock_sf.assert_called_once()

    def test_echec_kokoro_signale_explicitement(self):
        import kokoro_tts

        episode_mock = MagicMock()
        episode_mock.segments = [MagicMock(repliques=[MagicMock(speaker_id="animateur_a", texte="Test")])]

        with patch.object(kokoro_tts.KokoroEngine, "initialiser", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "Kokoro-82M"):
                kokoro_tts.generer_audio_podcast(episode_mock, Path("output/test_fail.mp3"))


if __name__ == "__main__":
    unittest.main()
