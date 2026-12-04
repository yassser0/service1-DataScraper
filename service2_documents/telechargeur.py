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
from urllib.parse import unquote

import requests

from commun.controle import Bloque, controler, sauvegarder
from commun.etape1_session import creer_session, requete
from commun.etape8_mongo import connecter
from service2_documents.etape14_dce import ouvrir_telechargement_dce
from service2_documents.etape11_stockage import (chemin_de, cle_stockage, ranger, recevoir,
                                                 zip_valide)
from service2_documents.etape12_documents_mongo import (a_traiter, bilan, infos_annonce,
                                                        marquer_echec, marquer_ok, prendre, preparer)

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


def traiter_un(session, db, doc: dict, etiquette: str = ""):
    """Telecharge un fichier deja reserve et note le resultat (OK, panne ou echec)."""
    try:
        cle, taille = telecharger(session, db, doc)
        print(f"  {etiquette} OK     {doc['type']} {doc['reference']} -> {cle} ({taille / 1024 ** 2:.1f} Mo)")
        return True
    except Bloque:
        # On libere le fichier (il sera repris apres la pause) et on previent l'appelant
        db.documents.update_one({"_id": doc["_id"]}, {"$set": {"prochain_essai": doc["prochain_essai"]}})
        raise
    except Exception as erreur:
        # Panne du portail ou coupure reseau : reessai sans abandon. Autres erreurs : 5 essais.
        temporaire = isinstance(erreur, PanneTemporaire) or (
            isinstance(erreur, requests.RequestException) and not isinstance(erreur, requests.HTTPError))
        marquer_echec(db, doc, str(erreur) or repr(erreur), temporaire)
        print(f"  {etiquette} {'PANNE ' if temporaire else 'ECHEC '} {doc['type']} {doc['reference']} : "
              f"{erreur!r}" + (" (nouvel essai plus tard)" if temporaire else ""))
        return False


class Telechargeurs:
    """Telechargeurs qui tournent EN FOND, en continu, pendant que le service 2 cherche
    les fichiers des nouvelles annonces : un fichier est telecharge des qu'il entre dans la file.

    workers_dce ouvriers pour les DCE (gros .zip, retrait) + 1 ouvrier pour les avis.
    Chaque ouvrier a sa propre session et RESERVE son fichier dans MongoDB (prendre),
    donc deux ouvriers ne prennent jamais le meme fichier.
    Si le portail bloque (403/429), tous les ouvriers s'arretent et 'bloque' contient l'erreur."""

    def __init__(self, db, workers_dce: int = 2, attente_vide: int = 5):
        self.db = db
        self.attente_vide = attente_vide   # secondes d'attente quand la file est vide
        self.arret = threading.Event()
        self.bloque = None                 # l'erreur Bloque, si le portail a bloque
        self.compteur = 0                  # fichiers traites (OK + echecs)
        self.verrou = threading.Lock()
        modes = ["dce"] * workers_dce + ["direct"]
        self.threads = [threading.Thread(target=self._ouvrier, args=(m, i + 1), daemon=True,
                                         name=f"telechargeur-{m}-{i + 1}") for i, m in enumerate(modes)]

    def demarrer(self):
        for t in self.threads:
            t.start()
        return self

    def arreter(self, attente: float = 120):
        """Demande l'arret. Un telechargement en cours se termine (au plus 'attente' secondes)."""
        self.arret.set()
        fin = time.monotonic() + attente
        for t in self.threads:
            t.join(max(0.0, fin - time.monotonic()))

    def actifs(self) -> bool:
        return any(t.is_alive() for t in self.threads)

    def traites_depuis(self, avant: int) -> int:
        with self.verrou:
            return self.compteur - avant

    def _ouvrier(self, mode: str, numero: int):
        etiquette = "[DCE] " if mode == "dce" else "[AVIS]"
        session = creer_session()
        while not self.arret.is_set():
            try:
                doc = prendre(self.db, mode)
            except Exception as erreur:  # MongoDB indisponible un instant
                print(f"  {etiquette} erreur MongoDB : {erreur!r}")
                self.arret.wait(self.attente_vide)
                continue
            if doc is None:
                self.arret.wait(self.attente_vide)  # file vide : on regarde a nouveau dans 5 s
                continue
            try:
                ok = traiter_un(session, self.db, doc, etiquette)
            except Bloque as erreur:
                self.bloque = erreur
                self.arret.set()  # previent les autres ouvriers
                return
            except Exception as erreur:  # imprevu : on note et on continue avec une session neuve
                print(f"  {etiquette} erreur imprevue : {erreur!r}")
                ok = False
                session = creer_session()
            with self.verrou:
                self.compteur += 1
            if not ok:
                session = creer_session()  # apres une coupure, on repart d'une session propre
            self.arret.wait(PAUSE_FICHIER)  # politesse envers le portail


def telecharger_en_parallele(db, workers_dce: int = 2) -> int:
    """Vide la file une fois (pour les tests et --une-fois), avec les memes ouvriers.
    Retourne le nombre de fichiers traites. Leve Bloque si le portail bloque."""
    equipe = Telechargeurs(db, workers_dce, attente_vide=1).demarrer()
    while equipe.actifs():
        # on s'arrete quand la file est vide et que plus personne ne telecharge
        if a_traiter(db, limite=1) == [] and not equipe.arret.is_set():
            time.sleep(PAUSE_FICHIER + 1)
            if a_traiter(db, limite=1) == []:
                equipe.arreter(attente=24 * 3600)
        time.sleep(1)
    if equipe.bloque:
        raise equipe.bloque
    return equipe.compteur


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--une-fois", action="store_true", help="un seul passage puis arret")
    parser.add_argument("--workers-dce", type=int, default=2, help="DCE telecharges en meme temps")
    args = parser.parse_args()

    db = connecter()
    preparer(db)
    print("Telechargeur demarre. Bilan :", bilan(db) or "vide")

    while True:
        try:
            traites = telecharger_en_parallele(db, args.workers_dce)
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