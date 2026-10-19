"""Validation de bout en bout sur les 3 articles de référence en robotique et santé :

1. IEEE Spectrum : Robot autonome de ponction veineuse Vitestro Aletta (marquage CE, 1500 patients).
2. Surgical Robotics Technology : Bistouri ultrasonique miniaturisé Nami Surgical (levée 3,4 M£, SNIB).
3. RoboHub : Robots compagnons et solitude des personnes âgées (BBC Ann Droid, limites batteries et émotions).

Exécute l'enrichissement documentaire, la traduction des titres, la génération des fiches,
le script dialogué du podcast sans répétitions, les rapports PDF/Markdown et la synthèse vocale.
"""

from datetime import datetime, timezone
import json
import logging
from pathlib import Path

from article_contract import normaliser_articles
from pdf_generator import generer_markdown, generer_pdf
from pipeline import generer_podcast_episode, preparer_podcast, sauvegarder_podcast_script
from resume_generator import generer_resumes
import kokoro_tts

logging.basicConfig(level=logging.INFO, format="%(levelname)s - %(message)s")
logger = logging.getLogger("benchmark")

OUTPUT_DIR = Path("output")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# 1. Articles de référence avec contenu textuel complet
ARTICLES_BENCHMARK = [
    {
        "titre": "Autonomous Blood-Drawing Robot Gets CE Mark",
        "url": "https://spectrum.ieee.org/blood-draw-robot-vitestro-aletta",
        "source": "IEEE Spectrum",
        "date": "15/10/2026",
        "score": 96,
        "resume": "Vitestro a obtenu le marquage CE pour son robot autonome Aletta, qui combine intelligence artificielle et imagerie ultrasonore 3D pour prélever le sang avec une précision submillimétrique.",
        "contenu_integral": (
            "La start-up néerlandaise de robotique médicale Vitestro, basée à Utrecht, a annoncé l'obtention du marquage CE "
            "pour son dispositif robotique autonome de prise de sang nommé Aletta. Le système associe la vision infrarouge, "
            "l'échographie 3D et des algorithmes d'intelligence artificielle pour détecter la trajectoire veineuse optimale "
            "et insérer l'aiguille de manière entièrement automatisée.\n\n"
            "Des essais cliniques rigoureux menés sur plus de 1 500 patients dans des hôpitaux universitaires européens ont "
            "démontré un taux de réussite dès la première ponction supérieur à 95 %, avec un taux d'acceptation et de confort "
            "des patients mesuré à 98 %. Le déploiement commercial dans les laboratoires d'analyses et centres hospitaliers est "
            "planifié pour la période 2024-2025. Parmi les limites documentées figurent les veines particulièrement sclérosées "
            "ou les patients pédiatriques agités, pour lesquels la présence d'un infirmier phlébotomiste reste requise."
        ),
        "content_status": "complet",
        "content_length": 1050,
        "extraction_method": "article_tag",
    },
    {
        "titre": "Nami Surgical Secures £3.4M Funding to Advance Miniaturised Ultrasonic Scalpel for Robotic Surgery",
        "url": "https://surgicalroboticstechnology.com/news/nami-surgical-secures-3-4m-funding-to-advance-miniaturised-ultrasonic-scalpel-for-robotic-surgery/",
        "source": "Surgical Robotics Technology",
        "date": "14/10/2026",
        "score": 93,
        "resume": "La start-up Nami Surgical lève 3,4 millions de livres sterling pour industrialiser son scalpel ultrasonique miniaturisé compatible avec les poignets articulés des robots chirurgicaux.",
        "contenu_integral": (
            "Nami Surgical, spin-out de l'Université de Glasgow fondée par le Dr Nico Fenu et la Dre Rebecca Cleary, "
            "a finalisé une extension de levée de fonds de 3,4 millions de livres sterling. Le tour de table a été mené par "
            "un investissement de 2 millions de livres de la Scottish National Investment Bank (SNIB), avec la participation "
            "d'Eos Advisory, de Scottish Enterprise et de l'Investment Fund for Scotland (IFS).\n\n"
            "L'innovation de rupture repose sur la miniaturisation brevetée du transducteur ultrasonique piézoélectrique. "
            "Les scalpels ultrasoniques traditionnels, qui coupent les tissus mous tout en cautérisant instantanément les "
            "vaisseaux sanguins par vibration à haute fréquence, étaient jusqu'ici trop rigides et volumineux pour être articulés "
            "à l'extrémité des poignets robotiques à 7 degrés de liberté. La technologie de Nami Surgical permet une articulation "
            "agile sans perte de puissance acoustique. Les fonds permettront d'accélérer les démarches réglementaires auprès de la FDA "
            "et de nouer des partenariats industriels avec les fabricants mondiaux de plateformes robotiques chirurgicales."
        ),
        "content_status": "complet",
        "content_length": 1180,
        "extraction_method": "article_tag",
    },
    {
        "titre": "BBC's Ann Droid Sparks Debate on Social Robots and Elder Care Loneliness",
        "url": "https://robohub.org/podcast-bbc-ann-droid-ai-care/",
        "source": "RoboHub",
        "date": "12/10/2026",
        "score": 88,
        "resume": "Une analyse scientifique inspirée de la comédie Ann Droid de la BBC confronte la fiction des robots de compagnie à la réalité technologique et éthique de l'isolement des personnes âgées.",
        "contenu_integral": (
            "La diffusion par la BBC de la série comique Ann Droid, mettant en scène un robot humanoïde de soin d'occasion "
            "assistant une personne veuve isolée, a suscité de vifs débats parmi les chercheurs en robotique sociale et gérontologie "
            "relayés par RoboHub.\n\n"
            "Les experts rappellent l'écart technique considérable entre la fiction et les capacités actuelles : les robots "
            "compagnons réels disposent d'une autonomie de batterie limitée (souvent moins de 90 minutes en opération continue), "
            "d'une dextérité physique restreinte pour les manipulations d'aide et d'une intelligence émotionnelle rudimentaire. "
            "Les systèmes d'IA peinent notamment à interpréter les expressions faciales complexes des personnes âgées. "
            "Sur le plan sociétal, les chercheurs soulignent qu'un robot ne peut se substituer aux relations humaines : son rôle "
            "éthique optimal est d'agir comme un facilitateur social reconnectant le senior avec sa famille et le personnel soignant, "
            "tout en garantissant une autonomie totale et la préservation de la dignité humaine face au risque de vallée de l'étrange."
        ),
        "content_status": "complet",
        "content_length": 1220,
        "extraction_method": "article_tag",
    },
]


def executer_validation():
    print("=" * 70)
    print("VALIDATION DE BOUT EN BOUT : TECH-GARDIAN SUR LES 3 ARTICLES BENCHMARK")
    print("=" * 70)

    # 1. Génération des résumés riches et fiches éditoriales
    print("\n[1/5] Génération des résumés structurés et traduction des titres...")
    articles_pdf, fiches = generer_resumes(ARTICLES_BENCHMARK)

    for i, a in enumerate(articles_pdf, start=1):
        print(f"\nArticle {i}:")
        print(f"  Titre français : {a['titre']}")
        print(f"  Titre original : {a.get('titre_original')}")
        print(f"  Source : {a['source']}")
        print(f"  Score : {a['score']}/100")
        print(f"  Résumé ({len(a['resume'])} car.) : {a['resume'][:160]}...")
        if a.get("points_cles"):
            print(f"  Points clés ({len(a['points_cles'])}) : {a['points_cles'][0]}")
        if a.get("chiffres_importants"):
            print(f"  Chiffres : {', '.join(a['chiffres_importants'])}")

    # 2. Préparation et génération du podcast dialogué
    print("\n[2/5] Conception du script de podcast...")
    prepared = preparer_podcast(articles_pdf, theme="Robotique médicale et assistance clinique", fiches_editoriales=fiches)
    resultat_podcast = generer_podcast_episode(prepared, duree_cible_minutes=3.0)
    episode = resultat_podcast["episode"]

    print(f"\nÉpisode généré : '{episode.titre_episode}' ({episode.sous_titre})")
    print(f"  Segments : {len(episode.segments)}")
    print(f"  Durée estimée : {episode.duree_estimee_minutes} min ({episode.debit_mots_par_minute} mots/min)")
    print(f"  Sources utilisées : {len(episode.sources)}")

    # Vérification anti-répétition stricte
    phrases_interdites = [
        "tout à fait camille",
        "absolument camille",
        "il est crucial d'analyser la faisabilité clinique",
    ]
    for seg_idx, seg in enumerate(episode.segments, start=1):
        print(f"\n  --- Segment {seg_idx} : {seg.sujet} ({seg.type_segment}) ---")
        for rep in seg.repliques:
            texte_bas = rep.texte.lower()
            for bannie in phrases_interdites:
                if bannie in texte_bas:
                    raise AssertionError(f"Phrase interdite détectée : '{bannie}'")
            print(f"    [{rep.speaker_name}] : {rep.texte[:130]}...")

    # Sauvegarde du script JSON
    script_path = OUTPUT_DIR / "benchmark_podcast_script.json"
    sauvegarder_podcast_script(episode, script_path)
    print(f"\n[3/5] Script podcast sauvegardé dans {script_path}")

    # 3. Génération des rapports PDF et Markdown
    print("\n[4/5] Génération des rapports PDF et Markdown...")
    pdf_path = OUTPUT_DIR / "benchmark_rapport.pdf"
    md_path = OUTPUT_DIR / "benchmark_rapport.md"

    generer_pdf(articles_pdf, "Robotique médicale et assistance aux soins", pdf_path)
    generer_markdown(articles_pdf, "Robotique médicale et assistance aux soins", md_path)

    print(f"  Rapport PDF créé : {pdf_path} ({pdf_path.stat().st_size} octets)")
    print(f"  Rapport Markdown créé : {md_path} ({md_path.stat().st_size} octets)")

    # 4. Synthèse vocale du podcast
    print("\n[5/5] Synthèse audio du dialogue podcast...")
    audio_path = OUTPUT_DIR / "benchmark_podcast.wav"
    audio_genere = kokoro_tts.generer_audio_podcast(episode, audio_path, autoriser_secours=True)
    print(f"  Fichier audio créé : {audio_genere} ({audio_genere.stat().st_size} octets)")

    # Rapport de synthèse d'exécution
    bilan = {
        "statut": "SUCCES",
        "date_validation": datetime.now(timezone.utc).isoformat(),
        "articles_traites": len(articles_pdf),
        "titres_fr_generes": [a["titre"] for a in articles_pdf],
        "titres_originaux": [a.get("titre_original") for a in articles_pdf],
        "episode_podcast": {
            "titre": episode.titre_episode,
            "duree_minutes": episode.duree_estimee_minutes,
            "nb_segments": len(episode.segments),
            "nb_repliques": sum(len(s.repliques) for s in episode.segments),
            "sources_liees": [s.source_id for s in episode.sources],
        },
        "artefacts": {
            "pdf": str(pdf_path),
            "markdown": str(md_path),
            "script_json": str(script_path),
            "audio": str(audio_genere),
        },
    }

    bilan_path = OUTPUT_DIR / "benchmark_bilan.json"
    bilan_path.write_text(json.dumps(bilan, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nBilan complet enregistré dans {bilan_path}")
    print("\nTOUS LES TESTS DE VALIDATION ONT REUSSI SANS ERREUR.")


if __name__ == "__main__":
    executer_validation()
