import asyncio
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from bs4 import BeautifulSoup
import feedparser
import httpx

from rss_discovery import decouvrir_flux

NAVIGATOR_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml, */*",
    "Accept-Language": "en-US,en;q=0.9,fr;q=0.8",
}


def convertir_date(entree):
    """Convertit la date du flux en objet datetime UTC, ou None si absente."""
    date_brute = (
        entree.get("published_parsed")
        or entree.get("updated_parsed")
    )
    if date_brute:
        try:
            dt = datetime(*date_brute[:6], tzinfo=timezone.utc)
            return dt
        except Exception:
            pass

    date_str = entree.get("published") or entree.get("updated") or ""
    if not date_str:
        return None

    try:
        dt = parsedate_to_datetime(date_str)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        try:
            dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError):
            return None


def nettoyer_resume(texte):
    soup = BeautifulSoup(texte or "", "html.parser")
    propre = " ".join(soup.get_text(" ").split())
    # Retire le pied WordPress « The post X appeared first on Y. »
    return re.sub(r"\s+The post\s.+?\sappeared first on\s.+$", "", propre,
                  flags=re.I | re.S).strip()


def compter_liens_externes(texte_html, url_article):
    """Compte les liens pointant vers un autre domaine avant nettoyage HTML."""
    if not texte_html:
        return 0
    soup = BeautifulSoup(texte_html, "html.parser")
    domaine_base = httpx.URL(url_article).host if url_article else ""
    compteur = 0
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.startswith("http") and domaine_base and domaine_base not in href:
            compteur += 1
    return compteur


async def collecter(sites):
    """Lit tous les flux et renvoie un tuple (articles, statuts_sources)."""
    articles = []
    statuts_sources = {}

    async with httpx.AsyncClient(
        timeout=15.0,
        follow_redirects=True,
        headers=NAVIGATOR_HEADERS,
    ) as client:

        async def traiter_site(site):
            source_id = site.get("id") or site.get("source_id")
            try:
                flux_url = site.get("flux") or await decouvrir_flux(client, site["url"])
                if not flux_url:
                    statuts_sources[source_id] = {
                        "active": False,
                        "dernier_article": None,
                        "erreur": "Flux introuvable",
                    }
                    return

                # Essai avec 1 retry si échec réseau/403
                reponse = None
                dernier_err = None
                for tentative in range(2):
                    try:
                        reponse = await client.get(flux_url)
                        if reponse.status_code in (403, 503) and tentative == 0:
                            await asyncio.sleep(1.0)
                            continue
                        reponse.raise_for_status()
                        break
                    except Exception as err:
                        dernier_err = err
                        if tentative == 0:
                            await asyncio.sleep(1.0)

                if reponse is None or reponse.is_error:
                    msg = str(dernier_err) if dernier_err else f"HTTP {getattr(reponse, 'status_code', 'erreur')}"
                    statuts_sources[source_id] = {
                        "active": False,
                        "dernier_article": None,
                        "erreur": msg,
                    }
                    return

                flux = feedparser.parse(reponse.content)

                if flux.bozo and not flux.entries:
                    statuts_sources[source_id] = {
                        "active": False,
                        "dernier_article": None,
                        "erreur": "Flux illisible",
                    }
                    return

                dates_articles = []

                for entree in flux.entries:
                    titre = entree.get("title", "").strip()
                    url = entree.get("link", "").strip()

                    if not titre or not url:
                        continue

                    date_dt = convertir_date(entree)
                    if date_dt:
                        dates_articles.append(date_dt)

                    resume_brut = (
                        entree.get("summary")
                        or entree.get("description")
                        or ""
                    )

                    auteur = entree.get("author", None)
                    if auteur in ["admin", "redaction", site.get("nom")]:
                        auteur = None

                    auteurs = [a.get("name") for a in entree.get("authors", []) if "name" in a]
                    contact = entree.get("author_detail", {}).get("email", None)
                    contenu = entree.get("content")
                    html_complet = contenu[0].get("value", "") if contenu else resume_brut
                    nb_liens = compter_liens_externes(html_complet, url)

                    articles.append({
                        "titre": titre,
                        "url": url,
                        "source": site.get("nom", source_id),
                        "source_id": source_id,
                        "date": date_dt,
                        "resume": nettoyer_resume(resume_brut),
                        "auteur": auteur,
                        "auteurs": auteurs,
                        "contact": contact,
                        "nb_liens_externes": nb_liens,
                        "lien_ok": None,  # Renseigné par enrichir()
                    })

                dernier_art = max(dates_articles) if dates_articles else None
                actif = True
                if not dernier_art:
                    actif = False
                else:
                    delta_jours = (datetime.now(timezone.utc) - dernier_art).days
                    if delta_jours > 90:
                        actif = False

                statuts_sources[source_id] = {
                    "active": actif,
                    "dernier_article": dernier_art,
                    "erreur": None,
                }

            except Exception as erreur:
                statuts_sources[source_id] = {
                    "active": False,
                    "dernier_article": None,
                    "erreur": str(erreur),
                }

        await asyncio.gather(
            *(traiter_site(site) for site in sites)
        )

    return articles, statuts_sources


async def enrichir(articles):
    """Vérifie le lien et complète l'auteur, en parallèle."""
    async with httpx.AsyncClient(
        timeout=8.0,
        follow_redirects=True,
        headers=NAVIGATOR_HEADERS,
    ) as client:
        await asyncio.gather(*(verifier_article(client, a) for a in articles))
    return articles


async def verifier_article(client, article):
    url = article.get("url")
    if not url:
        article["lien_ok"] = False
        return

    besoin_auteur = not article.get("auteur") and not article.get("auteurs")
    try:
        if besoin_auteur:
            reponse = await client.get(url)
        else:
            reponse = await client.head(url)
            if reponse.status_code in (403, 405, 429, 501):
                reponse = await client.get(url)
    except Exception:
        article["lien_ok"] = None
        return

    code = reponse.status_code
    if 200 <= code < 400:
        article["lien_ok"] = True
    elif code in (404, 410):
        article["lien_ok"] = False
    else:
        article["lien_ok"] = None

    if article["lien_ok"] and besoin_auteur:
        try:
            soup = BeautifulSoup(reponse.text, "html.parser")
            meta = soup.find("meta", attrs={"name": ["author", "parsely-author"]})
            if meta and meta.get("content"):
                article["auteur"] = meta["content"].strip()
        except Exception:
            pass