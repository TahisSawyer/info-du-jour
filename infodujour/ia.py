"""Rédaction par IA avec charte de neutralité, contrôles automatiques et relecture par un second modèle.

- Les sujets sont envoyés par petits lots ; chacun reçoit un résumé, un développement en parties, des repères
  chiffrés, les points de vue en présence et ce qui reste incertain.
- Chaque réponse est validée sujet par sujet (sources citées, chiffres présents dans les extraits, vocabulaire) ;
  un sujet refusé est redemandé seul avec ses défauts. Au second refus, il passe en mode sans IA.
- Modèle saturé ou quota atteint : le modèle suivant prend le relais aussitôt, puis le fournisseur suivant,
  puis le mode sans IA. Chaque appel est enregistré dans le compteur d'IA.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from .compteur import Compteur, jour_quota, lire_quota_refus
from .config import reglages, termes_connotes
from .texte import contient_terme, hors_guillemets, normaliser_mots, phrases

log = logging.getLogger(__name__)

MOTIFS = {
    "quota": "Quota d'IA atteint",
    "indisponible": "Service d'IA indisponible",
    "non_conforme": "Résumé IA non conforme",
    "delai": "Délai de traitement dépassé",
    "desactivee": "IA désactivée",
    "sans_cle": "Aucune clé d'IA configurée",
}

CONSIGNE = """Tu es rédacteur dans une agence de presse. Tu rédiges en français des synthèses strictement
factuelles et neutres, à partir des seuls extraits d'articles fournis.

Règles de fond :
1. N'utilise que les faits présents dans les extraits. Aucune connaissance extérieure, aucune supposition,
   aucun pronostic, aucun chiffre qui ne figure pas dans les extraits. Traduis en français les extraits étrangers.
2. Attribue toute affirmation contestée ou toute opinion à son auteur (« selon le gouvernement »,
   « d'après l'opposition », « estime X »). Un fait rapporté par une seule source est attribué à cette source
   (« selon Le Figaro ») et n'est jamais présenté comme établi.
3. Pas d'adjectifs évaluatifs ni de vocabulaire connoté. Les termes propres à un camp sont cités
   entre guillemets.
4. Chaque phrase du résumé et du développement se termine par les sources qui l'étayent entre crochets : [S1, S4].
5. Les extraits marqués « tribune » sont des opinions : ne les utilise jamais pour les faits, seulement pour
   les points de vue. Une « reprise de dépêche » n'est pas une confirmation indépendante.
6. Si un extrait ne parle pas du même événement que les autres, ignore-le.
7. Les extraits de type « encyclopédie » servent uniquement au contexte (qui est qui, rappel historique, fonctionnement
   d'une institution), avec leur référence. Ils peuvent être dépassés : ne les utilise jamais pour les faits du jour.
   Quand "rappels" liste de tels extraits, la partie « Le contexte » contient une à trois phrases qui en tirent ce qui aide
   le lecteur à comprendre le sujet et que les articles ne disent pas ; ignore l'extrait s'il est sans rapport.

8. Un sujet qui porte "angle" le respecte strictement : titre, résumé et développement portent sur l'information propre
   indiquée. Le fait déjà traité ailleurs n'apparaît pas dans le titre et n'est rappelé qu'en une demi-phrase, si c'est utile.

Règles de forme, pour chaque sujet :
- "titre" : factuel et précis (qui, quoi), 12 mots au plus, sans point d'exclamation ni question.
- "resume" : 3 à 4 phrases, l'essentiel pour qui ne lira que cela.
- "developpement" : ce qui permet de vraiment comprendre le sujet, en parties titrées. Choisis parmi « Les faits »,
  « Le contexte », « Les réactions », « Les chiffres et les enjeux », « Les suites attendues », ou un titre plus précis.
  Longueur visée si "niveau" vaut "complet" : 3 à 4 parties, 250 à 400 mots au total ; si "niveau" vaut "developpe" :
  2 à 3 parties, 120 à 220 mots. Donne les noms, fonctions, lieux, dates, chiffres et déclarations présents dans les
  extraits. Ne répète pas le résumé. Si les extraits sont maigres, écris moins : n'étire jamais et n'invente rien.
- "reperes" : 0 à 5 chiffres ou dates clés des extraits, chacun avec "valeur", "libelle" et "sources".
- "inconnues" : 0 à 3 points que les extraits signalent comme incertains, contestés ou à venir. Sinon liste vide.
- "notions" : 0 à 3 personnes, institutions ou termes cités dans les extraits qu'un lecteur peut vouloir découvrir,
  sous leur nom d'article Wikipédia en français (ex. « Cour des comptes (France) »). Sinon liste vide.
- "controverse" et "points_de_vue" : si des acteurs ou des sources divergent sur les faits, l'interprétation ou les
  conséquences, mets "controverse": true et une entrée par position (2 à 4), résumées équitablement en 1 à 3 phrases
  de longueur comparable, avec leurs sources. Nomme les positions de façon neutre. N'arbitre jamais.
  Un sujet marqué "debat_probable": true a de grandes chances d'être dans ce cas : cherche les positions en présence.
- "limites" : seulement si toutes les sources viennent d'une seule sensibilité ; sinon chaîne vide.
- "evolution" : si un "resume_precedent" est fourni, une ou deux phrases sur ce qui a changé depuis ; sinon vide.

Réponds uniquement avec un objet JSON contenant TOUS les sujets demandés, un objet par identifiant :
{"sujets": [
 {"id": "T1", "titre": "...", "resume": "... [S1, S2]",
  "developpement": [{"titre": "Les faits", "texte": "... [S1]. ... [S3]."}, {"titre": "Le contexte", "texte": "... [S2]."}],
  "reperes": [{"valeur": "75 000", "libelle": "manifestants selon les organisateurs", "sources": ["S1"]}],
  "inconnues": ["..."], "notions": ["..."], "controverse": true,
  "points_de_vue": [{"position": "...", "synthese": "...", "sources": ["S1"]}, {"position": "...", "synthese": "...", "sources": ["S2"]}],
  "limites": "", "evolution": ""},
 {"id": "T2", "titre": "...", ...}
]}"""

CONSIGNE_ESSENTIEL = """Tu es rédacteur dans une agence de presse. Pour chaque sujet fourni, dans l'ordre donné,
écris en français UNE phrase factuelle et neutre (20 à 35 mots) qui résume l'essentiel du sujet, sans adjectif
évaluatif ni opinion, sans rien ajouter aux textes fournis. Une opinion ou une affirmation contestée est attribuée
à son auteur. Réponds uniquement avec un objet JSON : {"points": ["phrase du sujet 1", "phrase du sujet 2", ...]}"""

CONSIGNE_TRI = """Tu es documentaliste dans une agence de presse. Chaque groupe ci-dessous réunit des titres d'articles
censés traiter d'un même événement. Pour chacun, indique :
- "p" : "F" si l'événement concerne d'abord la France (lieu, personnalités, institutions, entreprises, clubs ou
  société française), sinon "I" ;
- "r" : la rubrique la plus juste parmi RUBRIQUES (guerres, diplomatie et relations entre États : politique) ;
- "m" : true si les titres mélangent des événements sans rapport entre eux (« fourre-tout »), sinon false. Plusieurs
  angles, réactions ou étapes d'une même affaire ne sont pas un mélange.
Réponds uniquement avec un objet JSON contenant tous les identifiants : {"G1": {"p": "F", "r": "politique", "m": false}, "G2": {...}}"""

CONSIGNE_DOUBLONS = """Tu es documentaliste dans une agence de presse. Voici les sujets retenus pour une édition, chacun
avec quelques titres d'articles. Repère les sujets qui traitent du même événement ou de la même affaire et qui feraient
double emploi pour un lecteur. Deux sujets seulement proches par le thème ou le pays ne sont pas des doublons.
Réponds uniquement avec un objet JSON : {"paires": [["G2", "G9"], ...]} (liste vide s'il n'y en a pas)."""

CONSIGNE_RECOUPEMENTS = """Tu es rédacteur en chef dans une agence de presse. Voici les sujets rédigés pour une même édition, du
plus au moins important. Repère les paires qui se répètent pour le lecteur, et classe-les :
- "meme" : les deux sujets racontent le même événement ou la même affaire, un seul suffirait ;
- "recoupe" : "a" et "b" ont chacun leur propre information, mais "b" reprend dans son titre ou en tête de son résumé le fait
  qui est l'objet principal de "a". Résume alors dans "propre", en une phrase factuelle tirée du texte de "b", ce que "b"
  apporte et que "a" ne dit pas.
Ne signale jamais deux sujets seulement proches par le thème, le pays ou les personnes : deux informations différentes sur une
même guerre, une même élection ou une même entreprise sont deux sujets. En cas de doute, ne signale rien.
Réponds uniquement avec un objet JSON (liste vide s'il n'y a rien) :
{"paires": [{"type": "meme", "a": "G2", "b": "G9", "propre": ""}, {"type": "recoupe", "a": "G4", "b": "G7", "propre": "..."}]}"""

CONSIGNE_FICHES = """Tu es documentaliste dans une agence de presse. Pour chaque sujet d'actualité ci-dessous, donne le titre
exact de 1 à 3 articles de Wikipédia en français qui éclairent son contexte : affaire ou conflit en cours, loi, institution,
entreprise, personnalité peu connue du grand public. Choisis des articles précis, jamais un pays, une ville, une notion
générale ni une personnalité que tout le monde connaît. Liste vide si rien n'est utile.
Réponds uniquement avec un objet JSON contenant tous les identifiants : {"G1": ["Titre exact"], "G2": []}"""

CONSIGNE_RELECTURE = """Tu es relecteur dans une agence de presse, chargé de la fiabilité et de la neutralité. Pour chaque
sujet, compare la synthèse aux extraits des sources. Signale uniquement les problèmes réels et importants :
- "fait" : une affirmation, un chiffre ou un nom absent des extraits ou contredit par eux ;
- "neutralite" : une formulation qui prend parti, un jugement de valeur non attribué à son auteur ;
- "desequilibre" : un point de vue présenté nettement plus favorablement ou plus longuement que l'autre.
"noms_absents" liste les noms qu'un contrôle automatique n'a trouvés dans aucun article : vérifie-les en priorité (personne
inexistante, nom déformé). Un prénom exact ajouté à une personnalité connue n'est pas un problème.
Ne signale ni le style, ni une omission, ni une reformulation fidèle. En cas de doute, ne signale rien.
Réponds uniquement avec un objet JSON contenant tous les identifiants :
{"T1": {"problemes": []}, "T2": {"problemes": [{"type": "fait", "passage": "...", "explication": "..."}]}}"""


class PointDeVue(BaseModel):
    position: str = Field(min_length=2)
    synthese: str = Field(min_length=10)
    sources: list[str] = Field(default_factory=list)

    @field_validator("sources", mode="before")
    @classmethod
    def _eclater(cls, v):
        """Accepte « S1, S3 », ["S1, S3"] ou ["S1", "S3"]."""
        if isinstance(v, str):
            v = [v]
        cles = []
        for x in v or []:
            cles += [c.strip() for c in re.split(r"[,;\s]+", str(x)) if c.strip()]
        return cles


class Partie(BaseModel):
    titre: str = Field(min_length=2)
    texte: str = Field(min_length=20)


class Repere(BaseModel):
    valeur: str = Field(min_length=1)
    libelle: str = Field(min_length=3)
    sources: list[str] = Field(default_factory=list)

    @field_validator("valeur", mode="before")
    @classmethod
    def _texte(cls, v):
        return str(v)

    _eclater = field_validator("sources", mode="before")(PointDeVue._eclater.__func__)


class SortieSujet(BaseModel):
    id: str
    titre: str = Field(min_length=5)
    resume: str = Field(min_length=60)
    controverse: bool = False
    points_de_vue: list[PointDeVue] = Field(default_factory=list)
    limites: str = ""
    evolution: str = ""
    developpement: list[Partie] = Field(default_factory=list)
    reperes: list[Repere] = Field(default_factory=list)
    inconnues: list[str] = Field(default_factory=list)
    notions: list[str] = Field(default_factory=list)

    @field_validator("limites", "evolution", mode="before")
    @classmethod
    def _chaine(cls, v):
        return "" if v is None else str(v)

    @field_validator("inconnues", "notions", mode="before")
    @classmethod
    def _liste_textes(cls, v):
        if isinstance(v, str):
            v = [v]
        return [str(x).strip() for x in (v or []) if isinstance(x, (str, int, float)) and str(x).strip()]

    @field_validator("points_de_vue", "developpement", "reperes", mode="before")
    @classmethod
    def _tolerer(cls, v, info):
        """Un élément facultatif mal formé est ignoré : il ne doit pas faire refuser tout le sujet."""
        modele = {"points_de_vue": PointDeVue, "developpement": Partie, "reperes": Repere}[info.field_name]
        gardes = []
        for x in v if isinstance(v, list) else []:
            try:
                gardes.append(modele.model_validate(x))
            except ValidationError:
                continue
        return gardes


_REFS = re.compile(r"\[(\s*S\d+(?:\s*[,;]\s*S\d+)*\s*)\]")
_NOMBRE = re.compile(r"\d+(?:[ \u00a0\u202f.,]\d+)*")


# =================================================================== contrôles
def _cles_nombre(brut: str) -> set[str]:
    """Formes comparables d'un nombre : « 75 000 », « 75,000 » et « 75 mille » donnent tous « 75 »."""
    morceaux = re.split(r"[ \u00a0\u202f.,]", brut)
    return {(re.sub(r"\D", "", x).strip("0") or "0") for x in [brut] + morceaux if x}


def corpus_nombres(sujet: dict) -> set[str]:
    textes = [(sujet.get("precedent") or {}).get("resume") or ""]
    for s in sujet["sources"]:
        textes += [s.get("titre", ""), s.get("extrait") or s.get("chapo", ""), s.get("media", "")]
        jour = (s.get("publie_le") or "")[:10]
        if jour:
            a, m, j = jour.split("-")
            textes += [a, str(int(m)), str(int(j)), str(int(a) + 1), str(int(a) - 1)]
    cles: set[str] = set()
    for brut in _NOMBRE.findall(" \n ".join(textes)):
        cles |= _cles_nombre(brut)
    return cles


def nombres_absents(texte: str, corpus: set[str]) -> list[str]:
    """Nombres d'un texte (hors renvois et petits nombres) introuvables dans les extraits fournis à l'IA."""
    absents = []
    for brut in _NOMBRE.findall(_REFS.sub(" ", texte)):
        chiffres = re.sub(r"\D", "", brut)
        if len(chiffres) <= 1 or int(chiffres) <= 12:
            continue
        entier = chiffres.strip("0") or "0"
        parties = [x.strip("0") or "0" for x in re.split(r"[ \u00a0\u202f.,]", brut) if x]
        if entier not in corpus and not all(x in corpus for x in parties):
            absents.append(brut)
    return absents


def _terme_connote(texte: str) -> str | None:
    t = normaliser_mots(hors_guillemets(texte))
    return next((terme for terme in termes_connotes() if contient_terme(t, terme)), None)


def _bords(sujet: dict) -> set[str]:
    return {s["bord"] for s in sujet["sources"] if not s.get("encyclopedie")}


def valider(sortie: SortieSujet, sujet: dict) -> list[str]:
    """Contrôles automatiques de conformité. Renvoie la liste des défauts (vide si conforme)."""
    defauts = []
    cles = {s["cle"]: s for s in sujet["sources"]}
    if len(sortie.titre.split()) > 16:
        defauts.append("titre trop long (12 mots maximum)")
    morceaux = phrases(sortie.resume) or [sortie.resume]
    avec_ref = 0
    for p in morceaux:
        refs = _REFS.findall(p)
        if refs:
            avec_ref += 1
        for groupe in refs:
            for c in re.split(r"[,;]", groupe):
                if c.strip() not in cles:
                    defauts.append(f"source inexistante citée : {c.strip()}")
    if avec_ref < max(1, round(0.6 * len(morceaux))):
        defauts.append("chaque phrase du résumé doit citer ses sources entre crochets")
    if len(sortie.resume) > 1300:
        defauts.append("résumé trop long (4 phrases maximum)")
    if all("titre" in s for s in sujet["sources"]):
        absents = nombres_absents(sortie.titre + " " + sortie.resume, corpus_nombres(sujet))
        if absents:
            defauts.append("chiffre absent des extraits : " + ", ".join(absents[:3]))
    bords_presents = _bords(sujet)
    if sortie.controverse:
        if len(sortie.points_de_vue) < 2:
            defauts.append("controverse sans au moins deux points de vue")
        else:
            longueurs = [max(len(p.synthese.split()), 1) for p in sortie.points_de_vue]
            if max(longueurs) / min(longueurs) > 2.0:
                defauts.append("points de vue de longueurs trop inégales")
            bords_cites = set()
            for p in sortie.points_de_vue:
                if not p.sources:
                    defauts.append(f"point de vue « {p.position} » sans source")
                for c in p.sources:
                    if c.strip() not in cles:
                        defauts.append(f"source inexistante citée : {c}")
                    elif not cles[c.strip()].get("encyclopedie"):
                        bords_cites.add(cles[c.strip()]["bord"])
            # points de vue tous issus d'un même bord : accepté, mais les colonnes par bord seront ajoutées
            sujet["_completer_par_bord"] = len(bords_presents) >= 2 and len(bords_cites) < 2
    elif sujet.get("debat") and {"gauche", "droite"} <= bords_presents:
        # l'IA ne voit pas de controverse là où le lexique en suggère une : on accepte le résumé
        # et on affiche en plus « Comment chaque bord en parle » (double éclairage garanti)
        sujet["_completer_par_bord"] = True
    terme = _terme_connote(" ".join([sortie.titre, sortie.resume] + [p.synthese for p in sortie.points_de_vue]))
    if terme:
        defauts.append(f"terme connoté hors guillemets : « {terme} »")
    return defauts


def nettoyer_complements(sortie: SortieSujet, sujet: dict) -> dict:
    """Développement, repères, inconnues : chaque élément non conforme est retiré, sans refuser le sujet."""
    cles = {s["cle"] for s in sujet["sources"]}
    corpus = corpus_nombres(sujet)
    parties, retires = [], 0
    for partie in sortie.developpement[:5]:
        refs = {c.strip() for g in _REFS.findall(partie.texte) for c in re.split(r"[,;]", g)}
        if not refs or not refs <= cles or _terme_connote(partie.titre + " " + partie.texte) \
                or nombres_absents(partie.texte, corpus) or len(partie.texte) < 60:
            retires += 1
            continue
        parties.append({"titre": partie.titre.strip().rstrip(":. "), "texte": partie.texte.strip()})
    reperes = []
    for r in sortie.reperes[:5]:
        sources = [c for c in r.sources if c in cles]
        if not sources or nombres_absents(r.valeur + " " + r.libelle, corpus) or _terme_connote(r.libelle) or len(r.valeur) > 40:
            retires += 1
            continue
        reperes.append({"valeur": r.valeur.strip(), "libelle": r.libelle.strip().rstrip("."), "sources": sources})
    inconnues = [x for x in sortie.inconnues[:3] if 15 <= len(x) <= 300 and not _terme_connote(x)
                 and not nombres_absents(x, corpus)]
    return {"developpement": parties, "reperes": reperes, "inconnues": inconnues,
            "notions": [n for n in sortie.notions if 2 < len(n) < 90][:3], "_retires": retires}


# à augmenter quand la consigne de rédaction change : les Tops du cache écrits avec l'ancienne sont rédigés à nouveau
VERSION_CONSIGNE = 2

# champs rédigés par l'IA : mêmes champs dans le cache, la relecture et la reprise d'un résumé préparé
CHAMPS_IA = ("titre", "resume", "controverse", "points_de_vue", "par_bord", "limites", "evolution", "ia_modele",
             "developpement", "reperes", "inconnues", "notions", "relecture", "sources", "absorbe", "angle")


def appliquer(sujet: dict, sortie: SortieSujet, fournisseur: str, modele: str) -> None:
    sujet["titre"] = sortie.titre.strip().rstrip(".")
    sujet["resume"] = sortie.resume.strip()
    sujet["controverse"] = sortie.controverse
    sujet["points_de_vue"] = [{**p.model_dump(), "synthese": re.sub(r"\s*" + _REFS.pattern, "", p.synthese).strip()}
                              for p in sortie.points_de_vue] if sortie.controverse else []
    # une limite n'est signalée que si toutes les sources sont réellement du même bord
    sujet["limites"] = sortie.limites.strip() if len(_bords(sujet)) == 1 else ""
    sujet["evolution"] = sortie.evolution.strip() if sujet.get("precedent") else ""
    complements = nettoyer_complements(sortie, sujet)
    complements.pop("_retires")
    sujet.update(complements)
    sujet["statut_ia"] = "ia"
    sujet["motif_ia"] = ""
    sujet["ia_modele"] = f"{fournisseur} · {modele}"
    sujet.pop("relecture", None)
    if sujet.pop("_completer_par_bord", False):
        from .extraction import par_bord

        sujet["par_bord"] = par_bord(sujet["sources"])
    else:
        sujet.pop("par_bord", None)


def _date_courte(iso: str) -> str:
    from .stockage import depuis_iso
    from .temps import heure_paris

    try:
        return heure_paris(depuis_iso(iso)).strftime("%d/%m %Hh%M")
    except (ValueError, AttributeError):
        return ""


def entree_ia(sujet: dict, cle_locale: str, niveau: str = "tops") -> dict:
    """Prépare l'entrée d'un sujet : au plus 3 articles par média et 6 par orientation."""
    par_media: dict[str, int] = {}
    par_orientation: dict[str, int] = {}
    extraits = []
    for s in sujet["sources"]:
        if par_media.get(s["media"], 0) >= 3 or par_orientation.get(s["orientation"], 0) >= 6:
            continue
        par_media[s["media"]] = par_media.get(s["media"], 0) + 1
        par_orientation[s["orientation"]] = par_orientation.get(s["orientation"], 0) + 1
        nature = "encyclopédie" if s.get("encyclopedie") else "tribune" if s["opinion"] else ("reprise de dépêche" if s["reprise"] else "article")
        extraits.append({"cle": s["cle"], "media": s["media"], "orientation": s["orientation_libelle"],
                         "type": nature, "langue": s["langue"], "publie": _date_courte(s.get("publie_le", "")),
                         "titre": s["titre"], "texte": s.get("extrait") or s["chapo"]})
    entree = {"id": cle_locale, "niveau": "complet" if niveau == "tops" else "developpe", "sources": extraits}
    if sujet.get("debat"):
        entree["debat_probable"] = True
    if sujet.get("angle"):
        entree["angle"] = sujet["angle"]
    rappels = [e["cle"] for e in extraits if e["type"] == "encyclopédie"]
    if rappels:
        entree["rappels"] = rappels
    resume_precedent = (sujet.get("precedent") or {}).get("resume")
    if resume_precedent:
        entree["resume_precedent"] = resume_precedent[:600]
    return entree


# =================================================================== fournisseurs
@dataclass
class Fournisseur:
    nom: str
    url: str
    cle: str
    intervalle: float
    modeles: dict
    epuise: bool = False
    hors_service: bool = False
    modeles_refuses: set = field(default_factory=set)
    appels: int = 0
    disponibles: list | None = None
    capacites: dict = field(default_factory=dict)       # paramètres acceptés par modèle (OpenRouter)
    extra: dict = field(default_factory=dict)
    sans_extra: set = field(default_factory=set)        # modèles qui refusent les paramètres facultatifs
    gratuit_seulement: bool = False
    annonce: bool = False
    intervalles: dict = field(default_factory=dict)     # intervalle propre à un modèle
    derniers_appels: dict = field(default_factory=dict)
    pauses: dict = field(default_factory=dict)          # modèle saturé : mis de côté jusqu'à cette heure
    echecs: dict = field(default_factory=dict)          # échecs consécutifs par modèle (pause de plus en plus longue)
    usages: list = field(default_factory=list)          # usages autorisés (vide : tous)
    secours: bool = False                               # sollicité seulement si les autres fournisseurs ont échoué
    delai: float = 0.0                                  # durée maximale d'une réponse


class ErreurIA(Exception):
    def __init__(self, nature: str, detail: str = ""):
        super().__init__(detail)
        self.nature = nature


class Redacteur:
    def __init__(self, echeance: float | None = None):
        cfg = reglages()["ia"]
        self.actif = cfg.get("actif", True)
        lots = cfg.get("taille_lot", {"tops": 2, "rubriques": 3})
        self.lots = lots if isinstance(lots, dict) else {"tops": lots, "rubriques": lots}
        self.temperature = cfg.get("temperature", 0.2)
        self.delai_reponse = cfg.get("delai_reponse_s", 100)
        self.echeance = echeance
        self.fournisseurs = []
        for f in cfg.get("fournisseurs", []):
            cle = os.environ.get(f["cle_env"], "").strip()
            if cle:
                self.fournisseurs.append(Fournisseur(
                    f["nom"], f["url"], cle, f.get("intervalle_s", 2), f["modeles"],
                    extra=dict(f.get("parametres", {}) or {}), intervalles=dict(f.get("intervalles_s", {}) or {}),
                    gratuit_seulement=bool(f.get("gratuit_seulement", False)), sans_extra=set(f.get("sans_parametres", [])),
                    usages=list(f.get("usages", [])), secours=bool(f.get("secours", False)),
                    delai=float(f.get("delai_reponse_s", self.delai_reponse))))
        self.client = httpx.Client(timeout=httpx.Timeout(40, connect=15))
        self.compteur = Compteur()
        self.exclus: set[str] = set()     # modèles à ne pas utiliser pour l'appel en cours
        self.bilan = {"appels": 0, "rejets": 0, "fournisseurs": {}}
        self.dernier_motif = "indisponible"

    # ---------------------------------------------------------------- état
    def disponible(self) -> bool:
        return any(not f.epuise and not f.hors_service for f in self.fournisseurs)

    def _temps_restant(self) -> float:
        return self.echeance - time.time() if self.echeance else 3600.0

    def motif_absence(self) -> str:
        if not self.actif:
            return MOTIFS["desactivee"]
        if not self.fournisseurs:
            return MOTIFS["sans_cle"]
        if self._temps_restant() <= 0:
            return MOTIFS["delai"]
        return MOTIFS.get(self.dernier_motif, MOTIFS["indisponible"])

    def _erreur(self, cle: str) -> None:
        e = self.bilan.setdefault("erreurs", {})
        e[cle] = e.get(cle, 0) + 1

    def terminer(self) -> None:
        """À appeler en fin d'exécution : relève le solde OpenRouter et enregistre le compteur."""
        for f in self.fournisseurs:
            if f.nom == "OpenRouter" and f.appels:
                try:
                    r = self.client.get(f.url.rsplit("/chat/completions", 1)[0] + "/key",
                                        headers={"Authorization": f"Bearer {f.cle}"}, timeout=20)
                    d = (r.json().get("data") or {}).get("free_model_daily_requests") or {}
                    if d.get("limit"):
                        self.compteur.soldes[f.nom] = {"jour": jour_quota(f.nom), "limite": d["limit"], "utilises": d.get("used", 0)}
                except (httpx.HTTPError, ValueError, AttributeError):
                    pass
        self.compteur.sauver()

    # ---------------------------------------------------------------- appels
    @staticmethod
    def _mettre_en_pause(f: Fournisseur, modele: str, secondes: float) -> None:
        """Une saturation dure souvent quelques secondes : pause courte d'abord, puis doublée à chaque échec."""
        n = f.echecs[modele] = f.echecs.get(modele, 0) + 1
        f.pauses[modele] = time.time() + min(secondes * 2 ** (n - 1), 600)

    def _envoyer(self, f: Fournisseur, corps: dict) -> tuple[int, httpx.Headers, str]:
        """Envoi avec une limite de durée totale (certains services gardent la connexion ouverte sans répondre)."""
        limite = time.time() + min(f.delai or self.delai_reponse, max(self._temps_restant(), 20))
        morceaux = []
        with self.client.stream("POST", f.url, json=corps, headers={"Authorization": f"Bearer {f.cle}"}) as r:
            for m in r.iter_bytes():
                morceaux.append(m)
                if time.time() > limite:
                    raise httpx.ReadTimeout("réponse trop longue à venir")
            return r.status_code, r.headers, b"".join(morceaux).decode("utf-8", "replace")

    def _appeler(self, f: Fournisseur, modele: str, systeme: str, contenu: str):
        """Un appel à un modèle. Lève ErreurIA : l'appelant décide alors d'essayer un autre modèle."""
        attente = f.intervalles.get(modele, f.intervalle) - (time.time() - f.derniers_appels.get(modele, 0.0))
        if attente > 0 and f.intervalle > 0:
            time.sleep(attente)
        corps = {"model": modele, "temperature": self.temperature, "max_tokens": 12000,
                 "response_format": {"type": "json_object"},
                 "messages": [{"role": "system", "content": systeme}, {"role": "user", "content": contenu}]}
        if modele not in f.sans_extra:
            corps.update(f.extra)
        capacites = f.capacites.get(modele)
        if capacites and not {"response_format", "structured_outputs"} & set(capacites):
            corps.pop("response_format")
        for _ in range(3):  # au plus deux reprises, uniquement pour retirer un paramètre refusé
            if self._temps_restant() <= 0:
                raise ErreurIA("delai")
            f.derniers_appels[modele] = time.time()
            f.appels += 1
            self.bilan["appels"] += 1
            self.bilan["fournisseurs"][f.nom] = f.appels
            try:
                statut, _, texte = self._envoyer(f, corps)
            except httpx.HTTPError as exc:
                log.warning("%s · %s : erreur réseau %s", f.nom, modele, exc)
                self._erreur(f"{f.nom} sans réponse")
                self.compteur.compter(f.nom, modele, "sature")
                self._mettre_en_pause(f, modele, 240)
                if f.secours:  # service de secours trop lent : on n'insiste pas pendant cette exécution
                    f.epuise = True
                raise ErreurIA("surcharge", str(exc))
            if statut == 429:
                self._erreur(f"{f.nom} HTTP 429")
                self.compteur.compter(f.nom, modele, "refus")
                quotidien, valeur = lire_quota_refus(texte)
                if quotidien:  # quota gratuit du jour atteint pour ce modèle : inutile d'insister aujourd'hui
                    self.compteur.marquer_epuise(f.nom, modele, valeur)
                    f.modeles_refuses.add(modele)
                    log.info("%s · %s : quota du jour atteint (%s)", f.nom, modele, valeur if valeur is not None else "?")
                f.pauses[modele] = time.time() + (600 if f.gratuit_seulement else 65)
                raise ErreurIA("quota", "429")
            if statut >= 400:
                log.warning("%s · %s : HTTP %s %s", f.nom, modele, statut, texte[:300].replace("\n", " "))
                self._erreur(f"{f.nom} HTTP {statut}")
                self.compteur.compter(f.nom, modele, "sature" if statut >= 500 else "erreur")
            if statut == 401:
                f.hors_service = True
                raise ErreurIA("indisponible", "clé refusée (401)")
            if statut == 400 and modele not in f.sans_extra and any(k in corps for k in f.extra):
                f.sans_extra.add(modele)  # paramètre facultatif refusé par ce modèle : on le retire et on recommence
                for k in f.extra:
                    corps.pop(k, None)
                continue
            if statut == 400 and "response_format" in corps and "json" in texte.lower():
                corps.pop("response_format")
                continue
            if statut in (400, 403, 404, 422):
                f.modeles_refuses.add(modele)
                raise ErreurIA("modele", texte[:300])
            if statut >= 500:
                self._mettre_en_pause(f, modele, 20)
                raise ErreurIA("surcharge", f"HTTP {statut}")
            usage = {}
            try:
                reponse = json.loads(texte)
                usage = reponse.get("usage") or {}
                message = reponse["choices"][0]["message"].get("content")
                if not message:  # certains modèles « à raisonnement » ne renvoient aucun texte : on l'écarte
                    f.modeles_refuses.add(modele)
                    raise ValueError("réponse vide")
                resultat = lire_json_souple(message)
            except (KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
                self._erreur(f"{f.nom} réponse illisible")
                self.compteur.compter(f.nom, modele, "erreur", usage)
                raise ErreurIA("format", str(exc))
            self.compteur.compter(f.nom, modele, "ok", usage)
            f.echecs.pop(modele, None)
            m = self.bilan.setdefault("modeles", {})
            m[modele] = m.get(modele, 0) + 1
            return resultat
        raise ErreurIA("modele", "paramètres refusés")

    def _modeles_disponibles(self, f: Fournisseur) -> list[str]:
        """Liste les modèles accessibles avec la clé (point d'accès /models compatible OpenAI).
        Les noms de modèles changent souvent : on garde ceux de la configuration qui existent encore,
        et à défaut on prend automatiquement les modèles « flash » ou « small » les plus récents."""
        if f.disponibles is None:
            f.disponibles = []
            try:
                url = f.url.rsplit("/chat/completions", 1)[0] + "/models"
                r = self.client.get(url, headers={"Authorization": f"Bearer {f.cle}"}, timeout=30)
                if r.status_code == 200:
                    liste = r.json().get("data", [])
                    ids = [str(m.get("id", "")) for m in liste]
                    f.capacites = {str(m.get("id", "")): m["supported_parameters"] for m in liste if m.get("supported_parameters")}
                    f.disponibles = sorted(set(ids) | {i.split("/")[-1] for i in ids if i.startswith("models/")})
                    log.info("%s : %s modèles disponibles", f.nom, len(f.disponibles))
                else:
                    log.warning("%s : liste des modèles indisponible (HTTP %s) %s", f.nom, r.status_code, r.text[:200])
            except (httpx.HTTPError, ValueError) as exc:
                log.warning("%s : liste des modèles indisponible (%s)", f.nom, exc)
        return f.disponibles

    def _candidats(self, f: Fournisseur, niveau: str) -> list[str]:
        def utilisable(m: str) -> bool:
            return m not in f.modeles_refuses and m not in self.exclus and not self.compteur.est_epuise(f.nom, m)

        configures = f.modeles.get(niveau) or f.modeles.get("rubriques") or f.modeles.get("tops") or []
        voulus = [m for m in configures if utilisable(m) and (not f.gratuit_seulement or m.endswith(":free"))]
        dispo = self._modeles_disponibles(f)
        if not dispo:
            return voulus
        gardes = [m for m in voulus if m in dispo]
        if not f.gratuit_seulement and (gardes or any(m in dispo for m in configures)):
            return gardes
        exclus = ("image", "tts", "live", "audio", "embed", "vision", "imagen", "veo", "omni", "robotics",
                  "computer", "preview", "exp", "thinking", "translate", "ocr", "moderation", "codestral", "toolcall")
        if f.gratuit_seulement:  # OpenRouter : uniquement les modèles gratuits (« :free »), jamais payants
            auto = [m for m in dispo if m.endswith(":free") and not m.startswith("~") and not any(k in m for k in exclus)
                    and utilisable(m) and m not in gardes
                    and max([float(x) for x in re.findall(r"(\d+(?:\.\d+)?)b\b", m)] or [99]) >= 20]  # trop petits : résumés peu fiables
        else:
            auto = [m for m in dispo if any(k in m for k in ("flash", "small", "medium"))
                    and not any(k in m for k in exclus) and utilisable(m)]

        def cle_tri(m: str):
            if f.gratuit_seulement:  # le plus gros modèle gratuit d'abord (ex. 120b, 70b)
                tailles = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)b\b", m)] or [0.0]
                return (False, -max(tailles))
            nombres = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", m)] or [0.0]
            leger = "lite" in m or "small" in m
            return (leger if niveau == "tops" else not leger, -nombres[0])

        auto.sort(key=cle_tri)
        if f.gratuit_seulement:
            choix = (gardes + auto)[:6]
            if choix and not f.annonce:
                f.annonce = True
                log.info("%s : modèles gratuits retenus : %s", f.nom, choix)
            return choix
        if auto:
            log.info("%s : modèles configurés absents, choix automatique : %s", f.nom, auto[:3])
        return auto[:3]

    def demander(self, niveau: str, systeme: str, contenu: str):
        """Essaie chaque modèle autorisé, sans insister sur un modèle saturé : le suivant prend le relais aussitôt.
        Si tous sont saturés, on patiente quelques secondes (les pics sont brefs) et on recommence, deux fois.
        Les fournisseurs « secours » (lents) ne sont sollicités qu'ensuite. Lève ErreurIA si tout échoue."""
        derniere = ErreurIA("indisponible")
        principaux = [f for f in self.fournisseurs if not f.secours]
        secours = [f for f in self.fournisseurs if f.secours]
        etapes = [(principaux, 0), (principaux, 10), (principaux, 25)] if principaux else []
        etapes += [(secours, 0)] if secours else []
        for tour, (groupe, attente) in enumerate(etapes):
            actifs = [f for f in groupe if not f.epuise and not f.hors_service and (not f.usages or niveau in f.usages)]
            essais = {f.nom: self._candidats(f, niveau) for f in actifs}
            if attente and any(essais.values()):
                if self._temps_restant() < attente + 40:
                    continue
                time.sleep(attente)
            for f in actifs:
                if not essais[f.nom]:
                    if f.modeles_refuses or f.disponibles:
                        f.epuise = not self._candidats(f, "rubriques") and not self._candidats(f, "tops")
                        derniere = ErreurIA("quota")
                    continue
                for modele in essais[f.nom]:
                    if modele in f.modeles_refuses or f.pauses.get(modele, 0) > time.time():
                        continue
                    try:
                        return self._appeler(f, modele, systeme, contenu), f.nom, modele
                    except ErreurIA as e:
                        derniere = e
                        if e.nature == "delai":
                            self.dernier_motif = "delai"
                            raise
                        if f.hors_service or f.epuise:
                            break
        self.dernier_motif = {"quota": "quota", "delai": "delai"}.get(derniere.nature, "indisponible")
        raise derniere

    # ---------------------------------------------------------------- rédaction
    def rediger(self, sujets: list[dict], niveau: str, corrections: dict[str, list[str]] | None = None) -> list[dict]:
        """Rédige une liste de sujets (déjà dans l'ordre de priorité). Renvoie les sujets non traités."""
        restants = list(sujets)
        refus: dict[str, list[str]] = dict(corrections or {})
        absences: dict[str, int] = {}
        non_traites: list[dict] = []
        taille = max(int(self.lots.get(niveau, 3)), 1)
        while restants:
            if not self.actif or not self.disponible() or self._temps_restant() <= 0:
                non_traites.extend(restants)
                break
            # un sujet déjà refusé est redemandé seul avec ses défauts ; un sujet simplement oublié par l'IA
            # repart dans un lot normal (puis seul s'il est oublié deux fois)
            if restants[0]["id"] in refus or absences.get(restants[0]["id"], 0) >= 2:
                lot = restants[:1]
            else:
                lot = [s for s in restants[:taille] if s["id"] not in refus]
            restants = [s for s in restants if s not in lot]
            locales = {f"T{k}": s for k, s in enumerate(lot, 1)}
            try:
                entree = {"sujets": [entree_ia(s, c, niveau) for c, s in locales.items()]}
            except Exception as exc:  # garde-fou : un sujet mal formé ne doit jamais bloquer la suite
                log.warning("Entrée IA impossible à préparer : %s", exc)
                non_traites.extend(lot)
                continue
            message = json.dumps(entree, ensure_ascii=False)
            if len(lot) == 1 and lot[0]["id"] in refus:
                message += "\n\nTa réponse précédente pour ce sujet a été refusée. Corrige : " + "; ".join(refus[lot[0]["id"]])
            elif len(lot) > 1:
                message += f"\n\nRappel : la liste « sujets » de ta réponse doit contenir {len(lot)} objets, d'identifiants {', '.join(locales)}."
            try:
                reponse, fournisseur, modele = self.demander(niveau, CONSIGNE, message)
            except ErreurIA as e:
                if e.nature == "delai":
                    non_traites.extend(lot + restants)
                    break
                non_traites.extend(lot)
                continue
            except Exception as exc:  # garde-fou : une anomalie imprévue ne doit jamais bloquer l'édition
                log.warning("Erreur inattendue pendant la rédaction : %s", exc)
                non_traites.extend(lot)
                continue
            recus = {}
            for brut in deplier_sujets(reponse):
                try:
                    if len(lot) == 1:
                        brut = {**brut, "id": "T1"}
                    sortie = SortieSujet.model_validate(brut)
                    recus.setdefault(sortie.id, sortie)
                except ValidationError as exc:
                    log.info("Sujet mal formé (%s) : %s", brut.get("id"), str(exc.errors()[:2])[:200])
            if len(recus) < len(lot):
                self._erreur("sujets oubliés par l'IA")
                log.info("%s : %s sujets reçus sur %s (%s)", modele, len(recus), len(lot), json.dumps(reponse, ensure_ascii=False)[:250])
            a_reprendre = []
            for cle_locale, sujet in locales.items():
                sortie = recus.get(cle_locale)
                if sortie is None:
                    absences[sujet["id"]] = absences.get(sujet["id"], 0) + 1
                    if absences[sujet["id"]] >= 3:
                        sujet["_motif"] = MOTIFS["indisponible"]
                        non_traites.append(sujet)
                    else:
                        a_reprendre.append(sujet)
                    continue
                defauts = valider(sortie, sujet)
                if not defauts:
                    appliquer(sujet, sortie, fournisseur, modele)
                    continue
                self.bilan["rejets"] += 1
                log.info("Résumé refusé (%s) : %s", sortie.titre[:60], "; ".join(defauts[:4]))
                if sujet["id"] in refus:  # second refus
                    sujet["_motif"] = MOTIFS["non_conforme"]
                    non_traites.append(sujet)
                else:
                    refus[sujet["id"]] = defauts[:6]
                    a_reprendre.append(sujet)
            restants = a_reprendre + restants
        for s in non_traites:
            s.setdefault("_motif", self.motif_absence())
        return non_traites

    def _identifiants(self, niveau: str, systeme: str, message: str, prefixe: str) -> tuple[dict, str]:
        """Appel dont la réponse est un objet {identifiant: {...}}. Renvoie ({} , "") en cas d'échec."""
        if not self.actif or not self.disponible() or self._temps_restant() <= 0:
            return {}, ""
        try:
            reponse, _, modele = self.demander(niveau, systeme, message)
        except ErreurIA:
            return {}, ""
        except Exception as exc:  # garde-fou
            log.warning("%s : erreur inattendue %s", niveau, exc)
            return {}, ""
        if isinstance(reponse, list):
            fusion = {}
            for x in reponse:
                if isinstance(x, dict):
                    fusion.update({x["id"]: x} if "id" in x else x)
            reponse = fusion
        if isinstance(reponse, dict) and len(reponse) == 1 and isinstance(next(iter(reponse.values())), (dict, list)) \
                and not next(iter(reponse)).startswith(prefixe):
            interne = next(iter(reponse.values()))
            reponse = interne if isinstance(interne, dict) else {x.get("id"): x for x in interne if isinstance(x, dict)}
        return ({str(k): v for k, v in reponse.items() if isinstance(v, dict)} if isinstance(reponse, dict) else {}), modele

    def trier(self, groupes: list[list[str]], rubriques: list[str], taille: int = 25) -> list[dict | None]:
        """Qualifie des groupes d'articles d'après leurs titres : France ou international, rubrique,
        groupe fourre-tout. Renvoie une liste parallèle (None si l'IA n'a pas répondu)."""
        resultat: list[dict | None] = [None] * len(groupes)
        consigne = CONSIGNE_TRI.replace("RUBRIQUES", ", ".join(rubriques))
        for debut in range(0, len(groupes), taille):
            lot = groupes[debut: debut + taille]
            message = json.dumps({f"G{debut + k + 1}": titres for k, titres in enumerate(lot)}, ensure_ascii=False)
            reponse, _ = self._identifiants("tri", consigne, message, "G")
            for k in range(len(lot)):
                r = reponse.get(f"G{debut + k + 1}")
                if not r or r.get("p") not in ("F", "I"):
                    continue
                resultat[debut + k] = {"perimetre": "france" if r["p"] == "F" else "international",
                                       "rubrique": r.get("r") if r.get("r") in rubriques else None,
                                       "melange": r.get("m") is True}
        return resultat

    def fiches_utiles(self, groupes: list[list[str]]) -> list[list[str]]:
        """Titres d'articles Wikipédia utiles au contexte de chaque sujet (liste vide si l'IA n'a pas répondu)."""
        vide: list[list[str]] = [[] for _ in groupes]
        if not groupes or not self.actif or not self.disponible() or self._temps_restant() <= 0:
            return vide
        try:
            reponse, _, _ = self.demander("tri", CONSIGNE_FICHES, json.dumps({f"G{k + 1}": t for k, t in enumerate(groupes)}, ensure_ascii=False))
        except Exception as exc:  # enrichissement facultatif
            log.info("Recherche de fiches impossible : %s", exc)
            return vide
        if not isinstance(reponse, dict):
            return vide
        return [[str(t).strip() for t in (reponse.get(f"G{k + 1}") or []) if isinstance(t, str) and 2 < len(t) < 120][:3]
                if isinstance(reponse.get(f"G{k + 1}"), list) else [] for k in range(len(groupes))]

    def doublons(self, groupes: list[list[str]]) -> list[tuple[int, int]]:
        """Paires de sujets qui font double emploi dans une même édition (indices dans la liste)."""
        if len(groupes) < 2 or not self.actif or not self.disponible() or self._temps_restant() <= 0:
            return []
        message = json.dumps({f"G{k + 1}": t for k, t in enumerate(groupes)}, ensure_ascii=False)
        try:
            reponse, _, _ = self.demander("tri", CONSIGNE_DOUBLONS, message)
        except Exception as exc:  # contrôle facultatif
            log.info("Recherche de doublons impossible : %s", exc)
            return []
        paires = []
        for p in (reponse.get("paires") if isinstance(reponse, dict) else reponse) or []:
            nombres = [re.fullmatch(r"G(\d+)", str(x)) for x in p] if isinstance(p, list) and len(p) == 2 else [None]
            if all(nombres):
                a, b = sorted(int(n[1]) - 1 for n in nombres)
                if 0 <= a < b < len(groupes):
                    paires.append((a, b))
        return paires

    def recoupements(self, sujets: list[dict]) -> list[tuple[int, int, str, str]]:
        """Sujets rédigés qui se répètent : (indice a, indice b, « meme » ou « recoupe », information propre à b)."""
        if len(sujets) < 2 or not self.actif or not self.disponible() or self._temps_restant() <= 0:
            return []
        message = json.dumps({f"G{k + 1}": {"titre": s["titre"], "resume": re.sub(r"\s*" + _REFS.pattern, "", s["resume"])[:450]}
                              for k, s in enumerate(sujets)}, ensure_ascii=False)
        try:
            reponse, _, _ = self.demander("tri", CONSIGNE_RECOUPEMENTS, message)
        except Exception as exc:  # contrôle facultatif
            log.info("Recherche de recoupements impossible : %s", exc)
            return []
        paires, vues = [], set()
        for p in (reponse.get("paires") if isinstance(reponse, dict) else reponse) or []:
            if not isinstance(p, dict) or p.get("type") not in ("meme", "recoupe"):
                continue
            nombres = [re.fullmatch(r"G(\d+)", str(p.get(c))) for c in ("a", "b")]
            if all(nombres):
                a, b = (int(n[1]) - 1 for n in nombres)
                if a != b and 0 <= min(a, b) and max(a, b) < len(sujets) and frozenset((a, b)) not in vues:
                    vues.add(frozenset((a, b)))
                    paires.append((a, b, p["type"], str(p.get("propre") or "").strip()[:300]))
        return paires

    def relire(self, sujets: list[dict], taille: int = 3) -> int:
        """Fait relire les sujets par un second modèle. Un problème signalé entraîne une nouvelle rédaction ;
        à défaut, la réserve du relecteur est affichée. Renvoie le nombre de sujets relus."""
        relus = 0
        sujets = sorted(sujets, key=lambda s: s.get("ia_modele", ""))  # un lot = un même rédacteur, si possible
        for debut in range(0, len(sujets), taille):
            lot = sujets[debut: debut + taille]
            self.exclus = {s.get("ia_modele", "").split(" · ")[-1] for s in lot}  # jamais relu par son rédacteur
            entree = {}
            for k, s in enumerate(lot, 1):
                entree[f"T{k}"] = {
                    "extraits": [{x: e[x] for x in ("cle", "media", "type", "titre", "texte")} for e in entree_ia(s, "x")["sources"]],
                    "synthese": {"titre": s["titre"], "resume": s["resume"], "developpement": s.get("developpement", []),
                                 "points_de_vue": s.get("points_de_vue", [])}}
                if s.get("_noms_absents"):
                    entree[f"T{k}"]["noms_absents"] = s["_noms_absents"][:8]
            reponse, modele = self._identifiants("relecture", CONSIGNE_RELECTURE, json.dumps(entree, ensure_ascii=False), "T")
            self.exclus = set()
            for k, s in enumerate(lot, 1):
                r = reponse.get(f"T{k}")
                if r is None or not isinstance(r.get("problemes", []), list):
                    continue
                relus += 1
                problemes = [f"{p.get('type')} : {p.get('passage', '')} ({p.get('explication', '')})"[:300]
                             for p in r["problemes"] if isinstance(p, dict) and p.get("explication")] if r.get("problemes") else []
                if not problemes:
                    s["relecture"] = {"statut": "conforme", "modele": modele}
                    continue
                log.info("Relecture (%s) : %s", s["titre"][:60], " | ".join(problemes[:2]))
                avant = {c: s.get(c) for c in CHAMPS_IA}
                if not self.rediger([s], "tops", corrections={s["id"]: problemes[:4]}):
                    s["relecture"] = {"statut": "corrige", "modele": modele}
                else:  # nouvelle version impossible : on garde la première, avec la réserve du relecteur
                    s.update({c: v for c, v in avant.items() if v is not None})
                    s.pop("_motif", None)
                    s["statut_ia"], s["motif_ia"] = "ia", ""
                    s["relecture"] = {"statut": "reserve", "modele": modele, "note": problemes[0]}
        return relus

    def essentiel(self, sujets: list[dict]) -> list[str] | None:
        """Une phrase par sujet, pour la liste à puces « L'essentiel » (France ou International)."""
        if not sujets or not self.actif or not self.disponible():
            return None
        entree = [{"titre": s["titre"], "resume": re.sub(_REFS, "", s["resume"]).strip()} for s in sujets]
        try:
            reponse, _, _ = self.demander("rubriques", CONSIGNE_ESSENTIEL, json.dumps(entree, ensure_ascii=False))
        except ErreurIA:
            return None
        except Exception as exc:  # garde-fou
            log.warning("Essentiel : erreur inattendue %s", exc)
            return None
        if isinstance(reponse, dict):
            points = reponse.get("points") or reponse.get("texte") or []
        else:
            points = reponse
        if isinstance(points, str):
            points = phrases(points) or [points]
        points = [re.sub(_REFS, "", str(p)).strip(" -•") for p in points if str(p).strip()]
        if len(points) != len(sujets) or any(len(p) < 25 for p in points):
            return None
        # une phrase au vocabulaire connoté est remplacée par le titre du sujet, sans perdre les autres
        return [s["titre"] if _terme_connote(p) else p for p, s in zip(points, sujets)]


# =================================================================== lecture des réponses
def lire_json_souple(texte: str):
    """Lit la réponse JSON d'un modèle : retire l'habillage Markdown et accepte plusieurs objets à la suite."""
    texte = re.sub(r"^```(?:json)?|```$", "", texte.strip()).strip()
    try:
        return json.loads(texte)
    except ValueError:
        decodeur, objets, i = json.JSONDecoder(), [], 0
        while i < len(texte):
            suivant = re.compile(r"[\[{]").search(texte, i)
            if not suivant:
                break
            try:
                objet, i = decodeur.raw_decode(texte, suivant.start())
            except ValueError:
                break
            objets.append(objet)
        if not objets:
            raise
        return objets[0] if len(objets) == 1 else objets


def deplier_sujets(reponse) -> list[dict]:
    """Retrouve les sujets quelle que soit l'enveloppe choisie par le modèle (objet, liste, liste d'objets,
    dictionnaire par identifiant)."""
    if isinstance(reponse, list):
        return [s for x in reponse for s in deplier_sujets(x)]
    if not isinstance(reponse, dict):
        return []
    if "resume" in reponse and "titre" in reponse:
        return [reponse]
    sortie = []
    for cle, valeur in reponse.items():
        if cle == "sujets" or isinstance(valeur, list):
            sortie += deplier_sujets(valeur)
        elif isinstance(valeur, dict) and re.fullmatch(r"T\d+", str(cle)):
            sortie += deplier_sujets({"id": cle, **valeur})
    return sortie
