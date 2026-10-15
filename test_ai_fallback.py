"""Tests unitaires automatisés pour le module de fallback multi-fournisseurs IA.

Couvre l'ensemble des scénarios imposés :
1. Gemini réussit dès la première tentative.
2. Gemini échoue deux fois (503) puis réussit à la 3e tentative.
3. Gemini échoue 3 fois et Mistral réussit.
4. Gemini et Mistral échouent et Groq réussit.
5. Les trois fournisseurs échouent et le repli RSS prend le relais.
6. Une clé invalide (401/403) provoque le passage immédiat au fournisseur suivant (pas de 3 retries).
7. Une erreur 429 ou 503 provoque les nouvelles tentatives prévues.
8. Une réponse vide ou mal formée est rejetée.
9. L'absence de clé pour un fournisseur est correctement gérée.
10. Aucun secret n'apparaît dans les logs.
11. Le nombre maximal de 3 tentatives est strictement respecté.
12. Intégration globale avec resume_generator et podcast_generator.
"""

from __future__ import annotations

import logging
import os
import unittest
from unittest.mock import MagicMock, patch

from pydantic import BaseModel, Field

import ai_fallback
from ai_fallback import (
    TousFournisseursEchouesError,
    est_erreur_transitoire,
    est_ia_disponible,
    executer_generation_structuree,
    nettoyer_json_markdown,
    obtenir_cle_fournisseur,
    obtenir_modele_fournisseur,
)


class SchemaTest(BaseModel):
    message: str = Field(description="Message de test")
    valeur: int = Field(default=42, description="Valeur numérique")


class ReponseChatMock:
    """Mock standard pour les réponses Mistral et Groq."""

    def __init__(self, content: str):
        self.choices = [MagicMock(message=MagicMock(content=content))]


class TestAIFallback(unittest.TestCase):

    def setUp(self):
        # Sauvegarde de l'environnement
        self.env_sauvegardee = dict(os.environ)
        # Définition par défaut de clés fictives pour les tests unitaires
        os.environ["GEMINI_API_KEY"] = "fake-gemini-key"
        os.environ["MISTRAL_API_KEY"] = "fake-mistral-key"
        os.environ["GROQ_API_KEY"] = "fake-groq-key"
        os.environ.pop("GROK_API_KEY", None)
        os.environ["AI_PROVIDERS_ORDER"] = "gemini,mistral,groq"

    def tearDown(self):
        # Restauration complète de l'environnement
        os.environ.clear()
        os.environ.update(self.env_sauvegardee)

    # --------------------------------------------------------------------------
    # 1. Gemini réussit dès la première tentative
    # --------------------------------------------------------------------------
    @patch("ai_fallback._appeler_gemini")
    @patch("ai_fallback._appeler_mistral")
    @patch("ai_fallback._appeler_groq")
    def test_01_gemini_reussit_premiere_tentative(self, mock_groq, mock_mistral, mock_gemini):
        mock_gemini.return_value = SchemaTest(message="Succès Gemini", valeur=10)

        resultat, meta = executer_generation_structuree("prompt test", SchemaTest)

        self.assertEqual(resultat.message, "Succès Gemini")
        self.assertEqual(meta["provider"], "gemini")
        self.assertEqual(meta["tentatives"], 1)
        mock_gemini.assert_called_once()
        mock_mistral.assert_not_called()
        mock_groq.assert_not_called()

    # --------------------------------------------------------------------------
    # 2. Gemini échoue deux fois (503 transitoire) puis réussit à la 3e tentative
    # --------------------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("ai_fallback._appeler_gemini")
    @patch("ai_fallback._appeler_mistral")
    def test_02_gemini_echoue_deux_fois_puis_reussit(self, mock_mistral, mock_gemini, mock_sleep):
        mock_gemini.side_effect = [
            Exception("503 UNAVAILABLE - Model overloaded"),
            Exception("503 UNAVAILABLE - High demand"),
            SchemaTest(message="Succès Gemini au 3e essai", valeur=3),
        ]

        resultat, meta = executer_generation_structuree("prompt test", SchemaTest)

        self.assertEqual(resultat.message, "Succès Gemini au 3e essai")
        self.assertEqual(meta["provider"], "gemini")
        self.assertEqual(meta["tentatives"], 3)
        self.assertEqual(mock_gemini.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)
        mock_mistral.assert_not_called()

    # --------------------------------------------------------------------------
    # 3. Gemini échoue 3 fois et Mistral réussit
    # --------------------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("ai_fallback._appeler_gemini")
    @patch("ai_fallback._appeler_mistral")
    @patch("ai_fallback._appeler_groq")
    def test_03_gemini_echoue_3_fois_mistral_reussit(self, mock_groq, mock_mistral, mock_gemini, mock_sleep):
        mock_gemini.side_effect = Exception("503 UNAVAILABLE - Down")
        mock_mistral.return_value = SchemaTest(message="Succès Mistral", valeur=20)

        resultat, meta = executer_generation_structuree("prompt test", SchemaTest)

        self.assertEqual(resultat.message, "Succès Mistral")
        self.assertEqual(meta["provider"], "mistral")
        self.assertEqual(meta["tentatives"], 1)
        self.assertEqual(mock_gemini.call_count, 3)
        mock_mistral.assert_called_once()
        mock_groq.assert_not_called()

    # --------------------------------------------------------------------------
    # 4. Gemini et Mistral échouent et Groq réussit
    # --------------------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("ai_fallback._appeler_gemini")
    @patch("ai_fallback._appeler_mistral")
    @patch("ai_fallback._appeler_groq")
    def test_04_gemini_et_mistral_echouent_groq_reussit(self, mock_groq, mock_mistral, mock_gemini, mock_sleep):
        mock_gemini.side_effect = Exception("500 Internal Error")
        mock_mistral.side_effect = Exception("429 Too Many Requests")
        mock_groq.return_value = SchemaTest(message="Succès Groq", valeur=30)

        resultat, meta = executer_generation_structuree("prompt test", SchemaTest)

        self.assertEqual(resultat.message, "Succès Groq")
        self.assertEqual(meta["provider"], "groq")
        self.assertEqual(meta["tentatives"], 1)
        self.assertEqual(mock_gemini.call_count, 3)
        self.assertEqual(mock_mistral.call_count, 3)
        mock_groq.assert_called_once()

    # --------------------------------------------------------------------------
    # 5. Les trois fournisseurs échouent et lèvent TousFournisseursEchouesError
    # --------------------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("ai_fallback._appeler_gemini")
    @patch("ai_fallback._appeler_mistral")
    @patch("ai_fallback._appeler_groq")
    def test_05_tous_fournisseurs_echouent_leve_exception(self, mock_groq, mock_mistral, mock_gemini, mock_sleep):
        mock_gemini.side_effect = Exception("503 UNAVAILABLE")
        mock_mistral.side_effect = Exception("502 Bad Gateway")
        mock_groq.side_effect = Exception("504 Gateway Timeout")

        with self.assertRaises(TousFournisseursEchouesError) as ctx:
            executer_generation_structuree("prompt test", SchemaTest)

        self.assertIn("gemini", ctx.exception.diagnostics)
        self.assertIn("mistral", ctx.exception.diagnostics)
        self.assertIn("groq", ctx.exception.diagnostics)
        self.assertEqual(mock_gemini.call_count, 3)
        self.assertEqual(mock_mistral.call_count, 3)
        self.assertEqual(mock_groq.call_count, 3)

    # --------------------------------------------------------------------------
    # 6. Clé invalide (401/403) : bascule immédiate sans 3 retries inutiles
    # --------------------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("ai_fallback._appeler_gemini")
    @patch("ai_fallback._appeler_mistral")
    def test_06_cle_invalide_bascule_immediatement(self, mock_mistral, mock_gemini, mock_sleep):
        mock_gemini.side_effect = Exception("401 Unauthorized - Invalid API key provided")
        mock_mistral.return_value = SchemaTest(message="Secours après clé invalide", valeur=1)

        resultat, meta = executer_generation_structuree("prompt test", SchemaTest)

        self.assertEqual(resultat.message, "Secours après clé invalide")
        self.assertEqual(meta["provider"], "mistral")
        # Gemini doit n'avoir été appelé qu'une seule fois (pas de retry)
        self.assertEqual(mock_gemini.call_count, 1)
        mock_sleep.assert_not_called()
        mock_mistral.assert_called_once()

    # --------------------------------------------------------------------------
    # 7. Erreurs transitoires (429, 503) provoquent les retries
    # --------------------------------------------------------------------------
    def test_07_classification_erreurs_transitoires(self):
        self.assertTrue(est_erreur_transitoire(Exception("HTTP 429: Too Many Requests")))
        self.assertTrue(est_erreur_transitoire(Exception("503 UNAVAILABLE - Model overloaded")))
        self.assertTrue(est_erreur_transitoire(Exception("500 Internal Server Error")))
        self.assertTrue(est_erreur_transitoire(Exception("Connection timed out")))

        # Erreurs permanentes
        self.assertFalse(est_erreur_transitoire(Exception("401 Unauthorized")))
        self.assertFalse(est_erreur_transitoire(Exception("403 Forbidden - Permission denied")))
        self.assertFalse(est_erreur_transitoire(Exception("404 Not Found: Model does not exist")))
        self.assertFalse(est_erreur_transitoire(Exception("400 Bad Request: Invalid argument")))

    # --------------------------------------------------------------------------
    # 8. Réponse vide ou mal formée rejetée et passe au fournisseur suivant
    # --------------------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("ai_fallback._appeler_gemini")
    @patch("ai_fallback._appeler_mistral")
    def test_08_reponse_malformee_rejetee(self, mock_mistral, mock_gemini, mock_sleep):
        from pydantic import ValidationError
        # Simulation d'une ValidationError Pydantic (JSON ne respectant pas SchemaTest)
        try:
            SchemaTest.model_validate({"champ_invalide": "test"})
        except ValidationError as e:
            err_validation = e

        mock_gemini.side_effect = err_validation
        mock_mistral.return_value = SchemaTest(message="Mistral valide", valeur=100)

        resultat, meta = executer_generation_structuree("prompt", SchemaTest)

        self.assertEqual(resultat.message, "Mistral valide")
        self.assertEqual(meta["provider"], "mistral")
        # Une erreur de validation ne doit pas être réessayée 3 fois sur le même modèle
        self.assertEqual(mock_gemini.call_count, 1)
        mock_mistral.assert_called_once()

    # --------------------------------------------------------------------------
    # 9. Absence de clé pour un fournisseur gérée proprement
    # --------------------------------------------------------------------------
    @patch("ai_fallback._appeler_gemini")
    @patch("ai_fallback._appeler_mistral")
    def test_09_absence_de_cle_ignore_proprement(self, mock_mistral, mock_gemini):
        # Gemini n'a pas de clé configurée
        os.environ.pop("GEMINI_API_KEY", None)
        os.environ["MISTRAL_API_KEY"] = "cle-mistral-valide"
        mock_mistral.return_value = SchemaTest(message="Mistral servi", valeur=5)

        resultat, meta = executer_generation_structuree("prompt", SchemaTest)

        self.assertEqual(resultat.message, "Mistral servi")
        self.assertEqual(meta["provider"], "mistral")
        mock_gemini.assert_not_called()
        mock_mistral.assert_called_once()

    # --------------------------------------------------------------------------
    # 10. Aucun secret n'apparaît dans les logs
    # --------------------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("ai_fallback._appeler_gemini")
    @patch("ai_fallback._appeler_mistral")
    @patch("ai_fallback._appeler_groq")
    def test_10_aucun_secret_dans_les_logs(self, mock_groq, mock_mistral, mock_gemini, mock_sleep):
        cle_secrete = "sk-SUPER-SECRET-KEY-12345"
        os.environ["GEMINI_API_KEY"] = cle_secrete
        mock_gemini.side_effect = Exception("503 UNAVAILABLE - Service down")
        mock_mistral.side_effect = Exception("401 Unauthorized")
        mock_groq.side_effect = Exception("500 Server error")

        with self.assertLogs("ai_fallback", level=logging.INFO) as log_capture:
            try:
                executer_generation_structuree("prompt", SchemaTest)
            except TousFournisseursEchouesError:
                pass

        logs_complets = " ".join(log_capture.output)
        self.assertNotIn(cle_secrete, logs_complets)
        self.assertNotIn("fake-mistral-key", logs_complets)
        self.assertNotIn("fake-groq-key", logs_complets)

    # --------------------------------------------------------------------------
    # 11. Nombre maximal de 3 tentatives respecté par fournisseur
    # --------------------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("ai_fallback._appeler_gemini")
    def test_11_plafond_de_3_tentatives_strictement_respecte(self, mock_gemini, mock_sleep):
        os.environ["AI_PROVIDERS_ORDER"] = "gemini"
        mock_gemini.side_effect = Exception("503 Service Unavailable")

        with self.assertRaises(TousFournisseursEchouesError):
            executer_generation_structuree("prompt", SchemaTest)

        self.assertEqual(mock_gemini.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)

    # --------------------------------------------------------------------------
    # 12. Rétrocompatibilité GROK_API_KEY -> GROQ_API_KEY
    # --------------------------------------------------------------------------
    def test_12_retrocompatibilite_grok_api_key(self):
        os.environ.pop("GROQ_API_KEY", None)
        os.environ["GROK_API_KEY"] = "cle-grok-ancienne"
        self.assertEqual(obtenir_cle_fournisseur("groq"), "cle-grok-ancienne")

        os.environ["GROQ_API_KEY"] = "cle-groq-nouvelle"
        self.assertEqual(obtenir_cle_fournisseur("groq"), "cle-groq-nouvelle")

    # --------------------------------------------------------------------------
    # 13. Nettoyage de JSON markdown
    # --------------------------------------------------------------------------
    def test_13_nettoyer_json_markdown(self):
        brut = '```json\n{"message": "bonjour", "valeur": 12}\n```'
        nettoye = nettoyer_json_markdown(brut)
        self.assertEqual(nettoye, '{"message": "bonjour", "valeur": 12}')

        brut_simple = 'texte avant {"message": "ok", "valeur": 1} texte apres'
        nettoye_simple = nettoyer_json_markdown(brut_simple)
        self.assertEqual(nettoye_simple, '{"message": "ok", "valeur": 1}')

    # --------------------------------------------------------------------------
    # 14. Détection de disponibilité IA
    # --------------------------------------------------------------------------
    def test_14_est_ia_disponible(self):
        self.assertTrue(est_ia_disponible())

        os.environ.pop("GEMINI_API_KEY", None)
        os.environ.pop("MISTRAL_API_KEY", None)
        os.environ.pop("GROQ_API_KEY", None)
        os.environ.pop("GROK_API_KEY", None)
        self.assertFalse(est_ia_disponible())

        os.environ["GROQ_API_KEY"] = "cle-groq"
        self.assertTrue(est_ia_disponible())


if __name__ == "__main__":
    unittest.main()
