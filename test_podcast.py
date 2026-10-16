import unittest
from unittest.mock import patch

from pydantic import ValidationError

from editorial_contract import (
    ANIMATEURS,
    EpisodePodcast,
    RepliquePodcast,
    SegmentPodcast,
    SourceUtilisee,
    SyntheseEditoriale,
)
from podcast_generator import generer_podcast
from resume_generator import generer_synthese_globale


class Reponse:
    def __init__(self, parsed):
        self.parsed = parsed


class ModelesFictifs:
    def __init__(self, response):
        self.response = response
        self.appels = []

    def generate_content(self, **kwargs):
        self.appels.append(kwargs)
        return self.response


class ClientFictif:
    def __init__(self, response):
        self.models = ModelesFictifs(response)


def episode_fictif():
    return EpisodePodcast(
        titre_episode="La technologie sous conditions",
        resume_episode="Un épisode sur une annonce et les limites de sa vérification.",
        duree_estimee_minutes=12,
        debit_mots_par_minute=145,
        sujets_principaux=["Une annonce à nuancer"],
        segments=[
            SegmentPodcast(
                type_segment="introduction", sujet="Ouverture",
                sources_ids=["article:article-1"],
                repliques=[
                    RepliquePodcast(
                        speaker_id="animateur_a", speaker_name="Camille",
                        texte="On a une annonce qui paraît simple, mais elle cache une vraie question.",
                        sources_ids=["article:article-1"],
                    ),
                    RepliquePodcast(
                        speaker_id="animateur_b", speaker_name="Idriss",
                        texte="Oui, et les données disponibles permettent surtout de comprendre ses conditions.",
                        sources_ids=["article:article-1"],
                    ),
                ],
            ),
            SegmentPodcast(
                type_segment="conclusion", sujet="À retenir",
                sources_ids=["web:article-1:1"],
                repliques=[
                    RepliquePodcast(
                        speaker_id="animateur_a", speaker_name="Camille",
                        texte="Donc la bonne question n'est pas seulement ce qui est annoncé, mais dans quel contexte.",
                        sources_ids=["web:article-1:1"],
                    ),
                    RepliquePodcast(
                        speaker_id="animateur_b", speaker_name="Idriss",
                        texte="Exactement : il faut suivre les preuves, pas seulement la promesse.",
                        sources_ids=["web:article-1:1"],
                    ),
                ],
            ),
        ],
        sources=[
            SourceUtilisee(source_id="article:article-1", article_id="article-1"),
            SourceUtilisee(source_id="web:article-1:1", article_id="article-1", type_source="web"),
        ],
        conclusion="Suivre les preuves plutôt que la promesse.",
    )


class PodcastTests(unittest.TestCase):
    def setUp(self):
        self.articles = [{
            "id": "article-1", "titre": "Annonce IA", "resume": "Une entreprise annonce un modèle.",
            "source": "RSS Tech", "date": "2026-10-14", "url": "https://example.test/article",
        }]
        self.fiches = {"article-1": {
            "id": "article-1", "resume_fr": "Le modèle est annoncé, avec des limites.",
            "points_cles": ["Disponibilité progressive"], "noms_importants": ["Entreprise"],
            "chiffres_importants": [], "limites": "Résultats indépendants absents", "langue_source": "fr",
            "sources_web": [{"title": "Annonce officielle", "url": "https://example.test/source"}],
            "contradictions": [{"analyse": "La promesse n'est pas encore confirmée indépendamment."}],
        }}

    def test_noms_fixes_et_validation_des_locuteurs(self):
        self.assertEqual(ANIMATEURS["animateur_a"].nom_public, "Camille")
        self.assertEqual(ANIMATEURS["animateur_b"].nom_public, "Idriss")
        with self.assertRaises(ValidationError):
            RepliquePodcast(speaker_id="animateur_a", speaker_name="Idriss", texte="Erreur")
        with self.assertRaises(ValidationError):
            SegmentPodcast(
                type_segment="developpement", sujet="Alternance",
                repliques=[
                    RepliquePodcast(speaker_id="animateur_a", speaker_name="Camille", texte="Une phrase."),
                    RepliquePodcast(speaker_id="animateur_a", speaker_name="Camille", texte="Une autre phrase."),
                ],
            )

    @patch("podcast_generator.generer_synthese_globale")
    @patch("podcast_generator.executer_generation_structuree")
    def test_episode_structure_sources_et_personnalites(self, mock_exec, synthese):
        synthese.return_value = SyntheseEditoriale(
            resume_global="Une annonce à replacer dans son contexte.",
            sources_ids=["article:article-1"],
        )
        mock_exec.return_value = (episode_fictif(), {"fournisseur": "gemini"})

        episode = generer_podcast(self.articles, self.fiches, duree_cible_minutes=12, debit_mots_par_minute=140)

        self.assertIsInstance(episode, EpisodePodcast)
        self.assertEqual({r.speaker_name for s in episode.segments for r in s.repliques}, {"Camille", "Idriss"})
        self.assertEqual(episode.sources[1].url, "https://example.test/source")
        self.assertEqual(episode.duree_estimee_minutes, round(len(" ".join(r.texte for s in episode.segments for r in s.repliques).split()) / 140, 2))
        prompt = mock_exec.call_args.kwargs["prompt"]
        self.assertIn("Curieuse, spontanée", prompt)
        self.assertIn("Connaisseur, pédagogue", prompt)
        self.assertIn("Résultats indépendants absents", prompt)
        self.assertNotIn("indications_audio, jamais dans texte", " ".join(r.texte for s in episode.segments for r in s.repliques))

    def test_entree_vide_est_explicitement_refusee(self):
        with self.assertRaisesRegex(ValueError, "sans article"):
            generer_podcast([], {})

    @patch("resume_generator.executer_generation_structuree")
    def test_synthese_utilise_fiches_et_conserve_compatibilite_texte(self, mock_exec):
        synthese = SyntheseEditoriale(
            resume_global="Une tendance relie les deux éléments disponibles.",
            sources_ids=["article:article-1"],
        )
        mock_exec.return_value = (synthese, {"fournisseur": "gemini"})
        resultat = generer_synthese_globale(self.articles, fiches_editoriales=self.fiches, retourner_objet=True)
        self.assertIsInstance(resultat, SyntheseEditoriale)
        self.assertIn("points_cles", mock_exec.call_args.kwargs["prompt"])

        mock_exec.return_value = (synthese, {"fournisseur": "gemini"})
        self.assertEqual(
            generer_synthese_globale(self.articles, fiches_editoriales=self.fiches),
            "Une tendance relie les deux éléments disponibles.",
        )

    def test_code_langue_espeak_francais(self):
        from kokoro_tts import determiner_code_langue_espeak
        self.assertEqual(determiner_code_langue_espeak("fr"), "fr-fr")
        self.assertEqual(determiner_code_langue_espeak("FR"), "fr-fr")
        self.assertEqual(determiner_code_langue_espeak("fra"), "fr-fr")
        self.assertEqual(determiner_code_langue_espeak("french"), "fr-fr")
        self.assertEqual(determiner_code_langue_espeak("en"), "en-us")

    def test_charger_voix_idriss_numpy(self):
        from kokoro_tts import charger_voix_idriss_numpy
        from pathlib import Path
        if Path("mm_perso.pt").is_file():
            voix = charger_voix_idriss_numpy()
            self.assertIsNotNone(voix)
            self.assertEqual(voix.shape, (510, 1, 256))

    @patch("time.sleep", return_value=None)
    def test_gemini_503_retry_temporaire_puis_succes(self, mock_sleep):
        from resume_generator import appeler_gemini_avec_retry
        from unittest.mock import MagicMock

        client = MagicMock()
        client.models.generate_content.side_effect = [
            Exception("google.genai.errors.ServerError: 503 UNAVAILABLE - Model overloaded"),
            Reponse("succes"),
        ]

        res = appeler_gemini_avec_retry(client, "gemini-model", "test prompt", None, max_tentatives=3)
        self.assertEqual(res.parsed, "succes")
        self.assertEqual(client.models.generate_content.call_count, 2)
        mock_sleep.assert_called_once()

    @patch("time.sleep", return_value=None)
    @patch("resume_generator.executer_generation_structuree")
    def test_gemini_503_persistant_declenche_repli_rss(self, mock_exec, mock_sleep):
        from resume_generator import generer_resumes
        from ai_fallback import TousFournisseursEchouesError

        mock_exec.side_effect = TousFournisseursEchouesError("Tous les fournisseurs IA ont échoué")

        articles_input = [{
            "id": "a1", "titre": "Robot chirurgical innovant",
            "resume": "Une nouvelle plateforme robotique améliore la précision des gestes chirurgicaux.",
            "source": "Medical News", "date": "2026-10-15", "url": "https://example.com/robot",
        }]

        arts, fiches = generer_resumes(articles_input, taille_lot=1)
        self.assertEqual(len(arts), 1)
        self.assertIn("plateforme robotique", arts[0]["resume"])
        self.assertIn("https://example.com/robot", fiches)
        self.assertIn("Résumé généré à partir du flux RSS", fiches["https://example.com/robot"]["limites"])

    def test_audio_moteur_secours_quand_kokoro_echoue(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock, patch
        import kokoro_tts

        episode_mock = MagicMock()
        episode_mock.segments = [
            MagicMock(repliques=[
                MagicMock(speaker_id="animateur_a", texte="Bonjour Camille"),
                MagicMock(speaker_id="animateur_b", texte="Bonjour Idriss"),
            ])
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            cible = Path(tmpdir) / "test_secours.mp3"
            with patch.object(kokoro_tts.KokoroEngine, "initialiser", return_value=False):
                sortie = kokoro_tts.generer_audio_podcast(episode_mock, cible, autoriser_secours=True)
                self.assertTrue(Path(sortie).is_file())
                self.assertGreater(Path(sortie).stat().st_size, 1024)

    def test_audio_kokoro_sans_secours_leve_erreur(self):
        from unittest.mock import MagicMock, patch
        import kokoro_tts

        episode_mock = MagicMock()
        episode_mock.segments = [MagicMock(repliques=[MagicMock(speaker_id="animateur_a", texte="Test")])]

        with patch.object(kokoro_tts.KokoroEngine, "initialiser", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "Kokoro-82M"):
                kokoro_tts.generer_audio_podcast(episode_mock, "output/fail.mp3", autoriser_secours=False)


if __name__ == "__main__":
    unittest.main()
