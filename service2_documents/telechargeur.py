"""Service 2 - le telechargeur (processus separe du scraper).

Boucle : prend les fichiers "a_telecharger" dans MongoDB, les telecharge,
verifie, calcule le SHA-256, les range dans documents/ et met a jour la base.
Lancement :  python -m service2_documents.telechargeur
             python -m service2_documents.telechargeur --une-fois   (un seul passage, pour tester)
"""
import argparse
import mimetypes
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote

import requests

from commun.controle import Bloque, controler, sauvegarder
from commun.etape1_session import creer_session, requete
from commun.etape8_mongo import connecter
from service2_documents.etape14_dce import ouvrir_telechargement_dce
from service2_documents.etape11_stockage import (chemin_de, cle_stockage, ranger, recevoir,
                                                 zip_valide)
from service2_documents.etape12_documents_mongo import (a_traiter, bilan, infos_annonce,
                                                        marquer_echec, marquer_ok, preparer)

class PanneTemporaire(RuntimeError):
    """Le portail est indisponible (503, 502...) : on reessaiera plus tard, sans abandonner."""


PAUSE_FICHIER = 3    # secondes entre deux fichiers : on reste poli avec le portail
PAUSE_VIDE = 60      # secondes d'attente quand il n'y a rien a telecharger
MORCEAU = 1024 * 1024  # on lit 1 Mo a la fois


def nom_depuis_reponse(reponse, nom_defaut: str) -> str:
    """Nom du fichier donne par le serveur (Content-Disposition), sinon le nom connu."""
    entete = reponse.headers.get("Content-Disposition", "")
    if "filename*=" in entete:  # forme normalisee : filename*=UTF-8''R%C3%A9siliation.pdf
        return unquote(entete.split("filename*=")[-1].split("''")[-1].strip('"; '))
    if "filename=" not in entete:
        return nom_defaut
    nom = unquote(entete.split("filename=")[-1].strip('"; '))
    # Le serveur envoie de l'UTF-8 que requests lit en latin-1 : "RÃ©siliation" -> "Résiliation"
    try:
        return nom.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return nom


def telecharger(session, db, doc: dict):
    try:
        # stream=True : le fichier n'est pas charge en memoire d'un coup
        if doc.get("mode") == "dce":
            reponse = ouvrir_telechargement_dce(session, doc["url"])  # retrait + telechargement
        else:
            reponse = requete(session, "GET", doc["url"], stream=True)
    except requests.HTTPError as erreur:
        code = erreur.response.status_code
        if code in (403, 429):
            raise Bloque(f"HTTP {code}") from erreur
        if code >= 500:
            raise PanneTemporaire(f"HTTP {code} (portail indisponible)") from erreur
        raise RuntimeError(f"HTTP {code}") from erreur

    with reponse:
        if reponse.status_code != 200:
            raise RuntimeError(f"HTTP {reponse.status_code}")
        type_mime = reponse.headers.get("Content-Type", "").split(";")[0].strip()
        # Une page HTML au lieu d'un fichier = erreur, session expiree ou blocage
        if type_mime == "text/html":
            html = reponse.text
            controler(html, f"document_{doc['_id']}")  # leve Bloque si blocage
            page = sauvegarder(html, f"document_{doc['type']}_{doc['_id']}")  # pour l'analyser
            raise RuntimeError(f"page HTML recue au lieu d'un fichier -> {page}")
        nom = nom_depuis_reponse(reponse, doc["nom"])
        attendu = int(reponse.headers.get("Content-Length") or 0)
        temporaire, taille, sha = recevoir(reponse.iter_content(MORCEAU), str(doc["_id"]))

    try:
        if taille == 0:
            raise RuntimeError("fichier vide")
        if attendu and taille != attendu:
            raise RuntimeError(f"telechargement coupe ({taille}/{attendu} octets)")
        if nom.lower().endswith(".zip") and not zip_valide(temporaire):
            raise RuntimeError("zip corrompu")
    except Exception:
        temporaire.unlink(missing_ok=True)
        raise

    extension = nom.rsplit(".", 1)[-1] if "." in nom else (mimetypes.guess_extension(type_mime) or "").lstrip(".")
    # Doublon : le meme fichier (meme SHA-256) est deja sur le disque -> on ne le garde pas deux fois,
    # ce fichier pointe vers la copie existante (le lien avec son annonce reste dans la base)
    original = db.documents.find_one({"sha256": sha, "statut": "telecharge", "_id": {"$ne": doc["_id"]},
                                      "cle_stockage": {"$ne": None}})
    if original and chemin_de(original["cle_stockage"]).exists():
        temporaire.unlink(missing_ok=True)
        marquer_ok(db, doc, original["cle_stockage"], taille, sha, extension.lower())
        return original["cle_stockage"] + "  (doublon, deja present)", taille

    org, ref_consultation = infos_annonce(db, doc)  # dossier unique de l'annonce
    cle = cle_stockage(doc["type"], doc["reference"], nom, org, ref_consultation)
    # Meme nom mais contenu different dans la meme annonce : on ajoute un suffixe
    if db.documents.find_one({"cle_stockage": cle, "sha256": {"$ne": sha}}, {"_id": 1}):
        base, point, ext = nom.rpartition(".")
        nom = f"{base}_{sha[:8]}.{ext}" if point else f"{nom}_{sha[:8]}"
        cle = cle_stockage(doc["type"], doc["reference"], nom, org, ref_consultation)
    ranger(temporaire, cle)
    marquer_ok(db, doc, cle, taille, sha, extension.lower())
    return cle, taille


def passage(session, db, mode: str = None) -> int:
    """Un passage sur la file d'attente. Retourne le nombre de fichiers traites."""
    etiquette = {"dce": "[DCE] ", "direct": "[AVIS]"}.get(mode, "")
    docs = a_traiter(db, mode=mode)
    for doc in docs:
        try:
            cle, taille = telecharger(session, db, doc)
            print(f"  {etiquette} OK     {doc['type']} {doc['reference']} -> {cle} ({taille / 1024 ** 2:.1f} Mo)")
        except Bloque:
            raise  # on ne continue pas si le portail bloque
        except Exception as erreur:
            # Panne du portail ou coupure reseau : reessai sans abandon. Autres erreurs : 5 essais.
            temporaire = isinstance(erreur, PanneTemporaire) or (
                isinstance(erreur, requests.RequestException) and not isinstance(erreur, requests.HTTPError))
            marquer_echec(db, doc, str(erreur) or repr(erreur), temporaire)
            print(f"  {etiquette} {'PANNE ' if temporaire else 'ECHEC '} {doc['type']} {doc['reference']} : "
                  f"{erreur!r}" + (" (nouvel essai plus tard)" if temporaire else ""))
        time.sleep(PAUSE_FICHIER)
    return len(docs)


def telecharger_en_parallele(db) -> int:
    """Deux files en meme temps, chacune avec sa propre session :
    les DCE (gros .zip, retrait) et les avis (petits fichiers directs).
    Un gros DCE ne bloque donc plus les avis. Si le portail bloque, tout s'arrete."""
    arret = threading.Event()

    def vider(mode: str) -> int:
        session, total = creer_session(), 0
        while not arret.is_set():
            try:
                traites = passage(session, db, mode)
            except Bloque:
                arret.set()  # previent l'autre file
                raise
            total += traites
            if traites == 0:
                break
        return total

    with ThreadPoolExecutor(max_workers=2) as executeur:
        taches = [executeur.submit(vider, mode) for mode in ("dce", "direct")]
        resultats = [t.exception() or t.result() for t in taches]
    for r in resultats:
        if isinstance(r, Exception):
            raise r
    return sum(resultats)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--une-fois", action="store_true", help="un seul passage puis arret")
    args = parser.parse_args()

    db = connecter()
    preparer(db)
    print("Telechargeur demarre. Bilan :", bilan(db) or "vide")

    while True:
        try:
            traites = telecharger_en_parallele(db)
        except Bloque as erreur:
            print(f"  BLOQUE par le portail : {erreur}. Pause de 30 min.")
            if args.une_fois:
                break
            time.sleep(30 * 60)
            continue
        if args.une_fois:
            break
        if traites == 0:
            time.sleep(PAUSE_VIDE)
    print("Bilan :", bilan(db))


if __name__ == "__main__":
    main()