from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from article_contract import normaliser_articles
from resume_generator import generer_resumes
from pdf_generator import generer_markdown, generer_pdf


class RapportsTests(unittest.TestCase):
    def setUp(self):
        self.articles = [
            {
                "published": "13/10/2026", "feed_source": "Tech & sécurité",
                "title": "Un titre <spécial> et très long", "summary": "Résumé & détails. " * 300,
                "relevance_score": "85.4", "link": "https://example.com/article?x=1&y=2",
            },
            {"title": None, "score": 130, "url": "javascript:alert(1)", "resume": None},
            "entrée invalide",
        ]

    def test_normalisation_et_liens(self):
        articles = normaliser_articles(self.articles)
        self.assertEqual(len(articles), 2)
        self.assertEqual(articles[0]["score"], 85)
        self.assertEqual(articles[0]["url"], "https://example.com/article?x=1&y=2")
        self.assertEqual(articles[1]["titre"], "Sans titre")
        self.assertIsNone(articles[1]["score"])
        self.assertEqual(articles[1]["url"], "")

    def test_generateur_resumes_accepte_un_lot_vide_sans_appeler_le_modele(self):
        self.assertEqual(generer_resumes([]), ([], {}))

    @patch("resume_generator.resumer_lot")
    def test_generateur_resumes_normalise_et_associe_les_fiches(self, resumer_lot):
        resumer_lot.return_value = {
            "a00001": {
                "id": "a00001", "resume_fr": "Résumé généré.",
                "points_cles": [], "noms_importants": [],
                "chiffres_importants": [], "limites": "", "langue_source": "fr",
            }
        }
        articles, fiches = generer_resumes([
            {"title": "Titre RSS", "feed_source": "RSS", "link": "https://example.com", "score": "90"}
        ])
        self.assertEqual(articles[0]["titre"], "Titre RSS")
        self.assertEqual(articles[0]["resume"], "Résumé généré.")
        self.assertEqual(articles[0]["score"], 90)
        self.assertIn("https://example.com", fiches)

    def test_pdf_et_markdown_avec_donnees_incompletes(self):
        with TemporaryDirectory() as repertoire:
            pdf = Path(repertoire) / "rapport.pdf"
            markdown = Path(repertoire) / "rapport.md"
            date = datetime(2026, 10, 13, 12, 0)
            generer_pdf(self.articles, "IA & cybersécurité", pdf, date)
            generer_markdown(self.articles, "IA & cybersécurité", markdown, date)
            self.assertGreater(pdf.stat().st_size, 1_000)
            contenu = markdown.read_text(encoding="utf-8")
            self.assertIn("Articles inclus :** 2", contenu)
            self.assertIn("https://example.com/article?x=1&y=2", contenu)
            self.assertNotIn("javascript:alert", contenu)

    def test_note_de_verification_publiable_sans_metadonnees_internes(self):
        with TemporaryDirectory() as repertoire:
            markdown = Path(repertoire) / "rapport.md"
            generer_markdown([{
                "titre": "Article", "resume": "Résumé public.",
                "note_verification_pdf": "Les résultats indépendants restent limités.",
                "contradictions": [{"analyse": "Interne, ne doit pas être exporté"}],
            }], "Test", markdown)
            contenu = markdown.read_text(encoding="utf-8")
            self.assertIn("Note de vérification", contenu)
            self.assertIn("résultats indépendants", contenu)
            self.assertNotIn("Interne, ne doit pas être exporté", contenu)


if __name__ == "__main__":
    unittest.main()
