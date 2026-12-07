"""Tableau de bord local des services 1 (collecte) et 2 (documents), en lecture seule.

Lancement (depuis la racine du projet) :  uvicorn supervision.tableau_de_bord:app --port 8000
Puis ouvrir : http://localhost:8000
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from commun.mongo import connecter
from service3_recherche import etat as etat_s3

CATEGORIES = ["AO", "PV", "RD", "DR", "RA"]
JOURNAL = Path("outputs") / "journal_temps_reel.log"
LANCEUR = Path("outputs") / "lanceur.log"
JOURNAL_S2 = Path("outputs") / "journal_service2.log"
SILENCE_MAX = timedelta(minutes=6)      # plus de 6 min sans collecte = service 1 arrete
SILENCE_MAX_S2 = timedelta(minutes=20)  # plus de 20 min sans cycle = service 2 arrete
NUIT = ("00:05", "07:35")               # arret normal la nuit

app = FastAPI(title="Marches publics - tableau de bord")

# Page de recherche (service 3) : ajoutee seulement si opensearch-py est installe
try:
    from service3_recherche.web import routeur as routeur_recherche
    app.include_router(routeur_recherche)
except ImportError:
    pass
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


def problemes_recents(heures: int = 2, journal: Path = JOURNAL) -> list:
    """WARNING/ERROR des dernieres heures, sans le cas sans gravite MANQUANTES (1)."""
    limite = (datetime.now() - timedelta(hours=heures)).strftime("%Y-%m-%d %H:%M:%S")
    lignes = dernieres_lignes(journal, 500, ("WARNING", "ERROR"))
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
        statut, detail = "nuit", "Arrêt de nuit normal (00h05 - 07h30)."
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
    # Le marqueur n'existe que si l'export a REUSSI pour les 5 categories
    export_ok = (Path("outputs") / "exports_ok" / f"export_{hier}.ok").exists()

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
        "export_hier": {"jour": hier, "fichiers": exports, "reussi": export_ok},
        "documents": etat_documents(db, minuit),
        "recherche": etat_recherche(db),
        "problemes": problemes_recents(),
        "lanceur": dernieres_lignes(LANCEUR, 6),
        "mise_a_jour": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
        "base": base().name,
    }


def utc(d):
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


def etat_recherche(db) -> dict:
    """Partie service 3 : moteur de recherche (OpenSearch)."""
    s3 = etat_s3.bilan(db)
    if not s3["installe"]:
        return {"installe": False}
    if not s3["opensearch_ok"]:
        statut, detail = "arrete", s3["erreur_opensearch"]
    elif not s3["en_marche"]:
        statut, detail = "arrete", "L'indexation ne passe plus : relancer la tâche « Service 3 recherche »."
    else:
        statut, detail = "en_marche", "Les nouvelles annonces deviennent cherchables en 2 minutes."
    return {
        "installe": True, "statut": statut, "detail": detail,
        "index": s3["index"], "base": s3["base"], "retard": s3["retard"],
        "dernier_passage": locale(s3["dernier_passage"]),
        "erreur": s3["erreur_indexation"],
    }


def etat_documents(db, minuit) -> dict:
    """Partie service 2 : fichiers du jour, file d'attente, delai, derniers fichiers, echecs."""
    if not JOURNAL_S2.exists() and db.documents.estimated_document_count() == 0:
        return {"installe": False}
    maintenant = datetime.now(timezone.utc)

    # En marche ? -> derniere ligne "Cycle" ou "demarre" du journal du service 2
    dernier_cycle = None
    for ligne in dernieres_lignes(JOURNAL_S2, 1, ("Cycle", "demarre")):
        try:
            dernier_cycle = datetime.strptime(ligne[:19], "%Y-%m-%d %H:%M:%S").astimezone()
        except ValueError:
            pass
    heure = datetime.now().strftime("%H:%M")
    if dernier_cycle and maintenant - dernier_cycle <= SILENCE_MAX_S2:
        statut, detail = "en_marche", "Le service cherche et télécharge les fichiers normalement."
    elif NUIT[0] <= heure < NUIT[1]:
        statut, detail = "nuit", "Arrêt de nuit normal (00h05 - 07h35)."
    else:
        statut, detail = "arrete", "Aucun cycle depuis plus de 20 minutes : vérifier l'autre PC."

    # Fichiers telecharges aujourd'hui
    du_jour = list(db.documents.find({"statut": "telecharge", "telecharge_le": {"$gte": minuit}},
                                     {"mode": 1, "taille": 1}))
    dce = sum(1 for d in du_jour if d.get("mode") == "dce")

    # File d'attente
    hier_minuit = minuit - timedelta(days=1)
    statuts = {r["_id"]: r["n"] for r in db.documents.aggregate(
        [{"$group": {"_id": "$statut", "n": {"$sum": 1}}}])}
    annonces_attente = db.annonces.count_documents(
        {"premiere_vue": {"$gte": hier_minuit}, "documents_cherches_le": {"$exists": False}})

    # Delai detection (service 1) -> dernier fichier sur le disque, annonces de la derniere heure
    fin_par_annonce = {}
    for d in db.documents.find({"statut": "telecharge", "telecharge_le": {"$gte": maintenant - timedelta(hours=3)}},
                               {"annonce_cle": 1, "telecharge_le": 1}):
        t = utc(d["telecharge_le"])
        fin_par_annonce[d["annonce_cle"]] = max(t, fin_par_annonce.get(d["annonce_cle"], t))
    delais = []
    for a in db.annonces.find({"premiere_vue": {"$gte": maintenant - timedelta(hours=1)}},
                              {"cle": 1, "premiere_vue": 1}):
        if a["cle"] in fin_par_annonce:
            delais.append((fin_par_annonce[a["cle"]] - utc(a["premiere_vue"])).total_seconds() / 60)

    derniers = [{
        "type": d.get("type"), "reference": d.get("reference"), "mode": d.get("mode") or "direct",
        "nom": (d.get("cle_stockage") or d.get("nom") or "").replace("\\", "/").split("/")[-1][:90],
        "taille": round((d.get("taille") or 0) / 1024 ** 2, 1),
        "doublon": bool(d.get("doublon_de")),
        "heure": locale(d.get("telecharge_le")),
    } for d in db.documents.find({"statut": "telecharge"}).sort("telecharge_le", -1).limit(12)]

    echecs = [{
        "type": d.get("type"), "reference": d.get("reference"), "statut": d.get("statut"),
        "erreur": (d.get("derniere_erreur") or "")[:120], "prochain": locale(d.get("prochain_essai")),
    } for d in db.documents.find({"statut": {"$in": ["echec", "abandon"]}}).sort("prochain_essai", 1).limit(8)]

    return {
        "installe": True, "statut": statut, "detail": detail,
        "dernier_cycle": dernier_cycle.strftime("%d/%m %H:%M:%S") if dernier_cycle else None,
        "jour": {"fichiers": len(du_jour), "dce": dce, "avis": len(du_jour) - dce,
                 "mo": round(sum(d.get("taille") or 0 for d in du_jour) / 1024 ** 2)},
        "file": {"annonces": annonces_attente, "fichiers": statuts.get("a_telecharger", 0),
                 "echec": statuts.get("echec", 0), "abandon": statuts.get("abandon", 0),
                 "total": statuts.get("telecharge", 0)},
        "delai": {"median": round(median(delais), 1) if delais else None,
                  "max": round(max(delais), 1) if delais else None, "annonces": len(delais)},
        "derniers": derniers, "echecs": echecs,
        "problemes": problemes_recents(2, JOURNAL_S2),
    }


PAGE = """<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Marchés publics : poste de contrôle</title>
<style>
  :root {
    --papier:#EDF0F2; --plan:#FFFFFF; --encre:#1C2731; --gris:#5B6873; --trait:#C7CFD6;
    --acier:#0E5560; --vert:#23774A; --nuit:#4A57A0; --rouge:#B8322A; --ambre:#A86A12;
    --police: Bahnschrift, "DIN Alternate", "DIN 2014", "Segoe UI", system-ui, sans-serif;
  }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--papier); color:var(--encre); font:16px/1.5 var(--police);
         font-variant-numeric:tabular-nums; }
  a { color:var(--acier); text-underline-offset:2px; }
  a:focus-visible { outline:2px solid var(--acier); outline-offset:2px; border-radius:2px; }
  .cadre { max-width:1180px; margin:0 auto; padding:20px 24px 56px; }
  nav.pages { display:flex; gap:20px; align-items:baseline; font-size:15px; margin-bottom:18px; }
  nav.pages strong { font-weight:600; margin-right:auto; }
  nav.pages a[aria-current] { color:var(--encre); text-decoration:none; font-weight:600;
                              border-bottom:2px solid var(--acier); }

  /* En-tete : une phrase d'etat, en clair */
  .tete { display:flex; justify-content:space-between; align-items:flex-start; gap:16px; flex-wrap:wrap; }
  .tete p.source { margin:0; color:var(--gris); font-size:14px; }
  h1 { margin:6px 0 4px; font-size:clamp(28px, 4vw, 40px); line-height:1.1; font-weight:600;
       font-stretch:87.5%; letter-spacing:-.01em; max-width:24ch; }
  h1.rouge { color:var(--rouge); } h1.ambre { color:var(--ambre); }
  .sous { margin:0; color:var(--gris); max-width:70ch; }

  /* La chaine de traitement : la piece maitresse */
  .chaine { list-style:none; margin:32px 0 40px; padding:0; display:grid;
            grid-template-columns:repeat(var(--postes, 5), 1fr); position:relative; }
  .poste { position:relative; padding:0 12px 0 0; }
  .poste::before { content:""; position:absolute; top:13px; left:28px; right:0; height:4px;
                   background:var(--lien, var(--trait)); }
  .poste:last-child::before { display:none; }
  .borne { position:relative; width:30px; height:30px; border-radius:50%; background:var(--plan);
           border:4px solid var(--etat, var(--trait)); }
  .poste.arrete .borne { background:var(--rouge); }
  .poste h3 { margin:14px 0 0; font-size:17px; font-weight:600; }
  .poste .role { margin:0; color:var(--gris); font-size:14px; }
  .poste .mesure { margin:10px 0 0; font-size:34px; line-height:1; font-weight:600; font-stretch:75%; }
  .poste .mesure small { font-size:15px; font-weight:400; color:var(--gris); font-stretch:100%; margin-left:4px; }
  .poste .note { margin:4px 0 0; font-size:14px; color:var(--gris); }
  .poste .note.rouge { color:var(--rouge); font-weight:600; }

  /* Deux colonnes : collecte | documents */
  .colonnes { display:grid; grid-template-columns:1fr 1fr; gap:24px; align-items:start; }
  .panneau { background:var(--plan); border:1px solid var(--trait); border-radius:6px; padding:20px 22px 22px; }
  .panneau > h2 { margin:0 0 2px; font-size:21px; font-weight:600; font-stretch:87.5%; }
  .panneau > .role { margin:0 0 18px; color:var(--gris); font-size:14px; }
  h4 { margin:22px 0 8px; font-size:15px; font-weight:600; color:var(--acier); }

  .barres { display:grid; grid-template-columns:34px 1fr 44px 76px; gap:8px 10px; align-items:center; font-size:15px; }
  .barres .code { font-weight:600; }
  .barres .piste { height:10px; background:#E3E8EC; border-radius:5px; overflow:hidden; }
  .barres .piste i { display:block; height:100%; background:var(--acier); border-radius:5px; }
  .barres .n { text-align:right; font-weight:600; font-stretch:87.5%; font-size:18px; }
  .barres .base { text-align:right; color:var(--gris); font-size:13px; }

  dl.mesures { margin:0; display:grid; grid-template-columns:1fr auto; }
  dl.mesures dt, dl.mesures dd { padding:7px 0; border-bottom:1px solid #E3E8EC; margin:0; }
  dl.mesures dt { color:var(--gris); }
  dl.mesures dd { text-align:right; font-weight:600; font-size:18px; font-stretch:87.5%; }
  dl.mesures dd small { font-weight:400; font-size:14px; color:var(--gris); font-stretch:100%; }
  .rouge { color:var(--rouge); } .ambre { color:var(--ambre); } .vert { color:var(--vert); }

  .journal { margin:0; padding:10px 12px; background:#F4F6F8; border-left:3px solid var(--trait);
             font:12.5px/1.55 Consolas, "Cascadia Mono", ui-monospace, monospace; white-space:pre-wrap;
             word-break:break-word; max-height:220px; overflow:auto; }
  .journal.alerte { border-left-color:var(--ambre); }
  .calme { color:var(--gris); margin:0; font-size:15px; }

  /* Activite recente */
  .activite { margin-top:44px; }
  .activite > h2 { margin:0 0 12px; font-size:21px; font-weight:600; font-stretch:87.5%; }
  .table { overflow-x:auto; }
  table { width:100%; border-collapse:collapse; font-size:15px; }
  th { text-align:left; font-weight:600; font-size:14px; color:var(--gris); padding:0 10px 8px 0;
       border-bottom:2px solid var(--encre); white-space:nowrap; }
  td { padding:8px 10px 8px 0; border-bottom:1px solid var(--trait); vertical-align:top; }
  td.heure, td.taille { white-space:nowrap; font-stretch:87.5%; }
  td.taille { text-align:right; }
  .cat { font-weight:600; color:var(--acier); }
  .genre { font-size:13px; padding:1px 6px; border-radius:3px; border:1px solid var(--trait); white-space:nowrap; }
  .genre.dce { border-color:var(--acier); color:var(--acier); }
  .pied { margin-top:36px; color:var(--gris); font-size:13px; }

  @media (max-width:900px) {
    .colonnes { grid-template-columns:1fr; }
    .chaine { grid-template-columns:1fr; gap:0; }
    .poste { padding:0 0 22px 46px; }
    .poste::before { top:30px; bottom:0; left:13px; right:auto; width:4px; height:auto; }
    .borne { position:absolute; left:0; top:0; }
    .poste h3 { margin-top:2px; }
  }
</style>
</head>
<body>
<div class="cadre">
  <nav class="pages" aria-label="Pages">
    <strong>Marchés publics</strong>
    <a href="/" aria-current="page">Tableau de bord</a>
    <a href="/recherche">Recherche</a>
  </nav>
  <header class="tete">
    <div>
      <p class="source" id="source">Connexion à la base…</p>
      <h1 id="phrase">Lecture de l'état des services…</h1>
      <p class="sous" id="sous-phrase"></p>
    </div>
  </header>

  <ol class="chaine" id="chaine" aria-label="Chaîne de traitement, du portail au disque"></ol>

  <div class="colonnes">
    <section class="panneau" aria-labelledby="t-s1">
      <h2 id="t-s1">Collecte des annonces</h2>
      <p class="role" id="s1-role">Service 1</p>
      <div class="barres" id="categories"></div>
      <h4>Export Excel de la veille</h4>
      <p class="calme" id="export"></p>
      <h4>Avertissements des 2 dernières heures</h4>
      <div id="problemes"></div>
      <h4>Lanceur</h4>
      <div id="lanceur"></div>
    </section>

    <section class="panneau" aria-labelledby="t-s2" id="s2">
      <h2 id="t-s2">Documents des annonces</h2>
      <p class="role" id="s2-role">Service 2</p>
      <dl class="mesures" id="mesures2"></dl>
      <h4>Fichiers en échec</h4>
      <div id="echecs"></div>
      <h4>Avertissements des 2 dernières heures</h4>
      <div id="problemes2"></div>
    </section>
  </div>

  <section class="activite" aria-labelledby="t-annonces">
    <h2 id="t-annonces">Dernières annonces détectées</h2>
    <div class="table"><table>
      <thead><tr><th>Cat.</th><th>Détectée</th><th>Référence</th><th>Objet</th><th>Acheteur</th></tr></thead>
      <tbody id="recentes"></tbody></table></div>
  </section>

  <section class="activite" aria-labelledby="t-fichiers" id="s2-fichiers">
    <h2 id="t-fichiers">Derniers fichiers rangés sur le disque</h2>
    <div class="table"><table>
      <thead><tr><th>Cat.</th><th>Rangé</th><th>Référence</th><th>Fichier</th><th>Type</th><th style="text-align:right">Taille</th></tr></thead>
      <tbody id="derniers"></tbody></table></div>
  </section>

  <p class="pied" id="pied"></p>
</div>
<script>
const COULEUR = { en_marche:"var(--vert)", nuit:"var(--nuit)", arrete:"var(--rouge)", ok:"var(--vert)", inconnu:"var(--trait)" };
const GRAVITE = { arrete:3, inconnu:2, nuit:1, en_marche:0, ok:0 };
const ETAT_TEXTE = { en_marche:"en marche", nuit:"arrêt de nuit", arrete:"arrêté", ok:"disponible", inconnu:"" };
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const $ = id => document.getElementById(id);
const heure = t => t ? t.slice(6) : "—";              // "04/12 14:19:51" -> "14:19:51"
const journal = lignes => lignes.length
  ? `<pre class="journal alerte">${lignes.map(esc).join("<br>")}</pre>`
  : '<p class="calme">Rien à signaler.</p>';

function phrase(d) {
  const s2 = d.documents && d.documents.installe ? d.documents : null;
  const s3 = d.recherche && d.recherche.installe ? d.recherche : null;
  const arretes = [d.statut === "arrete" && "la collecte (service 1)", s2 && s2.statut === "arrete" && "les documents (service 2)",
                   s3 && s3.statut === "arrete" && "la recherche (service 3)"].filter(Boolean);
  if (arretes.length) return ["rouge", arretes.length > 1 ? `Arrêt anormal : ${arretes.join(", ")}.` :
      `Arrêt anormal : ${arretes[0]}.`, s3 && s3.statut === "arrete" && arretes.length === 1 ? s3.detail :
      "Vérifier la fenêtre du service sur le PC serveur, puis outputs\\\\journal_*.log."];
  if (d.statut === "nuit") return ["", "Arrêt de nuit.", "Les services reprennent seuls à 7 h 30 (collecte) et 7 h 35 (documents)."];
  if (s2 && s2.file.abandon) return ["ambre", `Tout tourne, mais ${s2.file.abandon} fichier(s) sont abandonnés.`,
      "Les relancer : python -m service2_documents.file_documents --reessayer-echecs"];
  if (!d.export_hier.reussi && new Date().getHours() >= 9) return ["ambre", `Tout tourne, mais l'export du ${d.export_hier.jour} n'a pas réussi.`,
      "Relancer : python -m service1_collecte.export_jour"];
  if (s3 && s3.retard > 20) return ["ambre", `Tout tourne, mais ${s3.retard} annonces ne sont pas encore cherchables.`,
      "Réindexer : python -m service3_recherche.indexer"];
  return ["", s3 ? "Les trois services tournent." : s2 ? "Les deux services tournent." : "La collecte tourne.",
      `Dernière collecte à ${heure(d.derniere_collecte)}` + (s2 && s2.derniers[0] ? `, dernier fichier rangé à ${heure(s2.derniers[0].heure)}.` : ".")];
}

function chaine(d) {
  const s2 = d.documents && d.documents.installe ? d.documents : null;
  const totalJour = d.categories.reduce((n, c) => n + c.aujourdhui, 0);
  const totalBase = d.categories.reduce((n, c) => n + c.total, 0);
  const postes = [
    { nom:"Portail", role:"marchespublics.gov.ma", etat: d.statut === "arrete" ? "inconnu" : d.statut === "nuit" ? "nuit" : "ok",
      mesure: heure(d.derniere_collecte).slice(0, 5), unite:"", note:"dernière lecture" },
    { nom:"Service 1", role:"collecte toutes les 2 min", etat:d.statut,
      mesure: totalJour, unite:"annonces", note: `aujourd'hui, ${d.cycles_derniere_heure} cycle${d.cycles_derniere_heure > 1 ? "s" : ""} en 1 h` },
    { nom:"MongoDB", role:"base " + d.base, etat:"ok",
      mesure: totalBase.toLocaleString("fr-FR"), unite:"annonces", note:"en base" },
    s2 ? { nom:"Service 2", role:"recherche et téléchargement", etat:s2.statut,
      mesure: s2.delai.median === null ? "—" : String(s2.delai.median).replace(".", ","), unite:"min",
      note: s2.file.annonces ? `délai médian, ${s2.file.annonces} annonce(s) en attente` : "délai médian, rien en attente",
      alerte: s2.file.annonces > 20 } :
      { nom:"Service 2", role:"non installé sur ce PC", etat:"inconnu", mesure:"—", unite:"", note:"" },
    s2 ? { nom:"Disque", role:"dossier documents", etat:"ok",
      mesure: s2.jour.fichiers, unite:"fichiers", note:`aujourd'hui, ${s2.jour.mo.toLocaleString("fr-FR")} Mo` } :
      { nom:"Disque", role:"dossier documents", etat:"inconnu", mesure:"—", unite:"", note:"" },
  ];
  const s3 = d.recherche && d.recherche.installe ? d.recherche : null;
  if (s3) postes.push({ nom:"Recherche", role:"OpenSearch, mise à jour toutes les 2 min", etat:s3.statut,
      mesure: s3.index === null ? "—" : s3.index.toLocaleString("fr-FR"), unite:"annonces",
      note: s3.retard > 20 ? `${s3.retard} pas encore cherchables` : `cherchables, passage à ${heure(s3.dernier_passage).slice(0, 5)}`,
      alerte: s3.retard > 20 || !!s3.erreur });
  $("chaine").style.setProperty("--postes", postes.length);
  $("chaine").innerHTML = postes.map((p, i) => {
    const suivant = postes[i + 1];
    const pire = suivant && GRAVITE[suivant.etat] > GRAVITE[p.etat] ? suivant.etat : p.etat;
    return `<li class="poste ${p.etat}" style="--etat:${COULEUR[p.etat]};--lien:${COULEUR[pire]}">
      <div class="borne" title="${ETAT_TEXTE[p.etat]}"></div>
      <h3>${esc(p.nom)}</h3><p class="role">${esc(p.role)}${p.etat !== "ok" && ETAT_TEXTE[p.etat] ? ", " + ETAT_TEXTE[p.etat] : ""}</p>
      <p class="mesure">${esc(p.mesure)}<small>${esc(p.unite)}</small></p>
      <p class="note ${p.alerte ? "rouge" : ""}">${esc(p.note)}</p></li>`;
  }).join("");
}

function service1(d) {
  $("s1-role").textContent = `Service 1, ${ETAT_TEXTE[d.statut]}. ${d.detail}`;
  const max = Math.max(1, ...d.categories.map(c => c.aujourdhui));
  $("categories").innerHTML = d.categories.map(c => `
    <span class="code">${c.type}</span>
    <span class="piste" aria-hidden="true"><i style="width:${c.aujourdhui / max * 100}%"></i></span>
    <span class="n">${c.aujourdhui}</span><span class="base">${c.total.toLocaleString("fr-FR")} en base</span>`).join("");
  const f = d.export_hier.fichiers;
  const manquants = Object.keys(f).filter(t => !f[t]);
  $("export").innerHTML = d.export_hier.reussi
    ? `<span class="vert">Réussi</span> pour le ${esc(d.export_hier.jour)}, les 5 catégories sont exportées.`
    : `<span class="rouge">Pas encore réussi</span> pour le ${esc(d.export_hier.jour)}` +
      (manquants.length ? ` (fichier absent : ${manquants.join(", ")}).` : ".") + " Il se fait le matin, après 7 h 30.";
  $("problemes").innerHTML = journal(d.problemes);
  $("lanceur").innerHTML = d.lanceur.length ? `<pre class="journal">${d.lanceur.map(esc).join("<br>")}</pre>`
    : '<p class="calme">Aucune ligne dans outputs\\\\lanceur.log.</p>';
}

function service2(s) {
  const visible = s && s.installe;
  $("s2").hidden = !visible; $("s2-fichiers").hidden = !visible;
  if (!visible) return;
  $("s2-role").textContent = `Service 2, ${ETAT_TEXTE[s.statut]}. ${s.detail}` + (s.dernier_cycle ? ` Dernier cycle à ${heure(s.dernier_cycle)}.` : "");
  const ligne = (nom, valeur, note = "", classe = "") => `<dt>${nom}</dt><dd class="${classe}">${valeur}${note ? ` <small>${note}</small>` : ""}</dd>`;
  $("mesures2").innerHTML =
    ligne("Fichiers rangés aujourd'hui", s.jour.fichiers, `${s.jour.dce} DCE, ${s.jour.avis} avis`) +
    ligne("Volume aujourd'hui", s.jour.mo.toLocaleString("fr-FR") + " Mo", `${s.file.total.toLocaleString("fr-FR")} fichiers en tout`) +
    ligne("Délai détection → disque", s.delai.median === null ? "—" : String(s.delai.median).replace(".", ",") + " min",
          s.delai.max === null ? "" : `médian, max ${String(s.delai.max).replace(".", ",")} min`) +
    ligne("Annonces pas encore lues", s.file.annonces, "", s.file.annonces > 20 ? "ambre" : "") +
    ligne("Fichiers à télécharger", s.file.fichiers) +
    ligne("Échecs réessayés seuls", s.file.echec) +
    ligne("Abandonnés, à relancer", s.file.abandon, "", s.file.abandon ? "rouge" : "");
  $("echecs").innerHTML = s.echecs.length ? `<div class="table"><table>
      <thead><tr><th>Cat.</th><th>Référence</th><th>Erreur</th><th>Nouvel essai</th></tr></thead><tbody>` +
    s.echecs.map(e => `<tr><td class="cat">${esc(e.type)}</td><td>${esc(e.reference)}${e.statut === "abandon" ? ' <span class="rouge">abandonné</span>' : ""}</td>
      <td>${esc(e.erreur)}</td><td class="heure">${esc(heure(e.prochain))}</td></tr>`).join("") + "</tbody></table></div>"
    : '<p class="calme">Aucun fichier en échec.</p>';
  $("problemes2").innerHTML = journal(s.problemes);
  $("derniers").innerHTML = s.derniers.map(f => `<tr><td class="cat">${esc(f.type)}</td><td class="heure">${esc(f.heure)}</td>
      <td>${esc(f.reference)}</td><td>${esc(f.nom)}${f.doublon ? ' <span class="calme">(doublon, déjà présent)</span>' : ""}</td>
      <td><span class="genre ${f.mode === "dce" ? "dce" : ""}">${f.mode === "dce" ? "DCE" : "avis"}</span></td>
      <td class="taille">${String(f.taille).replace(".", ",")} Mo</td></tr>`).join("")
    || '<tr><td colspan="6" class="calme">Aucun fichier rangé pour le moment.</td></tr>';
}

async function rafraichir() {
  try {
    const r = await fetch("/api/etat");
    if (!r.ok) throw new Error("HTTP " + r.status);
    const d = await r.json();
    const [classe, titre, sous] = phrase(d);
    $("phrase").className = classe; $("phrase").textContent = titre; $("sous-phrase").textContent = sous;
    $("source").textContent = `Base ${d.base}, mise à jour à ${d.mise_a_jour.slice(11)} (toutes les 30 s)`;
    chaine(d); service1(d); service2(d.documents);
    $("recentes").innerHTML = d.recentes.map(a => `<tr><td class="cat">${esc(a.type)}</td><td class="heure">${esc(a.vue)}</td>
       <td>${a.lien ? `<a href="${esc(a.lien)}" target="_blank" rel="noopener">${esc(a.reference)}</a>` : esc(a.reference)}</td>
       <td>${esc(a.objet)}</td><td>${esc(a.acheteur)}</td></tr>`).join("");
    $("pied").textContent = "Lecture seule : ce tableau de bord ne modifie ni la base ni les fichiers.";
  } catch (e) {
    $("phrase").className = "rouge";
    $("phrase").textContent = "Le tableau de bord ne reçoit plus de données.";
    $("sous-phrase").textContent = "Vérifier que MongoDB tourne et que la fenêtre uvicorn est ouverte, puis recharger la page.";
  }
}
rafraichir(); setInterval(rafraichir, 30000);
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def page():
    return PAGE