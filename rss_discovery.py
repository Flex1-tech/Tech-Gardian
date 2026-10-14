
import httpx
from bs4 import BeautifulSoup
from urllib.parse import urljoin


async def decouvrir_flux(client, url_site):
    try:
        reponse = await client.get(url_site)
        reponse.raise_for_status()

        soup = BeautifulSoup(reponse.text, "html.parser")

        # Chercher les flux déclarés dans la page
        for lien in soup.find_all("link", href=True):
            type_flux = lien.get("type", "").lower()

            if type_flux in (
                "application/rss+xml",
                "application/atom+xml"
            ):
                return urljoin(url_site, lien["href"])

        # Essayer quelques adresses courantes
        for chemin in ("/feed", "/rss", "/atom.xml"):
            url_flux = urljoin(url_site, chemin)

            try:
                resultat = await client.get(url_flux)
                resultat.raise_for_status()

                flux = BeautifulSoup(resultat.text, "xml")

                if flux.find("rss") or flux.find("feed"):
                    return url_flux

            except httpx.HTTPError:
                continue

        return None

    except httpx.HTTPError as erreur:
        print(f"Erreur sur {url_site} : {erreur}")
        return None
