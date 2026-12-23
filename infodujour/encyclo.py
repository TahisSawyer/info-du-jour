"""« Pour comprendre » : courtes définitions tirées de Wikipédia (licence CC BY-SA, lien vers l'article).

L'IA propose les notions utiles à partir des extraits ; le texte affiché, lui, vient toujours de Wikipédia.
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from urllib.parse import quote

import httpx

from . import stockage
from .config import reglages
from .texte import normaliser_mots, tronquer

log = logging.getLogger(__name__)
API = "https://fr.wikipedia.org/api/rest_v1/page/summary/"
AGENT = "BatNews/1.0 (https://github.com/TahisSawyer/info-du-jour)"


def _citee(notion: str, sujet: dict) -> bool:
    """La notion doit réellement figurer dans le sujet (évite les hors-sujet et les homonymes)."""
    base = re.sub(r"\s*\(.*?\)", "", notion)
    mots = [m for m in re.findall(r"[a-z0-9]+", normaliser_mots(base)) if len(m) > 2]
    texte = " ".join([sujet["titre"], sujet["resume"]] + [p["texte"] for p in sujet.get("developpement", [])]
                     + [s["titre"] + " " + s.get("chapo", "") for s in sujet["sources"]])
    texte = normaliser_mots(texte)
    return bool(mots) and all(m in texte for m in mots)


def _definition(client: httpx.Client, notion: str) -> dict | None:
    r = client.get(API + quote(notion.replace(" ", "_"), safe=""))
    if r.status_code != 200:
        return None
    d = r.json()
    texte = re.sub(r"\s+", " ", d.get("extract") or "").strip()
    if d.get("type") != "standard" or len(texte) < 50:  # page d'homonymie ou ébauche
        return None
    return {"terme": d.get("title", notion), "texte": tronquer(texte, 280),
            "url": (d.get("content_urls") or {}).get("mobile", {}).get("page") or f"https://fr.wikipedia.org/wiki/{quote(notion)}"}


def completer(sujets: list[dict], client: httpx.Client | None = None) -> int:
    """Remplace les notions proposées par leurs définitions. Une panne de Wikipédia n'est jamais bloquante."""
    if not reglages().get("encyclopedie", {}).get("actif", True):
        for s in sujets:
            s["notions"] = []
        return 0
    limite = stockage.iso(stockage.maintenant() - timedelta(days=30))
    cache = {k: v for k, v in (stockage.lire_json("notions.json", {}) or {}).items() if v.get("le", "") >= limite}
    client = client or httpx.Client(timeout=10, follow_redirects=True, headers={"User-Agent": AGENT})
    total, echecs = 0, 0
    for s in sujets:
        definitions = []
        for n in s.get("notions") or []:
            if isinstance(n, dict):  # déjà définie (résumé repris du cache)
                definitions.append(n)
                continue
            if not _citee(n, s):
                continue
            if n not in cache and echecs < 5:
                try:
                    cache[n] = {"le": stockage.iso(stockage.maintenant()), "def": _definition(client, n)}
                except (httpx.HTTPError, ValueError) as exc:
                    echecs += 1
                    log.info("Wikipédia : %s (%s)", n, type(exc).__name__)
            definition = (cache.get(n) or {}).get("def")
            if definition and definition["terme"] not in {d["terme"] for d in definitions}:
                definitions.append(definition)
        s["notions"] = definitions[:3]
        total += len(definitions)
    stockage.ecrire_json("notions.json", cache, compact=True)
    return total
