"""Tests unitaires pour la diffusion multi-destinataires de Tech-Gardian.

Couvre :
1. Diffusion podcast à plusieurs destinataires éligibles (réutilisation de file_id).
2. Diffusion rapport/veille à plusieurs destinataires éligibles.
3. Isolation des pannes : échec sur un destinataire n'empêche pas la livraison aux suivants.
4. Gestion des erreurs transitoires (HTTP 429 avec retry_after, HTTP 503) avec seek(0) des fichiers.
5. Retrait automatique des abonnés en cas d'erreur 403 (bot bloqué) sans interrompre les autres.
6. Déduplication et assainissement des identifiants (doublons, IDs invalides).
7. Gestion propre des listes vides de destinataires.
8. Utilisateur lambda (non abonné) recevant sa ressource sans inscription préalable.
9. Mutualisation de calcul : plusieurs requêtes concurrentes servies lors du même run.
10. Séparation stricte : diffusion collective (schedule) restreinte aux abonnés sans fuite vers les utilisateurs lambda ponctuels.
"""

from __future__ import annotations

import io
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from bot_runner import (
    assainir_destinataires,
    determiner_destinataires_eligibles,
    diffuser_resultats,
    orchestrer_run,
    CloudflareKV,
)
from telegram_notifier import Notifier


class TestDiffusionMultiDestinataires(unittest.TestCase):
    """Suite de validation pour la diffusion multi-destinataires et utilisateurs lambda."""

    def setUp(self):
        self.kv = MagicMock(spec=CloudflareKV)
        self.kv.est_configure = True
        self.kv.lister_abonnes.return_value = ["111", "222", "333", "444", "555"]

    def test_01_diffusion_podcast_cinq_destinataires(self):
        """Vérifie que 5 destinataires reçoivent bien le podcast et que file_id est mis en cache."""
        notifier = MagicMock(spec=Notifier)
        notifier.est_actif = True
        notifier.send_audio.side_effect = ["FILE_ID_AUDIO_1", "FILE_ID_AUDIO_1", "FILE_ID_AUDIO_1", "FILE_ID_AUDIO_1", "FILE_ID_AUDIO_1"]

        destinataires = ["101", "102", "103", "104", "105"]
        fichiers = {"audio": Path("dummy_podcast.mp3")}
        recap_data = {"top_articles": [{"titre": "Article Test"}]}

        with patch("time.sleep", return_value=None):
            statuts = diffuser_resultats(
                notifier=notifier,
                destinataires=destinataires,
                fichiers=fichiers,
                recap_data=recap_data,
                kv=self.kv,
                mode="podcast",
            )

        self.assertEqual(len(statuts), 5)
        self.assertTrue(all(statuts.values()), "Tous les 5 destinataires doivent être marqués livrés")
        self.assertEqual(notifier.send_audio.call_count, 5)
        self.assertEqual(recap_data.get("cached_file_ids", {}).get("audio"), "FILE_ID_AUDIO_1")
        self.assertEqual(recap_data["bilan_diffusion"]["succes"], 5)
        self.assertEqual(recap_data["bilan_diffusion"]["echecs"], 0)

    def test_02_diffusion_rapport_cinq_destinataires(self):
        """Vérifie que 5 destinataires reçoivent bien le rapport PDF et son récapitulatif."""
        notifier = MagicMock(spec=Notifier)
        notifier.est_actif = True
        notifier.send_document.side_effect = ["FILE_ID_PDF_1", "FILE_ID_PDF_1", "FILE_ID_PDF_1", "FILE_ID_PDF_1", "FILE_ID_PDF_1"]

        destinataires = ["201", "202", "203", "204", "205"]
        fichiers = {"pdf": Path("dummy_rapport.pdf")}
        recap_data = {"nb_articles": 10, "top_articles": []}

        with patch("time.sleep", return_value=None):
            statuts = diffuser_resultats(
                notifier=notifier,
                destinataires=destinataires,
                fichiers=fichiers,
                recap_data=recap_data,
                kv=self.kv,
                mode="report",
            )

        self.assertEqual(len(statuts), 5)
        self.assertTrue(all(statuts.values()))
        self.assertEqual(notifier.send_document.call_count, 5)
        self.assertEqual(notifier.envoyer_recapitulatif.call_count, 5)
        self.assertEqual(recap_data["bilan_diffusion"]["succes"], 5)

    def test_03_isolation_panne_destinataire(self):
        """L'échec sur le destinataire 2 ne bloque pas la livraison aux destinataires 3, 4 et 5."""
        notifier = MagicMock(spec=Notifier)
        notifier.est_actif = True

        def fake_send_audio(source, caption="", chat_id=None):
            if chat_id == "DEST_2":
                raise RuntimeError("Erreur réseau isolée pour DEST_2")
            return "FILE_ID_AUDIO"

        notifier.send_audio.side_effect = fake_send_audio

        destinataires = ["DEST_1", "DEST_2", "DEST_3", "DEST_4", "DEST_5"]
        fichiers = {"audio": Path("dummy.mp3")}
        recap_data = {}

        with patch("time.sleep", return_value=None):
            statuts = diffuser_resultats(
                notifier=notifier,
                destinataires=destinataires,
                fichiers=fichiers,
                recap_data=recap_data,
                kv=self.kv,
                mode="podcast",
            )

        self.assertTrue(statuts["DEST_1"])
        self.assertFalse(statuts["DEST_2"])
        self.assertTrue(statuts["DEST_3"])
        self.assertTrue(statuts["DEST_4"])
        self.assertTrue(statuts["DEST_5"])
        self.assertEqual(recap_data["bilan_diffusion"]["succes"], 4)
        self.assertEqual(recap_data["bilan_diffusion"]["echecs"], 1)

    def test_04_retry_transitoire_et_repositionnement_flux(self):
        """Vérifie le comportement du notifier face à un 429 suivi d'un succès avec seek(0)."""
        notifier = Notifier(token="123456:FAKE_TOKEN", chat_id="12345")
        
        flux = io.BytesIO(b"AUDIO_DATA_FOR_PODCAST")
        files = {"audio": ("test.mp3", flux)}
        
        reponse_429 = MagicMock()
        reponse_429.status_code = 429
        reponse_429.ok = False
        reponse_429.text = '{"ok": false, "description": "Too Many Requests"}'
        reponse_429.json.return_value = {"parameters": {"retry_after": 1}}

        reponse_200 = MagicMock()
        reponse_200.status_code = 200
        reponse_200.ok = True
        reponse_200.text = '{"ok": true, "result": {"audio": {"file_id": "RETRY_AUDIO_OK"}}}'
        reponse_200.json.return_value = {"ok": True, "result": {"audio": {"file_id": "RETRY_AUDIO_OK"}}}

        with patch("requests.post", side_effect=[reponse_429, reponse_200]) as mock_post, \
             patch("time.sleep", return_value=None) as mock_sleep:
            res = notifier._post("sendAudio", data={"chat_id": "12345"}, files=files, max_tentatives=2)

        self.assertIsNotNone(res)
        self.assertTrue(res.get("ok"))
        self.assertEqual(mock_post.call_count, 2)
        # Vérifie que seek(0) a permis au flux d'être repositionné au début
        self.assertEqual(flux.tell(), 0)

    def test_05_retrait_automatique_abonne_403(self):
        """Un destinataire retournant 403 (bot bloqué) est retiré de KV sans bloquer les autres."""
        notifier = MagicMock(spec=Notifier)
        notifier.est_actif = True

        def fake_send_doc(source, caption="", chat_id=None):
            if chat_id == "BLOCKED_USER":
                raise RuntimeError("Telegram API error: 403 Forbidden: bot was blocked by the user")
            return "FILE_ID_DOC"

        notifier.send_document.side_effect = fake_send_doc

        destinataires = ["USER_ACTIVE_1", "BLOCKED_USER", "USER_ACTIVE_2"]
        fichiers = {"pdf": Path("rapport.pdf")}
        recap_data = {}

        with patch("time.sleep", return_value=None):
            statuts = diffuser_resultats(
                notifier=notifier,
                destinataires=destinataires,
                fichiers=fichiers,
                recap_data=recap_data,
                kv=self.kv,
                mode="report",
            )

        self.assertTrue(statuts["USER_ACTIVE_1"])
        self.assertFalse(statuts["BLOCKED_USER"])
        self.assertTrue(statuts["USER_ACTIVE_2"])
        # Vérifie que la suppression a bien été ordonnée dans KV
        self.kv.supprimer_abonne.assert_called_once_with("BLOCKED_USER")
        self.assertEqual(recap_data["bilan_diffusion"]["succes"], 2)
        self.assertEqual(recap_data["bilan_diffusion"]["echecs"], 1)

    def test_06_deduplication_et_assainissement_destinataires(self):
        """Vérifie que les doublons et entrées invalides sont filtrés proprement."""
        bruts = ["1001", "1002", "1001", "", None, "  1003  ", "INVALID$$$CHAT", "1002", "TEST_CHAT"]
        assainis = assainir_destinataires(bruts)
        self.assertEqual(assainis, ["1001", "1002", "1003", "TEST_CHAT"])

    def test_07_liste_destinataires_vide(self):
        """Une liste vide ne déclenche aucune requête et renvoie un bilan vide sans erreur."""
        notifier = MagicMock(spec=Notifier)
        notifier.est_actif = True
        recap_data = {}

        statuts = diffuser_resultats(
            notifier=notifier,
            destinataires=[],
            fichiers={"pdf": Path("dummy.pdf")},
            recap_data=recap_data,
            kv=self.kv,
            mode="report",
        )

        self.assertEqual(statuts, {})
        self.assertEqual(recap_data["bilan_diffusion"]["total_eligibles"], 0)
        self.assertEqual(recap_data["bilan_diffusion"]["succes"], 0)
        self.assertEqual(recap_data["bilan_diffusion"]["echecs"], 0)

    def test_08_utilisateur_lambda_commande_individuelle(self):
        """Un utilisateur lambda (non abonné) exécutant une commande reçoit le contenu sur son propre chat_id."""
        lambda_chat_id = "987654321"
        demandes = [{"key": "req:test", "data": {"chat_id": lambda_chat_id}}]

        destinataires = determiner_destinataires_eligibles(
            chat_principal=lambda_chat_id,
            demandes_calcul=demandes,
            source="telegram",
            mode="podcast",
            kv=self.kv,
        )

        # L'utilisateur lambda est bien le seul destinataire retenu
        self.assertEqual(destinataires, [lambda_chat_id])
        # Les abonnés n'ont pas été sollicités
        self.kv.lister_abonnes.assert_not_called()

    def test_09_mutualisation_calcul_multiples_utilisateurs_lambda(self):
        """Plusieurs requêtes lambda concurrentes pour le même calcul sont toutes livrées."""
        demande_1 = {"key": "req:1", "data": {"chat_id": "LAMBDA_1"}}
        demande_2 = {"key": "req:2", "data": {"chat_id": "LAMBDA_2"}}
        demande_3 = {"key": "req:3", "data": {"chat_id": "LAMBDA_3"}}

        destinataires = determiner_destinataires_eligibles(
            chat_principal="LAMBDA_1",
            demandes_calcul=[demande_1, demande_2, demande_3],
            source="telegram",
            mode="report",
            kv=self.kv,
        )

        self.assertEqual(destinataires, ["LAMBDA_1", "LAMBDA_2", "LAMBDA_3"])

    def test_10_diffusion_collective_schedule_reservee_aux_abonnes(self):
        """En mode schedule, seuls les abonnés et le canal principal reçoivent la veille, pas les utilisateurs ponctuels."""
        self.kv.lister_abonnes.return_value = ["SUB_A", "SUB_B", "SUB_C"]

        destinataires = determiner_destinataires_eligibles(
            chat_principal="CANAL_PRINCIPAL",
            demandes_calcul=[],
            source="schedule",
            mode="schedule",
            kv=self.kv,
        )

        self.assertEqual(destinataires, ["CANAL_PRINCIPAL", "SUB_A", "SUB_B", "SUB_C"])
        self.kv.lister_abonnes.assert_called_once()


if __name__ == "__main__":
    unittest.main()
