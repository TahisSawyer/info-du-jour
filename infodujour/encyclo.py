"""Wikipédia (licence CC BY-SA, lien vers l'article), pour deux usages :

- « Pour comprendre » : courtes définitions. L'IA propose les notions, le texte affiché vient toujours de Wikipédia ;
- rappels de contexte des Tops : l'introduction de une ou deux fiches est fournie à l'IA comme extrait
  « encyclopédie », utilisable uniquement pour le contexte et citée comme les autres sources.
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


# =================================================================== rappels de contexte
API_TEXTE = "https://fr.wikipedia.org/w/api.php"


def _fiches(client: httpx.Client, titres: list[str], n: int) -> dict[str, dict]:
    """Introductions de plusieurs fiches (titre demandé -> fiche). Pages d'homonymie et ébauches ignorées."""
    sortie: dict[str, dict] = {}
    for debut in range(0, len(titres), 20):
        lot = titres[debut: debut + 20]
        r = client.get(API_TEXTE, params={"action": "query", "format": "json", "formatversion": 2, "redirects": 1,
                                          "prop": "extracts|info|pageprops", "ppprop": "disambiguation", "inprop": "url",
                                          "exintro": 1, "explaintext": 1, "exlimit": 20, "titles": "|".join(lot)})
        if r.status_code != 200:
            log.info("Wikipédia : HTTP %s", r.status_code)
            continue
        q = r.json().get("query") or {}
        suite = {x["from"]: x["to"] for c in ("normalized", "redirects") for x in q.get(c) or []}
        pages = {p.get("title"): p for p in q.get("pages") or []}
        for t in lot:
            final = suite.get(suite.get(t, t), suite.get(t, t))
            p = pages.get(final) or {}
            texte = re.sub(r"\s+", " ", p.get("extract") or "").strip()
            if "disambiguation" in (p.get("pageprops") or {}) or len(texte) < 120:
                continue
            sortie[t] = {"titre": final, "texte": tronquer(texte, n), "url": p.get("fullurl") or ""}
    return sortie


def documenter(sujets: list[dict], redacteur, client: httpx.Client | None = None) -> int:
    """Ajoute aux sujets une ou deux fiches Wikipédia, choisies par l'IA d'après les titres des articles."""
    cfg = reglages().get("encyclopedie", {}) or {}
    maxi = cfg.get("fiches_par_sujet", 2)
    if not sujets or not cfg.get("actif", True) or not maxi:
        return 0
    propositions = redacteur.fiches_utiles([[x["titre"] for x in s["sources"][:6]] for s in sujets])
    titres = list(dict.fromkeys(t for l in propositions for t in l))
    if not titres:
        return 0
    client = client or httpx.Client(timeout=12, follow_redirects=True, headers={"User-Agent": AGENT})
    fiches = _fiches(client, titres, cfg.get("caracteres_max", 1000))
    total = 0
    for s, proposees in zip(sujets, propositions):
        corpus = normaliser_mots(" ".join(x["titre"] + " " + (x.get("extrait") or x["chapo"]) for x in s["sources"]))
        ajoutees: set[str] = set()
        for t in proposees:
            f = fiches.get(t)
            mots = [m for m in re.findall(r"[a-z0-9]+", normaliser_mots(re.sub(r"\s*\(.*?\)", "", t))) if len(m) > 3]
            # la fiche doit porter sur un terme réellement présent dans les articles (évite homonymes et hors-sujet)
            if not f or f["titre"] in ajoutees or not mots or sum(m in corpus for m in mots) < max(1, len(mots) / 2):
                continue
            s["sources"].append({
                "cle": f"S{len(s['sources']) + 1}", "media": "Wikipédia", "source_id": "wikipedia", "orientation": "encyclopedie",
                "orientation_libelle": "Encyclopédie", "bord": "encyclopedie", "payant": False, "langue": "fr", "titre": f["titre"],
                "chapo": f["texte"], "extrait": f["texte"], "url": f["url"], "publie_le": "", "opinion": False, "reprise": False,
                "encyclopedie": True})
            ajoutees.add(f["titre"])
            total += 1
            if len(ajoutees) >= maxi:
                break
        if ajoutees:
            log.info("Contexte : %s <- %s", s["sources"][0]["titre"][:60], ", ".join(ajoutees))
    log.info("Rappels de contexte : %s fiches Wikipédia pour %s sujets", total, len(sujets))
    return total


def retirer_inutilisees(sujets: list[dict]) -> None:
    """Une fiche que la synthèse ne cite pas n'a pas à figurer dans les sources."""
    for s in sujets:
        textes = [s.get("resume") or ""] + [p["texte"] for p in s.get("developpement") or []]
        cites = set(re.findall(r"S\d+", " ".join(g for t in textes for g in re.findall(r"\[([^\]]*)\]", t))))
        cites |= {c for r in s.get("reperes") or [] for c in r["sources"]} | {c for p in s.get("points_de_vue") or [] for c in p["sources"]}
        s["sources"] = [x for x in s["sources"] if not x.get("encyclopedie") or x["cle"] in cites]
