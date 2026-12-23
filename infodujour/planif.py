"""Décide, à chaque déclenchement du workflow, quelles étapes exécuter.

Les déclenchements peuvent venir de GitHub (planification interne, souvent en retard ou perdue), d'un service
de planification extérieur (mode « auto ») ou du bouton Rafraîchir. Le raisonnement se fait donc en heure de
Paris et d'après ce qui a déjà été fait, jamais d'après l'heure exacte du déclenchement :
- une édition due et pas encore parue est produite au premier passage venu, jusqu'à minuit pour celle du soir ;
- deux passages trop rapprochés ne refont pas le même travail.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta

from . import stockage
from .config import reglages
from .temps import _hhmm, heure_paris


def _minutes(hhmm: str) -> int:
    h, m = _hhmm(hhmm)
    return h * 60 + m


def _dernier(journal: list[dict], etapes: tuple[str, ...], maintenant: datetime) -> float:
    """Minutes écoulées depuis la dernière étape de ce type (infini si aucune)."""
    for e in journal:
        if e.get("etape") in etapes:
            return (maintenant - stockage.depuis_iso(e["le"])).total_seconds() / 60
    return float("inf")


def edition_parue(edition: dict, maintenant: datetime, depuis: str) -> bool:
    """Une édition est-elle parue aujourd'hui depuis cette heure ? (un rafraîchissement manuel de
    l'après-midi ne remplace pas l'édition du soir)"""
    if not edition.get("genere_le"):
        return False
    parue = heure_paris(stockage.depuis_iso(edition["genere_le"]))
    return parue.date() == maintenant.date() and parue.hour * 60 + parue.minute >= _minutes(depuis)


def decider(evenement: str, mode_demande: str = "", forcer: bool = False,
            maintenant: datetime | None = None) -> dict:
    p = reglages()["planning"]
    now = heure_paris(maintenant)
    minute = now.hour * 60 + now.minute
    edition = stockage.lire_json("public/edition.json") or {}
    d = {"collecte": False, "regroupement": False, "mode": "", "moment": "", "declenchement": "planifie",
         "publication": False, "rattrapage": False, "message": ""}

    if evenement == "workflow_dispatch" and mode_demande != "auto":
        mode = mode_demande or "edition"
        if mode == "edition":
            if edition and not forcer:
                ecart = stockage.maintenant() - stockage.depuis_iso(edition["genere_le"])
                mini = p.get("delai_min_rafraichissement_min", 30)
                if ecart < timedelta(minutes=mini):
                    d["message"] = (f"Dernière édition il y a {int(ecart.total_seconds() // 60)} min : "
                                    f"attendre {mini} min entre deux rafraîchissements (ou cocher « forcer »).")
                    return d
            d.update(collecte=True, regroupement=True, mode="edition", declenchement="manuel", publication=True)
        elif mode == "rattrapage":
            d.update(rattrapage=True, message="Rattrapage demandé")
        elif mode == "collecte":
            d.update(collecte=True)
        elif mode == "preparation":
            d.update(collecte=True, regroupement=True, mode="preparation")
        return d

    # ------------------------------------------------------------ déclenchement planifié
    journal = stockage.lire_json("journal.json", []) or []
    soir = p.get("edition", "18:00")
    matin = p.get("matin", {}) or {}

    if minute >= _minutes(soir) and not edition_parue(edition, now, soir):
        retard = minute - _minutes(soir)
        d.update(collecte=True, regroupement=True, mode="edition", moment="soir", publication=True,
                 message=f"Édition du soir en retard de {retard} min" if retard > 45 else "")
        return d
    if matin.get("actif") and _minutes(matin["heure"]) <= minute < _minutes(matin.get("limite", "11:00")) \
            and not edition_parue(edition, now, "00:01"):
        d.update(collecte=True, regroupement=True, mode="edition", moment="matin", publication=True)
        return d

    if _dernier(journal, ("collecte", "rattrapage"), now) < p.get("delai_min_passages_min", 25):
        d["message"] = "Passage trop proche du précédent : rien à faire"
        return d
    if _minutes(p.get("collecte_debut", "06:00")) <= minute <= _minutes(p.get("collecte_fin", "22:00")):
        d["collecte"] = True

    prep = p.get("preparation", {}) or {}
    creneaux = [(prep.get("debut", "11:00"), soir)]
    if matin.get("actif"):
        creneaux.append((p.get("collecte_debut", "06:00"), matin["heure"]))
    if any(_minutes(a) <= minute < _minutes(b) for a, b in creneaux) \
            and _dernier(journal, ("redaction-preparation", "redaction-edition"), now) >= prep.get("intervalle_min", 50):
        d.update(collecte=True, regroupement=True, mode="preparation",
                 moment="matin" if minute < _minutes("11:00") else "soir")
        return d

    limite = _minutes(p.get("rattrapage_fin", "22:00")) + 30
    if (p.get("rattrapage_auto", True) and edition.get("date") == now.date().isoformat() and minute < limite
            and edition.get("statut_ia") != "complet"
            and any(s.get("statut_ia") == "en_attente" for s in edition.get("sujets", {}).values())):
        d["rattrapage"] = True
    return d


def ecrire_sorties(d: dict) -> None:
    sortie = os.environ.get("GITHUB_OUTPUT")
    lignes = [f"{k}={str(v).lower() if isinstance(v, bool) else v}" for k, v in d.items()]
    if sortie:
        with open(sortie, "a", encoding="utf-8") as f:
            f.write("\n".join(lignes) + "\n")
    resume = os.environ.get("GITHUB_STEP_SUMMARY")
    if resume:
        with open(resume, "a", encoding="utf-8") as f:
            f.write("### Planification\n\n" + "\n".join(f"- {l}" for l in lignes) + "\n")
    print("\n".join(lignes))
