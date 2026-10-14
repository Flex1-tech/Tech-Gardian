import asyncio
import json
import warnings
from datetime import datetime, timezone

from bs4 import XMLParsedAsHTMLWarning

from processor import finaliser, traiter
from rss_collector import collecter, enrichir

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)


async def main():
    with open("config.json", encoding="utf-8") as f:
        config = json.load(f)
    theme = config["themes"]["robotique_sante"]
    sites = {s["id"]: s for s in config["sites"]}

    print("Début de la collecte RSS...")
    articles, statuts = await collecter(config["sites"])
    print(f"{len(articles)} articles collectés, {len(statuts)} sources analysées")

    for sid, st in statuts.items():
        if st["erreur"] or not st["active"]:
            print(f"  à vérifier : {sid} ({st['erreur'] or 'inactive'})")

    inconnus = {a["source_id"] for a in articles} - set(sites)
    print("Sources absentes de config.json :", inconnus or "aucune")

    top = traiter(articles, theme)
    top = await enrichir(top)
    top = finaliser(top, theme, sites)

    donnees = {
        "date_execution": datetime.now(timezone.utc).isoformat(),
        "statuts_sources": statuts,
        "articles": top,
    }
    with open("resultats_veille.json", "w", encoding="utf-8") as f:
        json.dump(donnees, f, ensure_ascii=False, indent=4, default=str)
    print(f"[Succès] {len(top)} articles enregistrés dans resultats_veille.json")
    
    
    top = traiter(articles, theme)            # les 15 plus pertinents
    top = await enrichir(top)  
    top = finaliser(top, theme, sites)

    for a in top:                                       
        d = a.get("date")
        c =a["detail_pertinence"]
        print(a["score_pertinence"], a["score"],
              d.date() if d else "sans date",
              a["source_id"], "|", a["titre"][:60])
        print(a["titre"][:40], "|", c["specifiques_titre"] + c["specifiques_resume"],
          "| robot:", c["mots_robotique"], "| santé:", c["mots_sante"])
if __name__ == "__main__":
    asyncio.run(main())
