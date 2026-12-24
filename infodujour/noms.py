"""Contrôle des noms propres écrits par l'IA (« Jean-Louise Mélenchon » pour « Jean-Luc Mélenchon »).

Chaque nom composé (prénom et nom, organisation) est comparé à ceux des articles collectés :
- présent dans les articles : rien à faire ;
- absent, mais presque identique à un nom des articles : corrigé automatiquement ;
- absent et sans équivalent : laissé tel quel et signalé au relecteur, car l'IA a pu ajouter un prénom exact.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from difflib import SequenceMatcher

from .texte import normaliser_mots

log = logging.getLogger(__name__)

_MOT = r"[A-ZÀ-ÖØ-Þ][\wÀ-ÿ]*(?:[-‑][\wÀ-ÿ]+)*"
_LIEN = r"(?:de|du|des|la|le|van|von|der|ben|bin|al|el|da|dos|di)"
_NOM = re.compile(rf"\b{_MOT}(?:\s+(?:{_LIEN}\s+)?{_MOT})+")
_MOTS = re.compile(r"[^\W\d_]+(?:[-‑][^\W\d_]+)*")
SEUIL_PRENOM, SEUIL_NOM = 0.68, 0.88


def _cle(texte: str) -> str:
    return re.sub(r"\s+", " ", normaliser_mots(texte).replace("‑", "-").replace("’", "'")).strip()


def _proche(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


class Noms:
    def __init__(self, articles):
        """« articles » : tous les articles collectés (titre et chapô), dans toutes les langues."""
        self.graphies: dict[str, Counter] = {}      # nom normalisé -> graphies rencontrées
        self.par_mot: dict[str, set[str]] = {}      # premier ou dernier mot -> noms normalisés
        minuscules, majuscules = Counter(), Counter()
        textes = [a["titre"] + ". " + a["chapo"] for a in articles]
        for t in textes:
            for m in _MOTS.findall(t):
                (majuscules if m[0].isupper() else minuscules)[m.lower()] += 1
        # un mot surtout écrit en minuscules n'est pas un nom propre (« Selon », « Ministre »)
        self.communs = {m for m, n in minuscules.items() if n >= max(2, majuscules[m] * .5)}
        for t in textes:
            for nom in self._noms(t):
                cle = _cle(nom)
                self.graphies.setdefault(cle, Counter())[nom] += 1
                mots = cle.split()
                for m in {mots[0], mots[-1]}:
                    self.par_mot.setdefault(m, set()).add(cle)

    def _noms(self, texte: str) -> list[str]:
        """Suites de noms propres, sans les mots courants placés au début ou à la fin."""
        sortie = []
        for brut in _NOM.findall(re.sub(r"\s+", " ", texte)):
            mots = brut.split()
            while mots and (mots[0].lower() in self.communs or len(mots[0]) < 2):
                mots.pop(0)
            while mots and (mots[-1].lower() in self.communs or len(mots[-1]) < 2):
                mots.pop()
            if len(mots) >= 2 and not any(m.lower() in self.communs and not re.fullmatch(_LIEN, m, re.I) for m in mots):
                sortie.append(" ".join(mots))
        return sortie

    def _equivalent(self, cle: str, corpus: str) -> str | None:
        """Nom des articles presque identique, dont le nom de famille figure dans les sources du sujet."""
        mots = cle.split()
        meilleur, score_max = None, 0.0
        for autre in self.par_mot.get(mots[-1], set()) | self.par_mot.get(mots[0], set()):
            am = autre.split()
            if autre == cle or len(am) != len(mots) or am[-1] not in corpus:
                continue
            ecarts = [k for k in range(len(mots)) if mots[k] != am[k]]
            if len(ecarts) != 1:
                continue
            k, dernier = ecarts[0], ecarts[0] == len(mots) - 1
            p = _proche(mots[k], am[k])
            if p < (SEUIL_NOM if dernier else SEUIL_PRENOM) or (dernier and len(mots[k]) < 5):
                continue
            # le nom doit être bien établi : cité dans les sources du sujet, ou plusieurs fois ailleurs
            n = sum(self.graphies[autre].values())
            if autre not in corpus and n < 3:
                continue
            score = p + (.5 if autre in corpus else 0) + min(n, 20) / 100
            if score > score_max:
                meilleur, score_max = autre, score
        return meilleur

    @staticmethod
    def corpus(sujets: list[dict]) -> str:
        """Tout ce que l'IA avait sous les yeux : articles, fiches, résumé de la veille, définitions."""
        t = []
        for s in sujets:
            t += [x["titre"] + " " + (x.get("extrait") or "") + " " + x["chapo"] for x in s["sources"]]
            t += [(s.get("precedent") or {}).get(c, "") for c in ("titre", "resume")]
            t += [n["terme"] + " " + n["texte"] for n in s.get("notions") or [] if isinstance(n, dict)]
        return _cle(" ".join(t))

    def corriger(self, texte: str, corpus: str, inconnus: set[str] | None = None, corrections: list[str] | None = None) -> str:
        inconnus = set() if inconnus is None else inconnus
        corrections = [] if corrections is None else corrections
        for nom in dict.fromkeys(self._noms(texte or "")):
            cle = _cle(nom)
            if cle in corpus or cle in self.graphies:
                continue
            mots = nom.split()
            # « Le Premier ministre X Y » : la fin de la suite suffit si elle est connue
            if any(_cle(" ".join(mots[k:])) in self.graphies or _cle(" ".join(mots[:-k])) in self.graphies for k in range(1, len(mots) - 1)):
                continue
            # « Selon Jean-Louise Mélenchon » : le nom peut être précédé d'un mot en majuscule
            for k in range(len(mots) - 1):
                bon = self._equivalent(_cle(" ".join(mots[k:])), corpus)
                if bon:
                    nom = " ".join(mots[k:])
                    break
            if bon:
                graphie = self.graphies[bon].most_common(1)[0][0]
                texte = re.sub(rf"(?<!\w){re.escape(nom)}(?!\w)", lambda _: graphie, texte)
                corrections.append(f"{nom} -> {graphie}")
            else:
                inconnus.add(nom)
        return texte

    def verifier(self, sujet: dict) -> list[str]:
        """Corrige les textes d'un sujet rédigé par l'IA. Renvoie les corrections faites."""
        corpus = self.corpus([sujet])
        inconnus: set[str] = set()
        corrections: list[str] = []

        def c(t: str) -> str:
            return self.corriger(t, corpus, inconnus, corrections)

        for champ in ("titre", "resume", "evolution"):
            if sujet.get(champ):
                sujet[champ] = c(sujet[champ])
        for p in sujet.get("developpement") or []:
            p["titre"], p["texte"] = c(p["titre"]), c(p["texte"])
        for p in sujet.get("points_de_vue") or []:
            p["position"], p["synthese"] = c(p["position"]), c(p["synthese"])
        for r in sujet.get("reperes") or []:
            r["valeur"], r["libelle"] = c(r["valeur"]), c(r["libelle"])
        if sujet.get("inconnues"):
            sujet["inconnues"] = [c(x) for x in sujet["inconnues"]]
        sujet["_noms_absents"] = sorted(inconnus)
        if corrections:
            log.info("Noms corrigés (%s) : %s", sujet["titre"][:60], " ; ".join(dict.fromkeys(corrections)))
        return corrections


def verifier_sujets(sujets: list[dict], noms: Noms) -> dict:
    corrections = sum(len(noms.verifier(s)) for s in sujets if s.get("statut_ia") == "ia")
    absents = [n for s in sujets for n in s.get("_noms_absents") or []]
    log.info("Noms propres : %s corrections, %s noms absents des articles%s", corrections, len(absents),
             (" : " + ", ".join(absents[:15])) if absents else "")
    return {"noms_corriges": corrections, "noms_absents": len(absents)}
