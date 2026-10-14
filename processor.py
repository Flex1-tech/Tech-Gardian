import re
from datetime import datetime, timezone
import scoring
from scoring import calculer_similarites, normaliser_texte , score_final
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

LIMITE = 15
AGE_MAX_JOURS = 45


def nettoyer_url(url):
    p = urlsplit((url or "").strip())
    params = [(k, v) for k, v in parse_qsl(p.query)
              if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid")]
    hote = p.netloc.lower().removeprefix("www.")
    return urlunsplit((p.scheme.lower(), hote, p.path.rstrip("/"), urlencode(params), ""))


def cle_titre(article):
    return re.sub(r"\W+", " ", normaliser_texte(article.get("titre"))).strip()


def dedupliquer(articles):
    """Supprime les doublons d'URL, puis de titre. Garde la version au résumé le plus long."""
    def mieux(a, b):
        return a if len(a.get("resume") or "") >= len(b.get("resume") or "") else b

    par_url = {}
    for i, a in enumerate(articles):
        cle = nettoyer_url(a.get("url")) or f"__sans_url_{i}"
        par_url[cle] = mieux(par_url[cle], a) if cle in par_url else a

    par_titre, sans_titre = {}, []
    for a in par_url.values():
        cle = cle_titre(a)
        if not cle:
            sans_titre.append(a)
        else:
            par_titre[cle] = mieux(par_titre[cle], a) if cle in par_titre else a
    return list(par_titre.values()) + sans_titre


def cle_tri(a):
    date = a.get("date")
    ts = date.timestamp() if hasattr(date, "timestamp") else 0
    return (a["detail_pertinence"]["total_pondere"], a["score_pertinence"], ts)

def trop_ancien(article, age_max=AGE_MAX_JOURS):
    date = scoring.lire_date(article.get("date"))
    return date is not None and (datetime.now(timezone.utc) - date).days > age_max


def traiter(articles, theme, limite=LIMITE):
    articles = dedupliquer([a for a in articles if not trop_ancien(a)])
    similarites = calculer_similarites(articles, theme)
    retenus = []
    for a, sim in zip(articles, similarites):
        if not scoring.passe_filtre(a, theme):
            continue
        a["similarite"] = sim
        a["score_pertinence"], a["detail_pertinence"] = scoring.score_pertinence(a, theme, sim)
        retenus.append(a)
    retenus.sort(key=cle_tri, reverse=True)
    return retenus[:limite]


def finaliser(articles, theme, sites):
    """À appeler APRÈS enrichir() : calcule le score final des articles retenus."""
    for a in articles:
        source = sites.get(a.get("source_id"), {})
        a["score"], a["detail_score"] = score_final(a, source, theme, a["similarite"])
    return articles