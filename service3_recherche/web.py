"""Service 3 - page web de recherche, ajoutee au tableau de bord.

    http://localhost:8000/recherche            la page
    http://localhost:8000/api/recherche?q=...  les resultats (JSON)
    http://localhost:8000/api/recherche.csv?q=...  TOUS les resultats, en CSV (pour Excel)
    http://localhost:8000/fichier/<id>         telecharger un fichier d'une annonce

Lecture seule : la page ne modifie ni MongoDB, ni l'index, ni les fichiers.
"""
import csv
import io
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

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


def requete_de(q, type, reference, lieu, acheteur, procedure, estimation_min, estimation_max,
               limite_apres, limite_avant, depuis, ouvertes, avec_dce, tri, debut=0, taille=PAR_PAGE):
    """Les parametres de la page -> la requete OpenSearch (la meme pour l'ecran et le CSV)."""
    return construire_requete(
        q, type, depuis or None, None, acheteur or None, avec_dce, taille, reference or None,
        lieu or None, procedure or None, estimation_min, estimation_max, limite_apres or None,
        limite_avant or None, ouvertes, debut=max(0, debut),
        tri=tri if tri in ("pertinence", "recent", "limite") else "pertinence",
        balises=(DEBUT_SURLIGNE, FIN_SURLIGNE), comptes_toutes_categories=True)


@routeur.get("/api/recherche")
def api_recherche(q: str = "", type: Optional[List[str]] = Query(None), reference: str = "",
                  lieu: str = "", acheteur: str = "", procedure: str = "",
                  estimation_min: Optional[float] = None, estimation_max: Optional[float] = None,
                  limite_apres: str = "", limite_avant: str = "", depuis: str = "",
                  ouvertes: bool = False, avec_dce: bool = False,
                  tri: str = "pertinence", debut: int = 0):
    requete = requete_de(q, type, reference, lieu, acheteur, procedure, estimation_min, estimation_max,
                         limite_apres, limite_avant, depuis, ouvertes, avec_dce, tri, debut)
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


COLONNES_CSV = ["Catégorie", "Référence", "Objet", "Estimation TTC (DH)", "Lieu d'exécution",
                "Procédure", "Acheteur public", "Date limite", "Détectée le", "Fichiers", "DCE", "Lien"]


def date_fr(texte, avec_heure=True):
    if not texte:
        return ""
    try:
        d = datetime.fromisoformat(texte)
        d = d.astimezone() if d.tzinfo else d  # premiere_vue est en UTC, date_limite en heure du Maroc
        return d.strftime("%d/%m/%Y %H:%M" if avec_heure else "%d/%m/%Y")
    except ValueError:
        return texte


def montant_fr(valeur):
    return "" if valeur is None else f"{valeur:.2f}".replace(".", ",")  # Excel francais : virgule


@routeur.get("/api/recherche.csv")
def api_recherche_csv(q: str = "", type: Optional[List[str]] = Query(None), reference: str = "",
                      lieu: str = "", acheteur: str = "", procedure: str = "",
                      estimation_min: Optional[float] = None, estimation_max: Optional[float] = None,
                      limite_apres: str = "", limite_avant: str = "", depuis: str = "",
                      ouvertes: bool = False, avec_dce: bool = False, tri: str = "pertinence"):
    """TOUS les resultats de la recherche (pas seulement les 20 affiches), en CSV pour Excel."""
    requete = requete_de(q, type, reference, lieu, acheteur, procedure, estimation_min, estimation_max,
                         limite_apres, limite_avant, depuis, ouvertes, avec_dce, tri, taille=1000)
    for inutile in ("highlight", "aggs", "from"):
        requete.pop(inutile, None)
    requete["sort"] = requete["sort"] + [{"cle": "asc"}]  # ordre stable pour lire page apres page

    sortie = io.StringIO()
    ecrivain = csv.writer(sortie, delimiter=";", lineterminator="\r\n")
    ecrivain.writerow(COLONNES_CSV)
    while True:  # par paquets de 1000 (search_after) : pas de limite au nombre d'annonces
        try:
            hits = client().search(index=INDEX, body=requete)["hits"]["hits"]
        except HTTPException:
            raise
        except Exception as e:
            return JSONResponse({"erreur": f"L'export a echoue : {e!r}"[:300]}, status_code=503)
        for h in hits:
            a = h["_source"]
            ecrivain.writerow([
                a.get("type"), a.get("reference"), a.get("objet"), montant_fr(a.get("estimation")),
                a.get("lieu_execution"), a.get("procedure"), a.get("acheteur"),
                date_fr(a.get("date_limite")), date_fr(a.get("premiere_vue")),
                a.get("nb_documents") or 0, "oui" if a.get("a_dce") else "non", a.get("lien")])
        if len(hits) < requete["size"]:
            break
        requete["search_after"] = hits[-1]["sort"]

    mots = re.sub(r"[^\w]+", "_", q.strip(), flags=re.UNICODE).strip("_")[:40] or "toutes"
    horodatage = f"{datetime.now():%Y-%m-%d_%H%M}"
    nom = f"annonces_{mots}_{horodatage}.csv"
    # Un en-tete HTTP n'accepte pas l'arabe tel quel : nom encode (filename*) + nom de secours ASCII
    mots_ascii = re.sub(r"[^A-Za-z0-9_]", "", mots).strip("_") or "recherche"
    secours = f"annonces_{mots_ascii}_{horodatage}.csv"
    return Response("\ufeff" + sortie.getvalue(),  # BOM : Excel lit les accents et l'arabe correctement
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition":
                             f"attachment; filename=\"{secours}\"; filename*=UTF-8''{quote(nom)}"})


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