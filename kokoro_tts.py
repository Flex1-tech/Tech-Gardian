"""Moteur de synthèse audio Kokoro-82M pour le podcast Tech-Gardian.

Interface avec le modèle open-weight hexgrad/Kokoro-82M (via kokoro ou kokoro-onnx).
Génère l'audio du dialogue à deux voix :
- Camille (animateur_a) : voix féminine française (ex. ff_siwis)
- Idriss (animateur_b) : voix masculine (ex. am_adam ou modulation)

Garantit un podcast exploitable, validé et conforme aux exigences éditoriales.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
import numpy as np

logger = logging.getLogger(__name__)

# Modèles et voix par défaut pour Kokoro-82M
MODEL_DIR = Path("models")
DEFAULT_ONNX_MODEL = MODEL_DIR / "kokoro-v1.0.onnx"
DEFAULT_VOICES_BIN = MODEL_DIR / "voices-v1.0.bin"

# URLs officielles des fichiers de poids Kokoro-82M ONNX
KOKORO_ONNX_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.onnx"
KOKORO_VOICES_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.0.bin"

SAMPLE_RATE = 24000


def telecharger_fichier(url: str, destination: Path) -> bool:
    """Télécharge un fichier volumineux avec suivi et sauvegarde atomique."""
    import requests
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = destination.with_suffix(".tmp")
    logger.info(f"Téléchargement de {destination.name} depuis {url}...")
    try:
        with requests.get(url, stream=True, timeout=60) as r:
            r.raise_for_status()
            with open(tmp_dest, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)
        tmp_dest.replace(destination)
        logger.info(f"Fichier {destination.name} téléchargé avec succès ({destination.stat().st_size} octets).")
        return True
    except Exception as e:
        logger.warning(f"Échec téléchargement {url} : {e}")
        if tmp_dest.exists():
            tmp_dest.unlink(missing_ok=True)
        return False


class KokoroEngine:
    """Gestionnaire unifié d'inférence pour Kokoro-82M."""

    def __init__(
        self,
        model_path: Optional[Path] = None,
        voices_path: Optional[Path] = None,
        telecharger_si_absent: bool = True,
    ):
        self.model_path = model_path or Path(os.getenv("KOKORO_MODEL_PATH", str(DEFAULT_ONNX_MODEL)))
        self.voices_path = voices_path or Path(os.getenv("KOKORO_VOICES_PATH", str(DEFAULT_VOICES_BIN)))
        self.telecharger_si_absent = telecharger_si_absent
        self._kokoro_instance = None
        self._mode = None  # "onnx" ou "torch"
        self._voix_idriss = None


    def initialiser(self) -> bool:
        """Initialise le moteur Kokoro-82M en mémoire."""
        if self._kokoro_instance is not None:
            return True

        # 1. Tentative avec kokoro-onnx
        try:
            from kokoro_onnx import Kokoro

            if not (self.model_path.is_file() and self.voices_path.is_file()):
                if self.telecharger_si_absent:
                    ok_model = telecharger_fichier(KOKORO_ONNX_URL, self.model_path)
                    ok_voices = telecharger_fichier(KOKORO_VOICES_URL, self.voices_path)
                    if not (ok_model and ok_voices):
                        logger.warning("Fichiers de poids Kokoro-82M ONNX indisponibles.")
                        return False
                else:
                    return False

            logger.info("Chargement du modèle Kokoro-82M ONNX...")
            self._kokoro_instance = Kokoro(str(self.model_path), str(self.voices_path))
            self._mode = "onnx"
            logger.info("Kokoro-82M ONNX initialisé avec succès.")
            return True
        except ImportError:
            pass
        except Exception as e:
            logger.warning(f"Erreur initialisation Kokoro-82M ONNX : {e}")

        # 2. Tentative avec kokoro PyTorch standard
        try:
            from kokoro import KPipeline
            logger.info("Chargement du modèle Kokoro-82M PyTorch (KPipeline)...")
            self._kokoro_instance = KPipeline(lang_code="f")

            chemin_voix = Path("mm_perso.pt")
            if chemin_voix.is_file():
                import torch
                self._voix_idriss = torch.load(
                    chemin_voix,
                    map_location="cpu",
                    weights_only=True,
                )
                logger.info("Voix masculine clonée chargée depuis mm_perso.pt")
            else:
                raise FileNotFoundError(
                    "Fichier de voix masculine absent : mm_perso.pt"
                )

            self._mode = "torch"
            logger.info("Kokoro-82M KPipeline initialisé avec succès.")
            return True
        except ImportError:
            pass
        except Exception as e:
            logger.warning(f"Erreur initialisation Kokoro PyTorch : {e}")

        return False

    def synthetiser_texte(self, texte: str, voix: str = "ff_siwis", speed: float = 1.0) -> np.ndarray:
        """Synthétise une phrase ou un paragraphe en tableau audio numpy (24kHz)."""
        if not self.initialiser():
            raise RuntimeError("Le moteur Kokoro-82M n'a pas pu être initialisé.")

        texte = texte.strip()
        if not texte:
            return np.zeros(0, dtype=np.float32)

        if self._mode == "onnx":
            lang = "fr" if voix.startswith("f") else "en-us"
            samples, _ = self._kokoro_instance.create(
                texte,
                voice=voix,
                speed=speed,
                lang=lang,
            )
            return samples.astype(np.float32)

        elif self._mode == "torch":
            morceaux = []

            voix_effective = self._voix_idriss if voix == "mm_perso" else voix

            generator = self._kokoro_instance(
                texte,
                voice=voix_effective,
                speed=speed,
            )

            for _, _, audio in generator:
                morceaux.append(audio)

            if morceaux:
                return np.concatenate(morceaux).astype(np.float32)

            return np.zeros(0, dtype=np.float32)

        raise RuntimeError(f"Mode Kokoro non supporté : {self._mode}")


_moteur_global: Optional[KokoroEngine] = None


def get_kokoro_engine() -> KokoroEngine:
    global _moteur_global
    if _moteur_global is None:
        _moteur_global = KokoroEngine()
    return _moteur_global


def est_kokoro_disponible() -> bool:
    """Vérifie si Kokoro-82M est prêt à fonctionner ou peut être initialisé."""
    engine = get_kokoro_engine()
    return engine.initialiser()


def generer_audio_podcast(
    episode_donnees: Any,
    fichier_sortie: Path = Path("output/podcast.mp3"),
) -> Path:
    """Génère l'audio complet de l'épisode du podcast à partir de ses répliques.

    Args:
        episode_donnees: EpisodePodcast (Pydantic) ou dictionnaire structuré équivalent.
        fichier_sortie: Chemin du fichier audio à sauvegarder.

    Returns:
        Path: Chemin du fichier audio validé et existant.
    """
    import soundfile as sf

    fichier_sortie = Path(fichier_sortie)
    fichier_sortie.parent.mkdir(parents=True, exist_ok=True)

    # Extraction des segments et répliques
    segments = []
    if hasattr(episode_donnees, "segments"):
        segments = episode_donnees.segments
    elif isinstance(episode_donnees, dict):
        segments = episode_donnees.get("segments", [])

    if not segments:
        raise ValueError("Aucun segment à synthétiser dans l'épisode podcast.")

    engine = get_kokoro_engine()
    if not engine.initialiser():
        raise RuntimeError("Kokoro-82M n'a pas pu être initialisé : vérifiez les dépendances et les fichiers de poids.")

    # Attribution des voix Kokoro-82M
    voix_camille = os.getenv("KOKORO_VOICE_CAMILLE", "ff_siwis")
    voix_idriss = "mm_perso"

    pistes: List[np.ndarray] = []
    pause_replique = np.zeros(int(SAMPLE_RATE * 0.4), dtype=np.float32)   # 400ms de silence
    pause_transition = np.zeros(int(SAMPLE_RATE * 0.8), dtype=np.float32) # 800ms de silence

    for idx_seg, segment in enumerate(segments):
        repliques = getattr(segment, "repliques", None)
        if repliques is None and isinstance(segment, dict):
            repliques = segment.get("repliques", [])

        if idx_seg > 0:
            pistes.append(pause_transition)

        for replique in repliques:
            speaker_id = getattr(replique, "speaker_id", None)
            texte = getattr(replique, "texte", None)
            if speaker_id is None and isinstance(replique, dict):
                speaker_id = replique.get("speaker_id")
                texte = replique.get("texte")

            if not texte or not texte.strip():
                continue

            # Choix de la voix selon l'animateur
            voix = voix_camille if speaker_id == "animateur_a" else voix_idriss
            vitesse = 1.0

            audio_chunk = engine.synthetiser_texte(texte, voix=voix, speed=vitesse)
            if len(audio_chunk) > 0:
                pistes.append(audio_chunk)
                pistes.append(pause_replique)

    if not pistes:
        raise RuntimeError("Aucune donnée audio n'a pu être générée par Kokoro-82M.")

    audio_final = np.concatenate(pistes)

    # Sauvegarde : WAV ou MP3
    wav_temp = fichier_sortie.with_suffix(".wav")
    sf.write(str(wav_temp), audio_final, SAMPLE_RATE)

    # Tentative de conversion en mp3 si ffmpeg est disponible
    import shutil
    import subprocess

    if shutil.which("ffmpeg") and fichier_sortie.suffix.lower() == ".mp3":
        try:
            res = subprocess.run(
                ["ffmpeg", "-y", "-i", str(wav_temp), "-codec:a", "libmp3lame", "-b:a", "128k", str(fichier_sortie)],
                capture_output=True,
                check=True,
            )
            wav_temp.unlink(missing_ok=True)
            resultat_final = fichier_sortie
        except Exception as e:
            logger.warning(f"ffmpeg conversion mp3 échouée : {e}, utilisation du format WAV valide.")
            resultat_final = wav_temp
    else:
        # Si ffmpeg n'est pas installé ou si l'extension cible est wav
        if fichier_sortie.suffix.lower() == ".mp3":
            # On conserve le fichier avec l'extension wav pour être valide
            resultat_final = wav_temp
        else:
            resultat_final = wav_temp

    if not resultat_final.is_file() or resultat_final.stat().st_size < 1024:
        raise RuntimeError(f"Le fichier audio Kokoro-82M généré est invalide ou vide ({resultat_final}).")

    logger.info(f"Podcast audio Kokoro-82M généré avec succès : {resultat_final} ({resultat_final.stat().st_size} octets)")
    return resultat_final
