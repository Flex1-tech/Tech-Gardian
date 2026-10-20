"""Module de validation linguistique et éditoriale pour Tech-Gardian.

Garantit que tous les contenus produits (résumés, points clés, synthèses, scripts de podcast)
sont rédigés en français soigné, naturel et idiomatique.

Fournit :
1. Détection déterministe et robuste de la langue (français vs anglais) basée sur les
   mots-outils grammaticaux, la morphologie (accents, élisions) et les marqueurs éditoriaux.
2. Tolérance explicite pour les termes techniques médicaux/robotiques internationaux et
   les noms propres (ex: FDA, CE Mark, Intuitive, Da Vinci, ultrasonic scalpel, robotic surgery).
3. Détection des fragments de phrases, résumés vides ou génériques ("Données techniques...").
4. Création de fiches de repli sécurisées 100% en français, sans jamais injecter de texte brut anglais.
5. Invalidation et assainissement des articles avant intégration dans le PDF, le Markdown ou le podcast.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple


# ==============================================================================
# 1. LEXIQUES GRAMMATICAUX ET MARQUEURS DE LANGUE
# ==============================================================================

# Mots-outils grammaticaux strictement caractéristiques du français
# Ces mots structurent la syntaxe française et n'apparaissent pas dans un texte anglais normal.
MOTS_OUTILS_FR = {
    "le", "la", "les", "un", "une", "des", "du", "de", "d", "au", "aux",
    "ce", "cet", "cette", "ces", "ceci", "cela",
    "est", "sont", "était", "étaient", "fut", "sera", "seront", "a", "ont", "avait", "avaient", "aura",
    "été", "ayant", "étant", "fait", "font", "faire",
    "avec", "dans", "par", "pour", "en", "vers", "sur", "sous", "entre", "sans", "chez",
    "qui", "que", "quoi", "dont", "où", "quand", "comment", "pourquoi",
    "leur", "leurs", "lui", "ils", "elles", "on", "nous", "vous", "il", "elle", "se", "sa", "son", "ses",
    "et", "ou", "mais", "donc", "or", "ni", "car", "parce", "puisque", "lorsque",
    "aussi", "ainsi", "alors", "après", "avant", "pendant", "depuis", "toujours", "déjà",
    "plus", "moins", "très", "bien", "peu", "trop", "assez", "beaucoup",
    "notre", "nos", "votre", "vos", "comme", "même", "autre", "autres", "chaque", "tous", "tout", "toute", "toutes",
}

# Mots-outils grammaticaux strictement caractéristiques de l'anglais
# Ces mots structurent la syntaxe anglaise et n'apparaissent pas dans un texte français normal
# (sauf citations étrangères ou noms propres).
MOTS_OUTILS_EN = {
    "the", "a", "an",
    "this", "that", "these", "those",
    "is", "are", "was", "were", "been", "being", "has", "have", "had", "do", "does", "did",
    "with", "from", "for", "about", "into", "through", "during", "before", "after", "above", "below",
    "which", "when", "where", "while", "who", "whom", "whose", "why", "how",
    "their", "they", "them", "then", "there", "theirs", "its", "it",
    "and", "or", "but", "because", "although", "since", "unless",
    "also", "thus", "therefore", "however", "furthermore", "meanwhile",
    "more", "most", "less", "least", "very", "much", "many", "some", "any", "each", "both", "all",
    "our", "your", "his", "her", "we", "you", "he", "she",
    "can", "could", "will", "would", "shall", "should", "may", "might", "must",
    "such", "between", "under", "over", "against", "without", "within",
}

# Expressions types caractéristiques de flux RSS ou d'articles journalistiques anglophones
MOTIFS_ANGLAIS_SUSPECTS = [
    re.compile(r"\bin this episode\b", re.IGNORECASE),
    re.compile(r"\bhas announced that\b", re.IGNORECASE),
    re.compile(r"\bhave announced that\b", re.IGNORECASE),
    re.compile(r"\baccording to\b", re.IGNORECASE),
    re.compile(r"\byou sit down\b", re.IGNORECASE),
    re.compile(r"\bwe report\b", re.IGNORECASE),
    re.compile(r"\bthis study\b", re.IGNORECASE),
    re.compile(r"\bin a press release\b", re.IGNORECASE),
    re.compile(r"\bin a statement\b", re.IGNORECASE),
    re.compile(r"\bsaid in a statement\b", re.IGNORECASE),
    re.compile(r"\bresearchers have developed\b", re.IGNORECASE),
    re.compile(r"\bthe company announced\b", re.IGNORECASE),
    re.compile(r"\bclinicians across\b", re.IGNORECASE),
]

# Formulations génériques ou fragments indésirables à proscrire
FORMULATIONS_PROSCRITES = [
    re.compile(r"données techniques issues du flux source", re.IGNORECASE),
    re.compile(r"résumé généré à partir du flux rss", re.IGNORECASE),
    re.compile(r"actualité technologique\b", re.IGNORECASE),
]


# ==============================================================================
# 2. FONCTIONS DE DÉTECTION ET DE VALIDATION LINGUISTIQUE
# ==============================================================================

def extraire_mots(texte: str) -> List[str]:
    """Extrait les mots normalisés en minuscules d'un texte."""
    if not texte:
        return []
    # Remplacer les apostrophes typographiques par des apostrophes standards
    t = texte.replace("’", "'")
    # Séparer sur la ponctuation et les espaces, en préservant les lettres accentuées
    mots = re.findall(r"[A-Za-zÀ-ÿ]+", t.lower())
    return mots


LEXIQUE_FR = {
    "innovation", "technologie", "technologique", "robotique", "sante", "santé",
    "medical", "médical", "medicale", "médicale", "clinique", "chirurgical", "chirurgicale",
    "hopital", "hôpital", "recherche", "etude", "étude", "developpement", "développement",
    "patient", "patients", "systeme", "système", "dispositif", "donnees", "données",
    "analyse", "rapport", "publication", "avancee", "avancée",
}


def analyser_texte_francais(texte: str, min_mots: int = 4) -> Tuple[bool, float, Dict[str, Any]]:
    """Analyse détaillée déterminant si un texte est rédigé en français naturel.

    Retourne :
        (est_fr: bool, ratio_confiance: float, details: dict)
    """
    if not texte or not str(texte).strip():
        return False, 0.0, {"erreur": "texte_vide"}

    texte_propre = str(texte).strip()
    mots = extraire_mots(texte_propre)

    # Détection de motifs phrases journalistiques typiquement anglophones
    for motif in MOTIFS_ANGLAIS_SUSPECTS:
        if motif.search(texte_propre):
            return False, 0.0, {"motif_anglais_detecte": motif.pattern}

    if len(mots) < min_mots:
        # Pour les textes très courts (titres de quelques mots), vérifier l'absence de mots-outils anglais
        nb_en = sum(1 for m in mots if m in MOTS_OUTILS_EN)
        nb_fr = sum(1 for m in mots if m in MOTS_OUTILS_FR)
        nb_lex = sum(1 for m in mots if m in LEXIQUE_FR)
        has_accents = bool(re.search(r"[éèêëàâîïôùûçœæ]", texte_propre, re.IGNORECASE))
        est_valide = (nb_en == 0) and (has_accents or nb_fr >= 1 or nb_lex >= 1)
        return est_valide, 0.5, {"nb_mots": len(mots), "court": True, "nb_fr": nb_fr, "nb_en": nb_en}

    # Compter les mots-outils grammaticaux
    nb_fr = sum(1 for m in mots if m in MOTS_OUTILS_FR)
    nb_en = sum(1 for m in mots if m in MOTS_OUTILS_EN)
    nb_lexique = sum(1 for m in mots if m in LEXIQUE_FR)

    # Détection des accents français
    nb_accents = len(re.findall(r"[éèêëàâîïôùûçœæÉÈÊËÀÂÎÏÔÙÛÇ]", texte_propre))

    # Évaluations
    total_outils = nb_fr + nb_en
    if total_outils == 0:
        est_valide = (nb_accents > 0) or (nb_lexique > 0 and nb_en == 0)
        return est_valide, 0.5, {"nb_accents": nb_accents, "nb_lexique": nb_lexique, "total_outils": 0}

    ratio_fr = nb_fr / total_outils

    # Si les mots anglais dominent
    if nb_en > nb_fr:
        return False, ratio_fr, {"nb_fr": nb_fr, "nb_en": nb_en, "decision": "anglais_dominant"}

    # Si au moins 2 mots anglais et aucun mot français
    if nb_en >= 2 and nb_fr == 0:
        return False, 0.0, {"nb_fr": 0, "nb_en": nb_en, "decision": "anglais_pur"}

    est_fr = (nb_fr >= nb_en) and (ratio_fr >= 0.55 or nb_accents >= 1 or nb_en <= 1)

    return est_fr, ratio_fr, {
        "nb_fr": nb_fr,
        "nb_en": nb_en,
        "nb_accents": nb_accents,
        "ratio_fr": round(ratio_fr, 2),
    }


def est_texte_francais(texte: str, min_mots: int = 4) -> bool:
    """Détermine si un texte est rédigé en français naturel (retourne un booléen strict)."""
    est_fr, _, _ = analyser_texte_francais(texte, min_mots=min_mots)
    return bool(est_fr)


def valider_points_cles(points: Any) -> Tuple[bool, List[str]]:
    """Vérifie que les points clés forment des phrases informatives complètes en français.

    Rejette :
    - Les points clés vides ou en nombre insuffisant (< 2)
    - Les points rédigés en anglais
    - Les fragments de phrase non informatifs (< 15 caractères)
    - Les formulations génériques ("Données techniques issues du flux source")
    """
    if not isinstance(points, list) or len(points) < 2:
        return False, ["Nombre de points clés insuffisant (minimum 2 requis)"]

    erreurs = []
    for idx, p in enumerate(points):
        texte_p = str(p or "").strip()
        if len(texte_p) < 15:
            erreurs.append(f"Point clé {idx + 1} trop court ou fragmentaire : '{texte_p}'")
            continue

        # Vérifier formulation proscrite
        for proscrit in FORMULATIONS_PROSCRITES:
            if proscrit.search(texte_p):
                erreurs.append(f"Point clé {idx + 1} contient une formulation générique interdite : '{texte_p}'")
                break

        # Vérifier langue française
        if not est_texte_francais(texte_p, min_mots=3):
            erreurs.append(f"Point clé {idx + 1} n'est pas en français : '{texte_p}'")

    return (len(erreurs) == 0), erreurs


def valider_fiche_editoriale(fiche: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Valide la conformité linguistique et éditoriale complète d'une fiche d'article."""
    erreurs = []
    if not isinstance(fiche, dict):
        return False, ["La fiche éditoriale n'est pas un dictionnaire"]

    resume = str(fiche.get("resume_fr") or "").strip()
    if not resume:
        erreurs.append("Champ resume_fr manquant ou vide")
    elif len(resume) < 60:
        erreurs.append(f"Champ resume_fr trop court ({len(resume)} car., min 60 requis)")
    else:
        # Vérifier formulation proscrite
        for proscrit in FORMULATIONS_PROSCRITES:
            if proscrit.search(resume):
                erreurs.append("Champ resume_fr contient une formulation générique interdite")
                break

        if not est_texte_francais(resume, min_mots=6):
            erreurs.append("Champ resume_fr n'est pas en français")

    # Validation des points clés
    points = fiche.get("points_cles")
    pts_ok, pts_erreurs = valider_points_cles(points)
    if not pts_ok:
        erreurs.extend(pts_erreurs)

    # Validation du titre français
    titre_fr = str(fiche.get("titre_fr") or "").strip()
    if not titre_fr:
        erreurs.append("Champ titre_fr manquant ou vide")

    return (len(erreurs) == 0), erreurs


# ==============================================================================
# 3. GÉNÉRATEURS DE SECOURS ET ASSAINISSEURS CONFORMES (100% FRANÇAIS)
# ==============================================================================

def determiner_titre_secours_fr(titre: str, source: str = "") -> Tuple[str, bool]:
    """Détermine un titre français propre pour un article.

    Retourne :
        (titre_fr: str, est_deja_fr: bool)

    Règles strictes :
    - Si le titre source est déjà en français, le conserve sans altération.
    - Si le titre source est en anglais ou non conforme, ne fabrique AUCUNE traduction inventée.
    - Utilise un titre français neutre et descriptif (ex: 'Actualité en robotique médicale — {source}').
    """
    titre_str = str(titre or "").strip()
    source_str = str(source or "").strip()

    if est_texte_francais(titre_str, min_mots=2):
        return titre_str, True

    # Titre en anglais ou non-français : formuler un titre français neutre
    if source_str and source_str.lower() not in (
        "source inconnue",
        "source spécialisée",
        "publication spécialisée",
        "la source",
    ):
        titre_neutre = f"Actualité en robotique médicale — {source_str}"
    else:
        titre_neutre = "Actualité en robotique médicale et technologies de santé"

    return titre_neutre, False


def creer_fiche_secours_fr(element: Dict[str, Any], raison: Optional[str] = None) -> Dict[str, Any]:
    """Génère une fiche éditoriale de secours 100% en français si l'IA échoue ou renvoie de l'anglais.

    RÈGLE ABSOLUE : N'injecte JAMAIS de phrases brutes en anglais issues du flux RSS.
    Si le contenu source est déjà en français, le préserve. Sinon, formule une synthèse sobre en français.
    """
    import re

    article_id = element.get("id", "a00000")
    titre_source = str(element.get("titre") or "Innovation technologique en santé").strip()
    source_nom = str(element.get("source") or "Publication spécialisée").strip()
    contenu_brut = str(element.get("contenu") or element.get("resume") or "").strip()

    # Déterminer un titre français garanti sans recopier d'accroche anglaise
    titre_fr, titre_est_fr = determiner_titre_secours_fr(titre_source, source_nom)

    # Extraction des données chiffrées factuelles
    chiffres = re.findall(
        r"\b\d+(?:[\.,]\d+)?\s*(?:%|M£|M€|k€|\$|M\$|patients|minutes|mm|cm|ans|h)\b",
        contenu_brut,
        re.IGNORECASE,
    )
    chiffres_uniques = list(dict.fromkeys(chiffres))[:5]

    # Si le contenu source est déjà en français valide, l'utiliser proprement
    contenu_est_fr = est_texte_francais(contenu_brut, min_mots=4) if len(contenu_brut) >= 20 else False
    if contenu_est_fr:
        phrases = [
            p.strip()
            for p in re.split(r"(?<=[.!?])\s+", contenu_brut.replace("\n", " "))
            if len(p.strip()) > 15
        ]
        resume_fr = " ".join(phrases[:6]) if phrases else contenu_brut[:500]
        points_cles = phrases[:4] if len(phrases) >= 2 else [
            f"Information publiée par la source {source_nom}.",
            f"Développement technologique : {titre_fr}.",
        ]
    else:
        # Contenu anglophone ou indisponible : formulation sécurisée en français
        if titre_est_fr:
            resume_fr = (
                f"Actualité publiée par {source_nom} relative aux avancées technologiques et cliniques sur : {titre_source}. "
                f"Cette publication aborde les développements récents dans le secteur des technologies médicales. "
                f"L'analyse automatisée approfondie n'ayant pu être finalisée en français pour cette référence, "
                f"la consultation directe de l'article original est recommandée pour l'examen des données techniques intégrales."
            )
            points_cles = [
                f"Information publiée par la source de référence {source_nom}.",
                f"Thématique clinique et technologique ciblée : {titre_source}.",
            ]
        else:
            resume_fr = (
                f"Actualité publiée par {source_nom} relative aux avancées technologiques et cliniques dans le domaine "
                f"de la robotique médicale. L'analyse automatisée approfondie n'ayant pu être finalisée en français "
                f"pour cette référence anglophone, la consultation directe de l'article original est recommandée "
                f"pour l'examen des données techniques intégrales."
            )
            points_cles = [
                f"Information publiée par la source de référence {source_nom}.",
                f"Publication originale en langue source consultable via le lien dédié.",
            ]

        if chiffres_uniques:
            points_cles.append(f"Indicateurs chiffrés relevés dans l'annonce : {', '.join(chiffres_uniques)}.")
        else:
            points_cles.append("Consultation de la publication originale conseillée pour le protocole complet.")

    limite_msg = raison or "Résumé généré à partir du flux RSS (IA temporairement indisponible)."

    return {
        "id": article_id,
        "titre_fr": titre_fr,
        "resume_fr": resume_fr,
        "points_cles": points_cles[:4],
        "noms_importants": [source_nom] if source_nom else [],
        "chiffres_importants": chiffres_uniques,
        "limites": limite_msg,
        "langue_source": "en" if not titre_est_fr else "fr",
        "conforme_fr": True,
    }


def assainir_article_pour_rapport(article: Dict[str, Any], fiche: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """S'assure qu'un article transmis au générateur PDF/Markdown/Podcast possède un résumé, titre et points clés en français.

    Si le résumé ou le titre est en anglais, les remplace par une formulation française conforme et neutre.
    """
    art_copie = dict(article)

    # Sauvegarder le titre original si non fait
    titre_actuel = str(art_copie.get("titre") or "").strip()
    if not art_copie.get("titre_original"):
        art_copie["titre_original"] = titre_actuel

    source = str(art_copie.get("source") or "Publication spécialisée").strip()

    # Utiliser la fiche éditoriale si disponible et valide
    if fiche and fiche.get("resume_fr"):
        if est_texte_francais(fiche["resume_fr"]):
            art_copie["resume"] = fiche["resume_fr"].strip()
            if fiche.get("titre_fr") and est_texte_francais(fiche["titre_fr"], min_mots=2):
                art_copie["titre"] = fiche["titre_fr"].strip()
            else:
                titre_neutre, _ = determiner_titre_secours_fr(titre_actuel, source)
                art_copie["titre"] = titre_neutre

            if fiche.get("points_cles"):
                pts_ok, _ = valider_points_cles(fiche["points_cles"])
                if pts_ok:
                    art_copie["points_cles"] = fiche["points_cles"]
            return art_copie

    # Traitement du titre : déterminer un titre français propre
    titre_propre, _ = determiner_titre_secours_fr(titre_actuel, source)
    art_copie["titre"] = titre_propre

    # Vérifier le résumé actuel de l'article
    resume_actuel = str(art_copie.get("resume") or "").strip()
    if not est_texte_francais(resume_actuel) or len(resume_actuel) < 40:
        art_copie["resume"] = (
            f"Publication spécialisée issue de {source} concernant : {titre_propre}. "
            f"La synthèse détaillée en français n'étant pas disponible pour cette entrée, "
            f"le lecteur est invité à consulter la publication originale via le lien ci-dessous."
        )
        art_copie["points_cles"] = [
            f"Veille technologique issue de {source}.",
            f"Sujet référencé : {titre_propre}.",
            "Accès aux données intégrales via la publication originale.",
        ]

    return art_copie
