// Bat News — application (PWA) sans dépendance ni étape de compilation.
// Les données viennent des fichiers JSON publiés dans « donnees/ » par le workflow GitHub Actions.

const BORDS = [
  { id: "gauche", nom: "Gauche et centre-gauche" },
  { id: "centre", nom: "Centre et non partisans" },
  { id: "droite", nom: "Droite et centre-droit" },
];
const NOMS_BORDS_COURTS = { gauche: "gauche", centre: "centre", droite: "droite" };
const RUBRIQUES_DEFAUT = [
  ["politique", "Politique"], ["economie", "Économie & Finance"], ["technologie", "Technologie"],
  ["sciences-environnement", "Sciences & Environnement"], ["sante", "Santé"], ["culture", "Culture"],
  ["sport", "Sport"], ["societe", "Société"],
];
const ETAPES = ["Planification", "Collecte", "Regroupement et classement", "Rédaction IA", "Publication", "Mise en ligne"];

const etat = {
  config: { depot: "", workflow: "infodujour.yml", branche: "main" },
  derniere: null,   // dernière édition publiée
  edition: null,    // édition affichée (dernière ou archive)
  sources: null,
  pluralisme: null,
  index: null,
  recherche: null,
  semaines: null,
  compteur: null,
  suiviRafraichissement: null,
};

// ------------------------------------------------------------------ préférences locales
const prefs = (() => {
  let p = {};
  try { p = JSON.parse(localStorage.getItem("idj-prefs") || "{}"); } catch { p = {}; }
  return {
    get: (k, d) => (k in p ? p[k] : d),
    set: (k, v) => { p[k] = v; try { localStorage.setItem("idj-prefs", JSON.stringify(p)); } catch { /* stockage indisponible */ } },
  };
})();

// ------------------------------------------------------------------ outils
const $ = (sel, racine = document) => racine.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const sansAccents = (s) => String(s || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();

async function lireJSON(chemin, frais = false) {
  const r = await fetch(chemin + (frais ? `?t=${Date.now()}` : ""), { cache: frais ? "no-store" : "default" });
  if (!r.ok) throw new Error(`${chemin} : ${r.status}`);
  return r.json();
}

function dateLongue(iso) {
  const d = new Date(iso.length === 10 ? iso + "T12:00:00" : iso);
  return d.toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
}
function heure(iso) {
  return new Date(iso).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
}
function dateCourte(iso) {
  return new Date(iso.slice(0, 10) + "T12:00:00").toLocaleDateString("fr-FR", { weekday: "short", day: "numeric", month: "short" });
}
// nom du fichier d'archive d'une édition (« 2026-12-23 » le soir, « 2026-12-23-matin » le matin)
const fichierDe = (e) => e?.fichier || e?.date || "";
const lienSujet = (id, cle = "", fichier = fichierDe(etat.edition)) => `#/sujet/${fichier}/${id}${cle ? "/" + cle : ""}`;
const nomEdition = (fichier) => `${dateLongue(fichier.slice(0, 10))}${fichier.endsWith("-matin") ? " (matin)" : ""}`;
function ilYa(iso) {
  const min = Math.round((Date.now() - new Date(iso)) / 60000);
  if (min < 60) return `il y a ${min} min`;
  const h = Math.round(min / 60);
  return h < 24 ? `il y a ${h} h` : `le ${new Date(iso).toLocaleDateString("fr-FR")}`;
}

function nomRubrique(id) {
  const r = (etat.sources?.rubriques || []).find((x) => x.id === id) || RUBRIQUES_DEFAUT.find(([i]) => i === id);
  return r ? (r.nom || r[1]) : id;
}

// résumé avec renvois [S1, S2] transformés en petits liens vers les sources
function avecRenvois(texte, sujetId, cliquable = true) {
  return esc(texte).replace(/\s*\[(\s*S\d+(?:\s*[,;]\s*S\d+)*\s*)\]/g, (_, g) => {
    const cles = g.split(/[,;]/).map((c) => c.trim());
    return "\u00a0" + cles.map((c) => cliquable
      ? `<a class="ref" href="${lienSujet(sujetId, c)}" title="Voir la source ${c}">${c}</a>`
      : `<span class="ref">${c}</span>`).join("");
  }).replace(/« /g, "«\u00a0").replace(/(\S) ([»:;!?%€])/g, "$1\u00a0$2");  // espaces insécables
}

function correspondMotsCles(s) {
  const mots = prefs.get("motsCles", []);
  if (!mots.length) return false;
  const texte = sansAccents(`${s.titre} ${s.resume} ${(s.mots_cles || []).join(" ")}`);
  return mots.some((m) => m && texte.includes(sansAccents(m)));
}

// ------------------------------------------------------------------ pastilles et badges
// Seules les exceptions sont signalées : un sujet sans pastille est un sujet nouveau, bien couvert et rédigé par l'IA.
function badgeIA(s) {
  if (s.statut_ia === "ia") return "";
  if (s.statut_ia === "en_attente") return `<span class="badge badge-attente" title="${esc(s.motif_ia)} — un nouvel essai par l'IA est programmé. Résumé automatique en attendant.">⏳ IA en attente</span>`;
  return `<span class="badge badge-sans-ia" title="${esc(s.motif_ia || "Résumé automatique")} — résumé composé d'extraits des articles, sans IA.">⚠ Sans IA</span>`;
}

function badges(s) {
  const b = [badgeIA(s)];
  if (s.controverse || (s.points_de_vue || []).length) b.push(`<span class="badge badge-debat" title="Sujet en débat : plusieurs points de vue sont présentés">Débat</span>`);
  if (s.suivi === "suite") b.push(`<span class="badge badge-suite" title="Sujet déjà présent ${s.precedent ? "le " + dateCourte(s.precedent.date) : "les jours précédents"}">Suite</span>`);
  if (s.source_unique) b.push(`<span class="badge badge-unique" title="Un seul média a traité ce sujet : information non confirmée par d'autres médias">Source unique</span>`);
  else if (Object.keys(s.bords || {}).length === 1) b.push(`<span class="badge badge-partielle" title="Sujet couvert par une seule sensibilité">Couverture partielle</span>`);
  if (s.angle_mort) b.push(`<span class="badge badge-partielle" title="Sujet couvert surtout par les médias de ${s.angle_mort}">Angle mort : surtout ${s.angle_mort}</span>`);
  const html = b.filter(Boolean).join("");
  return html ? `<div class="badges">${html}</div>` : "";
}

function barreBords(s) {
  const total = Object.values(s.bords || {}).reduce((a, b) => a + b, 0) || 1;
  const parts = BORDS.map((b) => (s.bords?.[b.id] ? `<span class="b-${b.id}" style="width:${(100 * s.bords[b.id]) / total}%"></span>` : "")).join("");
  const texte = BORDS.map((b) => `${NOMS_BORDS_COURTS[b.id]} ${s.bords?.[b.id] || 0}`).join(", ");
  return `<div class="barre-bords" role="img" aria-label="Médias par sensibilité : ${texte}" title="Médias : ${texte}">${parts}</div>`;
}

// ------------------------------------------------------------------ sujets lus
// « lus » : piste du sujet -> date de l'édition où il a été lu pour la dernière fois
const lusCetteEdition = (s) => (prefs.get("lusEdition", {})[fichierDe(etat.edition)] || []).includes(s.id);
function marquerLu(s) {
  const lus = prefs.get("lus", {});
  lus[s.piste || s.id] = etat.edition.date;
  const cles = Object.keys(lus);
  if (cles.length > 400) cles.slice(0, cles.length - 400).forEach((k) => delete lus[k]);
  prefs.set("lus", lus);
  const parEdition = prefs.get("lusEdition", {});
  const f = fichierDe(etat.edition);
  parEdition[f] = [...new Set([...(parEdition[f] || []), s.id])];
  Object.keys(parEdition).sort().slice(0, -6).forEach((k) => delete parEdition[k]);
  prefs.set("lusEdition", parEdition);
}

// ------------------------------------------------------------------ contenu détaillé d'un sujet
function blocReperes(s, maxi = 5) {
  if (!s.reperes?.length) return "";
  return `<dl class="reperes">${s.reperes.slice(0, maxi).map((r) => `<div><dt>${esc(r.valeur)}</dt><dd>${esc(r.libelle)} ${r.sources.map((c) => `<a class="ref" href="${lienSujet(s.id, c)}">${c}</a>`).join("")}</dd></div>`).join("")}</dl>`;
}
function blocDeveloppement(s) {
  if (!s.developpement?.length) return "";
  return `<div class="developpement">${s.developpement.map((p) => `<h3>${esc(p.titre)}</h3>${p.texte.split(/\n+/).map((t) => `<p>${avecRenvois(t, s.id)}</p>`).join("")}`).join("")}</div>`;
}
function blocInconnues(s) {
  if (!s.inconnues?.length) return "";
  return `<div class="inconnues"><h3>Ce qu'on ne sait pas encore</h3><ul>${s.inconnues.map((x) => `<li>${avecRenvois(x, s.id)}</li>`).join("")}</ul></div>`;
}
function blocNotions(s) {
  if (!s.notions?.length) return "";
  return `<section class="bloc"><h2>Pour comprendre</h2>${s.notions.map((n) => `<p class="notion"><strong>${esc(n.terme)}.</strong> ${esc(n.texte)}
    <a href="${esc(n.url)}" target="_blank" rel="noopener noreferrer">Wikipédia</a></p>`).join("")}</section>`;
}
function blocFil(s) {
  const fil = (s.fil || []).filter((x) => x.id);
  if (!fil.length) return "";
  return `<section class="bloc"><h2>Le fil du sujet</h2><ol class="fil">${fil.map((x) => `<li><span>${dateCourte(x.date)}</span>
    <a href="${lienSujet(x.id, "", x.fichier || x.date)}">${esc(x.titre)}</a></li>`).join("")}</ol></section>`;
}

// ------------------------------------------------------------------ carte de sujet
function carte(s, rang) {
  const lus = prefs.get("lus", {});
  const lu = lusCetteEdition(s);
  const dejaLu = !lu && s.suivi === "suite" && lus[s.piste] && lus[s.piste] < etat.edition.date;
  const surligne = correspondMotsCles(s);
  const reprises = s.depeches ? ` · dont ${s.depeches} reprise${s.depeches > 1 ? "s" : ""} de dépêche` : "";
  const suite = blocDeveloppement(s) + blocInconnues(s);
  return `
  <article class="carte${surligne ? " surlignee" : ""}${lu ? " lue" : ""}" data-id="${s.id}">
    <button class="carte-titre" type="button" aria-expanded="false" aria-controls="corps-${s.id}">
      ${rang ? `<span class="rang" aria-hidden="true">${rang}</span>` : ""}
      <span class="carte-titre-texte">
        ${badges(s)}
        <span class="titre">${esc(s.titre)}</span>
        ${dejaLu ? `<span class="deja-lu">Sujet suivi, du nouveau depuis votre lecture</span>` : ""}
      </span>
      <span class="carte-lu" aria-label="Lu" ${lu ? "" : "hidden"}>✓</span>
      <span class="carte-chevron" aria-hidden="true">›</span>
    </button>
    <div class="carte-corps" id="corps-${s.id}" hidden>
      ${s.evolution ? `<p class="evolution"><strong>Ce qui a changé :</strong> ${esc(s.evolution)}</p>` : ""}
      <p class="resume">${avecRenvois(s.resume, s.id)}</p>
      ${s.resume_le ? `<p class="resume-date">Résumé rédigé à ${heure(s.resume_le)} : le sujet a pu évoluer depuis.</p>` : ""}
      ${blocReperes(s, 3)}
      ${suite ? `<button class="bouton bouton-suite" type="button" aria-expanded="false">Lire le développement</button><div class="carte-suite" hidden>${suite}</div>` : ""}
      ${barreBords(s)}
      <div class="carte-pied">
        <span>${s.nb_medias} média${s.nb_medias > 1 ? "s" : ""}${reprises}</span>
        <a href="${lienSujet(s.id)}">${(s.points_de_vue || []).length ? "Points de vue et sources" : "Fiche complète et sources"} →</a>
      </div>
    </div>
  </article>`;
}

function deplier(el, ouvrir) {
  el.querySelector(".carte-corps").hidden = !ouvrir;
  el.querySelector(".carte-titre").setAttribute("aria-expanded", String(ouvrir));
  el.classList.toggle("depliee", ouvrir);
}
function deplierSuite(el, ouvrir) {
  const b = el.querySelector(".bouton-suite");
  if (!b) return;
  el.querySelector(".carte-suite").hidden = !ouvrir;
  b.setAttribute("aria-expanded", String(ouvrir));
  b.textContent = ouvrir ? "Replier le développement" : "Lire le développement";
}

function brancherCartes(racine) {
  racine.querySelectorAll(".carte[data-id]").forEach((el) => {
    el.querySelector(".carte-titre").addEventListener("click", () => {
      const ouvrir = el.querySelector(".carte-corps").hidden;
      deplier(el, ouvrir);
      const s = etat.edition.sujets[el.dataset.id];
      if (ouvrir && s && !lusCetteEdition(s)) {
        marquerLu(s);
        el.classList.add("lue");
        el.querySelector(".carte-lu").hidden = false;
        majProgression();
      }
    });
    el.querySelector(".bouton-suite")?.addEventListener("click", () => {
      const ouvrir = el.querySelector(".carte-suite").hidden;
      deplierSuite(el, ouvrir);
      if (!ouvrir) el.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
  });
  racine.querySelectorAll("[data-aller]").forEach((b) => b.addEventListener("click", () => {
    const el = racine.querySelector(`.carte[data-id="${b.dataset.aller}"]`);
    if (!el) return;
    if (el.querySelector(".carte-corps").hidden) el.querySelector(".carte-titre").click();
    const haut = el.getBoundingClientRect().top + window.scrollY - ($(".entete")?.offsetHeight || 0) - 8;
    window.scrollTo({ top: haut, behavior: "smooth" });
  }));
}

function progression(ids) {
  const sujets = ids.map((id) => etat.edition.sujets[id]).filter(Boolean);
  const n = sujets.filter(lusCetteEdition).length;
  return n ? `${n} lu${n > 1 ? "s" : ""} sur ${sujets.length}` : "";
}
function majProgression() {
  const p = $(".progression");
  if (p) p.textContent = progression(p.dataset.ids.split(","));
}

function listeCartes(ids, numeroter = false) {
  const sujets = ids.map((id) => etat.edition.sujets[id]).filter(Boolean);
  if (!sujets.length) return `<p class="vide">Aucun sujet pour le moment.</p>`;
  return `<div class="liste">${sujets.map((s, k) => carte(s, numeroter ? k + 1 : null)).join("")}</div>`;
}

// ------------------------------------------------------------------ bandeaux
function parisMaintenant() {
  const d = new Date();
  return {
    jour: d.toLocaleDateString("sv-SE", { timeZone: "Europe/Paris" }),
    minutes: (() => { const [h, m] = d.toLocaleTimeString("fr-FR", { timeZone: "Europe/Paris", hour: "2-digit", minute: "2-digit" }).split(":").map(Number); return h * 60 + m; })(),
  };
}

const enMinutes = (hhmm) => { const [h, m] = String(hhmm).split(":").map(Number); return h * 60 + m; };
const enHeure = (min) => `${Math.floor(min / 60)} h${min % 60 ? " " + String(min % 60).padStart(2, "0") : ""}`;
function minutesParis(iso) {
  const [h, m] = new Date(iso).toLocaleTimeString("fr-FR", { timeZone: "Europe/Paris", hour: "2-digit", minute: "2-digit" }).split(":").map(Number);
  return h * 60 + m;
}

// Mention de l'actualisation : terminée (avec l'heure), à venir, en cours ou en retard.
function bandeauActualisation(e) {
  if (!etat.derniere || e.id !== etat.derniere.id) return "";
  const p = parisMaintenant();
  const debut = enMinutes(etat.config.heure_edition || "18:00");
  const matin = etat.config.heure_matin ? enMinutes(etat.config.heure_matin) : null;
  const dujour = e.date === p.jour;
  const bandeau = (genre, icone, texte) => `<div class="bandeau bandeau-${genre}" role="status"><span class="icone">${icone}</span><span>${texte}</span></div>`;
  if (dujour && minutesParis(e.genere_le) >= debut) {
    const fin = e.rattrape_le ? ` Résumés IA ${e.statut_ia === "complet" ? "complétés" : "mis à jour"} à ${heure(e.rattrape_le)}.` : "";
    return bandeau("ok", "✓", `<strong>Actualisation du soir terminée à ${heure(e.genere_le)}.</strong>${fin}`);
  }
  if (p.minutes >= debut + 90) {
    return `<div class="bandeau bandeau-partiel" role="status"><span class="icone">!</span><span><strong>L'édition de ${enHeure(debut)} est en retard.</strong> Elle paraîtra dès que GitHub lancera le traitement.</span>
      <button class="bouton" type="button" id="lancer-retard">Lancer</button></div>`;
  }
  if (p.minutes >= debut) return bandeau("info", "↻", `<strong>Actualisation du soir en cours</strong>, prête en général avant ${enHeure(debut + 60)}.`);
  if (dujour) return bandeau("ok", "✓", `<strong>Édition ${e.moment === "matin" ? "du matin parue" : "rafraîchie"} à ${heure(e.genere_le)}.</strong> Prochaine ce soir vers ${enHeure(debut)}.`);
  if (matin !== null && p.minutes < matin + 60) return bandeau("info", "i", `Prochaine édition ce matin vers <strong>${enHeure(matin)}</strong>.`);
  return bandeau("info", "i", `Prochaine actualisation aujourd'hui vers <strong>${enHeure(debut)}</strong>.`);
}

function bandeaux() {
  const zone = $("#bandeaux");
  const e = etat.edition;
  const html = [];
  const route = location.hash.replace(/^#\/?/, "").split("/")[0];
  // les bandeaux ne concernent que les pages d'une édition
  if (!e || !["", "edition", "international", "rubriques", "angles-morts", "sujet"].includes(route)) { zone.innerHTML = ""; return; }
  if (etat.derniere && e.id !== etat.derniere.id) {
    html.push(`<div class="bandeau bandeau-info"><span class="icone">i</span><span>Édition archivée : <strong>${nomEdition(fichierDe(e))}</strong>.</span><button class="bouton" type="button" id="revenir-jour">Revenir au jour</button></div>`);
  }
  if (route === "sujet") { zone.innerHTML = html.join(""); brancherBandeaux(); return; }
  const suivi = bandeauActualisation(e);
  if (suivi) html.push(suivi);
  if (e.statut_ia === "partiel") {
    const attente = Object.values(e.sujets).some((s) => s.statut_ia === "en_attente");
    html.push(`<div class="bandeau bandeau-partiel" role="status"><span class="icone">!</span><span><strong>Traitement IA incomplet : ${e.couverture_ia.ia} sujets sur ${e.couverture_ia.total}.</strong>
      Les sujets marqués « Sans IA » ont un résumé automatique composé d'extraits.${attente ? " Un nouvel essai par l'IA est programmé." : ""}</span></div>`);
  } else if (e.statut_ia === "aucun") {
    html.push(`<div class="bandeau bandeau-aucun" role="status"><span class="icone">!</span><span><strong>IA indisponible, édition en mode automatique.</strong>
      Résumés composés d'extraits des articles ; les points de vue sont présentés bord par bord.</span></div>`);
  }
  if (etat.nouvelle) {
    html.push(`<div class="bandeau bandeau-info"><span class="icone">↻</span><span>Une nouvelle édition est disponible.</span><button class="bouton" type="button" id="charger-nouvelle">Afficher</button></div>`);
  }
  const mots = prefs.get("motsCles", []);
  if (mots.length && e.id === etat.derniere?.id) {
    const n = Object.values(e.sujets).filter(correspondMotsCles).length;
    if (n) html.push(`<div class="bandeau bandeau-info"><span class="icone">★</span><span>${n} sujet${n > 1 ? "s correspondent" : " correspond"} à vos mots-clés suivis (surlignés).</span></div>`);
  }
  zone.innerHTML = html.join("");
  brancherBandeaux();
}

function brancherBandeaux() {
  $("#charger-nouvelle")?.addEventListener("click", async () => { etat.nouvelle = false; await chargerDerniere(true); afficher(); });
  $("#lancer-retard")?.addEventListener("click", demanderRafraichissement);
  $("#revenir-jour")?.addEventListener("click", () => {
    etat.edition = etat.derniere;
    if (location.hash.replace(/^#\/?/, "") === "") afficher(); else location.hash = "#/";
  });
}

function pointsEssentiel(e, perimetre) {
  const ess = e.essentiel || {};
  if (ess[perimetre]) return ess[perimetre];
  if (ess.texte) {  // ancien format : un paragraphe, découpé en phrases
    return { statut_ia: ess.statut_ia, points: ess.texte.split(/(?<=[.!?])\s+(?=[A-ZÀ-ÖØ-Þ«"])/).filter((p) => p.trim().length > 20) };
  }
  return null;
}

// la une du journal : la ville, la feuille et le titre (pages France et International)
function laUne() {
  const e = etat.edition;
  return `<div class="ciel" aria-hidden="true"><svg class="ville"><use href="#ville"/></svg><svg class="ville ville-2"><use href="#ville"/></svg>
      <svg class="feuilles" viewBox="0 0 400 40" preserveAspectRatio="none"><path class="f3" d="M0 30 400 0V40H0Z"/><path class="f2" d="M0 28 400 9V40H0Z"/><path class="f1" d="M0 25 400 18V40H0Z"/></svg></div>
    <div class="manchette">
      <span class="etiquette">Édition du ${e.moment === "matin" ? "matin" : "soir"}</span>
      <div class="cadre-titre"><svg class="titre-journal" role="img" aria-label="Bat News"><use href="#titre-journal"/></svg></div>
      <p class="ours"><span class="date">${dateLongue(e.date)}</span><span>${e.stats.medias_actifs} médias</span><span>${heure(e.genere_le)}</span></p>
    </div>`;
}

function teteEdition(perimetre = null) {
  const e = etat.edition;
  const ess = perimetre ? pointsEssentiel(e, perimetre) : null;
  const tops = perimetre ? e.tops[perimetre] || [] : [];
  // chaque phrase renvoie à son sujet : identifiants fournis, sinon même ordre que le Top 10 (anciennes éditions)
  const ids = ess?.ids || (ess?.points?.length === Math.min(5, tops.length) ? tops.slice(0, 5) : []);
  return `${perimetre ? "" : `
    <div class="tete-edition">
      <span class="date">${dateLongue(e.date)}</span>
      <span class="meta">Édition ${e.moment === "matin" ? "du matin, " : ""}de ${heure(e.genere_le)} · ${e.stats.articles} articles de ${e.stats.medias_actifs} médias</span>
    </div>`}
    ${ess && ess.points?.length ? `<section class="essentiel" aria-label="L'essentiel">
      <h2>L'essentiel ${perimetre === "france" ? "en France" : "à l'international"} ${ess.statut_ia === "ia" ? "" : `<span class="badge badge-sans-ia" title="Titres des principaux sujets, sans synthèse IA">⚠ Titres seuls</span>`}</h2>
      <ul>${ess.points.map((p, k) => `<li>${ids[k] ? `<button type="button" data-aller="${esc(ids[k])}">${avecRenvois(p, "", false)}</button>` : avecRenvois(p, "", false)}</li>`).join("")}</ul>
      ${e.audio && perimetre === "france" ? `<div class="ecoute"><strong>Écouter l'édition${e.audio_minutes ? ` (${e.audio_minutes} min)` : ""}</strong>
        <span>L'essentiel, puis les 5 premiers sujets de France et de l'international, lus par une voix de synthèse.</span><audio controls preload="none" src="donnees/${esc(e.audio)}"></audio></div>` : ""}
    </section>` : ""}`;
}

// ------------------------------------------------------------------ pages
function pageAccueil(perimetre) {
  const e = etat.edition;
  const ids = e.tops[perimetre] || [];
  return `${teteEdition(perimetre)}
    <div class="titre-liste"><h1>Top ${ids.length || 10} ${perimetre === "france" ? "France" : "International"}</h1><span class="progression" data-ids="${ids.join(",")}">${progression(ids)}</span></div>
    <div class="top">${listeCartes(ids, true)}</div>
    <p class="fin" aria-hidden="true"></p>`;
}

function ordreRubriques() {
  const connues = (etat.edition?.rubriques || []).map((r) => r.id);
  const ordre = prefs.get("ordreRubriques", connues).filter((id) => connues.includes(id));
  connues.forEach((id) => { if (!ordre.includes(id)) ordre.push(id); });
  const masquees = new Set(prefs.get("rubriquesMasquees", []));
  return ordre.filter((id) => !masquees.has(id));
}

function pageRubriques() {
  const e = etat.edition;
  const par = Object.fromEntries(e.rubriques.map((r) => [r.id, r]));
  const ouverte = sessionStorage.getItem("idj-rubrique-ouverte") || "";
  const blocs = ordreRubriques().map((id) => par[id]).filter((r) => r && r.sujets.length).map((r) => {
    const ouvert = r.id === ouverte;
    return `
    <section class="rubrique${ouvert ? " ouverte" : ""}" id="rub-${r.id}">
      <button class="rub-bouton" type="button" aria-expanded="${ouvert}" aria-controls="rub-contenu-${r.id}" data-rubrique="${r.id}">
        <span class="rub-nom">${esc(r.nom)}</span>
        <span class="rub-compte">${progression(r.sujets) || `${r.sujets.length} sujet${r.sujets.length > 1 ? "s" : ""}`}</span>
        <span class="rub-chevron" aria-hidden="true">›</span>
      </button>
      <div class="rub-contenu" id="rub-contenu-${r.id}" ${ouvert ? "" : "hidden"}>${listeCartes(r.sujets)}</div>
    </section>`;
  }).join("");
  return `${teteEdition()}<h1>Rubriques</h1>
    <p class="intro">Les sujets des Tops n'y sont pas répétés. Ordre et affichage : <a href="#/reglages">Réglages</a>.</p>
    <div class="rubriques-liste">${blocs || `<p class="vide">Aucune rubrique à afficher.</p>`}</div>`;
}

function brancherRubriques() {
  const entete = document.querySelector(".entete");
  document.querySelectorAll(".rub-bouton").forEach((b) => b.addEventListener("click", () => {
    const section = b.closest(".rubrique");
    const ouvrir = !section.classList.contains("ouverte");
    // une seule rubrique ouverte à la fois : son bouton reste visible en haut de l'écran pour la refermer
    document.querySelectorAll(".rubrique.ouverte").forEach((autre) => {
      autre.classList.remove("ouverte");
      autre.querySelector(".rub-bouton").setAttribute("aria-expanded", "false");
      autre.querySelector(".rub-contenu").hidden = true;
    });
    if (ouvrir) {
      section.classList.add("ouverte");
      b.setAttribute("aria-expanded", "true");
      section.querySelector(".rub-contenu").hidden = false;
      sessionStorage.setItem("idj-rubrique-ouverte", b.dataset.rubrique);
    } else {
      sessionStorage.removeItem("idj-rubrique-ouverte");
    }
    const haut = section.getBoundingClientRect().top + window.scrollY - (entete ? entete.offsetHeight : 0) - 6;
    window.scrollTo({ top: Math.max(haut, 0), behavior: "smooth" });
  }));
}

function pageAnglesMorts() {
  const e = etat.edition;
  return `<h1>Angles morts</h1>
    <p class="intro">Sujets couverts massivement par les médias d'un seul bord et peu ou pas par l'autre. Les comparer aide à
    repérer ce que chaque famille de presse met en avant… ou laisse de côté.</p>
    ${listeCartes(e.angles_morts || [])}`;
}

function pageSujet(id, cle) {
  const e = etat.edition;
  const s = e.sujets[id];
  if (!s) return `<p class="vide">Ce sujet n'existe pas dans l'édition affichée. <a href="#/">Retour</a></p>`;
  marquerLu(s);
  const parCle = Object.fromEntries(s.sources.map((x) => [x.cle, x]));
  const nbArticles = s.sources.filter((x) => !x.encyclopedie).length;
  const refs = (liste) => (liste || []).map((c) => parCle[c] ? `<a class="ref" href="${lienSujet(s.id, c)}">${c} ${esc(parCle[c].media)}</a>` : "").join(" ");
  let pdv = "";
  if ((s.points_de_vue || []).length) {
    pdv = `<section class="bloc"><h2>Points de vue en présence</h2><div class="colonnes">${s.points_de_vue.map((p) => `
      <div class="pdv"><strong>${esc(p.position)}</strong>${esc(p.synthese)}<div>${refs(p.sources)}</div></div>`).join("")}</div></section>`;
  }
  if (s.par_bord) {
    pdv += `<section class="bloc"><h2>Comment chaque bord en parle</h2><div class="colonnes">${BORDS.map((b) => `
      <div class="colonne c-${b.id}"><h3>${b.nom}</h3>${(s.par_bord[b.id] || []).map((x) => `
        <p class="extrait"><span class="media">${esc(x.media)}${x.opinion ? " · tribune" : ""}</span>
        <a href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">${esc(x.titre)}</a>${x.chapo ? `<br>${esc(x.chapo)}` : ""}</p>`).join("") || `<p class="vide">Aucun média de ce bord.</p>`}</div>`).join("")}</div></section>`;
  }
  const sourcesHtml = s.sources.map((x) => `
    <li id="src-${x.cle}">
      <span class="cle">${x.cle}</span><strong>${esc(x.media)}</strong>
      <span class="etiquettes"><span class="etiq"><span class="puce b-${x.bord}"></span>${esc(x.orientation_libelle)}</span>
        ${x.opinion ? `<span class="etiq">Tribune / opinion</span>` : ""}${x.reprise ? `<span class="etiq">Reprise de dépêche</span>` : ""}
        ${x.payant ? `<span class="etiq etiq-payant" title="Article souvent réservé aux abonnés">Abonnés</span>` : ""}${x.langue !== "fr" ? `<span class="etiq">${esc(x.langue.toUpperCase())}</span>` : ""}</span>
      <div><a class="titre-source" href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">${esc(x.titre)}</a></div>
      ${x.chapo ? `<div>${esc(x.encyclopedie && x.chapo.length > 300 ? x.chapo.slice(0, 300).replace(/\s\S*$/, "") + "…" : x.chapo)}</div>` : ""}
      ${x.publie_le ? `<small>${ilYa(x.publie_le)}</small>` : ""}
    </li>`).join("");
  const infoIA = s.statut_ia === "ia"
    ? `Résumé rédigé par l'IA (${esc(s.ia_modele || "")}) à partir des extraits ci-dessous, puis vérifié automatiquement : sources citées, chiffres présents dans les extraits, neutralité du vocabulaire, équilibre des points de vue.${{
      conforme: ` Relu par un second modèle (${esc(s.relecture?.modele)}), sans réserve.`,
      corrige: ` Corrigé après relecture par un second modèle (${esc(s.relecture?.modele)}).`,
      reserve: ` Réserve du second modèle (${esc(s.relecture?.modele)}) : ${esc(s.relecture?.note)}`,
    }[s.relecture?.statut] || ""}`
    : `Résumé automatique composé d'extraits des articles, sans IA. Motif : ${esc(s.motif_ia || "—")}.${s.statut_ia === "en_attente" ? " Un nouvel essai par l'IA est programmé." : ""}`;
  const depot = etat.config.depot;
  const signaler = depot ? `https://github.com/${depot}/issues/new?labels=biais&title=${encodeURIComponent("Biais signalé : " + s.titre)}&body=${encodeURIComponent(`Édition : ${e.id}\nSujet : ${s.titre}\n\nRésumé :\n${s.resume}\n\nCe qui me semble biaisé :\n`)}` : "";
  setTimeout(() => { if (cle) document.getElementById("src-" + cle)?.scrollIntoView({ behavior: "smooth", block: "center" }); }, 50);
  return `<article class="detail">
    <button class="retour" type="button" id="retour">← Retour</button>
    ${badges(s)}
    <h1>${esc(s.titre)}</h1>
    <p class="intro">${s.perimetre === "france" ? "France" : "International"} · ${esc(nomRubrique(s.rubrique))} · ${s.nb_medias} média${s.nb_medias > 1 ? "s" : ""} · dernier article ${ilYa(s.dernier)}</p>
    ${s.evolution ? `<p class="evolution"><strong>Ce qui a changé${s.precedent ? " depuis le " + dateCourte(s.precedent.date) : ""} :</strong> ${esc(s.evolution)}</p>` : ""}
    <p class="resume">${avecRenvois(s.resume, s.id)}</p>
    ${s.limites ? `<p class="limites">${esc(s.limites)}</p>` : ""}
    ${s.source_unique ? `<p class="limites">Un seul média a traité ce sujet : information non confirmée par d'autres médias.</p>` : ""}
    ${blocReperes(s)}
    ${blocDeveloppement(s)}
    ${blocInconnues(s)}
    ${barreBords(s)}
    ${pdv}
    ${blocNotions(s)}
    ${blocFil(s)}
    <section class="bloc"><h2>Sources (${nbArticles} article${nbArticles > 1 ? "s" : ""}, ${s.nb_medias} média${s.nb_medias > 1 ? "s" : ""} sur le sujet)</h2><ul class="sources-liste">${sourcesHtml}</ul></section>
    <p class="intro" style="font-size:.96rem">${infoIA}</p>
    <div class="actions-detail">
      ${signaler ? `<a class="bouton" href="${signaler}" target="_blank" rel="noopener">Signaler un biais</a>` : ""}
      ${navigator.share ? `<button class="bouton" type="button" id="partager">Partager</button>` : ""}
    </div>
  </article>`;
}

function graphiquePluralisme(series) {
  if (!series?.length) return `<p class="vide">L'historique se construit au fil des éditions.</p>`;
  const lignes = [...series].reverse().map((p) => {
    const total = BORDS.reduce((a, b) => a + (p.bords[b.id] || 0), 0) || 1;
    const parts = BORDS.map((b) => {
      const pc = Math.round((100 * (p.bords[b.id] || 0)) / total);
      return pc ? `<span class="seg b-${b.id}" style="width:${pc}%" title="${NOMS_BORDS_COURTS[b.id]} : ${pc} %">${pc >= 9 ? pc + " %" : ""}</span>` : "";
    }).join("");
    const d = new Date(p.date + "T12:00:00").toLocaleDateString("fr-FR", { day: "numeric", month: "short" });
    return `<div class="eq-ligne"><span class="eq-date">${d}</span><span class="eq-barre" role="img"
      aria-label="${d} : ${BORDS.map((b) => `${NOMS_BORDS_COURTS[b.id]} ${Math.round((100 * (p.bords[b.id] || 0)) / total)} %`).join(", ")}">${parts}</span></div>`;
  }).join("");
  return `<p class="legende-bords" style="font-size:.95rem;flex-wrap:wrap">${BORDS.map((b) => `<span><span class="puce b-${b.id}"></span>${b.nom}</span>`).join("")}</p>
    <div class="equilibre">${lignes}</div>
    <p class="aide">Part des liens affichés par sensibilité, édition la plus récente en haut. Un équilibre parfait serait proche d'un tiers chacun.</p>`;
}

function pageSources() {
  const src = etat.sources;
  if (!src) return `<p class="vide">Informations sur les sources indisponibles.</p>`;
  const rep = src.repartition_articles || {};
  const max = Math.max(1, ...Object.values(rep));
  const total = Object.values(rep).reduce((a, b) => a + b, 0);
  const ordreOrient = src.orientations.map((o) => o.id);
  const catalogue = [...src.catalogue].sort((a, b) => ordreOrient.indexOf(a.orientation) - ordreOrient.indexOf(b.orientation) || a.nom.localeCompare(b.nom));
  const dernier = etat.pluralisme?.[etat.pluralisme.length - 1];
  return `<h1>Nos sources</h1>
    <p class="intro">Bat News lit chaque heure les flux de ${src.catalogue.filter((c) => c.actif).length} médias aux lignes éditoriales variées.
    Chaque média compte pour une voix, quel que soit son nombre d'articles. Les orientations sont indicatives et modifiables.</p>
    <section class="bloc"><h2>Articles collectés sur 30 heures (${total})</h2><div class="repartition">${src.orientations.map((o) => `
      <div class="ligne"><span>${esc(o.libelle)}</span><span class="jauge"><span style="width:${(100 * (rep[o.id] || 0)) / max}%"></span></span><span>${rep[o.id] || 0}</span></div>`).join("")}</div></section>
    <section class="bloc"><h2>Équilibre des liens affichés (30 dernières éditions)</h2>${graphiquePluralisme(etat.pluralisme)}
      ${dernier?.alertes?.length ? `<p class="limites">Alerte d'équilibre : ${dernier.alertes.map(esc).join(" ; ")}</p>` : `<p class="intro" style="font-size:.96rem">Aucune alerte d'équilibre sur la dernière édition.</p>`}
      ${dernier ? `<p class="intro" style="font-size:.96rem">Dernière édition : diversité moyenne ${Math.round(dernier.diversite_moyenne * 100)} %, sujets à couverture partielle ${Math.round(dernier.part_couverture_partielle * 100)} %, sujets avec points de vue ${Math.round(dernier.part_points_de_vue * 100)} %.</p>` : ""}
    </section>
    <section class="bloc"><h2>Catalogue</h2><div style="overflow-x:auto"><table>
      <thead><tr><th>Média</th><th>Orientation</th><th>Pays</th><th>État du flux</th></tr></thead>
      <tbody>${catalogue.map((c) => `<tr><td>${esc(c.nom)}${c.payant ? ` <span class="etiq etiq-payant">Abonnés</span>` : ""}</td><td>${esc(c.orientation_libelle)}</td><td>${esc(c.pays)}</td>
        <td>${!c.actif ? "désactivé" : c.alerte ? `<span class="etat-ko" title="${esc(c.erreur || "")}">✗ en échec (${c.echecs} fois)</span>` : c.dernier_succes ? `<span class="etat-ok">✓</span> ${ilYa(c.dernier_succes)}` : (c.erreur ? `<span class="etat-ko">✗ ${esc(c.erreur)}</span>` : "—")}</td></tr>`).join("")}</tbody>
    </table></div>
    ${etat.config.depot ? `<p class="aide">Modifier le catalogue : <a href="https://github.com/${etat.config.depot}/edit/${etat.config.branche}/config/sources.yaml" target="_blank" rel="noopener">éditer sources.yaml sur GitHub</a> (pris en compte à l'exécution suivante).</p>` : ""}
    </section>`;
}

function pageArchives() {
  const idx = etat.index || [];
  return `<h1>Archives</h1><p class="intro">Les éditions sont conservées un an.</p>
    <input id="recherche" class="champ" type="search" placeholder="Rechercher un sujet, un nom, un lieu…" aria-label="Rechercher dans les archives" autocomplete="off">
    <div id="resultats"></div>
    <div class="archives" id="liste-archives">${idx.map((e) => { const f = fichierDe(e); return `<a href="#/edition/${f}"><span>${nomEdition(f)}</span>
      <span class="intro">${e.statut_ia === "complet" ? "" : e.statut_ia === "partiel" ? `IA ${e.couverture_ia.ia}/${e.couverture_ia.total}` : "sans IA"}</span></a>`; }).join("") || `<p class="vide">Aucune archive.</p>`}</div>`;
}

function brancherArchives() {
  const champ = $("#recherche");
  if (!champ) return;
  const chercher = async () => {
    const mots = sansAccents(champ.value).split(/\s+/).filter((m) => m.length > 1);
    $("#liste-archives").hidden = mots.length > 0;
    const zone = $("#resultats");
    if (!mots.length) { zone.innerHTML = ""; return; }
    if (!etat.recherche) {
      zone.innerHTML = `<p class="chargement">Chargement de l'index…</p>`;
      etat.recherche = await lireJSON("donnees/recherche.json", true).catch(() => null);
    }
    if (!etat.recherche) { zone.innerHTML = `<p class="vide">L'index de recherche sera disponible après la prochaine édition.</p>`; return; }
    const vus = new Set();
    const trouves = [];
    for (const [f, lignes] of Object.entries(etat.recherche)) {
      for (const [id, titre, rubrique] of lignes) {
        const cle = f.slice(0, 10) + titre;
        if (!vus.has(cle) && mots.every((m) => sansAccents(titre + " " + nomRubrique(rubrique)).includes(m))) { vus.add(cle); trouves.push({ f, id, titre }); }
      }
      if (trouves.length > 80) break;
    }
    zone.innerHTML = `<p class="intro">${trouves.length > 80 ? "Plus de 80 sujets trouvés, les plus récents d'abord" : `${trouves.length} sujet${trouves.length > 1 ? "s" : ""} trouvé${trouves.length > 1 ? "s" : ""}`}.</p>
      <ol class="fil">${trouves.slice(0, 80).map((x) => `<li><span>${dateCourte(x.f)}</span><a href="${lienSujet(x.id, "", x.f)}">${esc(x.titre)}</a></li>`).join("")}</ol>`;
  };
  champ.addEventListener("input", () => { sessionStorage.setItem("idj-recherche", champ.value); clearTimeout(champ._t); champ._t = setTimeout(chercher, 200); });
  champ.value = sessionStorage.getItem("idj-recherche") || "";
  return champ.value ? chercher() : null;
}

function pageSemaine(semaine) {
  if (!semaine) return `<h1>La semaine</h1><p class="vide">Le récapitulatif paraît chaque dimanche avec l'édition du soir.</p>`;
  const bloc = (perimetre, nom) => {
    const l = semaine.sujets.filter((s) => s.perimetre === perimetre);
    return l.length ? `<h2 class="titre-section">${nom}</h2><div class="liste">${l.map((s, k) => `
      <details class="carte semaine"><summary><span class="titre">${esc(s.titre)}</span></summary>
        <p class="resume">${esc(s.synthese)}</p>
        ${s.situation ? `<p class="evolution"><strong>En fin de semaine :</strong> ${esc(s.situation)}</p>` : ""}
        <ol class="fil">${s.jours.map((j) => `<li><span>${dateCourte(j.date)}</span><a href="${lienSujet(j.id, "", j.fichier)}">${esc(j.titre)}</a></li>`).join("")}</ol>
      </details>`).join("")}</div>` : "";
  };
  const autres = (etat.semaines || []).filter((x) => x.id !== semaine.id).slice(0, 12);
  return `<h1>La semaine</h1><p class="intro">Du ${dateCourte(semaine.debut)} au ${dateCourte(semaine.fin)} : les sujets qui ont le plus duré dans les Tops, à partir des ${semaine.nb_editions} éditions publiées.</p>
    ${bloc("france", "En France")}${bloc("international", "À l'international")}
    ${autres.length ? `<section class="bloc"><h2>Semaines précédentes</h2><div class="archives">${autres.map((x) => `<a href="#/semaine/${x.id}"><span>Du ${dateCourte(x.debut)} au ${dateCourte(x.fin)}</span></a>`).join("")}</div></section>` : ""}`;
}

const NOMS_FUSEAUX = { "America/Los_Angeles": "chaque jour vers 9 h", UTC: "chaque nuit vers 1 h" };
function pageIA() {
  const c = etat.compteur;
  if (!c?.fournisseurs?.length) return `<h1>Compteur d'IA</h1><p class="vide">Le compteur sera disponible après la prochaine édition.</p>`;
  const jauge = (m) => {
    const pc = m.epuise ? 100 : m.quota ? Math.min(100, Math.round((100 * m.utilises) / m.quota)) : 0;
    return `<div class="ia-ligne"><div class="ia-tete"><span>${esc(m.modele.replace(/^.*\//, "").replace(/:free$/, ""))}</span>
      <span>${m.utilises}${m.quota ? ` / ${m.quota}` : ""}${m.epuise ? " · quota atteint" : ""}</span></div>
      <div class="jauge${pc >= 90 ? " pleine" : ""}"><span style="width:${pc}%"></span></div>
      ${m.sature || m.erreur ? `<small>${m.ok} réussi${m.ok > 1 ? "s" : ""}${m.sature ? `, ${m.sature} modèle saturé` : ""}${m.erreur ? `, ${m.erreur} en erreur` : ""}</small>` : ""}</div>`;
  };
  const maxi = Math.max(1, ...c.historique.map((h) => h.ok + h.sature + h.erreur));
  return `<h1>Compteur d'IA</h1>
    <p class="intro">Appels gratuits utilisés aujourd'hui, relevés à ${heure(c.genere_le)}. Un appel rédige 2 ou 3 sujets.</p>
    ${c.fournisseurs.map((f) => `<section class="bloc"><h2>${esc(f.nom)}</h2>
      ${f.quota_total ? `<p class="ia-total"><strong>${Math.round((100 * f.utilises_total) / f.quota_total)} %</strong> utilisés : ${f.utilises_total} appel${f.utilises_total > 1 ? "s" : ""} sur ${f.quota_total}. Remise à zéro ${NOMS_FUSEAUX[f.fuseau] || "chaque jour"}.</p>` : ""}
      ${f.modeles.filter((m) => m.utilises || m.quota).map(jauge).join("")}</section>`).join("")}
    <section class="bloc"><h2>Derniers jours</h2><div class="ia-histo">${[...c.historique].reverse().map((h) => `<div class="eq-ligne"><span class="eq-date">${dateCourte(h.jour)}</span>
      <span class="ia-barre"><span class="ia-ok" style="width:${(100 * h.ok) / maxi}%"></span><span class="ia-ko" style="width:${(100 * (h.sature + h.erreur)) / maxi}%"></span></span><span>${h.ok}</span></div>`).join("")}</div>
      <p class="aide">En couleur : appels réussis. En gris : appels sans réponse (modèle saturé ou erreur).</p></section>
    <p class="aide">Les quotas de Google ne sont pas publiés officiellement : ce sont des valeurs constatées, corrigées automatiquement dès que Google en indique une autre.</p>`;
}

function pagePlus() {
  const lien = (h, titre, texte) => `<a href="${h}"><span><strong>${titre}</strong><small>${texte}</small></span><span aria-hidden="true">›</span></a>`;
  return `<h1>Plus</h1><div class="archives menu-plus">
    ${lien("#/angles-morts", "Angles morts", "Les sujets vus surtout par un seul bord")}
    ${lien("#/archives", "Archives et recherche", "Retrouver une édition ou un sujet")}
    ${lien("#/sources", "Nos sources", "Les médias suivis et l'équilibre des sensibilités")}
    ${lien("#/ia", "Compteur d'IA", "Ce qui est utilisé et ce qui reste de l'IA gratuite")}
    ${lien("#/reglages", "Réglages", "Rubriques, mots-clés, taille du texte, bouton Rafraîchir")}</div>`;
}

function pageReglages() {
  const rub = etat.edition?.rubriques?.map((r) => [r.id, r.nom]) || RUBRIQUES_DEFAUT;
  const noms = Object.fromEntries(rub);
  const ordre = prefs.get("ordreRubriques", rub.map((r) => r[0])).filter((id) => noms[id]);
  rub.forEach(([id]) => { if (!ordre.includes(id)) ordre.push(id); });
  const masquees = new Set(prefs.get("rubriquesMasquees", []));
  const theme = prefs.get("theme", "auto");
  return `<div class="reglages"><h1>Réglages</h1>
    <p class="intro">Ces réglages sont enregistrés sur cet appareil uniquement.</p>
    <fieldset><legend>Rubriques</legend><ul class="ordre-rubriques">${ordre.map((id, k) => `
      <li data-id="${id}"><input type="checkbox" ${masquees.has(id) ? "" : "checked"} aria-label="Afficher ${esc(noms[id])}"><span class="nom">${esc(noms[id])}</span>
      <button type="button" data-sens="-1" ${k === 0 ? "disabled" : ""} aria-label="Monter">↑</button><button type="button" data-sens="1" ${k === ordre.length - 1 ? "disabled" : ""} aria-label="Descendre">↓</button></li>`).join("")}</ul></fieldset>
    <fieldset><legend>Mots-clés suivis</legend>
      <label for="mots">Mots-clés séparés par des virgules</label>
      <input id="mots" type="text" value="${esc(prefs.get("motsCles", []).join(", "))}" placeholder="ex. retraites, Ukraine, intelligence artificielle">
      <p class="aide">Les sujets correspondants sont surlignés. Le classement reste le même pour tous : il ne s'adapte jamais à vos lectures.</p>
      <label><input id="notif" type="checkbox" ${prefs.get("notifications", false) ? "checked" : ""}> Me prévenir quand une nouvelle édition contient un mot-clé (si l'application est ouverte ou installée)</label>
    </fieldset>
    <fieldset><legend>Affichage</legend>
      <label><input type="radio" name="theme" value="auto" ${theme === "auto" ? "checked" : ""}> Thème automatique</label>
      <label><input type="radio" name="theme" value="clair" ${theme === "clair" ? "checked" : ""}> Clair, papier journal</label>
      <label><input type="radio" name="theme" value="sombre" ${theme === "sombre" ? "checked" : ""}> Sombre, édition de nuit</label>
      <label for="taille">Taille du texte</label>
      <select id="taille" class="champ">${[["93.75", "Petite"], ["100", "Normale"], ["112.5", "Grande"], ["125", "Très grande"]].map(([v, n]) => `<option value="${v}" ${String(prefs.get("taille", "100")) === v ? "selected" : ""}>${n}</option>`).join("")}</select>
      <button class="bouton" type="button" id="oublier-lus" style="margin-top:8px">Effacer l'historique de lecture</button>
    </fieldset>
    <fieldset><legend>Rafraîchissement à la demande</legend>
      <p class="aide">Le bouton « Rafraîchir » demande à GitHub de lancer une nouvelle édition. Il faut pour cela un jeton d'accès personnel
      (« fine-grained token ») limité à ce dépôt, avec la permission <strong>Actions : lecture et écriture</strong>. Le jeton reste sur cet appareil.</p>
      <label for="depot">Dépôt GitHub (propriétaire/nom)</label>
      <input id="depot" type="text" value="${esc(prefs.get("depot", etat.config.depot))}" placeholder="votre-compte/info-du-jour">
      <label for="jeton">Jeton d'accès GitHub</label>
      <input id="jeton" type="password" value="${esc(prefs.get("jeton", ""))}" autocomplete="off" placeholder="github_pat_…">
      <div class="actions-detail">
        <button class="bouton" type="button" id="enregistrer-jeton">Enregistrer et tester</button>
        <button class="bouton" type="button" id="completer-ia">Compléter les résumés IA maintenant</button>
        ${etat.config.depot ? `<a class="bouton" href="https://github.com/${etat.config.depot}/actions" target="_blank" rel="noopener">Historique des exécutions</a>` : ""}
      </div>
      <p class="aide" id="resultat-jeton"></p>
    </fieldset></div>`;
}

function brancherReglages() {
  const liste = $(".ordre-rubriques");
  const lireOrdre = () => [...liste.querySelectorAll("li")].map((li) => li.dataset.id);
  liste?.addEventListener("click", (ev) => {
    const b = ev.target.closest("button");
    if (!b) return;
    const ordre = lireOrdre();
    const i = ordre.indexOf(b.closest("li").dataset.id);
    const j = i + Number(b.dataset.sens);
    [ordre[i], ordre[j]] = [ordre[j], ordre[i]];
    prefs.set("ordreRubriques", ordre);
    afficher();
  });
  liste?.addEventListener("change", () => {
    prefs.set("rubriquesMasquees", [...liste.querySelectorAll("li")].filter((li) => !li.querySelector("input").checked).map((li) => li.dataset.id));
  });
  $("#mots")?.addEventListener("change", (ev) => prefs.set("motsCles", ev.target.value.split(",").map((m) => m.trim()).filter(Boolean)));
  $("#notif")?.addEventListener("change", async (ev) => {
    if (ev.target.checked && "Notification" in window) {
      const r = await Notification.requestPermission();
      ev.target.checked = r === "granted";
    }
    prefs.set("notifications", ev.target.checked);
  });
  document.querySelectorAll('input[name="theme"]').forEach((r) => r.addEventListener("change", () => { prefs.set("theme", r.value); appliquerTheme(); }));
  $("#taille")?.addEventListener("change", (ev) => { prefs.set("taille", ev.target.value); appliquerTheme(); });
  $("#oublier-lus")?.addEventListener("click", () => { prefs.set("lus", {}); prefs.set("lusEdition", {}); $("#oublier-lus").textContent = "Historique effacé"; });
  $("#enregistrer-jeton")?.addEventListener("click", async () => {
    prefs.set("depot", $("#depot").value.trim());
    prefs.set("jeton", $("#jeton").value.trim());
    const sortie = $("#resultat-jeton");
    sortie.textContent = "Test en cours…";
    try {
      const r = await github(`/repos/${depot()}/actions/workflows/${etat.config.workflow}`);
      sortie.textContent = `✓ Accès vérifié : workflow « ${r.name} » trouvé.`;
    } catch (e) { sortie.textContent = "✗ " + e.message; }
  });
  $("#completer-ia")?.addEventListener("click", () => lancer("rattrapage"));
}

// ------------------------------------------------------------------ GitHub : rafraîchissement à la demande
const depot = () => prefs.get("depot", "") || etat.config.depot;

async function github(chemin, options = {}) {
  const jeton = prefs.get("jeton", "");
  if (!jeton) throw new Error("Aucun jeton GitHub enregistré (Réglages).");
  const r = await fetch("https://api.github.com" + chemin, {
    ...options,
    headers: { Accept: "application/vnd.github+json", Authorization: `Bearer ${jeton}`, "X-GitHub-Api-Version": "2022-11-28", ...(options.headers || {}) },
  });
  if (r.status === 204) return {};
  const corps = await r.json().catch(() => ({}));
  if (!r.ok) {
    const msg = { 401: "jeton refusé ou expiré", 403: "jeton sans la permission Actions (écriture)", 404: "dépôt ou workflow introuvable (vérifiez le nom du dépôt et les droits du jeton)" }[r.status];
    throw new Error(msg || corps.message || `erreur ${r.status}`);
  }
  return corps;
}

function dialogue(html) {
  const d = $("#dialogue");
  d.innerHTML = html;
  if (!d.open) d.showModal();
  return d;
}

async function demanderRafraichissement() {
  if (!prefs.get("jeton", "") || !depot()) {
    const d = dialogue(`<h2>Rafraîchir l'édition</h2><p>Pour lancer une édition depuis l'application, enregistrez d'abord un jeton GitHub dans les réglages.
      Les éditions automatiques continuent sans cela (chaque matin vers 7 h et chaque soir vers 18 h).</p>
      <div class="boutons-dialogue"><button class="bouton" value="annuler">Fermer</button><a class="bouton bouton-plein" href="#/reglages">Aller aux réglages</a></div>`);
    d.querySelector("button").onclick = () => d.close();
    d.querySelector("a").onclick = () => d.close();
    return;
  }
  const e = etat.derniere;
  const recente = e && Date.now() - new Date(e.genere_le) < 30 * 60000;
  const d = dialogue(`<h2>Lancer une nouvelle édition ?</h2>
    <p>La collecte, le regroupement et la rédaction prennent environ 10 à 25 minutes. L'édition actuelle reste lisible pendant ce temps.</p>
    ${recente ? `<p class="limites">La dernière édition date de ${ilYa(e.genere_le)}. Un délai de 30 minutes est prévu entre deux rafraîchissements pour ménager le quota d'IA.</p>
      <label><input type="checkbox" id="forcer"> Lancer quand même</label>` : ""}
    <div class="boutons-dialogue"><button class="bouton" id="annuler">Annuler</button><button class="bouton bouton-plein" id="confirmer">Lancer</button></div>`);
  $("#annuler", d).onclick = () => d.close();
  $("#confirmer", d).onclick = () => lancer("edition", $("#forcer", d)?.checked);
}

async function lancer(mode, forcer = false) {
  const debut = new Date(Date.now() - 15000);
  const d = dialogue(`<h2>${mode === "edition" ? "Nouvelle édition en cours" : "Complément des résumés IA"}</h2><p id="etat-run">Envoi de la demande à GitHub…</p>
    <ul class="etapes" id="etapes"></ul><div class="boutons-dialogue"><button class="bouton" id="fermer">Continuer en arrière-plan</button></div>`);
  $("#fermer", d).onclick = () => d.close();
  $("#btn-rafraichir").disabled = true;
  try {
    await github(`/repos/${depot()}/actions/workflows/${etat.config.workflow}/dispatches`, {
      method: "POST", body: JSON.stringify({ ref: etat.config.branche || "main", inputs: { mode, forcer: forcer ? "true" : "false" } }),
    });
  } catch (e) {
    $("#etat-run", d).textContent = "Impossible de lancer : " + e.message;
    $("#btn-rafraichir").disabled = false;
    return;
  }
  suivreExecution(debut, mode);
}

async function suivreExecution(debut, mode) {
  const ancienne = etat.derniere?.id;
  let run = null;
  for (let k = 0; k < 400; k++) {
    await new Promise((r) => setTimeout(r, run ? 5000 : 3000));
    try {
      if (!run) {
        const runs = await github(`/repos/${depot()}/actions/workflows/${etat.config.workflow}/runs?event=workflow_dispatch&per_page=5`);
        run = (runs.workflow_runs || []).find((r) => new Date(r.created_at) >= debut) || null;
        if (!run) { majDialogue("En attente du démarrage par GitHub…"); continue; }
      }
      const [r, jobs] = await Promise.all([github(`/repos/${depot()}/actions/runs/${run.id}`), github(`/repos/${depot()}/actions/runs/${run.id}/jobs`)]);
      const etapes = {};
      for (const job of jobs.jobs || []) {
        for (const st of job.steps || []) etapes[st.name] = st;
        if (job.name === "Mise en ligne") etapes["Mise en ligne"] = { status: job.status, conclusion: job.conclusion };
      }
      afficherEtapes(etapes, mode);
      if (r.status === "completed") {
        if (r.conclusion !== "success") { majDialogue(`L'exécution s'est terminée en erreur. Détails : ${r.html_url}`); break; }
        const publie = etapes["Mise en ligne"] && etapes["Mise en ligne"].conclusion === "success";
        if (!publie) {
          majDialogue(mode === "edition" ? "Aucune nouvelle édition : la dernière est trop récente (délai de 30 minutes) ou rien n'a changé." : "Aucun résumé à compléter pour le moment.");
          break;
        }
        majDialogue("Terminé. Mise à jour de l'affichage…");
        for (let j = 0; j < 40; j++) {
          const e = await lireJSON("donnees/edition.json", true).catch(() => null);
          if (e && (e.id !== ancienne || e.rattrape_le !== etat.derniere?.rattrape_le)) {
            etat.derniere = e; etat.edition = e; etat.nouvelle = false;
            majDialogue("Nouvelle édition affichée.");
            afficher();
            break;
          }
          await new Promise((res) => setTimeout(res, 6000));
        }
        break;
      }
    } catch (e) { majDialogue("Suivi interrompu : " + e.message); break; }
  }
  $("#btn-rafraichir").disabled = false;
}

function majDialogue(texte) {
  const p = document.getElementById("etat-run");
  if (p) p.textContent = texte;
}

function afficherEtapes(etapes, mode) {
  const ul = document.getElementById("etapes");
  if (!ul) return;
  const liste = mode === "edition" ? ETAPES : ["Planification", "Rattrapage IA", "Mise en ligne"];
  ul.innerHTML = liste.map((nom) => {
    const st = etapes[nom];
    let cls = "e-attente", sym = "○";
    if (st?.status === "completed") { cls = st.conclusion === "skipped" ? "e-ignore" : "e-fait"; sym = st.conclusion === "skipped" ? "–" : st.conclusion === "success" ? "✓" : "✗"; }
    else if (st?.status === "in_progress") { cls = "e-cours"; sym = "●"; }
    return `<li class="${cls}"><span>${sym}</span>${nom}</li>`;
  }).join("");
  majDialogue("Traitement en cours sur les serveurs de GitHub…");
}

// ------------------------------------------------------------------ navigation
function appliquerTheme() {
  const t = prefs.get("theme", "auto");
  if (t === "auto") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", t);
  document.documentElement.style.fontSize = `${prefs.get("taille", "100")}%`;
}

// Position de lecture : retrouvée quand on revient en arrière (sujets dépliés et défilement compris)
const memoire = new Map();
let hashAffiche = location.hash;
let versLAvant = false;
function memoriserPosition() {
  const ids = (sel) => [...document.querySelectorAll(sel)].map((el) => el.closest(".carte").dataset.id);
  memoire.set(hashAffiche, { y: window.scrollY, depliees: ids(".carte.depliee > .carte-titre"), suites: ids(".bouton-suite[aria-expanded=true]") });
}
function restaurerPosition(m) {
  document.querySelectorAll(".carte[data-id]").forEach((el) => {
    if (m.depliees.includes(el.dataset.id)) deplier(el, true);
    if (m.suites.includes(el.dataset.id)) deplierSuite(el, true);
  });
  window.scrollTo(0, m.y);
}

const veilleUne = new IntersectionObserver(([x]) => document.body.classList.toggle("sur-une", x.isIntersecting), { rootMargin: "-56px 0px 0px 0px" });
const EST_FICHIER = /^\d{4}-\d{2}-\d{2}(-matin)?$/;
async function ouvrirEdition(fichier) {
  if (fichier === fichierDe(etat.derniere)) etat.edition = etat.derniere;
  else if (fichier !== fichierDe(etat.edition)) etat.edition = await lireJSON(`donnees/editions/${fichier}.json`);
}

async function afficher(conserver = false) {
  const h = location.hash.replace(/^#\/?/, "");
  let [route, a1, a2, a3] = h.split("/");
  const main = $("#contenu");
  if (["edition", "sujet"].includes(route) && EST_FICHIER.test(a1 || "")) {
    try {
      await ouvrirEdition(a1);
    } catch { main.innerHTML = `<p class="vide">L'édition du ${esc(a1)} n'est pas disponible. <a href="#/archives">Archives</a></p>`; return; }
    if (route === "sujet") [a1, a2] = [a2, a3];
  }
  if (!etat.edition) { main.innerHTML = `<p class="vide">Aucune édition publiée pour l'instant. La première édition sera disponible après la première exécution programmée.</p>`; return; }
  const onglet = { "": "france", edition: "france", international: "international", rubriques: "rubriques", semaine: "semaine", sujet: "" }[route] ?? "plus";
  document.querySelectorAll(".onglets a").forEach((a) => a.classList.toggle("actif", a.dataset.onglet === onglet));
  if (route === "sources" && !etat.pluralisme) {
    [etat.pluralisme, etat.sources] = await Promise.all([lireJSON("donnees/pluralisme.json").catch(() => []), etat.sources || lireJSON("donnees/sources.json").catch(() => null)]);
  }
  if (route === "archives" && !etat.index) etat.index = await lireJSON("donnees/index.json", true).catch(() => []);
  if (route === "ia") etat.compteur = await lireJSON("donnees/compteur_ia.json", true).catch(() => null);
  let semaine = null;
  if (route === "semaine") {
    etat.semaines ||= await lireJSON("donnees/semaines/index.json", true).catch(() => []);
    const id = etat.semaines.find((x) => x.id === a1)?.id || etat.semaines[0]?.id;
    if (id) semaine = await lireJSON(`donnees/semaines/${id}.json`).catch(() => null);
  }
  const pages = {
    "": () => pageAccueil("france"), edition: () => pageAccueil("france"), international: () => pageAccueil("international"),
    rubriques: pageRubriques, "angles-morts": pageAnglesMorts, sujet: () => pageSujet(a1, a2), sources: pageSources,
    archives: pageArchives, reglages: pageReglages, semaine: () => pageSemaine(semaine), ia: pageIA, plus: pagePlus,
  };
  const position = conserver ? (memoriserPosition(), memoire.get(hashAffiche)) : (!versLAvant && memoire.get(location.hash));
  const une = $("#une");
  const accueil = ["", "edition", "international"].includes(route) || !pages[route];
  une.innerHTML = accueil ? laUne() : "";
  // tant que le grand titre est à l'écran, l'en-tête s'efface pour laisser voir la ville (téléphone)
  document.body.classList.toggle("sur-une", accueil);
  veilleUne.disconnect();
  if (accueil) veilleUne.observe($(".titre-journal"));
  main.innerHTML = (pages[route] || pages[""])();
  hashAffiche = location.hash;
  versLAvant = false;
  bandeaux();
  if (route === "reglages") brancherReglages();
  if (route === "rubriques") brancherRubriques();
  if (route === "archives") await brancherArchives();
  if (route === "sujet") {
    const s = etat.edition.sujets[a1];
    $("#partager")?.addEventListener("click", () => navigator.share({ title: s?.titre, url: location.href.split("#")[0] + lienSujet(a1) }).catch(() => {}));
    $("#retour")?.addEventListener("click", () => { if (history.length > 1 && memoire.size) history.back(); else location.hash = "#/"; });
    // un renvoi [S3] fait défiler jusqu'à la source sans ajouter d'étape à l'historique
    main.querySelectorAll("a.ref").forEach((a) => a.addEventListener("click", (ev) => {
      ev.preventDefault();
      document.getElementById("src-" + a.getAttribute("href").split("/").pop())?.scrollIntoView({ behavior: "smooth", block: "center" });
    }));
  }
  brancherCartes(main);
  if (position) restaurerPosition(position);
  else if (!(route === "sujet" && a2)) window.scrollTo(0, 0);
}

async function chargerDerniere(frais = false) {
  etat.derniere = await lireJSON("donnees/edition.json", frais);
  etat.edition = etat.derniere;
}

async function verifierNouvelle() {
  try {
    const e = await lireJSON("donnees/edition.json", true);
    if (etat.derniere && e.id !== etat.derniere.id) {
      etat.nouvelle = true;
      if (prefs.get("notifications", false) && "Notification" in window && Notification.permission === "granted") {
        const n = Object.values(e.sujets).filter(correspondMotsCles);
        if (n.length) new Notification("Bat News", { body: `${n.length} sujet(s) sur vos mots-clés : ${n[0].titre}`, icon: "icones/icone-192.png" });
      }
      bandeaux();
    } else if (etat.derniere && e.rattrape_le !== etat.derniere.rattrape_le) {
      const affichee = etat.edition?.id === e.id;
      etat.derniere = e;
      if (affichee) { etat.edition = e; afficher(true); }
    }
  } catch { /* hors ligne */ }
}

async function demarrer() {
  appliquerTheme();
  try { etat.config = { ...etat.config, ...(await lireJSON("config.json", true)) }; } catch { /* configuration locale */ }
  try { await chargerDerniere(true); } catch { /* aucune édition encore */ }
  lireJSON("donnees/sources.json").then((s) => { etat.sources = s; }).catch(() => {});
  if ("scrollRestoration" in history) history.scrollRestoration = "manual";
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest("a[href^='#']");
    if (!a) return;
    versLAvant = true;
    if (a.getAttribute("href") === (location.hash || "#/")) { versLAvant = false; window.scrollTo({ top: 0, behavior: "smooth" }); }
  });
  window.addEventListener("hashchange", () => { memoriserPosition(); afficher(); });
  // titre affiché sur l'écran verrouillé pendant l'écoute
  document.addEventListener("play", () => {
    if (!("mediaSession" in navigator) || !etat.edition) return;
    navigator.mediaSession.metadata = new MediaMetadata({ title: `Édition du ${dateLongue(etat.edition.date)}`, artist: "Bat News",
      artwork: [{ src: "icones/icone-512.png", sizes: "512x512", type: "image/png" }] });
  }, true);
  const mesurer = () => document.documentElement.style.setProperty("--entete-h", `${$(".entete").offsetHeight}px`);
  mesurer();
  window.addEventListener("resize", mesurer);
  $("#btn-rafraichir").addEventListener("click", demanderRafraichissement);
  await afficher();
  document.querySelector(".marque").addEventListener("click", () => { etat.edition = etat.derniere; });
  setInterval(verifierNouvelle, 10 * 60000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) verifierNouvelle(); });
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});
}

demarrer();
