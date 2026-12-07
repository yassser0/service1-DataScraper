"""Service 2 - etape 13 : trouver les fichiers d'une annonce et les mettre dans la file.

Lit la page de detail de chaque annonce, repere les liens vers des fichiers
et les ajoute dans la collection "documents" (statut a_telecharger).
Le telechargeur s'occupe ensuite du telechargement.

Ce qu'on trouve sur le portail :
  - PV, RD, DR, RA : "Avis complementaire en ligne" (EntrepriseDownloadAvisJAL&idAvis=...)
  - AO : le DCE (formulaire de retrait, voir etape 14), seulement avec --avec-dce
  - les liens d'avis avec idAvis vide sont ignores (le portail renvoie sa page d'accueil)

Lancement :
    python -m service2_documents.etape13_liens_documents                 -> simulation, rien n'est ajoute
    python -m service2_documents.etape13_liens_documents --ajouter       -> ajoute dans la file
    options : --categories PV RD  --limite 5  --avec-dce  --inspecter-dce
"""
import argparse
import re
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from bs4 import BeautifulSoup

from commun.controle import Bloque, PageInattendue, controler
from commun.etape1_session import creer_session, requete
from commun.etape8_mongo import connecter
from service2_documents.etape11_stockage import nom_propre
from service2_documents.etape12_documents_mongo import ajouter, preparer
from service2_documents.etape14_dce import identite, url_dce

CATEGORIES = ["AO", "PV", "RD", "DR", "RA"]
# Tous les types de fichiers courants dans les marches publics
EXTENSIONS = (".pdf", ".zip", ".rar", ".7z", ".tar", ".gz",
              ".doc", ".docx", ".odt", ".rtf", ".txt",
              ".xls", ".xlsx", ".ods", ".csv",
              ".ppt", ".pptx", ".odp",
              ".jpg", ".jpeg", ".png", ".tif", ".tiff",
              ".dwg", ".dxf", ".xml")
MOTS_FICHIER = re.compile(r"download|t[ée]l[ée]charg", re.IGNORECASE)
MOTS_DCE = re.compile(r"\bdce\b|dossier de consultation|retrait|DemandeTelechargement", re.IGNORECASE)
PAUSE = 3  # secondes entre deux pages de detail


def trouver_fichiers(html: str, url_page: str):
    """Retourne (fichiers, boutons) :
    fichiers = liste de dicts {url, nom, dce} pour les liens directs,
    boutons  = textes des boutons PRADO (postback) qu'on ne sait pas encore suivre."""
    soup = BeautifulSoup(html, "html.parser")
    fichiers, vus, boutons = [], set(), []

    for lien in soup.find_all("a"):
        href = (lien.get("href") or "").strip()
        texte = " ".join(lien.get_text(" ", strip=True).split())
        onclick = lien.get("onclick") or ""

        if href.lower().startswith("javascript:") or "__doPostBack" in onclick:
            if MOTS_FICHIER.search(texte) or MOTS_DCE.search(texte):
                boutons.append(texte)
            continue
        if not href or href.startswith("#"):
            continue

        url = urljoin(url_page, href)
        # Lien d'avis sans numero (idAvis= vide) : le portail renvoie sa page d'accueil
        parametres = parse_qs(urlparse(url).query, keep_blank_values=True)
        if "idAvis" in parametres and not parametres["idAvis"][0].strip():
            continue
        chemin = unquote(urlparse(url).path)
        est_fichier = chemin.lower().endswith(EXTENSIONS) or MOTS_FICHIER.search(href + " " + texte)
        if not est_fichier or url in vus:
            continue
        vus.add(url)
        nom = PurePosixPath(chemin).name if chemin.lower().endswith(EXTENSIONS) else (texte or "fichier")
        fichiers.append({"url": url, "nom": nom[:150],
                         "dce": bool(MOTS_DCE.search(href + " " + texte))})
    return fichiers, boutons


def inspecter_dce(session, annonce: dict, url: str):
    """Regarde ce que renvoie le lien DCE, SANS remplir aucun formulaire :
    un fichier directement, ou une page (formulaire de retrait) ?"""
    with requete(session, "GET", url, stream=True) as reponse:
        type_mime = reponse.headers.get("Content-Type", "").split(";")[0].strip()
        print(f"   [inspection DCE]  {url}")
        print(f"      type recu : {type_mime or '?'}  -  "
              f"{reponse.headers.get('Content-Disposition', 'pas de nom de fichier')}")
        if type_mime != "text/html":
            print("      -> le DCE est un fichier en acces direct (pas de formulaire)")
            return
        html = reponse.text
    fichier = Path("outputs") / "details" / f"dce_{annonce['type']}_{nom_propre(annonce['reference'])}.html"
    fichier.parent.mkdir(parents=True, exist_ok=True)
    fichier.write_text(html, encoding="utf-8")
    champs = [c.get("name") for c in BeautifulSoup(html, "html.parser").find_all(["input", "select", "textarea"])
              if c.get("name") and c.get("type") != "hidden"]
    print(f"      -> page HTML (sans doute le formulaire de retrait), sauvegardee : {fichier}")
    print(f"      champs a remplir : {', '.join(champs[:15]) or 'aucun'}")


def traiter_annonce(session, db, annonce: dict, ajouter_en_base: bool, avec_dce: bool,
                    inspecter: bool = False, mise_a_jour: bool = False) -> int:
    """Cherche les fichiers de l'annonce et les ajoute dans la file.
    mise_a_jour=True : l'annonce a ete modifiee (rectificatif) apres une premiere recherche.
    Les nouveaux liens sont ajoutes normalement ; le DCE, qui garde la meme adresse,
    est retelecharge une fois par modification (s'il n'a pas change, il est reconnu
    comme doublon et n'est pas stocke deux fois)."""
    html = requete(session, "GET", annonce["lien"]).text
    controler(html, f"detail_{annonce['type']}")  # leve Bloque si le portail bloque
    fichiers, boutons = trouver_fichiers(html, annonce["lien"])

    print(f"\n{annonce['type']} {annonce['reference']} : {len(fichiers)} fichier(s)")
    nouveaux = 0
    for f in fichiers:
        if f["dce"] and inspecter:
            inspecter_dce(session, annonce, f["url"])
            continue
        if f["dce"] and not avec_dce:
            print(f"   [DCE ignore]  {f['nom']}")
            continue
        mode, url, nom = "direct", f["url"], f["nom"]
        if f["dce"]:
            # Adresse du formulaire de retrait, construite a partir de l'annonce
            mode, nom = "dce", "dossier_consultation.zip"
            if annonce.get("ref_consultation") and annonce.get("org_acronyme"):
                url = url_dce(annonce["ref_consultation"], annonce["org_acronyme"])
            if mise_a_jour and db.documents.find_one({"annonce_cle": annonce["cle"], "mode": "dce"}, {"_id": 1}):
                # Meme adresse que le premier DCE : on la distingue par un repere "#maj-..."
                # (la partie apres # n'est jamais envoyee au portail)
                quand = annonce.get("modifiee_le") or datetime.now(timezone.utc)
                url = f"{url}#maj-{quand:%Y%m%d%H%M}"
                nom = "dossier_consultation_maj.zip"
        if ajouter_en_base:
            nouveau = ajouter(db, annonce, url, nom, mode)
            nouveaux += nouveau
            print(f"   [{'ajoute' if nouveau else 'deja connu'}]  {mode:<6} {nom}  {url[:90]}")
        else:
            print(f"   [simulation]  {mode:<6} {nom}  {url[:90]}")
    for texte in boutons:
        print(f"   [bouton PRADO non gere]  {texte}")

    if ajouter_en_base:
        db.annonces.update_one({"_id": annonce["_id"]},
                               {"$set": {"documents_cherches_le": datetime.now(timezone.utc)}})
    return nouveaux


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ajouter", action="store_true", help="ajouter dans la file (sinon simulation)")
    parser.add_argument("--avec-dce", action="store_true", help="inclure les DCE (accord du chef requis)")
    parser.add_argument("--inspecter-dce", action="store_true",
                        help="regarder ce que renvoie le lien DCE (aucun formulaire rempli)")
    parser.add_argument("--categories", nargs="+", default=CATEGORIES)
    parser.add_argument("--limite", type=int, default=3, help="annonces par categorie")
    args = parser.parse_args()

    if args.avec_dce:
        identite()  # verifie tout de suite que l'identite du retrait est dans le .env
    db = connecter()
    preparer(db)
    session = creer_session()
    if not args.ajouter:
        print("SIMULATION : rien ne sera ajoute (utilisez --ajouter).")

    total = 0
    try:
        for t in args.categories:
            # Les annonces les plus recentes dont on n'a pas encore cherche les fichiers
            annonces = db.annonces.find({"type": t, "documents_cherches_le": {"$exists": False}},
                                        sort=[("premiere_vue", -1)], limit=args.limite)
            for annonce in annonces:
                try:
                    total += traiter_annonce(session, db, annonce, args.ajouter, args.avec_dce,
                                             args.inspecter_dce)
                except PageInattendue as erreur:
                    print(f"\n{t} {annonce['reference']} : page inattendue ({erreur})")
                time.sleep(PAUSE)
    except Bloque as erreur:
        print(f"\nBLOQUE par le portail : {erreur}. Arret.")
    print(f"\nTermine : {total} nouveau(x) fichier(s) dans la file.")


if __name__ == "__main__":
    main()