"""Lecture du texte des articles en accès libre, pour des sujets mieux documentés.

Règles de respect des éditeurs :
- jamais d'article réservé aux abonnés (média « payant » ou page signalée comme telle) ;
- le fichier robots.txt du site est respecté ;
- un site qui refuse l'usage de ses contenus par l'IA (robots.txt, en-tête ou balise « tdm-reservation »)
  n'est pas lu : seuls le titre et le chapô de son flux RSS, publics, sont utilisés ;
- les textes servent uniquement à rédiger la synthèse, en mémoire : ils ne sont ni enregistrés ni publiés.
"""
from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from .config import reglages, sources_par_id

log = logging.getLogger(__name__)
AGENT = "InfoDuJour/1.0 (lecteur de flux personnel; +https://github.com/TahisSawyer/info-du-jour)"
ROBOTS_IA = ("Google-Extended", "GPTBot", "ClaudeBot", "anthropic-ai", "CCBot")
_RESERVE = re.compile(r"<meta[^>]+name=[\"']tdm-reservation[\"'][^>]+content=[\"']?1", re.I)
_NOAI = re.compile(r"<meta[^>]+name=[\"']robots[\"'][^>]+content=[\"'][^\"']*\bno(?:image)?ai\b", re.I)
_PAYANT = re.compile(r"\"isAccessibleForFree\"\s*:\s*\"?false", re.I)


class Lecteur:
    """Lit les articles autorisés ; garde les textes en mémoire le temps d'une exécution."""

    def __init__(self, client: httpx.Client | None = None):
        cfg = reglages().get("lecture", {}) or {}
        self.actif = cfg.get("actif", True)
        self.max_car = cfg.get("caracteres_max", 2500)
        self.simultanees = cfg.get("simultanees", 6)
        self.client = client or httpx.Client(timeout=12, follow_redirects=True, headers={
            "User-Agent": AGENT, "Accept": "text/html,application/xhtml+xml"})
        self.robots: dict[str, tuple[RobotFileParser | None, str]] = {}
        self.textes: dict[str, str] = {}
        self.bilan = {"lus": 0, "refus_editeur": 0, "abonnes": 0, "echecs": 0}
        self.raisons: dict[str, str] = {}

    def _droit(self, url: str) -> str:
        """Renvoie « » si la lecture est autorisée, sinon le motif du refus."""
        hote = urlparse(url).netloc
        if hote not in self.robots:
            rp: RobotFileParser | None = RobotFileParser()
            texte = ""
            try:
                r = self.client.get(f"https://{hote}/robots.txt")
                if r.status_code == 200:
                    texte = r.text
                    rp.parse(texte.splitlines())
                elif r.status_code in (401, 403, 429) or r.status_code >= 500:
                    rp = None
                else:
                    rp.parse([])
            except httpx.HTTPError:
                rp = None
            self.robots[hote] = (rp, texte.lower())
        rp, texte = self.robots[hote]
        if rp is None:
            return "robots.txt inaccessible"
        if not rp.can_fetch("InfoDuJour", url):
            return "robots.txt interdit la lecture"
        for robot in ROBOTS_IA:
            if robot.lower() in texte and not rp.can_fetch(robot, url):
                return f"l'éditeur refuse l'IA ({robot})"
        return ""

    def _lire(self, article: dict) -> None:
        url = article["url"]
        src = sources_par_id().get(article.get("source") or article.get("source_id", ""))
        if src is not None and src.payant:
            self.bilan["abonnes"] += 1
            self.raisons[url] = "abonnés"
            return
        refus = self._droit(url)
        if refus:
            self.bilan["refus_editeur"] += 1
            self.raisons[url] = refus
            return
        try:
            r = self.client.get(url)
        except httpx.HTTPError as exc:
            self.bilan["echecs"] += 1
            self.raisons[url] = type(exc).__name__
            return
        if r.status_code != 200:
            self.bilan["echecs"] += 1
            self.raisons[url] = f"HTTP {r.status_code}"
            return
        if r.headers.get("tdm-reservation", "").strip() == "1" or _RESERVE.search(r.text) or _NOAI.search(r.text):
            self.bilan["refus_editeur"] += 1
            self.raisons[url] = "l'éditeur réserve ses droits (TDM)"
            return
        if _PAYANT.search(r.text):
            self.bilan["abonnes"] += 1
            self.raisons[url] = "abonnés"
            return
        texte = extraire(r.text)
        if len(texte) < 400:
            self.bilan["echecs"] += 1
            self.raisons[url] = "texte introuvable"
            return
        self.textes[url] = couper(texte, self.max_car)
        self.bilan["lus"] += 1

    def lire(self, articles: list[dict], echeance: float | None = None) -> None:
        """Lit en parallèle les articles pas encore vus. Une erreur n'est jamais bloquante."""
        if not self.actif:
            return
        a_lire, vus = [], set(self.textes) | set(self.raisons)
        for a in articles:
            if a["url"] not in vus and not (echeance and time.time() > echeance):
                vus.add(a["url"])
                a_lire.append(a)

        def sans_risque(a: dict) -> None:
            try:
                self._lire(a)
            except Exception as exc:  # garde-fou : la lecture est un enrichissement facultatif
                self.raisons[a["url"]] = f"erreur {type(exc).__name__}"
                self.bilan["echecs"] += 1

        # un seul article par site charge d'abord robots.txt, puis le reste est lu en parallèle
        with ThreadPoolExecutor(max_workers=self.simultanees) as ex:
            list(ex.map(sans_risque, a_lire))


def extraire(html: str) -> str:
    try:
        import trafilatura

        texte = trafilatura.extract(html, include_comments=False, include_tables=False, favor_precision=True) or ""
    except ImportError:
        texte = ""
    return re.sub(r"\s*\n\s*", "\n", texte).strip()


def couper(texte: str, n: int) -> str:
    """Coupe à la fin d'une phrase, au plus à n caractères."""
    if len(texte) <= n:
        return texte
    coupe = texte[:n]
    fin = max(coupe.rfind(". "), coupe.rfind(".\n"), coupe.rfind("! "), coupe.rfind("? "))
    return coupe[: fin + 1] if fin > n * 0.5 else coupe.rsplit(" ", 1)[0] + "…"
