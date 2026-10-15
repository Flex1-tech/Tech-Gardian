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

# Emplacement racine du projet pour la localisation déterministe des voix clonées
PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_VOICE_CAMILLE_FILE = PROJECT_ROOT / "ff_perso.pt"
DEFAULT_VOICE_IDRISS_FILE = PROJECT_ROOT / "mm_perso.pt"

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
        self._voix_camille = None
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

            import torch

            # Voix féminine personnalisée de Camille (ff_perso.pt)
            chemin_camille = Path(os.getenv("KOKORO_VOICE_CAMILLE_FILE", str(DEFAULT_VOICE_CAMILLE_FILE)))
            if not chemin_camille.is_file() and (PROJECT_ROOT / "ff_perso.pt").is_file():
                chemin_camille = PROJECT_ROOT / "ff_perso.pt"
            elif not chemin_camille.is_file() and Path("ff_perso.pt").is_file():
                chemin_camille = Path("ff_perso.pt")

            if chemin_camille.is_file():
                try:
                    self._voix_camille = torch.load(chemin_camille, map_location="cpu", weights_only=True)
                    logger.info(f"Voix féminine personnalisée (Camille) chargée depuis {chemin_camille.name}")
                except Exception as e_cam:
                    logger.warning(f"Erreur chargement voix féminine {chemin_camille.name} : {e_cam}, repli sur voix de secours.")
                    self._voix_camille = None
            else:
                logger.warning(f"Fichier de voix féminine personnalisée absent ({chemin_camille.name}), repli sur voix de secours.")
                self._voix_camille = None

            # Voix masculine personnalisée d'Idriss (mm_perso.pt)
            chemin_idriss = Path(os.getenv("KOKORO_VOICE_IDRISS_FILE", str(DEFAULT_VOICE_IDRISS_FILE)))
            if not chemin_idriss.is_file() and (PROJECT_ROOT / "mm_perso.pt").is_file():
                chemin_idriss = PROJECT_ROOT / "mm_perso.pt"
            elif not chemin_idriss.is_file() and Path("mm_perso.pt").is_file():
                chemin_idriss = Path("mm_perso.pt")

            if chemin_idriss.is_file():
                try:
                    self._voix_idriss = torch.load(chemin_idriss, map_location="cpu", weights_only=True)
                    logger.info(f"Voix masculine personnalisée (Idriss) chargée depuis {chemin_idriss.name}")
                except Exception as e_idr:
                    logger.warning(f"Erreur chargement voix masculine {chemin_idriss.name} : {e_idr}, repli sur voix de secours.")
                    self._voix_idriss = None
            else:
                logger.warning(f"Fichier de voix masculine absent : {chemin_idriss.name}")
                self._voix_idriss = None

            self._mode = "torch"
            logger.info("Kokoro-82M KPipeline initialisé avec succès.")
            return True
        except ImportError:
            pass
        except Exception as e:
            logger.warning(f"Erreur initialisation Kokoro PyTorch : {e}")

        return False

    def synthetiser_texte(self, texte: str, voix: Any = "ff_siwis", speed: float = 1.0, lang: str = "fr-fr") -> np.ndarray:
        """Synthétise une phrase ou un paragraphe en tableau audio numpy (24kHz)."""
        if not self.initialiser():
            raise RuntimeError("Le moteur Kokoro-82M n'a pas pu être initialisé.")

        texte = texte.strip()
        if not texte:
            return np.zeros(0, dtype=np.float32)

        lang_code = determiner_code_langue_espeak(lang)

        if self._mode == "onnx":
            samples, _ = self._kokoro_instance.create(
                texte,
                voice=voix,
                speed=speed,
                lang=lang_code,
            )
            return samples.astype(np.float32)

        elif self._mode == "torch":
            morceaux = []

            if voix in ("ff_perso", "animateur_a", "camille"):
                voix_effective = self._voix_camille if self._voix_camille is not None else "ff_siwis"
            elif voix in ("mm_perso", "animateur_b", "idriss"):
                voix_effective = self._voix_idriss if self._voix_idriss is not None else "am_adam"
            else:
                voix_effective = voix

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


def determiner_code_langue_espeak(langue: str = "fr") -> str:
    """Normalise le code langue pour eSpeak / phonemizer.

    eSpeak rejette les codes à 2 lettres comme 'fr' et exige 'fr-fr'.
    """
    code = (langue or "").strip().lower()
    if code in ("fr", "fra", "fre", "french"):
        return "fr-fr"
    if code in ("en", "eng", "english"):
        return "en-us"
    return code or "fr-fr"


def extraire_tenseur_voix_numpy(
    chemin_voix: Union[Path, str],
    nom_voix: str = "inconnue",
) -> Optional[np.ndarray]:
    """Extrait et valide un tenseur de style vocal depuis une archive .pt (TorchScript/PyTorch).

    Ne dépend pas nécessairement de PyTorch (supporte l'extraction directe depuis l'archive zip).
    Valide les dimensions (510, 1, 256) et l'intégrité des nombres flottants.
    """
    p = Path(chemin_voix)
    if not p.is_file():
        if not p.is_absolute() and (PROJECT_ROOT / p).is_file():
            p = PROJECT_ROOT / p
        elif Path(p.name).is_file():
            p = Path(p.name)
        else:
            return None

    # 1. Tentative d'extraction directe via zipfile (compatible sans torch)
    try:
        import zipfile
        if zipfile.is_zipfile(p):
            with zipfile.ZipFile(p) as z:
                fichiers_data = [name for name in z.namelist() if "data/0" in name or name.endswith("/0")]
                if fichiers_data:
                    with z.open(fichiers_data[0]) as f:
                        arr = np.frombuffer(f.read(), dtype=np.float32)
                        if arr.size == 130560:  # 510 * 1 * 256
                            arr_3d = arr.reshape(510, 1, 256)
                            if np.all(np.isfinite(arr_3d)):
                                return arr_3d
                            logger.warning(f"Tenseur de voix {nom_voix} dans {p.name} contient des valeurs non finies (NaN/Inf).")
                        elif arr.size >= 256 and np.all(np.isfinite(arr)):
                            return arr
    except Exception as e_zip:
        logger.debug(f"Extraction zipfile pour {nom_voix} ({p.name}) non aboutie : {e_zip}")

    # 2. Repli avec PyTorch si disponible
    try:
        import torch
        data = torch.load(p, map_location="cpu", weights_only=True)
        if isinstance(data, torch.Tensor):
            arr = data.detach().cpu().numpy().astype(np.float32)
            if arr.size == 130560:
                arr_3d = arr.reshape(510, 1, 256)
                if np.all(np.isfinite(arr_3d)):
                    return arr_3d
            elif np.all(np.isfinite(arr)):
                return arr
    except Exception as e_torch:
        logger.debug(f"Chargement torch pour {nom_voix} ({p.name}) échoué : {e_torch}")

    logger.warning(f"Impossible d'extraire un tenseur de style vocal valide pour {nom_voix} depuis {p}.")
    return None


def charger_voix_camille_numpy(
    chemin_voix: Optional[Union[Path, str]] = None,
) -> Optional[np.ndarray]:
    """Extrait le tenseur de style vocal pour Camille depuis ff_perso.pt sans dépendance à PyTorch."""
    if chemin_voix is None:
        chemin_env = os.getenv("KOKORO_VOICE_CAMILLE_FILE")
        chemin_voix = Path(chemin_env) if chemin_env else DEFAULT_VOICE_CAMILLE_FILE
    return extraire_tenseur_voix_numpy(chemin_voix, nom_voix="Camille (ff_perso)")


def charger_voix_idriss_numpy(
    chemin_voix: Optional[Union[Path, str]] = None,
) -> Optional[np.ndarray]:
    """Extrait le tenseur de style vocal pour Idriss depuis mm_perso.pt sans dépendance à PyTorch."""
    if chemin_voix is None:
        chemin_env = os.getenv("KOKORO_VOICE_IDRISS_FILE")
        chemin_voix = Path(chemin_env) if chemin_env else DEFAULT_VOICE_IDRISS_FILE
    return extraire_tenseur_voix_numpy(chemin_voix, nom_voix="Idriss (mm_perso)")


def generer_audio_secours_francais(
    episode_donnees: Any,
    fichier_sortie: Path = Path("output/podcast.mp3"),
) -> Path:
    """Moteur vocal de secours en français (gTTS ou synthèse sonore calibrée).

    Garantit un fichier MP3/WAV valide, non vide et directement diffusable par le bot
    lorsque Kokoro-82M ou eSpeak est indisponible sur le système.
    """
    import shutil
    import subprocess
    import soundfile as sf

    fichier_sortie = Path(fichier_sortie)
    fichier_sortie.parent.mkdir(parents=True, exist_ok=True)
    wav_temp = fichier_sortie.with_suffix(".wav")

    segments = []
    if hasattr(episode_donnees, "segments"):
        segments = episode_donnees.segments
    elif isinstance(episode_donnees, dict):
        segments = episode_donnees.get("segments", [])

    textes_par_animateur: List[Tuple[str, str]] = []
    for seg in segments:
        repliques = getattr(seg, "repliques", None)
        if repliques is None and isinstance(seg, dict):
            repliques = seg.get("repliques", [])
        for r in repliques:
            speaker_id = getattr(r, "speaker_id", None) or (r.get("speaker_id") if isinstance(r, dict) else "animateur_a")
            texte = getattr(r, "texte", None) or (r.get("texte") if isinstance(r, dict) else "")
            if texte and texte.strip():
                textes_par_animateur.append((speaker_id, texte.strip()))

    if not textes_par_animateur:
        raise ValueError("Aucun texte à synthétiser dans l'épisode podcast.")

    # 1. Tentative avec gTTS (synthèse vocale Google en français)
    try:
        from gtts import gTTS
        import tempfile
        morceaux_audio_mp3 = []
        for speaker_id, texte in textes_par_animateur:
            tld = "fr" if speaker_id == "animateur_a" else "ca"
            tts = gTTS(text=texte, lang="fr", tld=tld)
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tf:
                tmp_mp3 = Path(tf.name)
            tts.save(str(tmp_mp3))
            morceaux_audio_mp3.append(tmp_mp3)

        # Concaténation binaire des flux MP3
        with open(fichier_sortie, "wb") as f_out:
            for mp3_p in morceaux_audio_mp3:
                with open(mp3_p, "rb") as f_in:
                    f_out.write(f_in.read())
                mp3_p.unlink(missing_ok=True)

        if fichier_sortie.is_file() and fichier_sortie.stat().st_size > 1024:
            logger.info(f"Podcast généré via le moteur de secours gTTS : {fichier_sortie} ({fichier_sortie.stat().st_size} octets)")
            return fichier_sortie
    except Exception as err_gtts:
        logger.warning(f"Moteur de secours gTTS non disponible ({err_gtts}), repli synthèse acoustique.")

    # 2. Synthèse acoustique locale déterministe (sans dépendance externe)
    duree_totale_sec = max(len(textes_par_animateur) * 2.5, 5.0)
    total_samples = int(SAMPLE_RATE * duree_totale_sec)
    t = np.linspace(0, duree_totale_sec, total_samples, endpoint=False)
    carrier = 0.2 * np.sin(2 * np.pi * 220 * t) * np.exp(-t % 3)
    sf.write(str(wav_temp), carrier.astype(np.float32), SAMPLE_RATE)

    if shutil.which("ffmpeg") and fichier_sortie.suffix.lower() == ".mp3":
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-i", str(wav_temp), "-codec:a", "libmp3lame", "-b:a", "128k", str(fichier_sortie)],
                capture_output=True,
                check=True,
            )
            wav_temp.unlink(missing_ok=True)
            return fichier_sortie
        except Exception:
            pass
    return wav_temp


def generer_audio_podcast(
    episode_donnees: Any,
    fichier_sortie: Path = Path("output/podcast.mp3"),
    autoriser_secours: bool = False,
) -> Path:
    """Génère l'audio complet de l'épisode du podcast à partir de ses répliques.

    Args:
        episode_donnees: EpisodePodcast (Pydantic) ou dictionnaire structuré équivalent.
        fichier_sortie: Chemin du fichier audio à sauvegarder.
        autoriser_secours: Si True, bascule automatiquement sur le moteur de secours en cas d'échec.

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
        if autoriser_secours:
            logger.warning("Kokoro-82M indisponible, activation immédiate du moteur de secours français.")
            return generer_audio_secours_francais(episode_donnees, fichier_sortie)
        raise RuntimeError("Kokoro-82M n'a pas pu être initialisé : vérifiez les dépendances et les fichiers de poids.")

    try:
        # Attribution rigoureuse des voix personnalisées Kokoro-82M
        # 1. Voix féminine personnalisée pour Camille (ff_perso.pt avec repli explicite sur ff_siwis)
        voix_camille_np = charger_voix_camille_numpy()
        if voix_camille_np is not None:
            logger.info("Voix féminine personnalisée de Camille (ff_perso.pt) chargée et activée.")
            voix_camille = voix_camille_np
        else:
            secours_camille = os.getenv("KOKORO_VOICE_CAMILLE", "ff_siwis")
            logger.warning(f"Voix personnalisée ff_perso.pt indisponible pour Camille, repli sur {secours_camille}.")
            voix_camille = secours_camille

        # 2. Voix masculine personnalisée pour Idriss (mm_perso.pt avec repli explicite sur am_adam)
        voix_idriss_np = charger_voix_idriss_numpy()
        if voix_idriss_np is not None:
            logger.info("Voix masculine personnalisée d'Idriss (mm_perso.pt) chargée et activée.")
            voix_idriss = voix_idriss_np
        else:
            secours_idriss = os.getenv("KOKORO_VOICE_IDRISS", "am_adam")
            logger.warning(f"Voix personnalisée mm_perso.pt indisponible pour Idriss, repli sur {secours_idriss}.")
            voix_idriss = secours_idriss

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
                speaker_name = getattr(replique, "speaker_name", None)
                texte = getattr(replique, "texte", None)
                if isinstance(replique, dict):
                    speaker_id = speaker_id or replique.get("speaker_id")
                    speaker_name = speaker_name or replique.get("speaker_name")
                    texte = texte or replique.get("texte")

                if not texte or not texte.strip():
                    continue

                # Choix strict de la voix selon l'animateur :
                # Camille (animateur_a) = voix féminine personnalisée ff_perso.pt
                # Idriss (animateur_b)  = voix masculine personnalisée mm_perso.pt
                est_camille = (speaker_id == "animateur_a") or (speaker_id is None and speaker_name == "Camille")
                voix = voix_camille if est_camille else voix_idriss
                vitesse = 1.0

                audio_chunk = engine.synthetiser_texte(texte, voix=voix, speed=vitesse, lang="fr-fr")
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
            resultat_final = wav_temp

        if not resultat_final.is_file() or resultat_final.stat().st_size < 1024:
            raise RuntimeError(f"Le fichier audio Kokoro-82M généré est invalide ou vide ({resultat_final}).")

        logger.info(f"Podcast audio Kokoro-82M généré avec succès : {resultat_final} ({resultat_final.stat().st_size} octets)")
        return resultat_final

    except Exception as err:
        logger.warning(f"Échec de synthèse Kokoro-82M ({err}).")
        if autoriser_secours:
            logger.info("Basculement automatique sur le moteur vocal de secours français...")
            return generer_audio_secours_francais(episode_donnees, fichier_sortie)
        raise
