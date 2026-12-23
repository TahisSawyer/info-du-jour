"""« La semaine » : récapitulatif publié le dimanche avec l'édition du soir.

Les sujets les plus suivis de la semaine sont repérés grâce au suivi d'un jour à l'autre, puis l'IA rédige
pour chacun une synthèse à partir des résumés déjà publiés (jamais d'information nouvelle).
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta

from . import stockage
from .ia import _REFS, _terme_connote, corpus_nombres, nombres_absents
from .temps import heure_paris

log = logging.getLogger(__name__)

CONSIGNE = """Tu es rédacteur dans une agence de presse. Pour chaque sujet de la semaine, tu reçois les résumés publiés
jour après jour. Rédige en français, de façon strictement factuelle et neutre, sans rien ajouter à ces textes :
- "titre" : factuel, 12 mots au plus ;
- "synthese" : 4 à 6 phrases qui racontent l'évolution du sujet dans l'ordre, du début à la situation la plus récente,
  avec les dates ; toute opinion ou affirmation contestée est attribuée à son auteur ;
- "situation" : une phrase sur l'état du dossier en fin de semaine.
Réponds uniquement avec un objet JSON contenant tous les identifiants :
{"T1": {"titre": "...", "synthese": "...", "situation": "..."}, "T2": {...}}"""


def _numero(d: date) -> str:
    a, s, _ = d.isocalendar()
    return f"{a}-S{s:02d}"


def _editions(fin: date) -> list[tuple[str, dict]]:
    sortie = []
    for k in range(6, -1, -1):
        jour = (fin - timedelta(days=k)).isoformat()
        e = stockage.lire_json(f"public/editions/{jour}.json")
        if e:
            sortie.append((jour, e))
    return sortie


def choisir(editions: list[tuple[str, dict]], n_par_perimetre: int = 5) -> list[dict]:
    """Regroupe les sujets par « piste » et garde les plus présents dans les Tops de la semaine."""
    pistes: dict[str, dict] = {}
    for jour, e in editions:
        for perimetre in ("france", "international"):
            for rang, sid in enumerate(e["tops"].get(perimetre, []), 1):
                s = e["sujets"].get(sid)
                if not s:
                    continue
                p = pistes.setdefault(s.get("piste") or sid, {"jours": {}, "points": 0.0, "perimetre": perimetre})
                if jour not in p["jours"]:
                    p["jours"][jour] = {"fichier": jour, "id": sid, "titre": s["titre"], "resume": re.sub(r"\s*" + _REFS.pattern, "", s["resume"]).strip(),
                                        "nb_medias": s["nb_medias"]}
                    p["points"] += 11 - min(rang, 10) + s["nb_medias"] / 5
                    p["perimetre"] = perimetre
    choisis = []
    for perimetre in ("france", "international"):
        l = sorted((p for p in pistes.values() if p["perimetre"] == perimetre), key=lambda p: -p["points"])
        choisis += l[:n_par_perimetre]
    return choisis


def generer(redacteur, fin: date | None = None) -> dict | None:
    fin = fin or heure_paris().date()
    editions = _editions(fin)
    if len(editions) < 3:
        log.info("Semaine : pas assez d'éditions (%s)", len(editions))
        return None
    choisis = choisir(editions)
    if not choisis:
        return None
    textes: dict[int, dict] = {}
    for debut in range(0, len(choisis), 3):
        lot = {f"T{k + 1}": [{"jour": j, "titre": x["titre"], "resume": x["resume"]} for j, x in sorted(p["jours"].items())]
               for k, p in enumerate(choisis[debut: debut + 3], debut)}
        reponse, _ = redacteur._identifiants("tops", CONSIGNE, json.dumps(lot, ensure_ascii=False), "T")
        for cle, r in reponse.items():
            if re.fullmatch(r"T\d+", cle) and r.get("titre") and len(str(r.get("synthese", ""))) > 80:
                textes[int(cle[1:]) - 1] = r
    sujets = []
    for k, p in enumerate(choisis):
        jours = [dict(date=j, **{c: x[c] for c in ("fichier", "id", "titre")}) for j, x in sorted(p["jours"].items())]
        dernier = p["jours"][max(p["jours"])]
        r = textes.get(k)
        corpus = corpus_nombres({"sources": [{"titre": x["titre"], "chapo": x["resume"], "publie_le": j} for j, x in p["jours"].items()]})
        texte = " ".join([str(r.get(c, "")) for c in ("titre", "synthese", "situation")]) if r else ""
        if r and not _terme_connote(texte) and not nombres_absents(texte, corpus):
            sujets.append({"perimetre": p["perimetre"], "titre": r["titre"].strip().rstrip("."), "synthese": r["synthese"].strip(),
                           "situation": str(r.get("situation", "")).strip(), "statut_ia": "ia", "jours": jours})
        else:
            sujets.append({"perimetre": p["perimetre"], "titre": dernier["titre"], "synthese": dernier["resume"],
                           "situation": "", "statut_ia": "sans_ia", "jours": jours})
    semaine = {"id": _numero(fin), "debut": editions[0][0], "fin": editions[-1][0], "nb_editions": len(editions),
               "genere_le": stockage.iso(stockage.maintenant()), "sujets": sujets}
    stockage.ecrire_json(f"public/semaines/{semaine['id']}.json", semaine, compact=True)
    index = [x for x in stockage.lire_json("public/semaines/index.json", []) if x["id"] != semaine["id"]]
    index.insert(0, {c: semaine[c] for c in ("id", "debut", "fin")})
    stockage.ecrire_json("public/semaines/index.json", sorted(index, key=lambda x: x["id"], reverse=True)[:60])
    stockage.journaliser({"etape": "semaine", "id": semaine["id"], "sujets": len(sujets),
                          "ia": sum(1 for s in sujets if s["statut_ia"] == "ia")})
    return semaine
