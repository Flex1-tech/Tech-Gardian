"""Validation Gemini opt-in : jamais exécutée par défaut.

Exécution volontaire :
    $env:RUN_GEMINI_INTEGRATION='1'
    .\\.venv\\Scripts\\python.exe -m unittest -v test_gemini_integration.py

La commande utilise la clé GEMINI_API_KEY déjà configurée et effectue deux appels
(synthèse puis épisode). Elle ne crée aucun fichier et ne modifie aucune donnée.
"""

from __future__ import annotations

import csv
import os
from pathlib import Path
import unittest

from editorial_contract import ANIMATEURS, EpisodePodcast
from podcast_generator import generer_podcast

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


RACINE = Path(__file__).parent
ACTIVER = os.getenv("RUN_GEMINI_INTEGRATION") == "1"
CLE_DISPONIBLE = bool(os.getenv("GEMINI_API_KEY"))


def articles_representatifs() -> tuple[list[dict], dict[str, dict]]:
    """Sélectionne trois articles RSS déjà archivés, de sources distinctes."""
    articles: list[dict] = []
    fiches: dict[str, dict] = {}
    sources_vues: set[str] = set()
    with (RACINE / "rss_articles.csv").open(encoding="utf-8-sig", newline="") as fichier:
        for ligne in csv.DictReader(fichier):
            titre = (ligne.get("title") or "").strip()
            resume = (ligne.get("summary") or "").strip()
            source = (ligne.get("feed_source") or "").strip()
            if not titre or not resume or source in sources_vues:
                continue
            identifiant = f"integration-{len(articles) + 1}"
            articles.append({
                "id": identifiant,
                "titre": titre,
                "resume": resume,
                "source": source,
                "date": (ligne.get("published") or ligne.get("updated") or "").strip(),
                "url": (ligne.get("link") or "").strip(),
            })
            fiches[identifiant] = {
                "id": identifiant,
                "resume_fr": resume,
                "points_cles": [],
                "noms_importants": [],
                "chiffres_importants": [],
                "limites": "Validation intégration : aucune recherche complémentaire n'est lancée.",
                "langue_source": "inconnue",
            }
            sources_vues.add(source)
            if len(articles) == 3:
                break
    if len(articles) < 2:
        raise RuntimeError("Le jeu RSS archivé ne contient pas assez d'articles exploitables")
    return articles, fiches


@unittest.skipUnless(
    ACTIVER and CLE_DISPONIBLE,
    "Test Gemini désactivé : définir RUN_GEMINI_INTEGRATION=1 et GEMINI_API_KEY.",
)
class ValidationGeminiReelleTests(unittest.TestCase):
    def test_episode_reel_est_structurellement_et_editorialement_coherent(self):
        articles, fiches = articles_representatifs()
        episode = generer_podcast(
            articles,
            fiches,
            domaine="veille technologique",
            duree_cible_minutes=float(os.getenv("GEMINI_INTEGRATION_DURATION", "6")),
        )

        self.assertIsInstance(episode, EpisodePodcast)
        self.assertGreaterEqual(len(episode.segments), 2)
        repliques = [replique for segment in episode.segments for replique in segment.repliques]
        self.assertGreaterEqual(len(repliques), 6)
        self.assertEqual({r.speaker_id for r in repliques}, set(ANIMATEURS))
        self.assertTrue(any("?" in r.texte for r in repliques if r.speaker_id == "animateur_a"))
        self.assertTrue(any(r.sources_ids for r in repliques))
        self.assertTrue(episode.sources)
        self.assertGreater(episode.duree_estimee_minutes, 0)
        for replique in repliques:
            self.assertEqual(replique.speaker_name, ANIMATEURS[replique.speaker_id].nom_public)
            self.assertNotIn("[pause", replique.texte.lower())
            self.assertNotIn("[musique", replique.texte.lower())


if __name__ == "__main__":
    unittest.main()
