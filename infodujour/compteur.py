"""Compteur d'IA : appels effectués par modèle et par jour, comparés aux quotas gratuits.

Les fournisseurs remettent leurs quotas à zéro à des heures différentes (minuit en Californie pour
Gemini, minuit UTC pour OpenRouter) : chaque appel est donc rattaché au « jour de quota » du fournisseur.
Le quota réel est appris automatiquement quand le fournisseur l'indique (réponse 429, point d'accès /key).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import stockage
from .config import reglages

FICHIER = "compteur_ia.json"
JOURS_GARDES = 30


def _cfg(nom: str) -> dict:
    return next((f for f in reglages()["ia"].get("fournisseurs", []) if f["nom"] == nom), {})


def jour_quota(nom: str, maintenant: datetime | None = None) -> str:
    fuseau = ZoneInfo(_cfg(nom).get("fuseau_quota", "UTC"))
    return (maintenant or datetime.now(timezone.utc)).astimezone(fuseau).date().isoformat()


def lire_quota_refus(texte: str) -> tuple[bool, int | None]:
    """Analyse une réponse 429. Renvoie (quota quotidien atteint ?, valeur du quota quotidien si indiquée)."""
    bas = texte.lower()
    quotidien = any(k in bas for k in ("perday", "per day", "per-day", "daily", "per_day"))
    valeur = None
    try:
        donnees = json.loads(texte)
    except ValueError:
        return quotidien, None
    pile = [donnees]
    while pile:
        x = pile.pop()
        if isinstance(x, dict):
            if "quotaValue" in x and "perday" in str(x.get("quotaId", "")).lower():
                if re.fullmatch(r"\d+", str(x["quotaValue"])):
                    valeur = int(x["quotaValue"])
                quotidien = True
            pile.extend(x.values())
        elif isinstance(x, list):
            pile.extend(x)
    return quotidien, valeur


class Compteur:
    def __init__(self):
        d = stockage.lire_json(FICHIER, {}) or {}
        self.jours: dict = d.get("jours", {})
        self.quotas: dict = d.get("quotas", {})       # quotas appris auprès des fournisseurs
        self.epuises: dict = d.get("epuises", {})     # « fournisseur|modèle » -> jour de quota
        self.soldes: dict = d.get("soldes", {})       # solde déclaré par le fournisseur (OpenRouter)

    def _ligne(self, nom: str, modele: str) -> dict:
        jour = self.jours.setdefault(jour_quota(nom), {})
        return jour.setdefault(f"{nom}|{modele}", {"ok": 0, "sature": 0, "refus": 0, "erreur": 0, "entree": 0, "sortie": 0})

    def compter(self, nom: str, modele: str, issue: str, usage: dict | None = None) -> None:
        ligne = self._ligne(nom, modele)
        ligne[issue] = ligne.get(issue, 0) + 1
        if usage:
            ligne["entree"] += int(usage.get("prompt_tokens") or 0)
            ligne["sortie"] += int(usage.get("completion_tokens") or 0)

    def marquer_epuise(self, nom: str, modele: str, quota: int | None = None) -> None:
        self.epuises[f"{nom}|{modele}"] = jour_quota(nom)
        if quota is not None:
            self.quotas[f"{nom}|{modele}"] = quota

    def est_epuise(self, nom: str, modele: str) -> bool:
        return self.epuises.get(f"{nom}|{modele}") == jour_quota(nom)

    def quota(self, nom: str, modele: str) -> int | None:
        cle = f"{nom}|{modele}"
        if cle in self.quotas:
            return self.quotas[cle]
        return (_cfg(nom).get("quotas_jour") or {}).get(modele)

    def sauver(self) -> None:
        limite = (datetime.now(timezone.utc) - timedelta(days=JOURS_GARDES)).date().isoformat()
        self.jours = {j: v for j, v in self.jours.items() if j >= limite}
        self.epuises = {c: j for c, j in self.epuises.items() if j >= limite}
        stockage.ecrire_json(FICHIER, {"jours": self.jours, "quotas": self.quotas, "epuises": self.epuises,
                                       "soldes": self.soldes}, compact=True)
        stockage.ecrire_json("public/compteur_ia.json", self.public(), compact=True)

    def public(self) -> dict:
        """Vue simple pour l'application : une ligne par modèle (aujourd'hui) et un total par jour."""
        fournisseurs = []
        for f in reglages()["ia"].get("fournisseurs", []):
            nom, jour = f["nom"], jour_quota(f["nom"])
            faits = {c.split("|", 1)[1]: v for c, v in self.jours.get(jour, {}).items() if c.startswith(nom + "|")}
            if not faits and not any(c.startswith(nom + "|") for j in self.jours.values() for c in j):
                continue  # fournisseur jamais utilisé (clé absente)
            noms = list(dict.fromkeys(list(f.get("quotas_jour") or {}) + list(faits)))
            modeles = []
            for m in noms:
                v = faits.get(m, {})
                utilises = v.get("ok", 0) + v.get("sature", 0) + v.get("erreur", 0)
                q = self.quota(nom, m)
                if q == 0:
                    continue  # modèle non proposé gratuitement
                epuise = self.est_epuise(nom, m)
                modeles.append({"modele": m, "ok": v.get("ok", 0), "sature": v.get("sature", 0),
                                "refus": v.get("refus", 0), "erreur": v.get("erreur", 0), "utilises": utilises,
                                "quota": q, "epuise": epuise, "jetons": v.get("entree", 0) + v.get("sortie", 0)})
            global_ = f.get("quota_jour_total")
            solde = self.soldes.get(nom) if (self.soldes.get(nom) or {}).get("jour") == jour else None
            fournisseurs.append({"nom": nom, "jour": jour, "fuseau": f.get("fuseau_quota", "UTC"), "modeles": modeles,
                                 "quota_total": (solde or {}).get("limite") or global_ or sum(m["quota"] or 0 for m in modeles) or None,
                                 "utilises_total": (solde or {}).get("utilises") if solde else sum(m["utilises"] for m in modeles)})
        historique = []
        for j in sorted(self.jours)[-14:]:
            v = self.jours[j].values()
            historique.append({"jour": j, "ok": sum(x.get("ok", 0) for x in v), "sature": sum(x.get("sature", 0) for x in v),
                               "refus": sum(x.get("refus", 0) for x in v), "erreur": sum(x.get("erreur", 0) for x in v)})
        return {"genere_le": stockage.iso(stockage.maintenant()), "fournisseurs": fournisseurs, "historique": historique}
