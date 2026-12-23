"""Ligne de commande : python -m infodujour <commande>

Commandes :
  planifier          décide des étapes à exécuter (utilisé par le workflow GitHub)
  collecter          lit les flux RSS et les API
  regrouper          regroupe les articles en sujets et les classe (--mode edition|preparation)
  rediger            rédige les sujets retenus (IA, puis repli sans IA)
  publier            écrit l'édition dans etat/public/
  rattraper          relance l'IA sur les sujets restés sans IA (--forcer)
  audio              génère l'édition audio (si activée)
  site               assemble le site à publier (--sortie _site)
  verifier-flux      teste chaque flux du catalogue et affiche un rapport
  diagnostic         teste des flux candidats, la lecture des articles libres et les modèles d'IA
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import sys
from pathlib import Path

from . import stockage
from .config import reglages
from .config import DOSSIER_ETAT, RACINE


def _site(sortie: str) -> None:
    dest = Path(sortie)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(RACINE / "site", dest)
    public = DOSSIER_ETAT / "public"
    if public.exists():
        shutil.copytree(public, dest / "donnees")
    else:
        (dest / "donnees").mkdir()
    depot = os.environ.get("GITHUB_REPOSITORY", "")
    (dest / "config.json").write_text(json.dumps({
        "depot": depot,
        "workflow": "infodujour.yml",
        "branche": os.environ.get("GITHUB_REF_NAME", "main"),
        "heure_edition": reglages()["planning"].get("edition", "18:00"),
        "heure_matin": (reglages()["planning"].get("matin") or {}).get("heure", "") if (reglages()["planning"].get("matin") or {}).get("actif") else "",
    }, ensure_ascii=False), encoding="utf-8")
    (dest / ".nojekyll").write_text("")
    print(f"Site assemblé dans {dest}")


def _verifier_flux() -> int:
    from .collecte import _lire_flux
    from .config import sources
    import httpx

    async def tout():
        sem = asyncio.Semaphore(10)
        async with httpx.AsyncClient(timeout=20, follow_redirects=True,
                                     headers={"User-Agent": "InfoDuJour/1.0 (verification)"}) as client:
            return await asyncio.gather(*[_lire_flux(client, s, {}, sem, 48) for s in sources() if s.flux])

    resultats = asyncio.run(tout())
    noms = {s.id: s.nom for s in sources()}
    lignes = ["| Média | Résultat | Articles (48 h) |", "| --- | --- | --- |"]
    ko = 0
    for sid, articles, erreur in sorted(resultats, key=lambda r: (r[2] is None, r[0])):
        if erreur or not articles:
            ko += 1
        lignes.append(f"| {noms.get(sid, sid)} | {'❌ ' + erreur if erreur else ('⚠️ aucun article récent' if not articles else '✅')} | {len(articles)} |")
    rapport = f"### Vérification des flux : {len(resultats) - ko} OK, {ko} à revoir\n\n" + "\n".join(lignes)
    print(rapport)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(rapport + "\n")
    return 0


def _diagnostic() -> int:
    """Teste des flux candidats, la lecture des articles en accès libre et les modèles d'IA de la clé."""
    import calendar
    import time
    from collections import Counter, defaultdict

    import feedparser
    import httpx

    from .collecte import AGENT
    from .config import reglages, sources
    from .lecture import Lecteur

    candidats = RACINE / "config" / "flux_candidats.txt"
    with httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": AGENT}) as c:
        for ligne in candidats.read_text(encoding="utf-8").splitlines() if candidats.exists() else []:
            if not ligne.strip() or ligne.startswith("#"):
                continue
            try:
                r = c.get(ligne.strip())
                f = feedparser.parse(r.content)
                e = f.entries[0] if f.entries else {}
                acces = ""
                if f.entries:  # l'éditeur accepte-t-il la lecture du texte complet ?
                    essai = Lecteur()
                    liens = [x.get("link", "") for x in f.entries[:3] if x.get("link")]
                    essai.lire([{"url": u, "source": ""} for u in liens])
                    acces = " LISIBLE " + str([len(t) for t in essai.textes.values()]) if essai.textes else " refus : " + "; ".join(sorted(set(essai.raisons.values())))
                recents = sum(1 for x in f.entries if (d := x.get("published_parsed") or x.get("updated_parsed")) and time.time() - calendar.timegm(d) < 7 * 86400)
                print(f"FLUX {r.status_code} {len(f.entries):3} articles, {recents} sur 7 j | {ligne.strip()} |{acces} | {e.get('title', '')[:70]}")
            except Exception as exc:
                print(f"FLUX ERREUR {type(exc).__name__} | {ligne.strip()}")
        for f in reglages()["ia"]["fournisseurs"]:
            cle = os.environ.get(f["cle_env"], "")
            if cle:
                r = c.get(f["url"].rsplit("/chat/completions", 1)[0] + "/models", headers={"Authorization": f"Bearer {cle}"})
                ids = [m.get("id", "") for m in r.json().get("data", [])] if r.status_code == 200 else []
                garde = [i for i in ids if i.endswith(":free")] if f.get("gratuit_seulement") else [i for i in ids if "flash" in i or "gemma" in i or "gemini-4" in i or "helium" in i]
                print(f"MODELES {f['nom']} HTTP {r.status_code} : {garde}")
    articles = sorted(stockage.charger_articles().values(), key=lambda a: a["publie_le"], reverse=True)
    par = defaultdict(list)
    for a in articles:
        if len(par[a["source"]]) < 3:
            par[a["source"]].append(a)
    lecteur = Lecteur()
    lecteur.lire([a for l in par.values() for a in l])
    for s in sources():
        if par.get(s.id):
            l = par[s.id]
            print(f"LECTURE {s.id:14} {[len(lecteur.textes[a['url']]) if a['url'] in lecteur.textes else lecteur.raisons.get(a['url']) for a in l]} chapo {[len(a['chapo']) for a in l]}")
    print("BILAN", lecteur.bilan)
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s : %(message)s")
    p = argparse.ArgumentParser(prog="infodujour")
    sp = p.add_subparsers(dest="commande", required=True)
    pl = sp.add_parser("planifier")
    pl.add_argument("--evenement", default=os.environ.get("GITHUB_EVENT_NAME", "schedule"))
    pl.add_argument("--mode", default=os.environ.get("MODE_DEMANDE", ""))
    pl.add_argument("--forcer", default=os.environ.get("FORCER", "false"))
    sp.add_parser("collecter")
    rg = sp.add_parser("regrouper")
    rg.add_argument("--mode", default="edition", choices=["edition", "preparation"])
    rg.add_argument("--declenchement", default="planifie")
    rg.add_argument("--moment", default="")
    sp.add_parser("rediger")
    sp.add_parser("publier")
    rt = sp.add_parser("rattraper")
    rt.add_argument("--forcer", action="store_true")
    sp.add_parser("audio")
    st = sp.add_parser("site")
    st.add_argument("--sortie", default="_site")
    sp.add_parser("verifier-flux")
    sp.add_parser("diagnostic")
    a = p.parse_args(argv)

    if a.commande == "planifier":
        from .planif import decider, ecrire_sorties

        ecrire_sorties(decider(a.evenement, a.mode, str(a.forcer).lower() == "true"))
    elif a.commande == "collecter":
        from .collecte import collecter
        from .vecteurs import precalculer

        collecter()
        try:
            from .classement import fenetre_articles

            n = precalculer(fenetre_articles(stockage.charger_articles()))
            if n:
                logging.info("%s vecteurs précalculés", n)
        except Exception as exc:  # le précalcul est une optimisation : jamais bloquant
            logging.warning("Précalcul des vecteurs ignoré : %s", exc)
    elif a.commande == "regrouper":
        from .edition import regrouper_et_classer

        regrouper_et_classer(a.mode, a.declenchement, a.moment or None)
    elif a.commande == "rediger":
        from .edition import rediger

        rediger()
    elif a.commande == "publier":
        from .edition import publier

        e = publier()
        if e:
            print(f"Édition {e['id']} publiée : IA {e['couverture_ia']['ia']}/{e['couverture_ia']['total']}")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"publie={'true' if e else 'false'}\n")
    elif a.commande == "rattraper":
        from .edition import rattraper

        change = rattraper(a.forcer)
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"modifie={'true' if change else 'false'}\n")
    elif a.commande == "audio":
        from .audio import generer

        generer()
    elif a.commande == "site":
        _site(a.sortie)
    elif a.commande == "verifier-flux":
        return _verifier_flux()
    elif a.commande == "diagnostic":
        return _diagnostic()
    return 0


if __name__ == "__main__":
    sys.exit(main())
