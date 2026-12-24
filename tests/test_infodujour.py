import json
import subprocess
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from conftest import RACINE, fausse_ia

PARIS = ZoneInfo("Europe/Paris")


# ------------------------------------------------------------------ texte
def test_url_canonique_retire_le_pistage():
    from infodujour.texte import url_canonique

    assert url_canonique("http://www.lemonde.fr/a/b/?utm_source=x&id=3#top") == "https://lemonde.fr/a/b?id=3"


@pytest.mark.parametrize("url,titre,attendu", [
    ("https://www.lefigaro.fr/vox/politique/tribune-xyz", "Tribune : il faut agir", True),
    ("https://www.liberation.fr/idees-et-debats/opinions/xyz", "Un texte", True),
    ("https://www.theguardian.com/commentisfree/2026/nov/14/x", "A view", True),
    ("https://www.lemonde.fr/politique/article/2026/11/14/comment-le-budget-a-ete-vote", "Comment le budget a été voté", False),
    ("https://www.francetvinfo.fr/economie/greve.html", "Grève jeudi", False),
])
def test_detection_opinion(url, titre, attendu):
    from infodujour.texte import est_opinion

    assert est_opinion(url, [], titre) is attendu


def test_accroche():
    from infodujour.texte import est_accroche

    assert est_accroche("Découvrez notre sélection des meilleurs films de la semaine à voir absolument.")
    assert not est_accroche("Les députés ont adopté mardi le projet de loi de finances par 300 voix contre 250.")


# ------------------------------------------------------------------ configuration
def test_catalogue_equilibre():
    from infodujour.config import sources

    fr = [s for s in sources() if s.region == "france"]
    for o in ("gauche", "centre-gauche", "centre", "centre-droit", "droite"):
        assert sum(1 for s in fr if s.orientation == o) >= 2, o
    inter = [s for s in sources() if s.region != "france"]
    assert sum(1 for s in inter if s.bord == "gauche") >= 2
    assert sum(1 for s in inter if s.bord == "droite") >= 2
    regions = {s.region for s in inter}
    assert {"afrique", "asie", "amerique-latine", "moyen-orient"} <= regions


# ------------------------------------------------------------------ chaîne complète sans IA
def _pipeline(etat):
    sys.argv = ["demo"]
    subprocess.run([sys.executable, str(RACINE / "outils" / "demo.py")], check=True,
                   env={**__import__("os").environ, "INFODUJOUR_ETAT": str(etat)})
    from infodujour import edition

    edition.regrouper_et_classer("edition", "planifie")
    edition.rediger()
    return edition.publier()


def test_edition_sans_ia(etat, monkeypatch):
    for v in ("MISTRAL_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    e = _pipeline(etat)
    assert e["statut_ia"] == "aucun"
    assert e["tops"]["france"] and e["tops"]["international"]
    s = e["sujets"][e["tops"]["france"][0]]
    assert s["statut_ia"] == "sans_ia" and s["motif_ia"] == "Aucune clé d'IA configurée"
    assert s["resume"] and s["titre"] and "par_bord" in s
    assert (etat / "public" / "index.json").exists()
    assert (etat / "public" / "sources.json").exists()


def _brancher_fausse_ia(monkeypatch, comportement=None):
    from infodujour import ia

    appels = []

    def gestion(requete: httpx.Request):
        corps = json.loads(requete.content)
        appels.append((str(requete.url), corps["model"]))
        if comportement:
            r = comportement(requete, corps, len(appels))
            if r is not None:
                return r
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(fausse_ia(corps))}}]})

    original = ia.Redacteur.__init__

    def init(self, *a, **k):
        original(self, *a, **k)
        self.client = httpx.Client(transport=httpx.MockTransport(gestion))
        for f in self.fournisseurs:
            f.intervalle = 0

    monkeypatch.setattr(ia.Redacteur, "__init__", init)
    return appels


def test_edition_avec_ia_par_lots(etat, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    appels = _brancher_fausse_ia(monkeypatch)
    e = _pipeline(etat)
    total = e["couverture_ia"]["total"]
    assert e["statut_ia"] == "complet", [(s["titre"], s.get("motif_ia")) for s in e["sujets"].values()]
    # rédaction par lots de 2 ou 3, plus le tri, la relecture des Tops par trois et l'essentiel
    n_tops = len(e["tops"]["france"] + e["tops"]["international"])
    assert len(appels) <= n_tops // 2 + 2 + (total - n_tops) // 3 + 1 + n_tops // 3 + 1 + 2 + 3
    s = e["sujets"][e["tops"]["france"][0]]
    assert [p["titre"] for p in s["developpement"]] == ["Les faits"]  # la partie au chiffre inventé est retirée
    assert s["reperes"] == [] and s["inconnues"] and s["relecture"]["statut"] == "conforme"
    assert all("extrait" not in x for x in s["sources"])
    for p in ("france", "international"):
        assert e["essentiel"][p]["statut_ia"] == "ia"
        assert len(e["essentiel"][p]["points"]) == len(e["tops"][p][:5])
    assert any(s["points_de_vue"] for s in e["sujets"].values())


def test_quota_bascule_sur_gemini_puis_sans_ia(etat, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr("time.sleep", lambda s: None)

    def comportement(requete, corps, n):
        if "mistral" in str(requete.url):
            return httpx.Response(429, text="Requests per day limit reached")
        if n > 6:  # Gemini répond quelques fois puis atteint son quota du jour
            return httpx.Response(429, json=[{"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "quotaValue": "20"}]}]}}])
        return None

    _brancher_fausse_ia(monkeypatch, comportement)
    e = _pipeline(etat)
    assert e["statut_ia"] == "partiel"
    motifs = {s["motif_ia"] for s in e["sujets"].values() if s["statut_ia"] != "ia"}
    assert motifs == {"Quota d'IA atteint"}
    # les Tops France passent en premier : le n°1 France doit être rédigé par l'IA
    assert e["sujets"][e["tops"]["france"][0]]["statut_ia"] == "ia"


def test_reponse_non_conforme_redemandee_puis_refusee(etat, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    def comportement(requete, corps, n):
        donnees = fausse_ia(corps)
        if "sujets" in donnees:
            for s in donnees["sujets"]:
                s["resume"] = "Une décision scandaleuse a été prise hier sans aucune source citée ici."
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(donnees)}}]})

    _brancher_fausse_ia(monkeypatch, comportement)
    e = _pipeline(etat)
    assert all(s["motif_ia"] == "Résumé IA non conforme" for s in e["sujets"].values())


def test_rattrapage(etat, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)
    panne = {"active": True}

    def comportement(requete, corps, n):
        return httpx.Response(503) if panne["active"] else None

    _brancher_fausse_ia(monkeypatch, comportement)
    e = _pipeline(etat)
    assert e["statut_ia"] == "aucun"
    from infodujour import edition

    panne["active"] = False
    assert edition.rattraper(force=True)
    e2 = json.loads((etat / "public" / "edition.json").read_text())
    assert e2["statut_ia"] == "complet"
    assert "rattrape_le" in e2


# ------------------------------------------------------------------ validation
def test_validation_points_de_vue_desequilibres():
    from infodujour.ia import SortieSujet, valider

    sujet = {"sources": [{"cle": "S1", "bord": "gauche"}, {"cle": "S2", "bord": "droite"}], "debat": True}
    sortie = SortieSujet(id="T1", titre="Un titre factuel", resume="Phrase un sourcée ici [S1]. Phrase deux sourcée là [S2]. Fin du résumé de test [S1].",
                         controverse=True, points_de_vue=[
                             {"position": "Partisans", "synthese": "Court argument rapporté ici.", "sources": ["S1"]},
                             {"position": "Opposants", "synthese": " ".join(["Argument très long"] * 20), "sources": ["S2"]}])
    defauts = valider(sortie, sujet)
    assert any("inégales" in d for d in defauts)


def test_validation_source_inventee():
    from infodujour.ia import SortieSujet, valider

    sujet = {"sources": [{"cle": "S1", "bord": "centre"}]}
    sortie = SortieSujet(id="T1", titre="Un titre factuel", resume="Phrase sourcée inventée [S9]. Seconde phrase sourcée correcte [S1].")
    assert any("inexistante" in d for d in valider(sortie, sujet))


# ------------------------------------------------------------------ planification
def _paris(h, m, jour=22):
    return datetime(2026, 12, jour, h, m, tzinfo=PARIS)


def _parue(etat, h, m, jour=22, moment="soir", **k):
    from infodujour import stockage

    stockage.ecrire_json("public/edition.json", {"date": f"2026-12-{jour}", "moment": moment, "genere_le": stockage.iso(_paris(h, m, jour)), **k})


@pytest.mark.parametrize("heure,attendu", [
    ((3, 7), {"collecte": False, "mode": ""}),
    ((6, 20), {"collecte": True, "mode": "preparation", "moment": "matin"}),
    ((7, 40), {"mode": "edition", "moment": "matin", "publication": True}),
    ((10, 50), {"mode": "edition", "moment": "matin"}),       # édition du matin en retard
    ((11, 20), {"collecte": True, "mode": "preparation", "moment": "soir"}),
    ((17, 37), {"mode": "preparation"}),
    ((18, 7), {"mode": "edition", "moment": "soir", "publication": True}),
    ((21, 44), {"mode": "edition", "moment": "soir", "publication": True}),   # panne du 22/12
    ((23, 55), {"mode": "edition", "publication": True}),
])
def test_planification(etat, heure, attendu):
    from infodujour.planif import decider

    _parue(etat, 18, 30, jour=21)
    for evenement, mode in (("schedule", ""), ("workflow_dispatch", "auto")):
        d = decider(evenement, mode, maintenant=_paris(*heure))
        for k, v in attendu.items():
            assert d[k] == v, (heure, d)


def test_une_seule_edition_du_soir(etat):
    from infodujour.planif import decider

    _parue(etat, 18, 6)
    assert decider("schedule", maintenant=_paris(18, 27))["mode"] == ""
    _parue(etat, 14, 0)  # un rafraîchissement manuel l'après-midi ne remplace pas l'édition du soir
    assert decider("schedule", maintenant=_paris(18, 5))["mode"] == "edition"
    _parue(etat, 7, 20, moment="matin")
    assert decider("schedule", maintenant=_paris(9, 0))["mode"] == ""


def test_passages_rapproches(etat):
    from infodujour import stockage
    from infodujour.planif import decider

    _parue(etat, 7, 20, moment="matin")
    stockage.ecrire_json("journal.json", [{"le": stockage.iso(_paris(14, 0)), "etape": "redaction-preparation"},
                                          {"le": stockage.iso(_paris(13, 58)), "etape": "collecte"}])
    d = decider("schedule", maintenant=_paris(14, 10))
    assert not d["collecte"] and not d["mode"]
    d = decider("schedule", maintenant=_paris(14, 30))
    assert d["collecte"] and d["mode"] == ""
    assert decider("schedule", maintenant=_paris(14, 55))["mode"] == "preparation"
    assert decider("schedule", maintenant=_paris(18, 1))["mode"] == "edition"


def test_rattrapage_le_soir(etat):
    from infodujour.planif import decider

    _parue(etat, 18, 20, statut_ia="partiel", sujets={"a": {"statut_ia": "en_attente"}})
    assert decider("schedule", maintenant=_paris(19, 30))["rattrapage"]
    assert not decider("schedule", maintenant=_paris(22, 45))["rattrapage"]


def test_planification_heure_ete(etat):
    from infodujour.planif import decider

    d = decider("schedule", maintenant=datetime(2026, 7, 6, 18, 10, tzinfo=PARIS))
    assert d["mode"] == "edition"


def test_rafraichissement_trop_rapproche(etat):
    from infodujour import stockage
    from infodujour.planif import decider

    stockage.ecrire_json("public/edition.json", {"date": "2026-11-16", "genere_le": stockage.iso(stockage.maintenant())})
    assert not decider("workflow_dispatch", "edition")["regroupement"]
    assert decider("workflow_dispatch", "edition", forcer=True)["regroupement"]


def test_preparation_puis_reutilisation(etat, monkeypatch):
    """Les résumés préparés l'après-midi sont réutilisés à 18 h, même si l'IA est alors indisponible."""
    monkeypatch.setenv("MISTRAL_API_KEY", "test")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)
    panne = {"active": False}
    _brancher_fausse_ia(monkeypatch, lambda req, corps, n: httpx.Response(503) if panne["active"] else None)
    subprocess.run([sys.executable, str(RACINE / "outils" / "demo.py")], check=True,
                   env={**__import__("os").environ, "INFODUJOUR_ETAT": str(etat)})
    from infodujour import edition

    edition.regrouper_et_classer("preparation", "planifie")
    t = edition.rediger()
    assert t["ia_bilan"]["rediges"] > 0
    assert edition.publier() == {}  # une préparation ne publie rien
    panne["active"] = True
    edition.regrouper_et_classer("edition", "planifie")
    t = edition.rediger()
    assert t["ia_bilan"]["reutilises"] > 0
    e = edition.publier()
    tops = e["tops"]["france"] + e["tops"]["international"]
    assert all(e["sujets"][i]["statut_ia"] == "ia" for i in tops)


def test_choix_automatique_des_modeles(monkeypatch):
    """Si les modèles configurés n'existent plus, les plus récents « flash » sont choisis automatiquement."""
    from infodujour import ia

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    r = ia.Redacteur()
    liste = {"data": [{"id": "models/gemini-3.6-flash"}, {"id": "models/gemini-3.5-flash-lite"},
                      {"id": "models/gemini-3.1-flash-image"}, {"id": "models/gemini-embedding-2"}]}
    r.client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=liste)))
    f = r.fournisseurs[0]
    f.modeles = {"tops": ["gemini-2.5-flash"], "rubriques": ["gemini-2.5-flash-lite"]}
    assert r._candidats(f, "tops")[0] == "gemini-3.6-flash"
    assert r._candidats(f, "rubriques")[0] == "gemini-3.5-flash-lite"
    assert all("image" not in m and "embedding" not in m for m in r._candidats(f, "tops"))


def test_reponse_sous_forme_de_liste(etat, monkeypatch):
    """Un modèle qui renvoie la liste des sujets sans l'objet englobant ne doit pas faire échouer l'édition."""
    monkeypatch.setenv("MISTRAL_API_KEY", "test")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    def comportement(requete, corps, n):
        donnees = fausse_ia(corps)
        contenu = donnees["sujets"] if "sujets" in donnees else [donnees]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(contenu)}}]})

    _brancher_fausse_ia(monkeypatch, comportement)
    e = _pipeline(etat)
    assert e["statut_ia"] == "complet"


def test_sources_dans_une_seule_chaine():
    from infodujour.ia import SortieSujet, valider

    sujet = {"sources": [{"cle": "S1", "bord": "gauche"}, {"cle": "S2", "bord": "droite"}, {"cle": "S3", "bord": "centre"}]}
    sortie = SortieSujet(id="T1", titre="Un titre factuel", resume="Phrase un sourcée ici [S1, S2]. Phrase deux sourcée là [S3].",
                         controverse=True, points_de_vue=[
                             {"position": "Partisans", "synthese": "Argument rapporté par les uns ici.", "sources": ["S1, S3"]},
                             {"position": "Opposants", "synthese": "Argument rapporté par les autres là.", "sources": "S2"}])
    assert valider(sortie, sujet) == []


def test_debat_non_signale_accepte_avec_colonnes(etat):
    from infodujour.ia import SortieSujet, appliquer, valider

    sources = [{"cle": "S1", "bord": "gauche", "media": "A", "titre": "t", "chapo": "c", "url": "u", "opinion": False},
               {"cle": "S2", "bord": "droite", "media": "B", "titre": "t", "chapo": "c", "url": "u", "opinion": False}]
    sujet = {"id": "x", "sources": sources, "debat": True}
    sortie = SortieSujet(id="T1", titre="Un titre factuel", resume="Première phrase factuelle et sourcée ici [S1]. Seconde phrase factuelle et sourcée là [S2].")
    assert valider(sortie, sujet) == []
    appliquer(sujet, sortie, "Test", "m")
    assert sujet["statut_ia"] == "ia" and sujet["par_bord"]["gauche"] and sujet["par_bord"]["droite"]


def test_openrouter_uniquement_modeles_gratuits(monkeypatch):
    from infodujour import ia

    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    for v in ("GEMINI_API_KEY", "MISTRAL_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    r = ia.Redacteur()
    liste = {"data": [{"id": "openai/gpt-5"}, {"id": "meta-llama/llama-3.3-70b-instruct:free"},
                      {"id": "qwen/qwen3-8b:free"}, {"id": "google/gemma-3-27b-it:free"}]}
    r.client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=liste)))
    f = r.fournisseurs[0]
    assert f.nom == "OpenRouter"
    f.modeles = {"tops": ["openai/gpt-5", "un-modele-disparu:free"], "rubriques": []}
    candidats = r._candidats(f, "tops")
    assert candidats and all(m.endswith(":free") for m in candidats)
    assert candidats[0] == "meta-llama/llama-3.3-70b-instruct:free"


def test_groq_identifiants_complets(monkeypatch):
    from infodujour import ia

    monkeypatch.setenv("GROQ_API_KEY", "test")
    for v in ("GEMINI_API_KEY", "MISTRAL_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    r = ia.Redacteur()
    liste = {"data": [{"id": "openai/gpt-oss-120b"}, {"id": "llama-3.3-70b-versatile"}]}
    r.client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=liste)))
    assert r._candidats(r.fournisseurs[0], "tops")[:2] == ["openai/gpt-oss-120b", "llama-3.3-70b-versatile"]


def test_rattrapage_avec_sujet_suivi_publie(etat, monkeypatch):
    """Régression du 23/11 : dans l'édition publiée, « precedent » n'a plus de résumé ; le rattrapage ne doit pas planter."""
    monkeypatch.setenv("MISTRAL_API_KEY", "test")
    for v in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)
    panne = {"active": True}
    _brancher_fausse_ia(monkeypatch, lambda req, corps, n: httpx.Response(503) if panne["active"] else None)
    _pipeline(etat)
    e = json.loads((etat / "public" / "edition.json").read_text())
    for s in e["sujets"].values():
        s["suivi"], s["precedent"] = "suite", {"date": "2026-11-22", "titre": "Hier"}
    (etat / "public" / "edition.json").write_text(json.dumps(e))
    from infodujour import edition

    panne["active"] = False
    assert edition.rattraper(force=True)
    e2 = json.loads((etat / "public" / "edition.json").read_text())
    assert e2["statut_ia"] == "complet"


def test_repli_sur_resume_prepare(etat):
    from infodujour.edition import _reutiliser, _reutiliser_approche

    cache = [{"article_ids": ["a1", "a2", "a3", "a4"], "titre": "T", "resume": "R [S1].", "controverse": False,
              "points_de_vue": [], "limites": "", "evolution": "", "ia_modele": "m", "sources": [],
              "cree_le": "2026-11-25T13:00:00Z"}]
    sujet = {"article_ids": ["a1", "a2", "a3", "b1", "b2", "b3", "b4"]}  # le sujet a grossi depuis midi
    assert not _reutiliser(dict(sujet), cache)
    assert _reutiliser_approche(sujet, cache)
    assert sujet["statut_ia"] == "ia" and sujet["resume_le"] == "2026-11-25T13:00:00Z"
    autre = {"article_ids": ["z1", "z2", "a1"]}
    assert not _reutiliser_approche(autre, cache)


def test_double_eclairage_conserve_dans_le_cache(etat):
    """Défaut du 23/12 : un résumé repris du cache perdait « Comment chaque bord en parle »."""
    from infodujour.edition import _memoriser_cache, _reutiliser
    from infodujour import stockage

    bord = {"gauche": [{"media": "A"}], "centre": [], "droite": [{"media": "B"}]}
    s = {"id": "s1", "article_ids": ["a1", "a2"], "statut_ia": "ia", "titre": "T", "resume": "R [S1].", "par_bord": bord,
         "developpement": [{"titre": "Les faits", "texte": "x"}], "sources": [{"cle": "S1", "extrait": "long"}]}
    _memoriser_cache([s], ["s1"])
    cache = stockage.lire_json("cache_resumes.json")
    assert "extrait" not in cache[0]["sources"][0]
    neuf = {"id": "s2", "article_ids": ["a1", "a2"]}
    assert _reutiliser(neuf, cache, "tops")
    assert neuf["par_bord"] == bord and neuf["developpement"]


def test_version_courte_non_reprise_dans_les_tops(etat):
    from infodujour.edition import _reutiliser

    cache = [{"article_ids": ["a1", "a2"], "niveau": "rubriques", "titre": "T", "resume": "R", "developpement": [], "sources": [], "cree_le": "2026-12-23T10:00:00Z"}]
    assert not _reutiliser({"article_ids": ["a1", "a2"]}, cache, "tops")
    assert _reutiliser({"article_ids": ["a1", "a2"]}, cache, "rubriques")


def test_chiffre_invente_refuse():
    from infodujour.ia import SortieSujet, valider

    sujet = {"sources": [{"cle": "S1", "bord": "centre", "titre": "75,000 people march, 1.2bn at stake", "chapo": "", "media": "BBC", "publie_le": "2026-12-21T10:00:00Z"}]}
    bon = SortieSujet(id="T1", titre="Une marche réunit 75 000 personnes", resume="Le 21 décembre 2026, 75 000 personnes ont défilé [S1]. L'enjeu porte sur 1,2 milliard, selon la BBC [S1].")
    assert valider(bon, sujet) == []
    faux = SortieSujet(id="T1", titre="Une marche réunit 90 000 personnes", resume="Le 21 décembre 2026, 90 000 personnes ont défilé [S1]. L'enjeu porte sur une somme importante [S1].")
    assert any("chiffre absent" in d for d in valider(faux, sujet))


def test_sujets_oublies_redemandes_en_lot(etat, monkeypatch):
    """L'IA ne renvoie parfois que le premier sujet du lot : les autres repartent dans un lot, pas un par un."""
    monkeypatch.setenv("MISTRAL_API_KEY", "test")
    for v in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)
    vus = {"n": 0}

    def comportement(requete, corps, n):
        d = fausse_ia(corps)
        if "sujets" in d and len(d["sujets"]) > 1 and vus["n"] == 0:
            vus["n"] = 1
            d["sujets"] = d["sujets"][:1]
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(d)}}]})
        return None

    _brancher_fausse_ia(monkeypatch, comportement)
    assert _pipeline(etat)["statut_ia"] == "complet"


def test_compteur_et_quota_du_jour(etat, monkeypatch):
    from infodujour import ia, stockage

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    for v in ("MISTRAL_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)

    def comportement(requete, corps, n):
        if requete.method == "GET":
            return httpx.Response(200, json={"data": []})
        if corps["model"] == "gemini-4-hydrogen":
            return httpx.Response(429, json=[{"error": {"details": [{"violations": [{"quotaId": "RequestsPerDayPerProjectPerModel", "quotaValue": "20"}]}]}}])
        if corps["model"] == "gemini-3.8-flash":
            return httpx.Response(503)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{\"ok\": 1}"}}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}})

    def gestion(req):
        return comportement(req, json.loads(req.content) if req.content else {}, 0)

    r = ia.Redacteur()
    r.client = httpx.Client(transport=httpx.MockTransport(gestion))
    r.fournisseurs[0].intervalle = 0
    reponse, nom, modele = r.demander("tops", "s", "c")
    assert reponse == {"ok": 1} and modele == "gemini-3.6-flash"
    r.terminer()
    lignes = {m["modele"]: m for m in stockage.lire_json("public/compteur_ia.json")["fournisseurs"][0]["modeles"]}
    assert lignes["gemini-4-hydrogen"]["epuise"] and lignes["gemini-4-hydrogen"]["quota"] == 20
    assert lignes["gemini-3.8-flash"]["sature"] == 1 and lignes["gemini-3.6-flash"]["jetons"] == 120
    # à l'exécution suivante du même jour, le modèle épuisé n'est plus sollicité
    r2 = ia.Redacteur()
    r2.client = r.client
    assert "gemini-4-hydrogen" not in r2._candidats(r2.fournisseurs[0], "tops")


def test_relecture_corrige(etat, monkeypatch):
    from infodujour import ia

    monkeypatch.setenv("MISTRAL_API_KEY", "test")
    for v in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)

    def comportement(requete, corps, n):
        d = fausse_ia(corps)
        if "T1" in d and "problemes" in d["T1"]:
            d["T1"] = {"problemes": [{"type": "fait", "passage": "x", "explication": "absent des extraits"}]}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(d)}}]})
        return None

    _brancher_fausse_ia(monkeypatch, comportement)
    e = _pipeline(etat)
    statuts = {s["relecture"]["statut"] for s in e["sujets"].values() if s.get("relecture")}
    assert "corrige" in statuts and e["statut_ia"] == "complet"


def test_fourre_tout_divise_et_doublons_fusionnes(etat):
    import numpy as np

    from infodujour.edition import _affiner
    from infodujour.classement import construire_sujets
    from infodujour import stockage

    now = stockage.iso(stockage.maintenant())
    medias = ["lemonde", "lefigaro", "bfmtv", "liberation", "lacroix", "europe1", "rfi", "20minutes"]
    arts = [{"id": f"a{k}", "url": f"https://x.fr/{k}", "source": medias[k], "titre": f"Titre {k}", "chapo": "Un chapô.", "publie_le": now,
             "categories": [], "opinion": False, "accroche": False, "langue": "fr"} for k in range(8)]
    v = np.eye(4)[[0, 0, 0, 1, 1, 1, 2, 2]] + 0.0
    groupes = [[0, 1], [2, 6], [3, 4, 5, 7]]
    v[2], v[6] = np.eye(4)[0], np.eye(4)[0]

    class FauxRedacteur:
        def trier(self, g, rubriques):
            return [{"perimetre": "france", "rubrique": "sport", "melange": len(t) == 4} for t in g]

        def doublons(self, g):
            petits = [k for k, t in enumerate(g) if len(t) == 2]
            return [(petits[0], petits[1])] if len(petits) == 2 else []

    sujets = _affiner(arts, v, "fastembed", groupes, construire_sujets(arts, groupes), FauxRedacteur())
    tailles = sorted(len(s["article_ids"]) for s in sujets)
    assert tailles == [1, 3, 4]
    assert all(s["perimetre"] == "france" and s["rubrique"] == "sport" for s in sujets if s["nb_medias"] >= 2)


def test_semaine(etat, monkeypatch):
    from datetime import date

    from infodujour import semaine, stockage

    for j in range(14, 21):
        stockage.ecrire_json(f"public/editions/2026-12-{j}.json", {
            "date": f"2026-12-{j}", "tops": {"france": ["s1"], "international": ["s2"]},
            "sujets": {k: {"titre": f"Sujet {k} jour {j}", "resume": f"Résumé du {j} décembre [S1].", "nb_medias": 5, "piste": k} for k in ("s1", "s2")}})

    class R:
        def _identifiants(self, *a):
            return {"T1": {"titre": "La semaine du sujet un", "synthese": "Le 14 décembre, le sujet commence. " * 4, "situation": "Le 20 décembre, il continue."}}, "m"

    s = semaine.generer(R(), date(2026, 12, 20))
    assert s["id"] == "2026-S51" and len(s["sujets"]) == 2 and len(s["sujets"][0]["jours"]) == 7
    assert s["sujets"][0]["statut_ia"] == "ia" and s["sujets"][1]["statut_ia"] == "sans_ia"
    assert (etat / "public" / "semaines" / "index.json").exists()


def test_edition_matin_courte_et_archives(etat, monkeypatch):
    for v in ("MISTRAL_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    from datetime import timedelta

    from infodujour import edition, stockage
    from infodujour.temps import heure_paris

    subprocess.run([sys.executable, str(RACINE / "outils" / "demo.py")], check=True,
                   env={**__import__("os").environ, "INFODUJOUR_ETAT": str(etat)})
    veille = (heure_paris().date() - timedelta(days=1)).isoformat()
    stockage.ecrire_json(f"public/editions/{veille}.json", {"sujets": {}})
    for moment in ("matin", "soir"):
        edition.regrouper_et_classer("edition", "planifie", moment)
        edition.rediger()
        e = edition.publier()
        if moment == "matin":
            assert all(len(r["sujets"]) <= 3 for r in e["rubriques"]) and e["fichier"].endswith("-matin")
    index = stockage.lire_json("public/index.json")
    assert [x["moment"] for x in index] == ["soir", "matin"]
    assert len(stockage.lire_json("public/pluralisme.json")) == 1
    assert set(stockage.lire_json("public/recherche.json")) == {x["fichier"] for x in index}


def test_lecture_respecte_les_refus(etat):
    from infodujour.lecture import Lecteur

    page = "<html><body><article>" + "<p>Une phrase de texte assez longue pour être retenue par l'extraction.</p>" * 12 + "</article></body></html>"

    def gestion(req):
        hote = req.url.host
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text={"refus.fr": "User-agent: Google-Extended\nDisallow: /\n", "tdm.fr": ""}.get(hote, "User-agent: *\nAllow: /\n"))
        return httpx.Response(200, text=page, headers={"tdm-reservation": "1"} if hote == "tdm.fr" else {})

    l = Lecteur(httpx.Client(transport=httpx.MockTransport(gestion)))
    l.lire([{"url": f"https://{h}/a", "source": "x"} for h in ("refus.fr", "tdm.fr")] + [{"url": "https://www.lemonde.fr/a", "source": "lemonde"}])
    assert not l.textes and l.bilan["refus_editeur"] == 2 and l.bilan["abonnes"] == 1


def test_fiches_wikipedia_pour_le_contexte(etat):
    """Les fiches servent au contexte, sont citées comme des sources et ne comptent pas dans l'équilibre des sensibilités."""
    from infodujour import encyclo
    from infodujour.ia import SortieSujet, appliquer, entree_ia, valider

    def gestion(req):
        return httpx.Response(200, json={"query": {"normalized": [{"from": "cour des comptes", "to": "Cour des comptes"}],
                                                   "pages": [{"title": "Cour des comptes", "extract": "La Cour des comptes est une juridiction financière créée en 1807. " * 4, "fullurl": "https://fr.wikipedia.org/x"},
                                                             {"title": "Mercure", "pageprops": {"disambiguation": ""}, "extract": "x" * 300}]}})

    class R:
        def fiches_utiles(self, g):
            return [["cour des comptes", "Mercure"] for _ in g]

    src = {"cle": "S1", "bord": "gauche", "media": "Libération", "orientation": "gauche", "orientation_libelle": "Gauche", "titre": "La Cour des comptes critique Mercure",
           "chapo": "Un rapport.", "url": "u", "opinion": False, "reprise": False, "langue": "fr", "publie_le": "2026-12-23T10:00:00Z"}
    sujet = {"id": "s1", "titre": "T", "resume": "", "sources": [dict(src)]}
    assert encyclo.documenter([sujet], R(), httpx.Client(transport=httpx.MockTransport(gestion))) == 1
    assert entree_ia(sujet, "T1")["sources"][1]["type"] == "encyclopédie"
    assert entree_ia(sujet, "T1")["rappels"] == ["S2"]
    sortie = SortieSujet(id="T1", titre="Un rapport de la Cour des comptes", resume="La Cour des comptes publie un rapport critique [S1]. Elle a été créée en 1807 [S2].", limites="Une seule sensibilité.")
    assert valider(sortie, sujet) == []
    appliquer(sujet, sortie, "x", "y")
    assert sujet["limites"]  # la fiche ne compte pas comme une autre sensibilité
    encyclo.retirer_inutilisees([sujet])
    assert len(sujet["sources"]) == 2
    sujet["resume"] = "Sans la fiche [S1]."
    encyclo.retirer_inutilisees([sujet])
    assert len(sujet["sources"]) == 1


def _edition_pour_recoupements(etat):
    """Travail minimal : trois sujets en Top France, une rubrique de deux sujets et une réserve."""
    from infodujour import stockage
    from infodujour.classement import construire_sujets, sources_du_sujet

    now = stockage.iso(stockage.maintenant())
    medias = ["lemonde", "lefigaro", "liberation", "bfmtv"]
    themes = ["Dates du scrutin présidentiel avancées", "Dates du scrutin présidentiel modifiées", "Ralliements autour de David Lisnard",
              "Grève des transports parisiens", "Budget de la recherche publique", "Réforme des lycées professionnels"]
    arts = [{"id": f"a{t}{k}", "url": f"https://x.fr/{t}{k}", "source": m, "titre": f"{themes[t]} selon {m}", "chapo": f"Un chapô sur le thème {t}. " * 3,
             "publie_le": now, "categories": [], "opinion": False, "accroche": False, "langue": "fr"} for t in range(6) for k, m in enumerate(medias)]
    stockage.ecrire_json("articles.json.gz", arts)
    par_id = {a["id"]: a for a in arts}
    sujets = construire_sujets(arts, [list(range(4 * t, 4 * t + 4)) for t in range(6)])
    for t, s in enumerate(sujets):
        s.update(score=1 - t / 10, perimetre="france", rubrique="politique", sources=sources_du_sujet(s, par_id, 8), titre=themes[t],
                 resume=f"{themes[t]} : version initiale [S1]. Élection présidentielle, calendrier, annonce.", statut_ia="ia", developpement=[], suivi="nouveau")
    ids = [s["id"] for s in sujets]
    travail = {"sujets": {s["id"]: s for s in sujets[:5]}, "reserves": {ids[5]: sujets[5]},
               "selection": {"tops": {"france": ids[:3], "international": []}, "rubriques": [{"id": "politique", "nom": "Politique", "sujets": ids[3:5]}],
                             "angles_morts": [], "priorite": ids[:5]}}
    return travail, ids


class _RedacteurRecoupements:
    fournisseurs = ["x"]

    def __init__(self, paires, echec=()):
        self.paires, self.echec, self.rediges, self.demandes = paires, echec, [], 0

    def _temps_restant(self):
        return 3600

    def fiches_utiles(self, groupes):
        return [[] for _ in groupes]

    def recoupements(self, sujets):
        self.demandes += 1
        titres = [s["titre"] for s in sujets]
        return [(titres.index(a), titres.index(b), n, p) for a, b, n, p in self.paires if a in titres and b in titres]

    def rediger(self, sujets, niveau, corrections=None):
        from infodujour.ia import entree_ia

        echecs = []
        for s in sujets:
            self.rediges.append((s["id"], niveau, entree_ia(s, "T1", niveau).get("angle"), s["id"] in (corrections or {})))
            if s["id"] in self.echec:
                echecs.append(s)
            else:
                s.update(titre="Réécrit " + s["id"], resume="Nouvelle version [S1].", statut_ia="ia")
        return echecs


def test_doublon_apres_redaction_fusionne(etat):
    from infodujour import recoupements

    travail, ids = _edition_pour_recoupements(etat)
    r = _RedacteurRecoupements([("Dates du scrutin présidentiel avancées", "Dates du scrutin présidentiel modifiées", "meme", "")])
    bilan = recoupements.verifier(travail, r, [])
    sel, sujets = travail["selection"], travail["sujets"]
    assert bilan["fusions"] == 1 and ids[1] not in sujets
    # le meilleur sujet des rubriques monte dans le Top, la réserve prend sa place : aucune case vide
    assert sel["tops"]["france"] == [ids[0], ids[2], ids[3]]
    assert sel["rubriques"][0]["sujets"] == [ids[4], ids[5]]
    assert [sujets[i]["rang"] for i in sel["tops"]["france"]] == [1, 2, 3]
    assert set(sel["priorite"]) == set(sujets)
    assert {x["url"][-2] for x in sujets[ids[0]]["sources"]} == {"0", "1"}  # articles des deux sujets
    assert {(i, n) for i, n, *_ in r.rediges} == {(ids[0], "tops"), (ids[3], "tops"), (ids[5], "rubriques")}
    absorbe = sujets[ids[0]]["absorbe"]

    # au passage suivant, la fusion déjà faite est reconnue sans nouvelle rédaction du sujet conservé
    travail, ids = _edition_pour_recoupements(etat)
    travail["sujets"][ids[0]]["absorbe"] = absorbe
    r = _RedacteurRecoupements([])
    recoupements.verifier(travail, r, [])
    assert ids[1] not in travail["sujets"] and ids[0] not in [i for i, *_ in r.rediges]


def test_doublon_echec_de_redaction(etat):
    """Si l'IA échoue après la fusion, on garde le texte d'origine, les liens du doublon, et aucun sujet vide."""
    from infodujour import recoupements

    travail, ids = _edition_pour_recoupements(etat)
    r = _RedacteurRecoupements([("Dates du scrutin présidentiel avancées", "Dates du scrutin présidentiel modifiées", "meme", "")], echec=[f"{i}" for i in ids])
    recoupements.verifier(travail, r, [])
    garde = travail["sujets"][ids[0]]
    assert "version initiale" in garde["resume"] and len({x["cle"] for x in garde["sources"]}) == len(garde["sources"]) == 8
    assert ids[5] not in travail["sujets"] and all(s["statut_ia"] == "ia" for s in travail["sujets"].values())
    assert set(travail["selection"]["priorite"]) == set(travail["sujets"])


def test_recoupement_recentre(etat):
    from infodujour import recoupements

    travail, ids = _edition_pour_recoupements(etat)
    paire = ("Dates du scrutin présidentiel avancées", "Ralliements autour de David Lisnard", "recoupe", "Le maire de Cannes reçoit deux ralliements.")
    r = _RedacteurRecoupements([paire])
    bilan = recoupements.verifier(travail, r, [])
    assert bilan == {"fusions": 0, "recentres": 1} and len(travail["sujets"]) == 5
    (sid, niveau, angle, corrige), = r.rediges
    assert (sid, niveau, corrige) == (ids[2], "tops", True) and "Le maire de Cannes" in angle
    # un sujet proche mais sans fait commun n'est pas touché : trop peu de mots partagés
    travail, ids = _edition_pour_recoupements(etat)
    travail["sujets"][ids[3]]["resume"] = "Métros arrêtés mardi [S1]."
    r = _RedacteurRecoupements([("Dates du scrutin présidentiel avancées", "Grève des transports parisiens", "meme", "")])
    assert recoupements.verifier(travail, r, [])["fusions"] == 0


def test_noms_propres_compares_aux_articles():
    from infodujour.noms import Noms

    arts = [{"titre": t, "chapo": c} for t, c in [
        ("Jean-Luc Mélenchon veut limoger le gouverneur", "Le chef de La France insoumise, Jean-Luc Mélenchon, l'a annoncé mardi."),
        ("Volodymyr Zelensky à Paris", "Le président Volodymyr Zelensky est reçu à l'Élysée."), ("Zelenskyy meets Macron", "President Volodymyr Zelenskyy said."),
        ("Marine Le Pen et Jean-Marie Le Pen", "Selon Marine Le Pen, le procès de Jean-Marie Le Pen est une page tournée."),
        ("Les Jeux Olympiques de Los Angeles", "Les Jeux Olympiques se préparent."), ("Le ministre répond", "Selon le ministre, la face cachée du projet de loi est connue du ministre."),
    ] * 3]
    noms = Noms(arts)

    def sujet(resume, k=0):
        return {"titre": "Un titre", "resume": resume, "sources": [{**arts[k], "extrait": arts[k]["chapo"]}], "statut_ia": "ia",
                "developpement": [{"titre": "Les faits", "texte": resume}]}

    s = sujet("Selon Jean-Louise Mélenchon, le gouverneur doit partir [S1].")
    assert noms.verifier(s) and s["resume"] == "Selon Jean-Luc Mélenchon, le gouverneur doit partir [S1]."
    assert "Jean-Luc" in s["developpement"][0]["texte"] and s["_noms_absents"] == []
    # graphies attestées, homonymes et noms sans équivalent proche : jamais modifiés
    for texte, k in (("Volodymyr Zelensky a parlé.", 1), ("Jean-Marie Le Pen est cité.", 3), ("Les Jeux Paralympiques approchent.", 4), ("Emmanuel Macron a répondu.", 2)):
        s = sujet(texte, k)
        assert noms.verifier(s) == [] and s["resume"] == texte
    s = sujet("Gaspard Tournelle a répondu.", 0)
    assert noms.verifier(s) == [] and s["_noms_absents"] == ["Gaspard Tournelle"]
