"""Tests d'audit et de validation rigoureuse avant test réel pour Tech-Gardian.

Tous les tests sont déterministes, sans appel réseau réel et sans effet de production.
"""

from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch
import yaml

import bot_runner


class TestAuditAvantTest(unittest.TestCase):
    """Vérifications ciblées des modes, arguments, sécurité et gestion des erreurs."""

    def setUp(self):
        self.root_dir = Path(__file__).resolve().parent

    def test_validation_bornage_limite_et_duree(self):
        """Vérifie que limite et duree sont systématiquement bornés aux intervalles autorisés."""
        with patch("bot_runner.run_pipeline") as mock_pipe, patch("bot_runner.diffuser_resultats"):
            mock_pipe.return_value = {
                "success": True,
                "articles_count": 5,
                "pdf_path": str(Path(__file__).resolve()),
                "md_path": str(Path(__file__).resolve()),
            }

            # Cas 1 : Limite trop grande (> 30) et durée trop petite (< 3)
            bot_runner.orchestrer_run(mode="report", limite=150, duree=0.5, force=True)
            args, kwargs = mock_pipe.call_args
            self.assertEqual(kwargs["limite"], 30)
            self.assertEqual(kwargs["duree_podcast_minutes"], 3.0)

            # Cas 2 : Limite trop petite (< 1) et durée trop grande (> 20)
            bot_runner.orchestrer_run(mode="report", limite=-10, duree=55.0, force=True)
            args, kwargs = mock_pipe.call_args
            self.assertEqual(kwargs["limite"], 1)
            self.assertEqual(kwargs["duree_podcast_minutes"], 20.0)

    def test_validation_chat_id_securite(self):
        """Vérifie que les injections dans chat_id sont rejetées."""
        with patch("bot_runner.run_pipeline") as mock_pipe, patch("bot_runner.diffuser_resultats"):
            mock_pipe.return_value = {"success": True, "pdf_path": str(Path(__file__).resolve()), "md_path": str(Path(__file__).resolve())}

            with patch("bot_runner.Notifier") as mock_notifier:
                # Injection de caractères suspects
                bot_runner.orchestrer_run(mode="report", chat_id="12345; rm -rf /", force=True)
                # Le chat_id invalide a été ignoré et remplacé par le chat par défaut ou None
                chat_utilise = mock_notifier.call_args[0][1]
                self.assertNotEqual(chat_utilise, "12345; rm -rf /")

    def test_mode_schedule_active_force_et_both(self):
        """Vérifie que le mode schedule équivaut à both avec force=True et source=schedule."""
        with patch("bot_runner.run_pipeline") as mock_pipe, patch("bot_runner.diffuser_resultats"):
            mock_pipe.return_value = {
                "success": True,
                "articles_count": 5,
                "pdf_path": str(Path(__file__).resolve()),
                "md_path": str(Path(__file__).resolve()),
                "podcast_script_path": str(Path(__file__).resolve()),
            }
            with patch("bot_runner.CloudflareKV.lister_abonnes", return_value=["111", "222"]):
                code = bot_runner.orchestrer_run(mode="schedule")
                self.assertEqual(code, 0)
                # run_pipeline doit avoir été appelé avec generer_audio=True
                self.assertTrue(mock_pipe.call_args[1]["generer_audio"])

    def test_workflow_schedule_cron_exact(self):
        """Vérifie que le cron du workflow correspond strictement au lundi et jeudi à 07:00 UTC."""
        workflow_path = self.root_dir / ".github" / "workflows" / "tech-gardian.yml"
        with open(workflow_path, "r", encoding="utf-8") as f:
            y = yaml.safe_load(f)

        triggers = y.get("on") if "on" in y else y.get(True, {})
        schedules = triggers.get("schedule", [])
        self.assertTrue(len(schedules) > 0, "Aucun schedule trouvé")
        cron_expr = schedules[0].get("cron")
        self.assertEqual(cron_expr, "0 7 * * 1,4", "Le cron doit être '0 7 * * 1,4' (07:00 UTC)")

    def test_workflow_permissions_minimales(self):
        """Vérifie que les permissions du workflow respectent le moindre privilège (contents: write pour repository_dispatch)."""
        workflow_path = self.root_dir / ".github" / "workflows" / "tech-gardian.yml"
        with open(workflow_path, "r", encoding="utf-8") as f:
            y = yaml.safe_load(f)

        perms = y.get("permissions", {})
        self.assertEqual(perms, {"contents": "write"}, "Les permissions doivent être contents: write pour permettre repository_dispatch")

    def test_repli_propre_sans_cle_gemini(self):
        """Vérifie que l'absence de GEMINI_API_KEY ne bloque pas la production du rapport."""
        from pipeline import preparer_podcast, generer_podcast_episode
        with patch.dict("os.environ", {}, clear=True):
            articles = [
                {"titre": "Robot chirurgical test", "resume": "Avancée médicale clinique", "url": "https://test.fr/1"}
            ]
            theme = {"nom": "Robotique appliquée à la santé"}
            prepared = preparer_podcast(articles, theme, "robotique appliquée à la santé")
            self.assertEqual(prepared["mode"], "degrade")
            res = generer_podcast_episode(prepared)
            self.assertIsNotNone(res)
            self.assertEqual(res["mode"], "degrade")
            self.assertEqual(res["episode"].titre_episode, "Tech-Gardian : Robotique appliquée à la santé")


if __name__ == "__main__":
    unittest.main()
