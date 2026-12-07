"""Service 3 - page web de recherche, ajoutee au tableau de bord.

    http://localhost:8000/recherche            la page
    http://localhost:8000/api/recherche?q=...  les resultats (JSON)
    http://localhost:8000/fichier/<id>         telecharger un fichier d'une annonce

Lecture seule : la page ne modifie ni MongoDB, ni l'index, ni les fichiers.
"""
from pathlib import Path
from typing import List, Optional

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from commun.mongo import connecter as connecter_mongo
from service2_documents.stockage import RACINE, chemin_de
from service3_recherche.chercher import construire_requete
from service3_recherche.connexion import INDEX, connecter

routeur = APIRouter()
DEBUT_SURLIGNE, FIN_SURLIGNE = "", ""  # reperes invisibles, remplaces par <mark> dans la page
PAR_PAGE = 20
_client = None
_db = None


def client():
    global _client
    if _client is None:
        try:
            _client = connecter()
        except SystemExit as e:  # OpenSearch arrete
            raise HTTPException(503, str(e).splitlines()[0])
    return _client


def base():
    global _db
    if _db is None:
        _db = connecter_mongo()
    return _db


def fichiers_de(cles: list) -> dict:
    """Fichiers telecharges de chaque annonce, DCE en premier."""
    resultat = {}
    for d in base().documents.find({"annonce_cle": {"$in": cles}, "statut": "telecharge"},
                                   {"annonce_cle": 1, "cle_stockage": 1, "nom": 1, "mode": 1, "taille": 1}):
        nom = (d.get("cle_stockage") or d.get("nom") or "fichier").replace("\\", "/").rsplit("/", 1)[-1]
        resultat.setdefault(d["annonce_cle"], []).append({
            "id": str(d["_id"]), "nom": nom, "dce": d.get("mode") == "dce",
            "mo": round((d.get("taille") or 0) / 1024 ** 2, 1),
        })
    for liste in resultat.values():
        liste.sort(key=lambda f: (not f["dce"], f["nom"]))
    return resultat


@routeur.get("/api/recherche")
def api_recherche(q: str = "", type: Optional[List[str]] = Query(None), reference: str = "",
                  lieu: str = "", acheteur: str = "", procedure: str = "",
                  estimation_min: Optional[float] = None, estimation_max: Optional[float] = None,
                  limite_apres: str = "", limite_avant: str = "", depuis: str = "",
                  ouvertes: bool = False, avec_dce: bool = False,
                  tri: str = "pertinence", debut: int = 0):
    requete = construire_requete(
        q, type, depuis or None, None, acheteur or None, avec_dce, PAR_PAGE, reference or None,
        lieu or None, procedure or None, estimation_min, estimation_max, limite_apres or None,
        limite_avant or None, ouvertes, debut=max(0, debut),
        tri=tri if tri in ("pertinence", "recent", "limite") else "pertinence",
        balises=(DEBUT_SURLIGNE, FIN_SURLIGNE), comptes_toutes_categories=True)
    try:
        reponse = client().search(index=INDEX, body=requete)
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse({"erreur": f"La recherche a echoue : {e!r}"[:300]}, status_code=503)

    hits = reponse["hits"]["hits"]
    fichiers = fichiers_de([h["_source"]["cle"] for h in hits])
    resultats = []
    for h in hits:
        a = h["_source"]
        surligne = h.get("highlight", {})
        resultats.append({
            "type": a.get("type"), "reference": a.get("reference"),
            "objet": (surligne.get("objet") or surligne.get("objet.arabe") or [a.get("objet") or ""])[0],
            "acheteur": a.get("acheteur"), "lieu": a.get("lieu_execution"),
            "procedure": a.get("procedure"), "estimation": a.get("estimation"),
            "date_limite": a.get("date_limite"), "detectee": a.get("premiere_vue"),
            "lien": a.get("lien"), "fichiers": fichiers.get(a.get("cle"), []),
        })
    return {
        "total": reponse["hits"]["total"]["value"], "ms": reponse["took"],
        "par_type": {b["key"]: b["doc_count"] for b in reponse["aggregations"]["par_type"]["buckets"]},
        "debut": debut, "par_page": PAR_PAGE, "resultats": resultats,
    }


@routeur.get("/fichier/{identifiant}")
def fichier(identifiant: str):
    try:
        doc = base().documents.find_one({"_id": ObjectId(identifiant), "statut": "telecharge"})
    except InvalidId:
        doc = None
    if not doc or not doc.get("cle_stockage"):
        raise HTTPException(404, "Fichier inconnu.")
    chemin = chemin_de(doc["cle_stockage"]).resolve()
    if RACINE.resolve() not in chemin.parents or not chemin.is_file():  # jamais en dehors de documents/
        raise HTTPException(404, "Fichier absent du disque.")
    return FileResponse(chemin, filename=chemin.name)


@routeur.get("/recherche", response_class=HTMLResponse)
def page_recherche():
    return PAGE


PAGE = Path(__file__).with_name("page_recherche.html").read_text(encoding="utf-8")
