"""Construction, rédaction, publication et rattrapage d'une édition."""
from __future__ import annotations

import copy
import logging
import re
import time
from collections import Counter
from datetime import timedelta

from . import encyclo, extraction, recoupements, stockage, suivi
from .classement import (construire_sujets, fenetre_articles, infos_source, selectionner, sources_du_sujet)
from .config import BORD, ORIENTATIONS, LIBELLES_ORIENTATION, reglages, rubriques, sources
from .ia import CHAMPS_IA, MOTIFS, VERSION_CONSIGNE, Redacteur
from .noms import Noms, verifier_sujets
from .regroupement import diviser, marquer_reprises, proches, regrouper
from .temps import _hhmm, heure_paris
from .vecteurs import vectoriser

log = logging.getLogger(__name__)
TRAVAIL = "travail/edition.json"
_REFS = re.compile(r"\s*\[\s*S\d+(?:\s*[,;]\s*S\d+)*\s*\]")


# =================================================================== 1. regroupement et classement
def moment_du_jour(maintenant=None) -> str:
    return "matin" if heure_paris(maintenant).hour < 12 else "soir"


def _format(mode: str, moment: str, date: str) -> tuple[int | None, int | None]:
    """L'édition du matin est plus courte, sauf si l'édition de la veille au soir a manqué."""
    if moment != "matin" or mode not in ("edition", "preparation"):
        return None, None
    veille = (stockage.date_iso(date) - timedelta(days=1)).isoformat()
    if mode == "edition" and not stockage.chemin(f"public/editions/{veille}.json").exists():
        return None, None
    cfg = reglages()["planning"].get("matin", {}) or {}
    return cfg.get("taille_top", 5), cfg.get("sujets_par_rubrique", 3)


def _echantillon(s: dict, titres: dict, n: int = 6) -> list[str]:
    pas = max(1, len(s["article_ids"]) // n)
    return [f"{titres[i][0][:130]} ({titres[i][1]})" for i in s["article_ids"][::pas][:n]]


def _titres(articles: list[dict]) -> dict:
    return {a["id"]: (a["titre"], infos_source(a["source"])["nom"]) for a in articles}


def _qualifier(sujets: list[dict], articles: list[dict], redacteur, deja: list[dict], tous: bool = False) -> int:
    """Demande à l'IA le périmètre et la rubrique des sujets les plus importants, en réutilisant les
    réponses déjà obtenues dans la journée. Renvoie le nombre de sujets qualifiés."""
    cfg = reglages()["classement"]
    titres = _titres(articles)
    candidats = [s for s in sorted(sujets, key=lambda s: -s["score"]) if "tri" not in s
                 and (tous or (s["nb_medias"] >= 2 and not s["opinion_seule"]))][: cfg.get("tri_ia_max", 150)]
    a_demander = []
    for s in candidats:
        ids = set(s["article_ids"])
        connu = max(deja, key=lambda d: _jaccard(ids, d["ids"]), default=None)
        if connu and _jaccard(ids, connu["ids"]) >= 0.6:
            s["tri"] = connu["tri"]
        else:
            a_demander.append(s)
    if a_demander and redacteur is not None:
        # les groupes voisins sont présentés ensemble : l'IA repère mieux les doublons
        a_demander.sort(key=lambda s: (s["perimetre"], s["rubrique"], -s["score"]))
        groupes = [_echantillon(s, titres) for s in a_demander]
        for s, r in zip(a_demander, redacteur.trier(groupes, [r.id for r in rubriques()])):
            if r:
                s["tri"] = {c: r[c] for c in ("perimetre", "rubrique", "melange")}
                deja.append({"ids": set(s["article_ids"]), "tri": s["tri"], "v": 2, "le": stockage.iso(stockage.maintenant())})
    for s in candidats:
        if "tri" in s:
            s["perimetre"] = s["tri"]["perimetre"] if not s.get("etranger") else "international"
            s["rubrique"] = s["tri"]["rubrique"] or s["rubrique"]
            s["melange"] = s["tri"]["melange"]
    return sum(1 for s in candidats if "tri" in s)


def _affiner(articles: list[dict], vecteurs, moteur: str, groupes: list[list[int]], sujets: list[dict], redacteur,
             choisir=selectionner) -> list[dict]:
    """Classement par IA (France ou international, rubrique), division des groupes fourre-tout, puis vérification des
    sujets retenus : chacun est qualifié et ne fait pas double emploi. Sans IA, le classement par mots-clés est conservé."""
    limite = stockage.iso(stockage.maintenant() - timedelta(hours=36))
    deja = [{**d, "ids": set(d["ids"])} for d in stockage.lire_json("tri.json", []) if d["le"] >= limite and d.get("v") == 2]
    position = {a["id"]: k for k, a in enumerate(articles)}
    _qualifier(sujets, articles, redacteur, deja)

    # 1. groupes fourre-tout : redécoupés avec un seuil plus exigeant
    resultat, divisions = [], 0
    for g, s in zip(groupes, sujets):
        morceaux = diviser(g, vecteurs, moteur) if s.get("melange") else [g]
        divisions += len(morceaux) > 1
        resultat += morceaux
    if divisions:
        sujets = construire_sujets(articles, resultat)
        _qualifier(sujets, articles, redacteur, deja)

    # 2. sujets retenus : tous qualifiés, sans doublon
    maxi, fusions = reglages()["regroupement"].get("distance_fusion", 0.6) if moteur == "fastembed" else 0.95, 0
    titres = _titres(articles)

    def retenus_qualifies() -> list[dict]:
        for _ in range(3):  # qualifier un sujet peut changer la sélection : on recommence jusqu'à stabilité
            par_id = {s["id"]: s for s in sujets}
            retenus = [par_id[i] for i in choisir(sujets)["priorite"]]
            nouveaux = [s for s in retenus if "tri" not in s]
            if not nouveaux or redacteur is None or not _qualifier(nouveaux, articles, redacteur, deja, tous=True):
                break
        return retenus

    retenus = retenus_qualifies()
    if redacteur is not None:
        paires = redacteur.doublons([_echantillon(s, titres, 4) for s in retenus])
        absorbes: dict[str, str] = {}
        for a, b in paires:
            garde, double = sorted((retenus[a], retenus[b]), key=lambda s: -s["score"])
            if garde["id"] in absorbes or double["id"] in absorbes or double["id"] in absorbes.values():
                continue
            if proches(*[[position[i] for i in s["article_ids"]] for s in (garde, double)], vecteurs, maxi):
                absorbes[double["id"]] = garde["id"]
        log.info("Doublons signalés : %s, fusionnés : %s", len(paires), len(absorbes))
        if absorbes:
            fusions = len(absorbes)
            groupes_finaux = {s["id"]: [position[i] for i in s["article_ids"]] for s in sujets}
            for double, garde in absorbes.items():
                groupes_finaux[garde] += groupes_finaux.pop(double)
            sujets = construire_sujets(articles, list(groupes_finaux.values()))
            _qualifier(sujets, articles, redacteur, deja)
            retenus_qualifies()
    stockage.ecrire_json("tri.json", [{**d, "ids": sorted(d["ids"])} for d in deja][-900:], compact=True)
    log.info("Classement IA : %s sujets qualifiés, %s groupes divisés, %s doublons fusionnés",
             sum(1 for s in sujets if "tri" in s), divisions, fusions)
    return sujets


def regrouper_et_classer(mode: str = "edition", declenchement: str = "planifie", moment: str | None = None) -> dict:
    debut = time.time()
    depart = stockage.iso(stockage.maintenant())
    articles = sorted(fenetre_articles(stockage.charger_articles()), key=lambda a: a["publie_le"])
    log.info("%s articles dans la fenêtre", len(articles))
    vecteurs, moteur = vectoriser(articles) if articles else (None, "aucun")
    groupes = regrouper(vecteurs, moteur) if articles else []
    for g in groupes:
        marquer_reprises([articles[i] for i in g])
    sujets = construire_sujets(articles, groupes)
    date = heure_paris().date().isoformat()
    moment = moment or moment_du_jour()
    tailles = _format(mode, moment, date)
    if sujets and reglages()["ia"].get("actif", True):
        redacteur = Redacteur(echeance=debut + 5 * 60)
        try:
            sujets = _affiner(articles, vecteurs, moteur, groupes, sujets, redacteur if redacteur.fournisseurs else None,
                              choisir=lambda l: selectionner(l, *tailles))
        except Exception as exc:  # le classement par IA est une amélioration : jamais bloquant
            log.warning("Classement IA ignoré : %s", exc)
        redacteur.terminer()
    selection = selectionner(sujets, *tailles)
    reserves = recoupements.reserves(sujets, selection)
    par_article = {a["id"]: a for a in articles}
    par_sujet = {s["id"]: s for s in sujets}
    cfg = reglages()["classement"]
    tops = set(selection["tops"]["france"] + selection["tops"]["international"])
    retenus = {}
    for sid in selection["priorite"] + [s["id"] for s in reserves]:
        s = par_sujet[sid]
        s["sources"] = sources_du_sujet(s, par_article, cfg.get("sources_tops", 12) if sid in tops else cfg.get("sources_affichees", 8))
        s["source_unique"] = s["nb_medias"] == 1
        for c in ("tri", "melange", "etranger"):
            s.pop(c, None)
        retenus[sid] = s
    suivi.rattacher(list(retenus.values()), date)
    travail = {
        "mode": mode, "moment": moment, "declenchement": declenchement, "date": date, "debut": depart,
        "moteur": moteur, "nb_articles": len(articles), "nb_sujets": len(sujets),
        "medias_actifs": len({a["source"] for a in articles}),
        "repartition_articles": dict(Counter(infos_source(a["source"])["orientation"] for a in articles)),
        "selection": selection, "sujets": {i: retenus[i] for i in selection["priorite"]},
        "reserves": {s["id"]: retenus[s["id"]] for s in reserves},  # prêts à remplacer un doublon
    }
    stockage.ecrire_json(TRAVAIL, travail, compact=True)
    log.info("Regroupement : %s sujets, %s retenus (%s s, moteur %s)", len(sujets), len(selection["priorite"]),
             round(time.time() - debut), moteur)
    return travail


# =================================================================== 2. rédaction
def _jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _appliquer_cache(sujet: dict, c: dict) -> None:
    for cle in CHAMPS_IA:
        if c.get(cle) is not None:
            sujet[cle] = c[cle]
        elif cle not in ("titre", "resume", "sources"):
            sujet.pop(cle, None)
    sujet["statut_ia"], sujet["motif_ia"] = "ia", ""
    sujet["reutilise"] = True


def _reutiliser(sujet: dict, cache: list[dict], niveau: str = "rubriques") -> bool:
    """Réutilisation stricte : le sujet n'a presque pas changé depuis le résumé mis en cache.
    Un sujet monté dans les Tops n'est pas repris d'une version courte : il mérite la version complète."""
    cfg = reglages()["ia"]
    ids = set(sujet["article_ids"])
    for c in reversed(cache):
        anciens = set(c["article_ids"])
        if niveau == "tops" and c.get("niveau", "tops") != "tops" or c.get("developpement") is None:
            continue
        if niveau == "tops" and c.get("consigne", 1) != VERSION_CONSIGNE:
            continue
        # tolérance proportionnelle : 3 nouveaux articles pour un petit sujet, 15 % pour un très gros
        nouveaux_max = max(cfg.get("reutilisation_nouveaux_max", 3), round(0.15 * len(ids)))
        if _jaccard(ids, anciens) >= cfg.get("reutilisation_jaccard", 0.7) and len(ids - anciens) <= nouveaux_max:
            _appliquer_cache(sujet, c)
            return True
    return False


def _reutiliser_approche(sujet: dict, cache: list[dict]) -> bool:
    """Solution de repli quand l'IA est saturée : on reprend le résumé préparé plus tôt dans la journée
    pour ce même sujet (la majorité de ses articles d'alors y figurent encore), plutôt qu'un résumé
    sans IA. Le résumé est daté pour que le lecteur sache qu'il a pu évoluer depuis."""
    cfg = reglages()["ia"]
    ids = set(sujet["article_ids"])
    meilleur, score = None, 0.0
    for c in cache:
        anciens = set(c["article_ids"])
        if not anciens:
            continue
        couverture = len(ids & anciens) / len(anciens)
        j = _jaccard(ids, anciens)
        if couverture >= cfg.get("repli_couverture_min", 0.5) and j >= cfg.get("repli_jaccard_min", 0.25) and j > score:
            meilleur, score = c, j
    if not meilleur:
        return False
    _appliquer_cache(sujet, meilleur)
    sujet["resume_le"] = meilleur.get("cree_le", "")
    return True


def _memoriser_cache(sujets: list[dict], ids_tops=()) -> None:
    cache = stockage.lire_json("cache_resumes.json", [])
    limite = stockage.iso(stockage.maintenant() - timedelta(hours=30))
    cache = [c for c in cache if c["cree_le"] >= limite]
    def cle(ids, niveau):
        return frozenset(ids), niveau

    a_ranger = [(s, "tops" if s["id"] in ids_tops else "rubriques") for s in sujets
                if s.get("statut_ia") == "ia" and not s.get("reutilise")]
    nouvelles = {cle(s["article_ids"], n) for s, n in a_ranger}
    cache = [c for c in cache if cle(c["article_ids"], c.get("niveau", "tops")) not in nouvelles]  # version plus récente
    for s, niveau in a_ranger:
        entree = {k: s.get(k) for k in CHAMPS_IA} | {"article_ids": s["article_ids"], "niveau": niveau, "consigne": VERSION_CONSIGNE,
                                                     "cree_le": stockage.iso(stockage.maintenant())}
        entree["sources"] = [{k: v for k, v in x.items() if k != "extrait"} for x in s["sources"]]
        cache.append(entree)
    stockage.ecrire_json("cache_resumes.json", cache[-400:], compact=True)


def _documenter(sujets: list[dict], echeance: float) -> None:
    """Ajoute aux extraits le texte des articles en accès libre dont l'éditeur accepte la lecture."""
    from .config import sources_par_id
    from .lecture import Lecteur

    lecteur = Lecteur()
    vises = [x for s in sujets for x in s["sources"]
             if getattr(sources_par_id().get(x["source_id"]), "texte", False) and not x["opinion"]]
    lecteur.lire(vises, echeance)
    for x in vises:
        if x["url"] in lecteur.textes:
            x["extrait"] = lecteur.textes[x["url"]]
    if vises:
        log.info("Lecture d'articles libres : %s", lecteur.bilan)


def _retrouver_extraits(sujets: list[dict]) -> None:
    """Un sujet repris du cache n'a plus les textes longs de ses sources : on les relit dans les articles collectés,
    pour que le relecteur juge sur les mêmes extraits que le rédacteur."""
    textes = {a["url"]: a["chapo"] for a in stockage.charger_articles().values()}
    for s in sujets:
        for x in s["sources"]:
            if not x.get("extrait") and textes.get(x["url"]):
                x["extrait"] = textes[x["url"]]


def rediger() -> dict:
    travail = stockage.lire_json(TRAVAIL)
    if not travail:
        raise SystemExit("Aucun regroupement à rédiger")
    cfg = reglages()
    budget = cfg["planning"].get("budget_edition_min", 20) * 60
    debut = stockage.depuis_iso(travail["debut"]).timestamp()
    redacteur = Redacteur(echeance=debut + budget)
    sujets = travail["sujets"]
    sel = travail["selection"]
    ids_tops = sel["tops"]["france"] + sel["tops"]["international"]
    # la préparation rédige toute la future édition (Tops et rubriques), sans publier : les passages du
    # matin et du midi profitent d'une IA peu chargée, l'édition du soir n'a plus qu'à compléter
    ordre = sel["priorite"]
    cache = stockage.lire_json("cache_resumes.json", [])
    a_rediger = {"tops": [], "rubriques": []}
    reutilises = 0
    for sid in ordre:
        s = sujets[sid]
        niveau = "tops" if sid in ids_tops else "rubriques"
        if _reutiliser(s, cache, niveau):
            reutilises += 1
        else:
            a_rediger[niveau].append(s)
    try:
        _documenter(a_rediger["tops"] + a_rediger["rubriques"], time.time() + 60)
    except Exception as exc:  # enrichissement facultatif
        log.warning("Lecture des articles ignorée : %s", exc)
    try:
        encyclo.documenter(a_rediger["tops"], redacteur)
    except Exception as exc:  # enrichissement facultatif
        log.warning("Rappels de contexte ignorés : %s", exc)
    restants = redacteur.rediger(a_rediger["tops"], "tops")
    encyclo.retirer_inutilisees(a_rediger["tops"])
    _memoriser_cache([sujets[i] for i in ordre], ids_tops)
    restants += redacteur.rediger(a_rediger["rubriques"], "rubriques")
    restants = _seconde_passe(redacteur, restants, ids_tops)
    # sujets qui se répètent une fois rédigés : fusionnés ou recentrés, avant la relecture
    avant = copy.deepcopy((sujets, sel))
    doublons = {}
    try:
        doublons = recoupements.verifier(travail, redacteur, cache)
    except Exception as exc:  # amélioration facultative : on revient à l'état précédent
        log.warning("Seconde vérification des doublons ignorée : %s", exc)
        travail["sujets"], travail["selection"] = avant
    sujets, sel = travail["sujets"], travail["selection"]
    ordre, ids_tops = sel["priorite"], sel["tops"]["france"] + sel["tops"]["international"]
    restants = [sujets[s["id"]] for s in restants if s["id"] in sujets]
    # noms propres comparés à ceux des articles, avant la relecture (qui vérifie ceux qui restent inconnus)
    noms = _noms_des_articles()
    controle_noms = verifier_sujets([sujets[i] for i in ordre], noms) if noms else {}
    # relecture des Tops nouvellement rédigés par un second modèle, s'il reste du temps
    relus = 0
    if cfg["ia"].get("relecture", True) and redacteur.fournisseurs and redacteur._temps_restant() > 150:
        neufs = [s for s in (sujets[i] for i in ids_tops) if s.get("statut_ia") == "ia"
                 and (s.get("relecture") or {}).get("statut") in (None, "reserve") and s.get("developpement") is not None]
        _retrouver_extraits(neufs)
        marge = redacteur.echeance
        redacteur.echeance = marge - 90  # on garde du temps pour l'essentiel
        relus = redacteur.relire(neufs)
        for s in neufs:
            if s.get("relecture"):  # la version relue remplace celle du cache
                s.pop("reutilise", None)
        redacteur.echeance = marge
        encyclo.retirer_inutilisees(neufs)  # une correction peut ne plus citer une fiche
        if noms:
            controle_noms["noms_corriges"] += verifier_sujets(neufs, noms)["noms_corriges"]
    try:
        encyclo.completer([sujets[i] for i in ordre if sujets[i].get("statut_ia") == "ia"])
    except Exception as exc:  # enrichissement facultatif
        log.warning("Définitions ignorées : %s", exc)
    for i in ordre:  # seules des définitions vérifiées sont conservées
        sujets[i]["notions"] = [n for n in sujets[i].get("notions") or [] if isinstance(n, dict)]
    _memoriser_cache([sujets[i] for i in ordre], ids_tops)
    if travail["mode"] != "preparation":
        repris = [s for s in restants if _reutiliser_approche(s, cache)]
        reutilises += len(repris)
        restants = [s for s in restants if s not in repris]
    for s in restants:
        extraction.remplir_sans_ia(s, s.pop("_motif", redacteur.motif_absence()))
    if travail["mode"] != "preparation":
        travail["essentiel"] = {p: _essentiel(redacteur, [sujets[i] for i in sel["tops"][p][:5]])
                                for p in ("france", "international")}
        if noms:
            for p, ess in travail["essentiel"].items():
                corpus = noms.corpus([sujets[i] for i in sel["tops"][p][:5]])
                ess["points"] = [noms.corriger(x, corpus) for x in ess["points"]]
        if travail.get("moment") == "soir" and heure_paris().weekday() == 6 and redacteur.fournisseurs:
            from . import semaine

            try:
                semaine.generer(redacteur)
            except Exception as exc:  # contenu bonus : jamais bloquant
                log.warning("Récapitulatif de la semaine ignoré : %s", exc)
    travail["ia_bilan"] = {**redacteur.bilan, "reutilises": reutilises, "relus": relus, **doublons, **controle_noms,
                           "rediges": sum(1 for i in ordre if sujets[i].get("statut_ia") == "ia")}
    redacteur.terminer()
    stockage.ecrire_json(TRAVAIL, travail, compact=True)
    stockage.journaliser({"etape": f"redaction-{travail['mode']}", **travail["ia_bilan"],
                          "sans_ia": len(restants)})
    return travail


def _noms_des_articles() -> Noms | None:
    try:
        return Noms(stockage.charger_articles().values())
    except Exception as exc:  # contrôle facultatif : jamais bloquant
        log.warning("Contrôle des noms ignoré : %s", exc)
        return None


def _seconde_passe(redacteur, restants: list[dict], ids_tops) -> list[dict]:
    """Les modèles gratuits sont souvent saturés quelques minutes : si des sujets ont échoué pour cette
    raison et qu'il reste du temps, on attend une minute et on retente une fois."""
    a_retenter = [s for s in restants if s.get("_motif") == MOTIFS["indisponible"]]
    if not a_retenter or not redacteur.echeance or redacteur.echeance - time.time() < 240:
        return restants
    log.info("Seconde passe sur %s sujets après une pause d'une minute", len(a_retenter))
    time.sleep(60)
    for f in redacteur.fournisseurs:
        f.epuise = f.epuise and bool(f.modeles_refuses)  # une saturation passagère ne doit pas écarter le fournisseur
    autres = [s for s in restants if s not in a_retenter]
    for s in a_retenter:
        s.pop("_motif", None)
    encore = redacteur.rediger([s for s in a_retenter if s["id"] in ids_tops], "tops")
    encore += redacteur.rediger([s for s in a_retenter if s["id"] not in ids_tops], "rubriques")
    return autres + encore


def _essentiel(redacteur, tops: list[dict]) -> dict:
    """« L'essentiel » d'un périmètre : une phrase par sujet du Top 5 (IA), à défaut les titres.
    « ids » relie chaque phrase à son sujet."""
    points = None
    if redacteur is not None and tops and all(s.get("statut_ia") == "ia" for s in tops):
        points = redacteur.essentiel(tops)
    ids = [s["id"] for s in tops]
    if points:
        return {"points": points, "ids": ids, "statut_ia": "ia"}
    return {"points": [s.get("titre", "") for s in tops], "ids": ids, "statut_ia": "sans_ia"}


# =================================================================== 3. publication
def _rattrapage_possible() -> bool:
    p = reglages()["planning"]
    if not p.get("rattrapage_auto", True):
        return False
    h, m = _hhmm(p.get("rattrapage_fin", "22:00"))
    maintenant = heure_paris()
    return maintenant < maintenant.replace(hour=h, minute=m, second=0, microsecond=0)


_MOTIFS_RATTRAPABLES = {MOTIFS["quota"], MOTIFS["indisponible"], MOTIFS["delai"]}


def _statut_edition(sujets: list[dict]) -> tuple[str, int, int]:
    total = len(sujets)
    ia = sum(1 for s in sujets if s.get("statut_ia") == "ia")
    statut = "complet" if ia == total else ("aucun" if ia == 0 else "partiel")
    return statut, ia, total


def _public(s: dict) -> dict:
    garde = {k: v for k, v in s.items() if not k.startswith("_") and k not in ("article_ids", "debat_probable", "absorbe", "angle")}
    garde["sources"] = [{k: v for k, v in x.items() if k != "extrait"} for x in s["sources"]]
    if s.get("precedent"):
        garde["precedent"] = {"date": s["precedent"]["date"], "titre": s["precedent"]["titre"]}
    return garde


def _stats_pluralisme(edition: dict) -> dict:
    liens = Counter()
    for s in edition["sujets"].values():
        for src in s["sources"]:
            if not src.get("encyclopedie"):
                liens[src["orientation"]] += 1
    total = sum(liens.values()) or 1
    bords = Counter()
    for o, n in liens.items():
        bords[BORD.get(o, "centre")] += n
    sujets = list(edition["sujets"].values())
    cfg = reglages()["pluralisme"]
    alertes = [f"{LIBELLES_ORIENTATION[o]} : {round(100 * n / total)} % des liens affichés"
               for o, n in liens.items() if n / total > cfg.get("alerte_part_max", 0.35) and o not in ("non-partisan",)]
    for b in ("gauche", "droite"):
        if bords[b] / total < cfg.get("alerte_part_min", 0.10):
            alertes.append(f"Sensibilités de {b} : seulement {round(100 * bords[b] / total)} % des liens affichés")
    return {
        "date": edition["date"], "liens": dict(liens), "bords": dict(bords), "total_liens": total,
        "diversite_moyenne": round(sum(s["diversite"] for s in sujets) / max(len(sujets), 1), 3),
        "part_couverture_partielle": round(sum(1 for s in sujets if len(s["bords"]) == 1) / max(len(sujets), 1), 3),
        "part_points_de_vue": round(sum(1 for s in sujets if s.get("points_de_vue") or (s.get("controverse") and s.get("par_bord"))) / max(len(sujets), 1), 3),
        "alertes": alertes,
    }


def publier() -> dict:
    travail = stockage.lire_json(TRAVAIL)
    if not travail or travail["mode"] == "preparation":
        log.info("Rien à publier (préparation)")
        return {}
    if not travail["sujets"]:
        log.warning("Aucun sujet (flux injoignables ?) : l'édition précédente est conservée")
        stockage.journaliser({"etape": "publication", "annulee": "aucun sujet"})
        return {}
    rattrapable = _rattrapage_possible()
    for s in travail["sujets"].values():
        if s.get("statut_ia") != "ia" and rattrapable and s.get("motif_ia") in _MOTIFS_RATTRAPABLES:
            s["statut_ia"] = "en_attente"
    statut, ia, total = _statut_edition(list(travail["sujets"].values()))
    maintenant = stockage.maintenant()
    edition = {
        "version": 1,
        "id": heure_paris(maintenant).strftime("%Y-%m-%dT%H%M"),
        "date": travail["date"],
        "moment": travail.get("moment", "soir"),
        "fichier": nom_fichier(travail["date"], travail.get("moment", "soir")),
        "genere_le": stockage.iso(maintenant),
        "declenchement": travail["declenchement"],
        "statut_ia": statut,
        "couverture_ia": {"ia": ia, "total": total},
        "essentiel": travail.get("essentiel"),
        "tops": travail["selection"]["tops"],
        "rubriques": travail["selection"]["rubriques"],
        "angles_morts": travail["selection"]["angles_morts"],
        "sujets": {sid: _public(s) for sid, s in travail["sujets"].items()},
        "stats": {"articles": travail["nb_articles"], "sujets_detectes": travail["nb_sujets"],
                  "medias_actifs": travail["medias_actifs"], "moteur": travail["moteur"],
                  "repartition_articles": travail["repartition_articles"], "ia": travail.get("ia_bilan", {})},
    }
    edition["pluralisme"] = _stats_pluralisme(edition)
    _ecrire_edition(edition)
    suivi.memoriser(list(travail["sujets"].values()), travail["date"], edition["fichier"])
    _ecrire_sources()
    stockage.journaliser({"etape": "publication", "edition": edition["id"], "statut_ia": statut,
                          "ia": ia, "total": total})
    return edition


def nom_fichier(date: str, moment: str) -> str:
    return date if moment == "soir" else f"{date}-matin"


def _ecrire_edition(edition: dict) -> None:
    fichier = edition.get("fichier") or edition["date"]
    stockage.ecrire_json("public/edition.json", edition, compact=True)
    stockage.ecrire_json(f"public/editions/{fichier}.json", edition, compact=True)
    index = [e for e in stockage.lire_json("public/index.json", []) if e.get("fichier", e["date"]) != fichier]
    index.append({"date": edition["date"], "moment": edition.get("moment", "soir"), "fichier": fichier, "id": edition["id"],
                  "genere_le": edition["genere_le"], "statut_ia": edition["statut_ia"],
                  "couverture_ia": edition["couverture_ia"], "audio": edition.get("audio")})
    jours = reglages().get("archives_jours", 365)
    limite = (heure_paris() - timedelta(days=jours)).date().isoformat()
    for e in index:
        if e["date"] < limite:
            stockage.chemin(f"public/editions/{e.get('fichier', e['date'])}.json").unlink(missing_ok=True)
    index = sorted([e for e in index if e["date"] >= limite], key=lambda e: (e["date"], e.get("moment", "soir") == "soir"), reverse=True)
    stockage.ecrire_json("public/index.json", index)
    _ecrire_recherche(edition, fichier, {e.get("fichier", e["date"]) for e in index})
    if edition.get("moment", "soir") == "soir":
        plur = [p for p in stockage.lire_json("public/pluralisme.json", []) if p["date"] != edition["date"]]
        plur.append(edition["pluralisme"])
        plur = sorted(plur, key=lambda p: p["date"])[-30:]
        stockage.ecrire_json("public/pluralisme.json", plur)


def _ecrire_recherche(edition: dict, fichier: str, gardes: set[str]) -> None:
    """Index des titres de toutes les éditions, pour la recherche dans les archives."""
    def lignes(e: dict) -> list[list]:
        return [[sid, s["titre"], s.get("rubrique", "")] for sid, s in e["sujets"].items()]

    recherche = stockage.lire_json("public/recherche.json", {}) or {}
    for f in gardes:  # première fois : on indexe les éditions déjà archivées
        if f not in recherche and f != fichier:
            ancienne = stockage.lire_json(f"public/editions/{f}.json")
            if ancienne:
                recherche[f] = lignes(ancienne)
    recherche[fichier] = lignes(edition)
    stockage.ecrire_json("public/recherche.json", {f: recherche[f] for f in sorted(recherche, reverse=True) if f in gardes}, compact=True)


def _ecrire_sources() -> None:
    flux = stockage.lire_json("flux.json", {})
    seuil = reglages()["collecte"].get("alerte_echecs_consecutifs", 3)
    catalogue = []
    for s in sources():
        e = flux.get(s.id, {})
        catalogue.append({"id": s.id, "nom": s.nom, "pays": s.pays, "region": s.region, "nature": s.nature,
                          "orientation": s.orientation, "orientation_libelle": LIBELLES_ORIENTATION[s.orientation],
                          "payant": s.payant, "actif": s.actif, "flux": s.flux,
                          "dernier_succes": e.get("dernier_succes"), "echecs": e.get("echecs", 0),
                          "erreur": e.get("erreur"), "alerte": e.get("echecs", 0) >= seuil})
    articles = fenetre_articles(stockage.charger_articles())
    repartition = Counter(infos_source(a["source"])["orientation"] for a in articles)
    stockage.ecrire_json("public/sources.json", {
        "genere_le": stockage.iso(stockage.maintenant()),
        "orientations": [{"id": o, "libelle": LIBELLES_ORIENTATION[o]} for o in ORIENTATIONS],
        "rubriques": [{"id": r.id, "nom": r.nom} for r in rubriques()],
        "catalogue": catalogue,
        "repartition_articles": {o: repartition.get(o, 0) for o in ORIENTATIONS},
        "journal": stockage.lire_json("journal.json", [])[:30],
    })


# =================================================================== 4. rattrapage
def rattraper(force: bool = False) -> bool:
    """Relance l'IA sur les sujets de l'édition du jour restés sans IA. Renvoie True si l'édition a changé."""
    edition = stockage.lire_json("public/edition.json")
    if not edition or edition["date"] != heure_paris().date().isoformat():
        log.info("Pas d'édition du jour à compléter")
        return False
    # après l'heure limite, c'est le dernier essai : les sujets non rattrapés passent « Sans IA »
    dernier_passage = not force and not _rattrapage_possible()
    cibles = [s for s in edition["sujets"].values() if s.get("statut_ia") in ("en_attente", "sans_ia")
              and (force or s.get("motif_ia") in _MOTIFS_RATTRAPABLES)]
    if not cibles:
        return False
    ordre = {sid: k for k, sid in enumerate(edition["tops"]["france"] + edition["tops"]["international"]
                                            + [i for r in edition["rubriques"] for i in r["sujets"]]
                                            + edition["angles_morts"])}
    cibles.sort(key=lambda s: ordre.get(s["id"], 999))
    ids_tops = set(edition["tops"]["france"] + edition["tops"]["international"])
    redacteur = Redacteur(echeance=time.time() + 12 * 60)
    restants = redacteur.rediger([s for s in cibles if s["id"] in ids_tops], "tops")
    restants += redacteur.rediger([s for s in cibles if s["id"] not in ids_tops], "rubriques")
    restants = _seconde_passe(redacteur, restants, ids_tops)
    if dernier_passage:  # dernier essai de la soirée : plutôt un résumé IA de l'après-midi qu'aucun
        cache = stockage.lire_json("cache_resumes.json", [])
        restants = [s for s in restants if not _reutiliser_approche(s, cache)]
    noms = _noms_des_articles()
    if noms:
        verifier_sujets(cibles, noms)
    try:
        encyclo.completer([s for s in cibles if s.get("statut_ia") == "ia"])
    except Exception as exc:  # enrichissement facultatif
        log.warning("Définitions ignorées : %s", exc)
    for s in cibles:
        s["notions"] = [n for n in s.get("notions") or [] if isinstance(n, dict)]
    for s in restants:
        motif = s.pop("_motif", redacteur.motif_absence())
        s["motif_ia"] = motif
        s["statut_ia"] = "sans_ia" if (dernier_passage or motif not in _MOTIFS_RATTRAPABLES) else "en_attente"
    rattrapes = len(cibles) - len(restants)
    ess = edition.get("essentiel") or {}
    if "france" not in ess:  # ancien format (un seul paragraphe) : on le remplace
        ess = {}
    for p in ("france", "international"):
        tops = [edition["sujets"][i] for i in edition["tops"][p][:5]]
        if (ess.get(p) or {}).get("statut_ia") != "ia" and all(s.get("statut_ia") == "ia" for s in tops):
            ess[p] = _essentiel(redacteur, tops)
        elif p not in ess:
            ess[p] = _essentiel(None, tops)
    edition["essentiel"] = ess
    statut, ia, total = _statut_edition(list(edition["sujets"].values()))
    edition["statut_ia"], edition["couverture_ia"] = statut, {"ia": ia, "total": total}
    if rattrapes:
        edition["rattrape_le"] = stockage.iso(stockage.maintenant())
    redacteur.terminer()
    _ecrire_edition(edition)
    stockage.journaliser({"etape": "rattrapage", "rattrapes": rattrapes, "restants": len(restants), **redacteur.bilan})
    log.info("Rattrapage : %s sujets complétés, %s restants", rattrapes, len(restants))
    return True


def sans_references(texte: str) -> str:
    return _REFS.sub("", texte or "").strip()
