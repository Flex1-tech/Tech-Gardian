"""Module centralisé de fallback multi-fournisseurs IA pour Tech-Gardian.

Orchestre les appels vers les fournisseurs de modèles de langage selon un ordre
de priorité strict et configurable :
1. Google Gemini (GEMINI_API_KEY, GEMINI_MODEL)
2. Mistral AI (MISTRAL_API_KEY, MISTRAL_MODEL)
3. Groq (GROQ_API_KEY / GROK_API_KEY, GROQ_MODEL)
4. Repli hors-IA / mode dégradé (flux RSS)

Garantit :
- 3 tentatives maximum par fournisseur avec backoff exponentiel et jitter aléatoire
- Bascule immédiate en cas d'erreur permanente (authentification, modèle inexistant)
- Validation stricte du schéma Pydantic attendu quel que soit le fournisseur
- Journalisation anonymisée sans jamais exposer de clé API ou de secret
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import time
from typing import Any, Dict, List, Optional, Tuple, Type, TypeVar

from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# Modèles par défaut officiellement supportés
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_MISTRAL_MODEL = "mistral-small-latest"
DEFAULT_GROQ_MODEL = "llama-3.1-8b-instant"

DEFAULT_SYSTEM_INSTRUCTION = (
    "Tu es un rédacteur et analyste expert en veille technologique et scientifique. "
    "Tu rédiges STRICTEMENT et EXCLUSIVEMENT en français de haute qualité, clair, rigoureux et naturel. "
    "Tous les résumés, synthèses, dialogues et points clés doivent être en français. "
    "Aucun passage en anglais ne doit être conservé, à l'exception stricte des noms propres d'entreprises, de produits et des acronymes techniques officiels."
)

MAX_TENTATIVES_PAR_FOURNISSEUR = 3


class TousFournisseursEchouesError(RuntimeError):
    """Exception levée lorsque tous les fournisseurs IA ont été tentés sans succès."""

    def __init__(self, message: str, diagnostics: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.diagnostics = diagnostics or {}


def determiner_ordre_fournisseurs() -> List[str]:
    """Retourne la liste ordonnée des fournisseurs actifs à tenter."""
    ordre_brut = os.getenv("AI_PROVIDERS_ORDER", "gemini,mistral,groq")
    candidats = [p.strip().lower() for p in ordre_brut.split(",") if p.strip()]

    fournisseurs_actifs = []
    for f in candidats:
        desactive = os.getenv(f"DISABLE_{f.upper()}", "0").strip().lower() in ("1", "true", "yes")
        if not desactive and f in ("gemini", "mistral", "groq"):
            fournisseurs_actifs.append(f)

    return fournisseurs_actifs or ["gemini", "mistral", "groq"]


def obtenir_cle_fournisseur(provider: str) -> Optional[str]:
    """Récupère la clé d'API pour un fournisseur donné avec rétrocompatibilité."""
    if provider == "gemini":
        return os.getenv("GEMINI_API_KEY")
    elif provider == "mistral":
        return os.getenv("MISTRAL_API_KEY")
    elif provider == "groq":
        # Rétrocompatibilité : vérifie GROQ_API_KEY puis GROK_API_KEY
        return os.getenv("GROQ_API_KEY") or os.getenv("GROK_API_KEY")
    return None


def obtenir_modele_fournisseur(provider: str) -> str:
    """Récupère le nom du modèle configuré pour un fournisseur donné."""
    if provider == "gemini":
        return os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    elif provider == "mistral":
        return os.getenv("MISTRAL_MODEL", DEFAULT_MISTRAL_MODEL)
    elif provider == "groq":
        return os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL)
    return "default"


def est_ia_disponible() -> bool:
    """Vérifie si au moins un fournisseur IA est configuré avec une clé et actif."""
    for provider in determiner_ordre_fournisseurs():
        cle = obtenir_cle_fournisseur(provider)
        if cle and cle.strip():
            return True
    return False


def est_erreur_transitoire(exc: Exception) -> bool:
    """Détermine si une exception justifie un retry ou un passage immédiat au fournisseur suivant."""
    err_str = str(exc).lower()

    # Erreurs permanentes identifiées : basculer immédiatement au fournisseur suivant
    erreurs_permanentes = (
        "401", "unauthorized", "invalid_api_key", "invalid api key",
        "authentication", "auth_subrequest_error", "bad_api_key",
        "403", "forbidden", "permission_denied", "access_denied",
        "404", "not_found", "model_not_found", "unknown model", "does not exist",
        "400", "bad_request", "invalid_argument", "schema_validation_error",
    )
    for perm in erreurs_permanentes:
        if perm in err_str:
            return False

    # Erreurs transitoires (surcharge, limitation de débit, indisponibilité réseau)
    erreurs_transitoires = (
        "429", "rate_limit", "resource_exhausted", "too many requests", "quota",
        "500", "internal_server_error", "server_error",
        "502", "bad_gateway",
        "503", "unavailable", "service_unavailable", "high demand", "overloaded",
        "504", "gateway_timeout",
        "timeout", "timed out", "connection", "connecterror", "connectionerror",
    )
    for trans in erreurs_transitoires:
        if trans in err_str:
            return True

    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if status_code in (429, 500, 502, 503, 504):
        return True
    if status_code in (400, 401, 403, 404):
        return False

    return False


def nettoyer_json_markdown(texte: str) -> str:
    """Extrait la chaîne JSON brute si le modèle l'a enveloppée dans des balises markdown."""
    texte = texte.strip()
    if not texte:
        return ""

    # Nettoyer les balises de bloc de code ```json ... ```
    if "```" in texte:
        match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", texte, re.IGNORECASE)
        if match:
            texte = match.group(1).strip()

    # Isoler entre le premier { ou [ et le dernier } ou ]
    pos_debut_obj = texte.find("{")
    pos_debut_arr = texte.find("[")

    if pos_debut_obj != -1 and (pos_debut_arr == -1 or pos_debut_obj < pos_debut_arr):
        pos_fin = texte.rfind("}")
        if pos_fin != -1 and pos_fin > pos_debut_obj:
            texte = texte[pos_debut_obj : pos_fin + 1]
    elif pos_debut_arr != -1:
        pos_fin = texte.rfind("]")
        if pos_fin != -1 and pos_fin > pos_debut_arr:
            texte = texte[pos_debut_arr : pos_fin + 1]

    return texte


# ==============================================================================
# IMPLÉMENTATIONS DES CLIENTS FOURNISSEURS
# ==============================================================================


def _appeler_gemini(
    prompt: str,
    schema: Type[T],
    system_instruction: Optional[str],
    model: str,
    api_key: str,
    temperature: float,
) -> T:
    """Appel du modèle Google Gemini via le SDK google-genai."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)

    config_kwargs: Dict[str, Any] = {
        "response_mime_type": "application/json",
        "response_schema": schema,
        "temperature": temperature,
        "system_instruction": system_instruction or DEFAULT_SYSTEM_INSTRUCTION,
    }

    config = types.GenerateContentConfig(**config_kwargs)

    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=config,
    )

    resultat = getattr(response, "parsed", None)
    if resultat is not None:
        if isinstance(resultat, schema):
            return resultat
        return schema.model_validate(resultat)

    texte = str(getattr(response, "text", "") or "").strip()
    if not texte:
        raise ValueError("Gemini a retourné une réponse vide")

    return schema.model_validate_json(nettoyer_json_markdown(texte))


def _appeler_mistral(
    prompt: str,
    schema: Type[T],
    system_instruction: Optional[str],
    model: str,
    api_key: str,
    temperature: float,
) -> T:
    """Appel du modèle Mistral AI via le SDK mistralai avec mode JSON."""
    try:
        from mistralai import Mistral
    except ImportError:
        from mistralai.client import Mistral

    client = Mistral(api_key=api_key)

    consigne_schema = (
        f"\nIMPORTANT : Tu dois répondre STRICTEMENT par un objet JSON valide conforme à ce schéma :\n"
        f"{json.dumps(schema.model_json_schema(), ensure_ascii=False)}"
    )

    sys_inst = system_instruction or DEFAULT_SYSTEM_INSTRUCTION
    messages = [
        {"role": "system", "content": sys_inst + consigne_schema},
        {"role": "user", "content": prompt},
    ]

    response = client.chat.complete(
        model=model,
        messages=messages,
        response_format={"type": "json_object"},
        temperature=temperature,
    )

    if not response or not response.choices:
        raise ValueError("Mistral a retourné une réponse sans choix")

    texte_brut = str(response.choices[0].message.content or "").strip()
    if not texte_brut:
        raise ValueError("Mistral a retourné un contenu vide")

    texte_propre = nettoyer_json_markdown(texte_brut)
    return schema.model_validate_json(texte_propre)


def _appeler_groq(
    prompt: str,
    schema: Type[T],
    system_instruction: Optional[str],
    model: str,
    api_key: str,
    temperature: float,
) -> T:
    """Appel du modèle Groq via le SDK groq avec mode JSON."""
    from groq import Groq

    client = Groq(api_key=api_key)

    consigne_schema = (
        f"\nIMPORTANT : Tu dois répondre STRICTEMENT par un objet JSON valide conforme à ce schéma :\n"
        f"{json.dumps(schema.model_json_schema(), ensure_ascii=False)}"
    )

    sys_inst = system_instruction or DEFAULT_SYSTEM_INSTRUCTION
    messages = [
        {"role": "system", "content": sys_inst + consigne_schema},
        {"role": "user", "content": prompt},
    ]

    response = client.chat.completions.create(
        model=model,
        messages=messages,
        response_format={"type": "json_object"},
        temperature=temperature,
    )

    if not response or not response.choices:
        raise ValueError("Groq a retourné une réponse sans choix")

    texte_brut = str(response.choices[0].message.content or "").strip()
    if not texte_brut:
        raise ValueError("Groq a retourné un contenu vide")

    texte_propre = nettoyer_json_markdown(texte_brut)
    return schema.model_validate_json(texte_propre)


DISPATCH_APPEL = {
    "gemini": _appeler_gemini,
    "mistral": _appeler_mistral,
    "groq": _appeler_groq,
}


# ==============================================================================
# ORCHESTRATION DU FALLBACK AVEC POLIQUE DE RETRY
# ==============================================================================


def executer_generation_structuree(
    prompt: str,
    schema: Type[T],
    system_instruction: Optional[str] = None,
    temperature: float = 0.2,
) -> Tuple[T, Dict[str, Any]]:
    """Tente la génération structurée auprès des fournisseurs configurés dans l'ordre.

    Pour chaque fournisseur :
    - Exécute jusqu'à 3 tentatives avec backoff exponentiel sur erreur transitoire
    - Bascule directement sur le fournisseur suivant en cas d'erreur permanente
    - Valide que l'objet retourné correspond au modèle Pydantic attendu

    Returns:
        Tuple[T, Dict[str, Any]]: L'objet Pydantic validé et les métadonnées d'exécution.

    Raises:
        TousFournisseursEchouesError: Si aucun fournisseur n'a pu produire de résultat valide.
    """
    ordre = determiner_ordre_fournisseurs()
    diagnostics: Dict[str, Any] = {}

    for provider in ordre:
        cle = obtenir_cle_fournisseur(provider)
        model = obtenir_modele_fournisseur(provider)

        if not cle or not cle.strip():
            logger.info("Fournisseur %s ignoré : clé d'API non configurée.", provider.upper())
            diagnostics[provider] = {"statut": "ignore", "raison": "cle_manquante"}
            continue

        func = globals().get(f"_appeler_{provider}")
        if not func:
            logger.warning("Fournisseur %s inconnu dans le module.", provider)
            continue

        logger.info("Tentative de génération avec le fournisseur %s (modèle: %s)...", provider.upper(), model)
        debut_fournisseur = time.time()

        for tentative in range(1, MAX_TENTATIVES_PAR_FOURNISSEUR + 1):
            try:
                resultat = func(
                    prompt=prompt,
                    schema=schema,
                    system_instruction=system_instruction,
                    model=model,
                    api_key=cle,
                    temperature=temperature,
                )

                duree = time.time() - debut_fournisseur
                logger.info(
                    "Succès de la génération structurée avec %s (modèle: %s, tentative %d/%d, durée: %.2fs).",
                    provider.upper(), model, tentative, MAX_TENTATIVES_PAR_FOURNISSEUR, duree,
                )

                meta = {
                    "provider": provider,
                    "model": model,
                    "tentatives": tentative,
                    "duree_secondes": round(duree, 2),
                }
                return resultat, meta

            except ValidationError as err_val:
                logger.warning(
                    "Échec validation schéma pour %s (tentative %d/%d) : %s",
                    provider.upper(), tentative, MAX_TENTATIVES_PAR_FOURNISSEUR, str(err_val)[:200],
                )
                # La réponse reçue ne respecte pas le contrat : on ne retente pas inutilement
                diagnostics[provider] = {
                    "statut": "echec_validation",
                    "erreur": str(err_val)[:200],
                    "tentatives": tentative,
                }
                break

            except Exception as exc:
                err_type = type(exc).__name__
                err_desc = str(exc)[:250]
                est_trans = est_erreur_transitoire(exc)

                logger.warning(
                    "Erreur fournisseur %s (modèle: %s, tentative %d/%d, type: %s, transitoire: %s) : %s",
                    provider.upper(), model, tentative, MAX_TENTATIVES_PAR_FOURNISSEUR,
                    err_type, est_trans, err_desc,
                )

                if est_trans and tentative < MAX_TENTATIVES_PAR_FOURNISSEUR:
                    # Délai exponentiel avec jitter aléatoire : 1s..1.3s, 2s..2.4s
                    base_delay = 1.0 * (2 ** (tentative - 1))
                    jitter = random.uniform(0.1, 0.4)
                    delai = round(base_delay + jitter, 2)
                    logger.info("Attente de %.2fs avant la tentative %d/%d pour %s...", delai, tentative + 1, MAX_TENTATIVES_PAR_FOURNISSEUR, provider.upper())
                    time.sleep(delai)
                else:
                    diagnostics[provider] = {
                        "statut": "echec",
                        "type": err_type,
                        "erreur": err_desc,
                        "tentatives": tentative,
                    }
                    # Erreur permanente ou max tentatives atteint : bascule immédiate au suivant
                    break

    # Tous les fournisseurs ont échoué
    msg_fin = f"Tous les fournisseurs IA ont échoué ou sont non configurés ({list(diagnostics.keys())})."
    logger.warning(msg_fin)
    raise TousFournisseursEchouesError(msg_fin, diagnostics=diagnostics)
