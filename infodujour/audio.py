"""Édition audio (facultative) : synthèse vocale locale avec Piper, sans IA à quota.

Activée par « audio: actif: true » dans config/reglages.yaml. Le workflow installe alors piper-tts.
Seules les dernières éditions audio sont conservées (« conserver ») pour ne pas alourdir le dépôt.
"""
from __future__ import annotations

import logging
import subprocess
import sys
import tempfile
import os
import wave
from pathlib import Path

from . import stockage
from .config import reglages
from .edition import _ecrire_edition, sans_references

log = logging.getLogger(__name__)


def texte_a_lire(edition: dict) -> str:
    mois = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
            "novembre", "décembre"]
    a, m, j = edition["date"].split("-")
    morceaux = [f"Bat News, édition du {int(j)} {mois[int(m) - 1]} {a}."]
    ess = edition.get("essentiel") or {}
    for perimetre, titre in (("france", "L'essentiel en France."), ("international", "L'essentiel à l'international.")):
        points = (ess.get(perimetre) or {}).get("points") or []
        if points:
            morceaux += [titre] + [sans_references(p) for p in points]
    for perimetre, titre in (("france", "En France."), ("international", "À l'international.")):
        morceaux.append(titre)
        for sid in edition["tops"][perimetre][:5]:
            s = edition["sujets"][sid]
            morceaux.append(f"{s['titre']}. {sans_references(s['resume'])}")
    morceaux.append("Retrouvez toutes les sources et les points de vue dans l'application.")
    return "\n".join(morceaux)


def _mp3(wav: Path) -> bytes:
    import lameenc

    with wave.open(str(wav), "rb") as w:
        codeur = lameenc.Encoder()
        codeur.set_bit_rate(40)
        codeur.set_in_sample_rate(w.getframerate())
        codeur.set_channels(w.getnchannels())
        codeur.set_quality(5)
        return bytes(codeur.encode(w.readframes(w.getnframes())) + codeur.flush())


def generer() -> bool:
    cfg = reglages().get("audio", {})
    if not cfg.get("actif"):
        return False
    edition = stockage.lire_json("public/edition.json")
    if not edition:
        return False
    voix = cfg.get("voix", "fr_FR-siwis-medium")
    dossier_voix = Path(os.environ.get("INFODUJOUR_VOIX") or stockage.chemin("voix", "x").parent)
    dossier_voix.mkdir(parents=True, exist_ok=True)
    try:
        if not (dossier_voix / f"{voix}.onnx").exists():
            subprocess.run([sys.executable, "-m", "piper.download_voices", "--download-dir", str(dossier_voix), voix],
                           check=True, timeout=300)
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "edition.wav"
            subprocess.run([sys.executable, "-m", "piper", "-m", str(dossier_voix / f"{voix}.onnx"), "-f", str(wav)],
                           input=texte_a_lire(edition).encode("utf-8"), check=True, timeout=900)
            sortie = stockage.chemin("public", "audio", f"{edition.get('fichier') or edition['date']}.mp3")
            sortie.write_bytes(_mp3(wav))
            with wave.open(str(wav), "rb") as w:
                edition["audio_minutes"] = max(1, round(w.getnframes() / w.getframerate() / 60))
    except (subprocess.SubprocessError, OSError, ImportError, wave.Error) as exc:
        log.warning("Édition audio impossible : %s", exc)
        return False
    edition["audio"] = f"audio/{sortie.name}"
    _ecrire_edition(edition)
    fichiers = sorted(stockage.chemin("public", "audio", "x").parent.glob("*.*"))
    for vieux in fichiers[: -max(int(cfg.get("conserver", 2)), 1)]:
        vieux.unlink()
    return True
