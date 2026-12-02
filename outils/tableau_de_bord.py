"""Tableau de bord local du service 1 (lecture seule).

Lancement :  uvicorn outils.tableau_de_bord:app --port 8000
Puis ouvrir : http://localhost:8000
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from commun.etape8_mongo import connecter

CATEGORIES = ["AO", "PV", "RD", "DR", "RA"]
JOURNAL = Path("outputs") / "journal_temps_reel.log"
LANCEUR = Path("outputs") / "lanceur.log"
SILENCE_MAX = timedelta(minutes=6)  # plus de 6 min sans collecte = service arrete
NUIT = ("00:30", "07:30")           # arret normal la nuit

app = FastAPI(title="Service 1 - tableau de bord")
_db = None


def base():
    global _db
    if _db is None:
        _db = connecter()
    return _db


def locale(d):
    """Date MongoDB (UTC) -> heure locale du PC, texte."""
    if d is None:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone().strftime("%d/%m %H:%M:%S")


def dernieres_lignes(fichier: Path, n: int, filtre=None) -> list:
    if not fichier.exists():
        return []
    lignes = fichier.read_text(encoding="utf-8", errors="replace").splitlines()
    if filtre:
        lignes = [l for l in lignes if any(mot in l for mot in filtre)]
    return lignes[-n:][::-1]  # les plus recentes en haut


def problemes_recents(heures: int = 2) -> list:
    """WARNING/ERROR des dernieres heures, sans le cas sans gravite MANQUANTES (1)."""
    limite = (datetime.now() - timedelta(hours=heures)).strftime("%Y-%m-%d %H:%M:%S")
    lignes = dernieres_lignes(JOURNAL, 500, ("WARNING", "ERROR"))
    return [l for l in lignes if l[:19] >= limite and "MANQUANTES (1)" not in l][:15]


@app.get("/api/etat")
def etat():
    db = base()
    maintenant = datetime.now(timezone.utc)
    minuit = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)

    derniere = db.collectes.find_one(sort=[("date", -1)])
    derniere_date = derniere["date"] if derniere else None
    if derniere_date is not None and derniere_date.tzinfo is None:
        derniere_date = derniere_date.replace(tzinfo=timezone.utc)

    heure = datetime.now().strftime("%H:%M")
    if derniere_date and maintenant - derniere_date <= SILENCE_MAX:
        statut, detail = "en_marche", "Le service collecte normalement."
    elif NUIT[0] <= heure < NUIT[1]:
        statut, detail = "nuit", "Arrêt de nuit normal (00h30 - 07h30)."
    else:
        statut, detail = "arrete", "Aucune collecte depuis plus de 6 minutes : vérifier l'autre PC."

    categories = []
    for t in CATEGORIES:
        categories.append({
            "type": t,
            "aujourdhui": db.annonces.count_documents({"type": t, "premiere_vue": {"$gte": minuit}}),
            "total": db.annonces.count_documents({"type": t}),
        })

    recentes = [{
        "type": a.get("type"),
        "reference": a.get("reference"),
        "objet": (a.get("objet") or "")[:140],
        "acheteur": (a.get("acheteur") or "")[:80],
        "vue": locale(a.get("premiere_vue")),
        "lien": a.get("lien"),
    } for a in db.annonces.find({}, {"_id": 0}).sort("premiere_vue", -1).limit(15)]

    hier = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    exports = {t: (Path("outputs") / t / f"annonces_{t}_du_{hier}.xlsx").exists() for t in CATEGORIES}

    depuis = maintenant - timedelta(hours=1)
    cycles_heure = len({c["date"].replace(second=0, microsecond=0)
                        for c in db.collectes.find({"date": {"$gte": depuis}}, {"date": 1})})

    return {
        "statut": statut,
        "detail": detail,
        "derniere_collecte": locale(derniere_date),
        "cycles_derniere_heure": cycles_heure,
        "categories": categories,
        "recentes": recentes,
        "export_hier": {"jour": hier, "fichiers": exports},
        "problemes": problemes_recents(),
        "lanceur": dernieres_lignes(LANCEUR, 6),
        "mise_a_jour": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
        "base": base().name,
    }


PAGE = """<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Service 1 - tableau de bord</title>
<style>
  :root { --fond:#f6f5f1; --carte:#fff; --texte:#22201c; --doux:#6b665d; --trait:#e3dfd6;
          --brun:#7a5c00; --vert:#1b7f3b; --rouge:#b3261e; --bleu:#2f5d8a; }
  * { box-sizing:border-box; }
  body { margin:0; font:15px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif;
         background:var(--fond); color:var(--texte); }
  header { background:var(--brun); color:#fff; padding:14px 24px; display:flex;
           justify-content:space-between; align-items:baseline; flex-wrap:wrap; gap:8px; }
  header h1 { margin:0; font-size:18px; font-weight:600; }
  header span { font-size:13px; opacity:.85; }
  main { max-width:1100px; margin:0 auto; padding:20px 16px 40px; display:grid; gap:16px; }
  .carte { background:var(--carte); border:1px solid var(--trait); border-radius:10px; padding:16px 18px; }
  h2 { margin:0 0 10px; font-size:14px; text-transform:uppercase; letter-spacing:.04em; color:var(--doux); }
  .statut { display:flex; align-items:center; gap:14px; }
  .pastille { width:16px; height:16px; border-radius:50%; flex:none; }
  .en_marche .pastille { background:var(--vert); box-shadow:0 0 0 5px #1b7f3b22; }
  .nuit .pastille { background:var(--bleu); }
  .arrete .pastille { background:var(--rouge); box-shadow:0 0 0 5px #b3261e22; }
  .statut strong { font-size:20px; }
  .statut p { margin:2px 0 0; color:var(--doux); }
  .chiffres { display:grid; grid-template-columns:repeat(5, 1fr); gap:10px; }
  .chiffre { border:1px solid var(--trait); border-radius:8px; padding:10px 12px; }
  .chiffre b { display:block; font-size:12px; color:var(--doux); }
  .chiffre span { font-size:24px; font-weight:600; }
  .chiffre small { display:block; color:var(--doux); }
  table { width:100%; border-collapse:collapse; font-size:14px; }
  th, td { text-align:left; padding:6px 8px; border-bottom:1px solid var(--trait); vertical-align:top; }
  th { font-size:12px; color:var(--doux); font-weight:600; }
  .tag { display:inline-block; padding:1px 7px; border-radius:4px; background:#7a5c0018;
         color:var(--brun); font-weight:600; font-size:12px; }
  a { color:var(--bleu); }
  pre { margin:0; white-space:pre-wrap; font:12.5px/1.5 ui-monospace, Consolas, monospace; }
  .vide { color:var(--doux); font-style:italic; }
  .ok { color:var(--vert); font-weight:600; } .ko { color:var(--rouge); font-weight:600; }
  .deux { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
  @media (max-width:760px) { .chiffres { grid-template-columns:repeat(2, 1fr); } .deux { grid-template-columns:1fr; } }
</style>
</head>
<body>
<header><h1>Service 1 — Collecte des marchés publics</h1><span id="maj">Chargement…</span></header>
<main>
  <section class="carte statut" id="statut"><div class="pastille"></div>
    <div><strong id="statut-titre">…</strong><p id="statut-detail"></p></div></section>

  <section class="carte"><h2>Annonces détectées aujourd'hui</h2><div class="chiffres" id="chiffres"></div></section>

  <div class="deux">
    <section class="carte"><h2>Problèmes des 2 dernières heures (journal)</h2><pre id="problemes"></pre></section>
    <section class="carte"><h2>Lanceur et export de la veille</h2><pre id="lanceur"></pre>
      <p id="export" style="margin:12px 0 0"></p></section>
  </div>

  <section class="carte"><h2>Dernières annonces détectées</h2>
    <table><thead><tr><th>Cat.</th><th>Détectée</th><th>Référence</th><th>Objet</th><th>Acheteur</th></tr></thead>
    <tbody id="recentes"></tbody></table></section>
</main>
<script>
const TITRES = { en_marche: "En marche", nuit: "Arrêt de nuit", arrete: "ARRÊTÉ" };
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

async function rafraichir() {
  try {
    const r = await fetch("/api/etat"); const d = await r.json();
    document.getElementById("statut").className = "carte statut " + d.statut;
    document.getElementById("statut-titre").textContent = TITRES[d.statut];
    document.getElementById("statut-detail").textContent =
      d.detail + (d.derniere_collecte ? " Dernière collecte : " + d.derniere_collecte +
      " — " + d.cycles_derniere_heure + " cycle(s) sur la dernière heure." : "");
    document.getElementById("chiffres").innerHTML = d.categories.map(c =>
      `<div class="chiffre"><b>${c.type}</b><span>${c.aujourdhui}</span><small>${c.total} en base</small></div>`).join("");
    document.getElementById("problemes").innerHTML = d.problemes.length
      ? d.problemes.map(esc).join("\\n") : '<span class="vide">Aucun avertissement ni erreur.</span>';
    document.getElementById("lanceur").innerHTML = d.lanceur.length
      ? d.lanceur.map(esc).join("\\n") : '<span class="vide">lanceur.log absent.</span>';
    const f = d.export_hier.fichiers;
    document.getElementById("export").innerHTML = "Export du " + d.export_hier.jour + " : " +
      Object.keys(f).map(t => `${t} <span class="${f[t] ? "ok" : "ko"}">${f[t] ? "✓" : "✗"}</span>`).join(" · ");
    document.getElementById("recentes").innerHTML = d.recentes.map(a =>
      `<tr><td><span class="tag">${esc(a.type)}</span></td><td>${esc(a.vue)}</td>
       <td>${a.lien ? `<a href="${esc(a.lien)}" target="_blank" rel="noopener">${esc(a.reference)}</a>` : esc(a.reference)}</td>
       <td>${esc(a.objet)}</td><td>${esc(a.acheteur)}</td></tr>`).join("");
    document.getElementById("maj").textContent = "Base : " + d.base + " — Mis à jour : " + d.mise_a_jour + " (toutes les 30 s)";
  } catch (e) {
    document.getElementById("statut").className = "carte statut arrete";
    document.getElementById("statut-titre").textContent = "Tableau de bord sans réponse";
    document.getElementById("statut-detail").textContent = "Vérifier que uvicorn et MongoDB tournent.";
  }
}
rafraichir(); setInterval(rafraichir, 30000);
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def page():
    return PAGE