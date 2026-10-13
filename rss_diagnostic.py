"""Diagnostic manuel des flux RSS et export de leurs schémas observés."""

import feedparser
import pandas as pd
import requests
from collections import Counter
from urllib.parse import urlparse

FEEDS = [
    "https://medtechintelligence.com/feed/",
    "https://www.surgicalroboticstechnology.com/feed/",
    "https://www.medicaldesignandoutsourcing.com/feed/",
    "https://www.nature.com/natbiomedeng.rss",
    "https://www.sciencedaily.com/rss/top/technology.xml",
    "https://www.techno-science.net/fr/actualites/rss.xml",
    "https://medicalxpress.com/rss-feed/",
    "https://spectrum.ieee.org/rss/robotics/fulltext",
    "https://medicalfuturist.com/feed/",
    "https://techxplore.com/rss-feed/",
    "https://www.sciencedaily.com/rss/health_medicine.xml",
    "https://medicaldevice-network.com/feed/",
    "https://devicetalks.com/feed/",
    "https://robohub.org/feed/",
    "https://www.therobotreport.com/feed/",
]

headers = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml, */*",
    "Accept-Language": "en-US,en;q=0.9",
}

session = requests.Session()
session.headers.update(headers)


feed_report = []
article_report = []
field_report = []

for url in dict.fromkeys(FEEDS):  # supprime les doublons
    domain = urlparse(url).netloc
    print(f"\nAnalyse : {url}")

    try:
        response = session.get(url, timeout=25)
        response.raise_for_status()

        parsed = feedparser.parse(response.content)

        feed_meta = dict(parsed.feed)
        entries = parsed.entries

        feed_report.append(
            {
                "source": domain,
                "url": url,
                "http_status": response.status_code,
                "format": parsed.version or "inconnu",
                "feed_title": feed_meta.get("title"),
                "feed_description": feed_meta.get("subtitle")
                or feed_meta.get("description"),
                "feed_language": feed_meta.get("language"),
                "feed_link": feed_meta.get("link"),
                "feed_author": feed_meta.get("author"),
                "articles_count": len(entries),
                "parser_warning": (str(parsed.bozo_exception) if parsed.bozo else ""),
            }
        )

        # Champs disponibles dans les métadonnées du flux
        for field in feed_meta:
            field_report.append(
                {
                    "source": domain,
                    "level": "feed",
                    "field": field,
                }
            )

        # Champs présents dans les articles
        for entry in entries:
            article = dict(entry)

            for field in article:
                field_report.append(
                    {
                        "source": domain,
                        "level": "article",
                        "field": field,
                    }
                )

            content = article.get("content", [])
            content_text = " ".join(item.get("value", "") for item in content)

            tags = article.get("tags", [])

            article_report.append(
                {
                    "feed_source": domain,
                    "feed_url": url,
                    "title": article.get("title"),
                    "link": article.get("link"),
                    "published": article.get("published"),
                    "updated": article.get("updated"),
                    "author": article.get("author"),
                    "summary": article.get("summary"),
                    "content": content_text or None,
                    "category": ", ".join(tag.get("term", "") for tag in tags),
                    "guid": article.get("id"),
                    "image": ", ".join(
                        item.get("href", "")
                        for item in article.get("links", [])
                        if item.get("rel") == "enclosure"
                    ),
                    "raw_fields": ", ".join(sorted(article.keys())),
                }
            )

        print(f"  Format : {parsed.version or 'inconnu'}")
        print(f"  Articles : {len(entries)}")
        print(f"  Champs du flux : {list(feed_meta.keys())}")

        if entries:
            print(f"  Champs du 1er article : " f"{list(dict(entries[0]).keys())}")

    except Exception as exc:
        feed_report.append(
            {
                "source": domain,
                "url": url,
                "http_status": None,
                "format": None,
                "feed_title": None,
                "feed_description": None,
                "feed_language": None,
                "feed_link": None,
                "feed_author": None,
                "articles_count": 0,
                "parser_warning": str(exc),
            }
        )
        print(f"  ERREUR : {exc}")


# Champs communs à tous les articles
if article_report:
    # Ensemble des champs présents dans chaque article
    common_fields = set(article_report[0]["raw_fields"].split(", "))

    for article in article_report[1:]:
        fields = set(article["raw_fields"].split(", "))
        common_fields.intersection_update(fields)

    common_fields = sorted(common_fields)

    print("\nChamps communs à tous les articles :")
    for field in common_fields:
        print(f"- {field}")

    print(f"\nNombre de champs communs : {len(common_fields)}")

    # Export CSV
    pd.DataFrame({"common_field": common_fields}).to_csv(
        "rss_common_article_fields.csv", index=False, encoding="utf-8-sig"
    )

else:
    print("Aucun article disponible pour effectuer la comparaison.")


# Export des résultats
pd.DataFrame(feed_report).to_csv(
    "rss_feeds_report.csv", index=False, encoding="utf-8-sig"
)

pd.DataFrame(article_report).to_csv(
    "rss_articles.csv", index=False, encoding="utf-8-sig"
)

fields_df = pd.DataFrame(field_report)

if not fields_df.empty:
    schema = (
        fields_df.groupby(["source", "level"])["field"]
        .agg(lambda x: ", ".join(sorted(set(x))))
        .reset_index()
    )
    schema.to_csv("rss_schema_by_source.csv", index=False, encoding="utf-8-sig")

    counts = (
        fields_df.groupby(["level", "field"])["source"]
        .nunique()
        .reset_index(name="number_of_sources")
        .sort_values("number_of_sources", ascending=False)
    )
    counts.to_csv("rss_fields_frequency.csv", index=False, encoding="utf-8-sig")

print("\nAnalyse terminée.")
print("Fichiers générés :")
print("- rss_feeds_report.csv")
print("- rss_articles.csv")
print("- rss_schema_by_source.csv")
print("- rss_fields_frequency.csv")
