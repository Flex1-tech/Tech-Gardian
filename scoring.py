#imports
import pandas as pd 
import numpy as np 
import re
import unicodedata
from datetime import datetime, timezone
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity



def lire_date(valeur):
    """Accepte un datetime, un texte ISO ou None. Renvoie un datetime UTC ou None."""
    if isinstance(valeur, datetime):
        d = valeur
    elif not valeur:
        return None
    else:
        try:
            d = datetime.fromisoformat(str(valeur))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)

#ACTUALITES
points_actu = {"date":8 , "recence":6, "liens":6}

def score_actualite(article):
    detail= {"date":0, "recence":0, "lien":0}
    
    date_txt = lire_date(article.get("date"))
    if date_txt:
        detail["date"] = points_actu["date"]
        age = (datetime.now(timezone.utc) - date_txt).days
        
        if age <= 7:
            detail["recence"]= points_actu["recence"]
        elif age > 7 and age<=30:
            detail["recence"]= 4
        else :
            detail["recence"]= 2
    
        
    #liens hypertextes 
    
    if article.get("lien_ok") is True:
        detail["lien"] =points_actu["lien"]
    elif article.get("lien_ok") is None:
        detail["lien"] =points_actu["lien"] // 2
    return sum(detail.values()), detail
             
    
    #PERTINENCE
RESUME_MAX_CARS = 400
POIDS_TITRE = 2           # un mot-clé trouvé dans le titre compte double
POIDS_RESUME = 1          # un mot-clé trouvé seulement dans le résumé
MAX_PONDERE = 6           # MAX 
POINTS_MOTS_CLES = {0: 0, 1: 5, 2: 8, 3: 11, 4: 14, 5: 14, 6: 14}   # total pondéré plafonné 14
POINTS_SIMILARITE = 6     # points maximum pour la similarité TF-IDF
SIMILARITE_MAX = 0.25     # similarité qui donne le maximum de points (à calibrer)


def normaliser_texte(texte):
    """Minuscules, sans accents, apostrophes droites."""
    texte = (texte or "").lower().replace("’", "'")
    texte = unicodedata.normalize("NFD", texte)
    return "".join(c for c in texte if unicodedata.category(c) != "Mn")


 
def _trouves(texte_normalise, mots):
    trouves = [m for m in mots
               if re.search(r"\b" + re.escape(normaliser_texte(m)), texte_normalise)]
    n = {m: normaliser_texte(m) for m in trouves}
    # un mot-clé qui n'est que le début d'un autre mot-clé trouvé ne compte pas
    return [m for m in trouves
            if not any(n[o] != n[m] and n[o].startswith(n[m]) for o in trouves)]
 
def analyser_mots_cles(article, theme):
    """Deux sortes de correspondances :
    1. un mot-clé spécifique (ex. 'robotic surgery') compte à lui seul ;
    2. une paire = un mot du groupe robotique ET un mot du groupe santé.
       Une paire correspond à deux mots, un de chaque groupe."""
    titre = normaliser_texte(article.get("titre"))
    resume = normaliser_texte((article.get("resume") or "")[:RESUME_MAX_CARS])
    complet = titre + " " + resume
 
    spec_titre = _trouves(titre, theme["mots_cles"])
    spec_resume = [m for m in _trouves(resume, theme["mots_cles"]) if m not in spec_titre]
 
    rob_titre = _trouves(titre, theme["mots_cles_robotique"])
    san_titre = _trouves(titre, theme["mots_cles_sante"])
    rob_total = _trouves(complet, theme["mots_cles_robotique"])
    san_total = _trouves(complet, theme["mots_cles_sante"])
 
    paires_titre = min(len(rob_titre), len(san_titre))
    paires_total = min(len(rob_total), len(san_total))
 
    return {
        "specifiques_titre": spec_titre,
        "specifiques_resume": spec_resume,
        "mots_robotique": rob_total,
        "mots_sante": san_total,
        "paires_titre": paires_titre,
        "paires_resume": paires_total - paires_titre,
    }
 
 
def passe_filtre(article, theme):
    """Un article est retenu s'il contient un mot-clé spécifique ou au moins une paire."""
    a = analyser_mots_cles(article, theme)
    return (len(a["specifiques_titre"]) + len(a["specifiques_resume"])
            + a["paires_titre"] + a["paires_resume"]) >= 1
 
 
def texte_reference(theme):
    """Texte qui décrit le thème, utilisé pour la similarité TF-IDF."""
    return " ".join([theme.get("description", ""),
                     *theme.get("mots_cles", []),
                     *theme.get("mots_cles_robotique", []),
                     *theme.get("mots_cles_sante", [])])
 
 
def calculer_similarites(articles, theme):
    """Similarité TF-IDF de chaque article avec le thème, calculée une fois pour tout le lot."""
    if not articles:
        return []
    textes = [(a.get("titre") or "") + " " + (a.get("resume") or "")[:RESUME_MAX_CARS] for a in articles]
    corpus = [texte_reference(theme)] + textes
    try:
        vectoriseur = TfidfVectorizer(preprocessor=normaliser_texte,
                                      analyzer="char_wb", ngram_range=(3, 5))
        matrice = vectoriseur.fit_transform(corpus)
    except ValueError:
        return [0.0] * len(articles)
    return [float(s) for s in cosine_similarity(matrice[0], matrice[1:])[0]]
 
 
def score_pertinence(article, theme, similarite):
    """Note UN article. Renvoie (points sur 20, détail)."""
    a = analyser_mots_cles(article, theme)
    pondere = (POIDS_TITRE * (len(a["specifiques_titre"]) + a["paires_titre"])
               + POIDS_RESUME * (len(a["specifiques_resume"]) + a["paires_resume"]))
    pts_mots = POINTS_MOTS_CLES[min(pondere, MAX_PONDERE)]
    pts_sim = round(POINTS_SIMILARITE * min(similarite / SIMILARITE_MAX, 1))
    return pts_mots + pts_sim, {
        **a,
        "total_pondere": pondere,
        "points_mots_cles": pts_mots,
        "similarite": round(similarite, 3),
        "points_similarite": pts_sim,
    }
    
    
#AUTORITE

def normaliser_texte(texte):
    """Minuscules, sans accents, apostrophes droites."""
    texte = (texte or "").lower().replace("’", "'")
    texte = unicodedata.normalize("NFD", texte)
    return "".join(c for c in texte if unicodedata.category(c) != "Mn")
 

POINTS_AUTEUR = 10
POINTS_TYPE = {"officiel": 5, "scientifique": 5, "media": 3, "blog": 2, "autre": 1}
POINTS_INSTITUTION = 5
AUTEURS_GENERIQUES = {"admin", "administrator", "redaction", "staff", "editorial",
                      "editors", "team"}
 
ORGANISATION = re.compile(r"\b(universit|institut|societ|associat|laborator|college|school|"
                          r"foundation|academy|ieee|hospital|hopital|centre|center|council|"
                          r"department|ministry|agency)")

def auteur_valide(nom, source):
    n = normaliser_texte(nom).strip()
    if not n or n in AUTEURS_GENERIQUES or n == normaliser_texte(source.get("nom")):
        return False
    if n in {normaliser_texte(x) for x in source.get("auteurs_ignores", [])}:
        return False
    return not ORGANISATION.search(n)          # une organisation n'est pas un auteur

def auteur_institutionnel(article, source):
    noms = [article.get("auteur")] + list(article.get("auteurs") or [])
    return any(ORGANISATION.search(normaliser_texte(n)) for n in noms if n)
 
def score_autorite(article, source):
    """Note un article. `source` = la fiche du site dans config.json.
    Renvoie (points sur 20, détail)."""
    detail = {"auteur": 0, "type": 0, "institution": 0}
 
    noms = [article.get("auteur")] + list(article.get("auteurs") or [])
    if any(auteur_valide(n, source) for n in noms if n):
        detail["auteur"] = POINTS_AUTEUR
 
    detail["type"] = POINTS_TYPE.get(source.get("type"), 0)
 
    if source.get("institution")or auteur_institutionnel(article, source):        
        detail["institution"] = POINTS_INSTITUTION
 
    return sum(detail.values()), detail

#PRECISION 

POINTS_AUTEURS = 6                                  # 2 auteurs valides ou plus
POINTS_REFERENCES = {0: 0, 1: 4, 2: 8}              # 2 liens externes ou plus = 8
POINTS_RESUME = {"vide": 0, "court": 2, "correct": 4, "long": 6}
SEUIL_RESUME_CORRECT = 15                           # en mots
SEUIL_RESUME_LONG = 40                              # en mots


def score_precision(article, source):
    detail = {"auteurs": 0, "references": 0, "resume": 0}

    # 1. Plusieurs auteurs : noms distincts et valides
    noms = [article.get("auteur")] + list(article.get("auteurs") or [])
    distincts = {normaliser_texte(n).strip() for n in noms
                 if n and auteur_valide(n, source)}
    if len(distincts) >= 2:
        detail["auteurs"] = POINTS_AUTEURS

    # 2. Références à d'autres sources (champ fourni par la personne 1)
    nb_liens = article.get("nb_liens_externes") or 0
    detail["references"] = POINTS_REFERENCES[min(nb_liens, 2)]

    # 3. Taille du résumé, en mots
    nb_mots = len((article.get("resume") or "").split())
    if nb_mots == 0:
        detail["resume"] = POINTS_RESUME["vide"]
    elif nb_mots < SEUIL_RESUME_CORRECT:
        detail["resume"] = POINTS_RESUME["court"]
    elif nb_mots < SEUIL_RESUME_LONG:
        detail["resume"] = POINTS_RESUME["correct"]
    else:
        detail["resume"] = POINTS_RESUME["long"]

    return sum(detail.values()), detail



#OBJECTIF

POINTS_FINALITE = {"information": 20, "expertise": 14, "commercial": 6}


def score_but(source):
    """Note la finalité de la source. `article` n'est pas utilisé : la finalité est
    la même pour tous les articles d'un site, mais on garde la même signature que
    les autres catégories pour faciliter l'assemblage."""
    finalite = (source.get("finalite") or "").strip().lower()
    points = POINTS_FINALITE.get(finalite, 0)
    return points, {"finalite": finalite or None, "points": points}

def verifier_config(config):
    for s in config["sites"]:
        if s.get("finalite") not in POINTS_FINALITE:
            print(f"Finalité invalide pour {s['id']} : {s.get('finalite')!r}")


def score_final(article, source, theme, similarite):
    resultats = {
        "actualite":  score_actualite(article),
        "pertinence": score_pertinence(article, theme, similarite),
        "autorite":   score_autorite(article, source),
        "precision":  score_precision(article, source),
        "but":        score_but(source),
    }

    total = sum(points for points, _ in resultats.values())
    detail = {nom: {"points": points, "detail": det}
              for nom, (points, det) in resultats.items()}
    return total, detail