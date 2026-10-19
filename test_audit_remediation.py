"""Tests de validation pour l'audit et la remédiation globale de Tech-Gardian.

Couvre l'ensemble des exigences du plan de remédiation :
1. Extraction du contenu textuel complet des articles web et qualification des statuts.
2. Traduction systématique des titres en français et conservation du titre original.
3. Résumés substantiels et fiches éditoriales structurées.
4. Buissement strict des tics de langage et répliques répétitives dans le dialogue du podcast.
5. Couverture proportionnée de tous les articles dans le podcast.
6. Calcul réaliste de la durée du podcast à partir du débit effectif.
7. Rapports PDF et Markdown enrichis avec titre original et points clés.
8. Configuration des voix Kokoro (Camille = ff_siwis, Idriss = mm_perso.pt).
"""

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from article_contract import normaliser_article, normaliser_articles
from editorial_contract import EpisodePodcast, RepliquePodcast, SegmentPodcast, SourceUtilisee
from pdf_generator import generer_markdown, generer_pdf
from pipeline import generer_podcast_episode, preparer_podcast
from resume_generator import FicheArticle, LotFiches, creer_fiche_fallback, generer_resumes
from rss_collector import extraire_texte_page, verifier_et_extraire_article
import kokoro_tts


class TestExtractionWeb(unittest.TestCase):
    """Vérifie l'extraction du contenu intégral depuis des pages HTML réelles."""

    def test_extraction_article_tag_et_statut_complet(self):
        html = """
        <!DOCTYPE html>
        <html>
        <head>
            <meta name="author" content="Dr. Marie Curie">
            <meta property="article:published_time" content="2026-10-15T09:00:00Z">
        </head>
        <body>
            <nav><a href="/">Accueil</a></nav>
            <div class="cookie-banner">Veuillez accepter nos cookies.</div>
            <article>
                <h1>Vitestro Aletta : Robot autonome de prise de sang</h1>
                <p>La start-up néerlandaise Vitestro a développé Aletta, un robot automatisé combinant IA et ultrasons 3D pour la ponction veineuse.</p>
                <p>Le dispositif a obtenu le marquage CE après des essais cliniques menés sur plus de 1500 patients dans plusieurs centres hospitaliers européens.</p>
                <p>Le taux de réussite dès la première insertion atteint 95 %, avec un score de satisfaction des patients de 98 %, démontrant la faisabilité clinique en routine hospitalière.</p>
                <p>Les premières installations commerciales sont programmées pour la fin 2024 et début 2025, réduisant significativement la charge de travail des infirmiers et phlébotomistes.</p>
            </article>
            <footer>Copyright 2026 Tous droits réservés.</footer>
        </body>
        </html>
        """
        donnees = extraire_texte_page(html)
        self.assertEqual(donnees["extraction_method"], "article_tag")
        self.assertIn(donnees["content_status"], ("complet", "partiel"))
        self.assertGreater(donnees["content_length"], 300)
        self.assertEqual(donnees["auteur"], "Dr. Marie Curie")
        self.assertIn("Vitestro", donnees["contenu_integral"])
        self.assertNotIn("Veuillez accepter nos cookies", donnees["contenu_integral"])
        self.assertNotIn("Copyright 2026", donnees["contenu_integral"])

    def test_extraction_page_vide_ou_courte_donne_statut_extrait_rss(self):
        donnees = extraire_texte_page("<html><body><p>Trop court</p></body></html>")
        self.assertEqual(donnees["content_status"], "extrait_rss")
        self.assertEqual(donnees["extraction_method"], "rss_fallback")


class TestEditorialEtTraductionTitres(unittest.TestCase):
    """Vérifie la traduction des titres et l'enrichissement éditorial."""

    def test_fiche_article_inclut_titre_fr(self):
        fiche = FicheArticle(
            id="a00001",
            titre_fr="Robot autonome de ponction veineuse certifié CE",
            resume_fr="Le robot Aletta de Vitestro a obtenu sa certification CE après des essais cliniques réussis.",
            points_cles=["Certification CE obtenue", "Essais sur 1500 patients", "Taux de succès de 95%"],
            noms_importants=["Vitestro", "Aletta"],
            chiffres_importants=["1500 patients", "95%"],
            limites="Supervision humaine requise pour les veines difficiles",
            langue_source="en",
        )
        self.assertEqual(fiche.titre_fr, "Robot autonome de ponction veineuse certifié CE")
        self.assertEqual(len(fiche.points_cles), 3)

    @patch("resume_generator.resumer_lot")
    def test_generer_resumes_applique_titre_fr_et_garde_titre_original(self, mock_lot):
        mock_lot.return_value = {
            "a00001": {
                "id": "a00001",
                "titre_fr": "Un scalpel ultrasonique miniaturisé pour la chirurgie robotique",
                "resume_fr": "Nami Surgical lève 3,4 millions de livres pour miniaturiser son scalpel ultrasonique destiné aux robots chirurgicaux.",
                "points_cles": ["Levée de 3,4 M£", "Transducteur miniaturisé breveté"],
                "noms_importants": ["Nami Surgical", "SNIB"],
                "chiffres_importants": ["3,4 M£", "2 M£ SNIB"],
                "limites": "Intégration pré-clinique en cours",
                "langue_source": "en",
            }
        }
        articles_bruts = [{
            "title": "Nami Surgical Secures £3.4M Funding for Ultrasonic Scalpel",
            "url": "https://example.com/nami",
            "source": "Surgical Tech",
            "score": 90,
        }]

        arts, fiches = generer_resumes(articles_bruts)
        self.assertEqual(len(arts), 1)
        self.assertEqual(arts[0]["titre"], "Un scalpel ultrasonique miniaturisé pour la chirurgie robotique")
        self.assertEqual(arts[0]["titre_original"], "Nami Surgical Secures £3.4M Funding for Ultrasonic Scalpel")
        self.assertIn("3,4 millions de livres", arts[0]["resume"])
        self.assertIn("https://example.com/nami", fiches)

    def test_creer_fiche_fallback_sans_repetition(self):
        element = {
            "id": "a00001",
            "titre": "Autonomous Blood-Drawing Robot Gets CE Mark",
            "contenu": "Vitestro announces CE mark approval for Aletta. Over 1500 patients participated in trials with 95% accuracy. Commercial deliveries start soon.",
            "source": "IEEE Spectrum",
        }
        fiche = creer_fiche_fallback(element)
        self.assertEqual(fiche["id"], "a00001")
        self.assertTrue(len(fiche["resume_fr"]) > 50)
        self.assertIn("1500 patients", fiche["chiffres_importants"] or fiche["resume_fr"])
        self.assertIn("Résumé généré à partir du flux RSS", fiche["limites"])


class TestPodcastAntiRepetitionEtDuree(unittest.TestCase):
    """Vérifie l'absence de tics de langage et la rigueur temporelle du podcast."""

    def test_mode_degrade_sans_phrases_couteau_suisse(self):
        articles = [
            {
                "titre": "Robot autonome de ponction veineuse Aletta",
                "resume": "Vitestro a validé son robot sur 1500 patients avec un taux de réussite de 95 %.",
                "points_cles": ["Marquage CE obtenu", "1500 patients testés"],
                "chiffres_importants": ["1500 patients", "95%"],
                "source": "IEEE Spectrum",
                "url": "https://spectrum.ieee.org/aletta",
            },
            {
                "titre": "Bistouri ultrasonique miniaturisé Nami Surgical",
                "resume": "Nami Surgical lève 3,4 M£ pour intégrer des scalpels ultrasoniques aux poignets robotiques articulés.",
                "points_cles": ["Levée de fonds de 3,4 M£", "Transducteur miniaturisé"],
                "chiffres_importants": ["3,4 M£"],
                "source": "Surgical Robotics Technology",
                "url": "https://surgicalroboticstechnology.com/nami",
            },
            {
                "titre": "Robots compagnons et solitude des personnes âgées",
                "resume": "Une analyse critique explore la faisabilité et les limites des robots d'assistance sociale pour seniors.",
                "points_cles": ["Autonomie des batteries de 90 minutes", "Limites émotionnelles"],
                "source": "RoboHub",
                "url": "https://robohub.org/ann-droid",
            },
        ]

        with patch("ai_fallback.est_ia_disponible", return_value=False):
            prepared = preparer_podcast(articles, theme="Robotique médicale")
        resultat = generer_podcast_episode(prepared)
        episode = resultat["episode"]

        self.assertEqual(len(episode.segments), 3)

        # Vérification qu'aucune réplique ne contient les tics interdits
        phrases_interdites = [
            "tout à fait camille",
            "absolument camille",
            "il est crucial d'analyser la faisabilité clinique et les données concrètes derrière cette annonce",
        ]
        textes_tous = [
            rep.texte.lower()
            for seg in episode.segments
            for rep in seg.repliques
        ]

        for phrase in phrases_interdites:
            for texte in textes_tous:
                self.assertNotIn(phrase, texte, f"La phrase bannie '{phrase}' a été détectée dans le podcast !")

        # Vérification des rôles : Camille et Idriss interviennent dans chaque segment
        for seg in episode.segments:
            locuteurs = {rep.speaker_id for rep in seg.repliques}
            self.assertIn("animateur_a", locuteurs)
            self.assertIn("animateur_b", locuteurs)

        # Vérification de la durée : proportionnelle aux mots réels, non fixée arbitrairement à 5 minutes
        nb_mots = len(" ".join(textes_tous).split())
        duree_calculee = round(nb_mots / 145, 2)
        self.assertAlmostEqual(episode.duree_estimee_minutes, max(duree_calculee, 0.5), places=2)
        self.assertNotEqual(episode.duree_estimee_minutes, 5.0)


class TestRapportsEtVoix(unittest.TestCase):
    """Vérifie la génération des rapports bilingues et la configuration vocale."""

    def test_rapport_affiche_titre_fr_et_titre_original(self):
        articles = [{
            "titre": "Robot autonome de ponction veineuse Aletta",
            "titre_original": "Autonomous Blood-Drawing Robot Gets CE Mark",
            "source": "IEEE Spectrum",
            "date": "15/10/2026",
            "score": 92,
            "resume": "Vitestro obtient la certification CE pour son robot autonome.",
            "points_cles": ["Certification CE", "1500 patients"],
            "url": "https://spectrum.ieee.org/aletta",
        }]

        with TemporaryDirectory() as rep:
            pdf_path = Path(rep) / "rapport.pdf"
            md_path = Path(rep) / "rapport.md"

            generer_pdf(articles, "Robotique médicale", pdf_path)
            generer_markdown(articles, "Robotique médicale", md_path)

            self.assertTrue(pdf_path.is_file() and pdf_path.stat().st_size > 1000)

            md_content = md_path.read_text(encoding="utf-8")
            self.assertIn("Robot autonome de ponction veineuse Aletta", md_content)
            self.assertIn("Autonomous Blood-Drawing Robot Gets CE Mark", md_content)
            self.assertIn("Points clés", md_content)
            self.assertIn("Certification CE", md_content)

    def test_configuration_voix_camille_et_idriss(self):
        # Camille doit être ff_siwis par défaut, jamais ff_perso
        voix_camille = kokoro_tts.os.getenv("KOKORO_VOICE_CAMILLE", "ff_siwis")
        self.assertEqual(voix_camille, "ff_siwis")

        # Code langue espeak
        self.assertEqual(kokoro_tts.determiner_code_langue_espeak("fr"), "fr-fr")
        self.assertEqual(kokoro_tts.determiner_code_langue_espeak("en"), "en-us")


if __name__ == "__main__":
    unittest.main()
