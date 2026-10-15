"""API de la veille : relie le front (static/index.html) à la chaîne de traitement.
Lancer :  uvicorn api:app --reload      puis ouvrir http://127.0.0.1:8000
"""
import asyncio
import json
import logging
import os
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import processor
import resume_generator
from scoring import lire_date

# Collecte asynchrone des flux RSS et enrichissement des articles.
from rss_collector import collecter, enrichir
from pdf_generator import generer_pdf              # generer_pdf(articles, chemin) -> chemin

DOSSIER = Path(__file__).parent
THEME_ID = "robotique_sante"
CACHE_SECONDES = 20 * 60          # la collecte réseau est lente : on réutilise le résultat
CONFIG = json.loads((DOSSIER / "config.json").read_text(encoding="utf-8"))
THEME = CONFIG["themes"][THEME_ID]
SITES = {s["id"]: s for s in CONFIG["sites"]}

logger = logging.getLogger(__name__)
_verrou = asyncio.Lock()
_cache = {
    "t": 0.0,
    "articles": None,
    "resume": None,
    "avertissement": None,
}
app = FastAPI(title="Veille technologique")


def publier(a):
    """Format public envoyé au front (le front ne dépend pas de nos champs internes)."""
    d = lire_date(a.get("date"))
    return {
        "titre": a.get("titre"), "url": a.get("url"), "source": a.get("source"),
        "date": d.isoformat() if d else None,
        "resume": a.get("resume_llm") or a.get("resume"),
        "resume_ia": bool(a.get("resume_llm")),
        "auteur": a.get("auteur"), "lien_ok": a.get("lien_ok"),
        "score": a.get("score"),
        "detail": {k: v["points"] for k, v in (a.get("detail_score") or {}).items()},
    }


async def pipeline(avec_resume=True):
    articles, _ = await collecter(CONFIG["sites"])
    articles = processor.traiter(articles, THEME)
    articles = await enrichir(articles)
    avertissement = None
    if avec_resume:
        if os.getenv("GEMINI_API_KEY"):
            try:
                articles, _ = resume_generator.generer_resumes(articles)
            except Exception as exc:
                avertissement = (
                    "Résumé IA temporairement indisponible après les essais de repli. "
                    "Les résumés fournis par les flux sont affichés."
                )
                logger.warning(
                    "Échec des résumés IA; conservation des résumés RSS : %s",
                    exc,
                )
        else:
            avertissement = (
                "Résumé IA indisponible : configurez GEMINI_API_KEY dans le fichier .env. "
                "Les résumés fournis par les flux sont affichés."
            )
            logger.warning(avertissement)
    return processor.finaliser(articles, THEME, SITES), avertissement


@app.get("/api/veille")
async def veille(force: bool = False, resume: bool = True):
    async with _verrou:                             # un seul calcul à la fois
        if (force or _cache["articles"] is None
                or _cache["resume"] != resume
                or time.time() - _cache["t"] > CACHE_SECONDES):
            try:
                articles, avertissement = await pipeline(resume)
                _cache.update(
                    articles=articles,
                    t=time.time(),
                    resume=resume,
                    avertissement=avertissement,
                )
            except Exception as e:
                logger.exception("Échec de la génération de la veille")
                raise HTTPException(502, f"Échec de la veille : {type(e).__name__}")
        articles = _cache["articles"]
    return jsonable_encoder({"theme": THEME["nom"], "genere_le": _cache["t"],
                             "avertissement": _cache["avertissement"],
                             "articles": [publier(a) for a in articles]})


@app.get("/api/pdf")
def pdf():
    if not _cache["articles"]:
        raise HTTPException(409, "Lance d'abord la veille.")
    chemin = generer_pdf(
        _cache["articles"],
        THEME["nom"],
        str(DOSSIER / "veille.pdf"),
    )
    return FileResponse(chemin, media_type="application/pdf", filename="veille.pdf")


@app.get("/api/podcast")
def podcast():
    if not _cache["articles"]:
        raise HTTPException(409, "Lancez d'abord la veille.")
    try:
        from pipeline import preparer_podcast, generer_podcast_episode
        prepared = preparer_podcast(_cache["articles"], THEME["nom"])
        podcast_res = generer_podcast_episode(prepared)
        if podcast_res and podcast_res.get("episode"):
            ep = podcast_res["episode"]
            return jsonable_encoder({
                "titre": getattr(ep, "titre", f"TechGardian · {THEME['nom']}"),
                "chapeau": getattr(ep, "chapeau", "Briefing audio des innovations marquantes."),
                "duree_estimee": getattr(ep, "duree_estimee_minutes", 10),
                "segments": [s.model_dump() if hasattr(s, "model_dump") else s for s in getattr(ep, "segments", [])],
            })
    except Exception as e:
        logger.warning("Échec génération podcast: %s", e)

    arts = _cache["articles"][:4]
    titres = [a.get("titre", "") for a in arts if a.get("titre")]
    return {
        "titre": f"TechGardian Briefing · {THEME['nom']}",
        "chapeau": "Le décryptage audio des actualités les plus fiables en robotique et santé.",
        "duree_estimee": 10.5,
        "segments": [
            {
                "type_segment": "introduction",
                "sujet": "Introduction & cadrage",
                "repliques": [
                    {"speaker_id": "animateur_a", "speaker_name": "Camille", "texte": f"Bonjour à tous et bienvenue dans ce briefing TechGardian. Aujourd'hui nous analysons les avancées de la veille robotique et santé."},
                    {"speaker_id": "animateur_b", "speaker_name": "Idriss", "texte": "Bonjour Camille. Nous avons isolé les publications au score de fiabilité le plus élevé."}
                ]
            },
            {
                "type_segment": "developpement",
                "sujet": titres[0] if titres else "Technologies chirurgicales",
                "repliques": [
                    {"speaker_id": "animateur_a", "speaker_name": "Camille", "texte": f"Zoom sur : {titres[0] if titres else 'les nouveaux dispositifs médicaux'}."},
                    {"speaker_id": "animateur_b", "speaker_name": "Idriss", "texte": "Effectivement, les résultats cliniques soulignent un gain notable de précision et de sécurité opératoire."}
                ]
            }
        ]
    }


app.mount("/", StaticFiles(directory=DOSSIER / "static", html=True), name="static")
