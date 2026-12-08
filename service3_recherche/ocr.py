"""Service 3 - OCR : lire le texte des PDF SCANNES (et des images) avec Tesseract.

Un PV ou un RD scanne est une photo de page : la lecture normale n'y trouve aucun texte (statut "vide").
Ici, chaque page est transformee en image puis lue par Tesseract, en francais ET en arabe.
Le texte trouve remplace le texte vide dans l'index "pieces" : la recherche dans les documents
le trouve alors comme les autres, sans rien changer a la page web.

L'OCR est lent (quelques secondes par page) : il tourne EN FOND dans le service 3, seulement quand
la lecture normale n'a plus rien a lire, une piece a la fois, avec une pause entre deux pages.

Tesseract est un logiciel a installer UNE FOIS sur le PC serveur (il ne passe pas par GitHub) :
https://github.com/UB-Mannheim/tesseract/wiki  (cocher Arabic et French a l'installation).
Sans Tesseract, rien ne plante : l'OCR est simplement saute.

Lancement :
    python -m service3_recherche.ocr --verifier      Tesseract est-il la, avec le francais et l'arabe ?
    python -m service3_recherche.ocr --bilan         combien de pieces scannees, combien deja lues par OCR
    python -m service3_recherche.ocr --lire 3        lire 3 pieces scannees maintenant (test)
"""
import sys
import argparse
import io
import logging
import os
import shutil
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from service3_recherche.extraction import TAILLE_MAX_PIECE, TEXTE_MAX, nom_zip

os.environ.setdefault("OMP_THREAD_LIMIT", "1")  # Tesseract sur 1 seul coeur : le PC sert aussi aux services 1 et 2

LANGUES = "fra+ara"
PAGES_MAX_OCR = 20       # pages lues au plus par piece (un PV fait 1 a 5 pages ; les infos utiles sont au debut)
RESOLUTION = 250         # points par pouce : bon compromis lisibilite / vitesse
PAUSE_PAGE = 0.5         # secondes entre deux pages
DELAI_PAGE = 120         # une page qui prend plus de 2 min est abandonnee
IMAGES = {"jpg", "jpeg", "png", "tif", "tiff", "bmp"}
CHEMINS_WINDOWS = [r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                   r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"]

_tesseract = None  # chemin trouve, garde en memoire


def trouver_tesseract():
    """Chemin de tesseract(.exe), ou None s'il n'est pas installe. TESSERACT_CMD dans le .env pour forcer."""
    global _tesseract
    if _tesseract:
        return _tesseract
    for chemin in [os.getenv("TESSERACT_CMD"), *CHEMINS_WINDOWS, shutil.which("tesseract")]:
        if chemin and Path(chemin).exists():
            _tesseract = chemin
            return chemin
    return None


def verifier() -> tuple:
    """(ok, message) : Tesseract present, avec le francais et l'arabe."""
    chemin = trouver_tesseract()
    if not chemin:
        return False, "Tesseract n'est pas installe"
    try:
        import pytesseract
        pytesseract.pytesseract.tesseract_cmd = chemin
        langues = set(pytesseract.get_languages(config=""))
    except Exception as erreur:
        return False, f"Tesseract ne repond pas ({erreur!r})"[:150]
    manque = [l for l in LANGUES.split("+") if l not in langues]
    if manque:
        return False, f"langue(s) manquante(s) : {', '.join(manque)}"
    return True, f"{chemin} ({LANGUES})"


def lire_image(image) -> str:
    import pytesseract
    pytesseract.pytesseract.tesseract_cmd = trouver_tesseract()
    # --psm 3 : page entiere, colonnes detectees automatiquement
    return pytesseract.image_to_string(image.convert("L"), lang=LANGUES, config="--psm 3", timeout=DELAI_PAGE)


def ocr_pdf(donnees: bytes) -> tuple:
    """(texte, nombre de pages du PDF). Seules les PAGES_MAX_OCR premieres pages sont lues."""
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(donnees)
    try:
        total = len(pdf)
        morceaux = []
        for i in range(min(total, PAGES_MAX_OCR)):
            page = pdf[i]
            try:
                image = page.render(scale=RESOLUTION / 72).to_pil()
                morceaux.append(lire_image(image))
            except RuntimeError:  # delai depasse ou page illisible : on passe a la suivante
                morceaux.append("")
            finally:
                page.close()
            if sum(map(len, morceaux)) > TEXTE_MAX:
                break
            time.sleep(PAUSE_PAGE)
        return "\n".join(morceaux), total
    finally:
        pdf.close()


def ocr_fichier(nom: str, donnees: bytes) -> tuple:
    """(texte, nombre de pages) d'un PDF scanne ou d'une image."""
    extension = PurePosixPath(nom.lower()).suffix.lstrip(".")
    if extension == "pdf":
        return ocr_pdf(donnees)
    from PIL import Image
    return lire_image(Image.open(io.BytesIO(donnees))), 1


def donnees_piece(chemin: Path, piece: str) -> bytes:
    """Les octets d'une piece : le fichier lui-meme, ou un fichier dans le zip (ou dans un zip du zip)."""
    if not chemin.name.lower().endswith(".zip"):
        return chemin.read_bytes()
    return _dans_zip(chemin.read_bytes(), piece)


def _dans_zip(donnees: bytes, piece: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(donnees)) as archive:
        for info in archive.infolist():
            nom = nom_zip(info)
            if nom == piece:
                return archive.read(info)
            if nom.lower().endswith(".zip") and piece.startswith(nom + "/"):
                return _dans_zip(archive.read(info), piece[len(nom) + 1:])
    raise FileNotFoundError(f"{piece} introuvable dans le zip")


# --- choix des pieces a lire et mise a jour de l'index -------------------------------------------

def requete_a_lire() -> dict:
    """Pieces scannees (PDF sans texte) ou images, pas encore passees a l'OCR."""
    return {"bool": {
        "should": [
            {"bool": {"filter": [{"term": {"statut": "vide"}}, {"term": {"format": "pdf"}}]}},
            {"bool": {"filter": [{"term": {"statut": "non_lu"}}, {"terms": {"format": sorted(IMAGES)}}]}},
        ],
        "minimum_should_match": 1,
        "must_not": [{"exists": {"field": "ocr"}}],
    }}


def a_lire(client, limite: int = 1) -> list:
    from service3_recherche.pieces import INDEX_PIECES
    r = client.search(index=INDEX_PIECES, body={
        "size": limite, "query": requete_a_lire(), "sort": [{"lu_le": "desc"}],  # les plus recents d'abord
        "_source": {"excludes": ["texte"]}})
    return r["hits"]["hits"]


def _id_mongo(texte: str):
    from bson import ObjectId
    return ObjectId(texte) if ObjectId.is_valid(texte) else texte


def lire_piece(db, client, hit: dict) -> str:
    """OCR d'une piece de l'index. Retourne "ok" (texte trouve), "vide", "absent" ou "erreur"."""
    from service2_documents.stockage import chemin_de
    from service3_recherche.pieces import INDEX_PIECES
    s = hit["_source"]
    doc = db.documents.find_one({"_id": _id_mongo(s["document_id"])}, {"cle_stockage": 1})
    maintenant = datetime.now(timezone.utc).isoformat()
    maj = {"ocr_le": maintenant}
    try:
        if not doc or not doc.get("cle_stockage") or not chemin_de(doc["cle_stockage"]).exists():
            maj["ocr"] = "absent"
        else:
            donnees = donnees_piece(chemin_de(doc["cle_stockage"]), s["piece"])
            if len(donnees) > TAILLE_MAX_PIECE:
                maj["ocr"] = "trop_gros"
            else:
                texte, pages = ocr_fichier(s["piece"], donnees)
                texte = " ".join(texte.split())[:TEXTE_MAX]
                maj["nb_pages"] = pages
                if sum(c.isalnum() for c in texte) >= 10:
                    maj.update({"ocr": "ok", "statut": "ok", "texte": texte})
                else:
                    maj["ocr"] = "vide"  # page blanche, plan, photo sans texte
    except Exception as erreur:
        maj["ocr"] = "erreur"
        logging.warning("OCR : %s %s illisible (%r)", s.get("reference"), s["piece"], erreur)
    client.update(index=INDEX_PIECES, id=hit["_id"], body={"doc": maj}, retry_on_conflict=3)
    if maj["ocr"] == "ok":  # le compte du bilan : une piece scannee de moins, une piece lue de plus
        inc = {"texte_pieces_lues": 1}
        if s.get("statut") == "vide":
            inc["texte_scannees"] = -1
        db.documents.update_one({"_id": _id_mongo(s["document_id"])},
                                {"$inc": inc, "$set": {"texte_statut": "ok"}})
    return maj["ocr"]


def passage(db, client, limite: int = 1) -> int:
    """OCR de jusqu'a 'limite' pieces. Retourne le nombre de pieces traitees (0 : plus rien a lire)."""
    from service3_recherche.pieces import INDEX_PIECES
    hits = a_lire(client, limite)
    for hit in hits:
        s = hit["_source"]
        debut = time.monotonic()
        resultat = lire_piece(db, client, hit)
        logging.info("OCR : %s %s - %s : %s (%.0f s)", s.get("type"), s.get("reference"), s["piece"],
                     {"ok": "texte trouve", "vide": "aucun texte", "absent": "fichier ABSENT",
                      "erreur": "illisible", "trop_gros": "trop gros"}[resultat], time.monotonic() - debut)
    if hits:
        client.indices.refresh(index=INDEX_PIECES)
    return len(hits)


def bilan(client) -> dict:
    from service3_recherche.pieces import INDEX_PIECES
    if not client.indices.exists(index=INDEX_PIECES):
        return {"restantes": 0, "faites": 0, "avec_texte": 0}
    compter = lambda q: client.count(index=INDEX_PIECES, body={"query": q})["count"]
    return {"restantes": compter(requete_a_lire()),
            "faites": compter({"exists": {"field": "ocr"}}),
            "avec_texte": compter({"term": {"ocr": "ok"}})}


def main():
    ap = argparse.ArgumentParser(description="OCR des PDF scannes (Tesseract)")
    ap.add_argument("--verifier", action="store_true", help="Tesseract est-il installe, avec fra et ara ?")
    ap.add_argument("--bilan", action="store_true")
    ap.add_argument("--lire", type=int, metavar="N", help="lire N pieces scannees maintenant (test)")
    args = ap.parse_args()
    # affichage sans plantage quand la sortie passe dans | Select-String (cp1252 sous Windows)
    sys.stdout.reconfigure(errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("opensearch").setLevel(logging.WARNING)

    ok, message = verifier()
    print(("OK   " if ok else "NON  ") + "Tesseract : " + message)
    if args.verifier or not (args.bilan or args.lire):
        return
    from commun.mongo import connecter as connecter_mongo
    from service3_recherche.connexion import connecter
    from service3_recherche.pieces import creer_index_pieces
    db, client = connecter_mongo(), connecter()
    creer_index_pieces(client)  # ajoute les champs "ocr" a un index deja cree
    if args.lire:
        if not ok:
            raise SystemExit("Installer Tesseract d'abord (voir en haut de ce fichier).")
        passage(db, client, args.lire)
    b = bilan(client)
    print(f"\nOCR : {b['faites']} piece(s) deja passee(s) - {b['avec_texte']} avec du texte trouve - "
          f"reste a lire : {b['restantes']}")


if __name__ == "__main__":
    main()