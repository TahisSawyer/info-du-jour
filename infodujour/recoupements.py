"""Seconde vérification des doublons, une fois les sujets rédigés.

Le premier contrôle (classement) ne voit que des titres d'articles : deux sujets peuvent sembler distincts, puis se répéter
une fois rédigés. Ici, l'IA compare les titres et résumés de l'édition entière et signale deux cas :
- « meme » : même événement. Les deux sujets sont fusionnés et la place libérée revient au sujet suivant ;
- « recoupe » : chacun a son information propre, mais l'un reprend le fait principal de l'autre. Il est recentré.
Aucun sujet n'est perdu si l'IA échoue : l'ancienne version est alors conservée.
"""
from __future__ import annotations

import copy
import logging
import re
import time

from . import encyclo, stockage
from .classement import construire_sujets, est_angle_mort, sources_du_sujet
from .config import reglages
from .regroupement import marquer_reprises
from .texte import normaliser_mots

log = logging.getLogger(__name__)

COUVERTURE = ("nb_medias", "couverture_effective", "orientations", "bords", "diversite", "fraicheur", "reprise_ext",
              "debat", "opinion_seule", "depeches", "premier", "dernier")
MAX_PAR_TOUR = 4     # au-delà, l'IA confond sans doute « même thème » et « même événement »
RECOUVREMENT = 0.6   # part des articles d'un sujet déjà absorbés par un autre lors d'un passage précédent


def _mots(s: dict) -> set[str]:
    return {m for m in re.findall(r"[a-z0-9]+", normaliser_mots(s["titre"] + " " + s["resume"])) if len(m) > 4}


def reserves(sujets: list[dict], selection: dict, par_rubrique: int = 2) -> list[dict]:
    """Sujets suivants de chaque rubrique, prêts à prendre la place d'un doublon. Seulement des sujets vérifiés par l'IA."""
    pris, sortie = set(selection["priorite"]), []
    candidats = sorted((s for s in sujets if s["id"] not in pris and "tri" in s and not s.get("melange")
                        and not s["opinion_seule"] and s["nb_medias"] >= 2), key=lambda s: -s["score"])
    for r in selection["rubriques"]:
        sortie += [s for s in candidats if s["rubrique"] == r["id"]][:par_rubrique]
    return sortie


class Recoupements:
    def __init__(self, travail: dict, redacteur, cache: list[dict]):
        self.sujets, self.sel = travail["sujets"], travail["selection"]
        self.reserves: dict[str, dict] = travail.get("reserves") or {}
        self.redacteur, self.cache = redacteur, cache
        self.articles = stockage.charger_articles()
        self.bilan = {"fusions": 0, "recentres": 0}

    # ------------------------------------------------------------- édition
    @property
    def tops(self) -> set[str]:
        return set(self.sel["tops"]["france"] + self.sel["tops"]["international"])

    def _listes(self) -> list[list[str]]:
        return [self.sel["tops"]["france"], self.sel["tops"]["international"], *(r["sujets"] for r in self.sel["rubriques"]),
                self.sel["angles_morts"]]

    def _ranger(self) -> None:
        self.sel["priorite"] = list(dict.fromkeys(i for l in self._listes() for i in l))
        for p in ("france", "international"):
            for rang, i in enumerate(self.sel["tops"][p], 1):
                self.sujets[i]["rang"] = rang

    # ------------------------------------------------------------- fusion
    def _couverture(self, s: dict) -> list[dict]:
        """Recalcule la couverture (médias, sensibilités) d'un sujet avec les articles qu'il a absorbés."""
        ids = list(dict.fromkeys(s["article_ids"] + (s.get("absorbe") or [])))
        arts = [dict(self.articles[i]) for i in ids if i in self.articles]
        if arts:
            marquer_reprises(arts)
            neuf = construire_sujets(arts, [list(range(len(arts)))])[0]
            s.update({c: neuf[c] for c in COUVERTURE})
            s["source_unique"] = neuf["nb_medias"] == 1
            # couvert désormais par plusieurs sensibilités : ce n'est plus un angle mort
            if s["id"] in self.sel["angles_morts"] and self._place(s["id"])[0] and not est_angle_mort(s):
                self.sel["angles_morts"].remove(s["id"])
                s.pop("angle_mort", None)
        return arts

    def _fusionner(self, garde: dict, double: dict) -> dict | None:
        """« double » disparaît au profit de « garde ». Renvoie l'état de secours si une nouvelle rédaction est nécessaire."""
        deja = set(garde.get("absorbe") or [])
        connu = len(deja & set(double["article_ids"])) >= RECOUVREMENT * len(double["article_ids"])
        secours = None
        if not connu:
            secours = copy.deepcopy(garde)
            vus = {x["url"] for x in secours["sources"]}
            for x in [x for x in double["sources"] if not x.get("encyclopedie") and x["url"] not in vus][:4]:
                secours["sources"].append({**x, "cle": f"S{1 + max(int(y['cle'][1:]) for y in secours['sources'])}"})
        garde["absorbe"] = sorted(deja | set(double["article_ids"]))
        arts = self._couverture(garde)
        if secours is not None:
            for c in ("absorbe", "source_unique", *COUVERTURE):
                secours[c] = garde[c]
            cfg = reglages()["classement"]
            fiches = [x for x in garde["sources"] if x.get("encyclopedie")]
            par_id = {a["id"]: a for a in arts}
            maxi = cfg.get("sources_tops", 12) if garde["id"] in self.tops else cfg.get("sources_affichees", 8)
            garde["sources"] = sources_du_sujet({**garde, "article_ids": list(par_id)}, par_id, maxi)
            garde["sources"] += [{**f, "cle": f"S{len(garde['sources']) + k}", "extrait": f["chapo"]} for k, f in enumerate(fiches, 1)]
        for l in self._listes():
            if double["id"] in l:
                l.remove(double["id"])
        self.sujets.pop(double["id"], None)
        self.bilan["fusions"] += 1
        log.info("Doublon : « %s » fusionné dans « %s »", double["titre"][:70], garde["titre"][:70])
        return secours

    def _remplacer(self, place: str, rubrique: str) -> dict[str, tuple[str, dict]]:
        """Comble la place libérée. Dans un Top : le meilleur sujet des rubriques y monte, puis la réserve prend sa place."""
        a_rediger: dict[str, tuple[str, dict]] = {}
        if place in ("france", "international"):
            mini = reglages()["classement"].get("medias_min_top", 2)
            candidats = [self.sujets[i] for r in self.sel["rubriques"] for i in r["sujets"]]
            candidats = [s for s in candidats if s["perimetre"] == place and s["nb_medias"] >= mini and s.get("statut_ia") == "ia"]
            if not candidats:
                return {}
            s = max(candidats, key=lambda s: s["score"])
            for r in self.sel["rubriques"]:
                if s["id"] in r["sujets"]:
                    r["sujets"].remove(s["id"])
                    rubrique = r["id"]
            self.sel["tops"][place].append(s["id"])
            a_rediger[s["id"]] = ("promu", copy.deepcopy(s))
            if set(s["article_ids"]) <= set(self.articles) and not s.get("absorbe"):
                arts = [dict(self.articles[i]) for i in s["article_ids"]]
                marquer_reprises(arts)
                s["sources"] = sources_du_sujet(s, {a["id"]: a for a in arts}, reglages()["classement"].get("sources_tops", 12))
        suivant = next((s for s in self.reserves.values() if s["rubrique"] == rubrique), None)
        if suivant:
            self.reserves.pop(suivant["id"])
            self.sujets[suivant["id"]] = suivant
            next(r for r in self.sel["rubriques"] if r["id"] == rubrique)["sujets"].append(suivant["id"])
            a_rediger[suivant["id"]] = ("reserve", {})
        return a_rediger

    def _place(self, sid: str) -> tuple[str, str]:
        for p in ("france", "international"):
            if sid in self.sel["tops"][p]:
                return p, ""
        return next((("rubrique", r["id"]) for r in self.sel["rubriques"] if sid in r["sujets"]), ("", ""))

    # ------------------------------------------------------------- un tour
    def tour(self) -> int:
        a_rediger: dict[str, tuple[str, dict]] = {}   # identifiant -> (raison, état de secours)
        angles: dict[str, list[str]] = {}

        def fusion(garde: dict, double: dict) -> None:
            place, rubrique = self._place(double["id"])
            a_rediger.pop(double["id"], None)
            angles.pop(double["id"], None)
            secours = self._fusionner(garde, double)
            if secours is not None and garde["id"] not in a_rediger:
                a_rediger[garde["id"]] = ("fusion", secours)
            if place:
                a_rediger.update(self._remplacer(place, rubrique))

        # fusions déjà faites lors d'un passage précédent : appliquées sans nouvel appel
        for i in list(self.sel["priorite"]):
            garde = self.sujets.get(i)
            if not garde or not garde.get("absorbe"):
                continue
            self._couverture(garde)
            absorbes = set(garde["absorbe"])
            for j in list(self.sel["priorite"]):
                double = self.sujets.get(j)
                if double and j != i and len(absorbes & set(double["article_ids"])) >= RECOUVREMENT * len(double["article_ids"]):
                    fusion(garde, double)
        self._ranger()

        presents = [self.sujets[i] for i in self.sel["priorite"] if self.sujets[i].get("statut_ia") == "ia"]
        paires = self.redacteur.recoupements(presents)
        fusions = recentres = 0
        for a, b, nature, propre in paires:
            premier, second = presents[a], presents[b]
            if premier["id"] not in self.sujets or second["id"] not in self.sujets or len(_mots(premier) & _mots(second)) < 3:
                continue
            if nature == "meme" and fusions < MAX_PAR_TOUR:
                garde, double = (premier, second) if a < b else (second, premier)  # le mieux classé est conservé
                if garde["id"] not in angles:
                    fusion(garde, double)
                    fusions += 1
            elif nature == "recoupe" and recentres < MAX_PAR_TOUR and propre and not second.get("angle") \
                    and second["id"] not in a_rediger and second["id"] not in angles:
                a_rediger[second["id"]] = ("angle", copy.deepcopy(second))
                second["angle"] = f"Le sujet « {premier['titre']} » est traité ailleurs dans l'édition. Information propre à celui-ci : {propre}"
                angles[second["id"]] = ["le titre et le résumé répètent un autre sujet de l'édition ; respecte « angle »"]
                recentres += 1
                log.info("Recoupement : « %s » recentré (%s)", second["titre"][:70], propre[:120])
        self._ranger()
        self._rediger(a_rediger, angles)
        log.info("Seconde vérification des doublons : %s paires signalées, %s fusions, %s recentrages", len(paires), fusions, recentres)
        return len(a_rediger)

    def _rediger(self, a_rediger: dict[str, tuple[str, dict]], angles: dict[str, list[str]]) -> None:
        from .edition import _documenter, _reutiliser

        attente: dict[str, list[dict]] = {"tops": [], "rubriques": []}
        for sid, (raison, _) in a_rediger.items():
            s, niveau = self.sujets[sid], "tops" if sid in self.tops else "rubriques"
            if raison in ("promu", "reserve") and _reutiliser(s, self.cache, niveau):
                continue
            attente[niveau].append(s)
        tous = attente["tops"] + attente["rubriques"]
        if not tous:
            return
        try:
            _documenter(tous, time.time() + 20)
            encyclo.documenter([s for s in attente["tops"] if a_rediger[s["id"]][0] == "promu"], self.redacteur)
        except Exception as exc:  # enrichissement facultatif
            log.warning("Enrichissement ignoré : %s", exc)
        echecs = [s["id"] for niveau, l in attente.items() for s in self.redacteur.rediger(l, niveau, corrections=dict(angles))]
        for s in tous:
            raison, secours = a_rediger[s["id"]]
            if s["id"] not in echecs:
                s.pop("reutilise", None)
                s.pop("_motif", None)
                self.bilan["recentres"] += raison == "angle"
            elif raison == "reserve":  # une rubrique à quatre sujets vaut mieux qu'un sujet non rédigé
                for l in self._listes():
                    if s["id"] in l:
                        l.remove(s["id"])
                self.sujets.pop(s["id"])
            else:
                s.clear()
                s.update(secours)
                if raison == "promu":  # version courte : à ne pas mettre en cache comme sujet de Top
                    s["reutilise"] = True
                else:
                    s.pop("reutilise", None)
        encyclo.retirer_inutilisees([s for s in tous if s["id"] in self.sujets])
        self._ranger()


def verifier(travail: dict, redacteur, cache: list[dict]) -> dict:
    """Au plus deux tours : le second contrôle les sujets arrivés en remplacement."""
    r = Recoupements(travail, redacteur, cache)
    for _ in range(2):
        if not redacteur.fournisseurs or redacteur._temps_restant() < 300 or not r.tour():
            break
    return r.bilan
