"""Service 3 - extraire le TEXTE des fichiers telecharges (avis, PV, DCE) pour pouvoir chercher dedans.

Formats lus : PDF, Word (.docx), Excel (.xlsx), texte (.txt, .csv), et l'interieur des .zip
(un DCE contient souvent 10 a 50 fichiers ; un zip dans un zip est ouvert aussi, un niveau).
Non lus pour l'instant : anciens formats Office (.doc, .xls), .rar, plans (.dwg), images.
Un PDF scanne (une image) donne un texte vide : il est note "scanne" (OCR plus tard).

Chaque fichier lu devient une "piece" : un document de l'index OpenSearch "pieces", qui dit
dans quel fichier (et a quel endroit du zip) se trouve le texte.
"""
import io
import logging
import zipfile
from pathlib import PurePosixPath

from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader

logging.getLogger("pypdf").setLevel(logging.ERROR)  # les PDF mal formes sont frequents : pas de bruit

TAILLE_MAX_PIECE = 40 * 1024 ** 2      # un fichier de plus de 40 Mo (decompresse) n'est pas lu
PAGES_MAX = 400                        # au-dela, on ne lit que les 400 premieres pages
TEXTE_MAX = 400_000                    # caracteres gardes par piece (~150 pages de texte)
PIECES_MAX = 200                       # fichiers lus au plus dans un zip
LISIBLES = {".pdf", ".docx", ".xlsx", ".xlsm", ".txt", ".csv"}


def nom_zip(info: zipfile.ZipInfo) -> str:
    """Nom d'un fichier du zip, avec les accents corriges (les zips Windows sont en cp437/cp850)."""
    if info.flag_bits & 0x800:  # deja en UTF-8
        return info.filename
    brut = info.filename.encode("cp437", errors="replace")
    for codage in ("utf-8", "cp850", "cp1252"):
        try:
            return brut.decode(codage)
        except UnicodeDecodeError:
            continue
    return info.filename


def texte_pdf(donnees: bytes) -> tuple:
    """(texte, nombre de pages). Un PDF protege sans mot de passe est ouvert si possible."""
    lecteur = PdfReader(io.BytesIO(donnees))
    if lecteur.is_encrypted:
        lecteur.decrypt("")  # beaucoup de PDF "proteges" n'ont qu'un mot de passe vide
    morceaux = []
    for page in lecteur.pages[:PAGES_MAX]:
        try:
            morceaux.append(page.extract_text() or "")
        except Exception:  # une page illisible n'empeche pas de lire les autres
            morceaux.append("")
        if sum(map(len, morceaux)) > TEXTE_MAX:
            break
    return "\n".join(morceaux), len(lecteur.pages)


def texte_docx(donnees: bytes) -> str:
    doc = Document(io.BytesIO(donnees))
    lignes = [p.text for p in doc.paragraphs if p.text.strip()]
    for tableau in doc.tables:
        for rang in tableau.rows:
            lignes.append(" | ".join(c.text.strip() for c in rang.cells if c.text.strip()))
    return "\n".join(lignes)


def texte_xlsx(donnees: bytes) -> str:
    classeur = load_workbook(io.BytesIO(donnees), read_only=True, data_only=True)
    lignes = []
    for feuille in classeur.worksheets:
        for rang in feuille.iter_rows(values_only=True):
            valeurs = [str(v) for v in rang if v not in (None, "")]
            if valeurs:
                lignes.append(" | ".join(valeurs))
            if sum(map(len, lignes)) > TEXTE_MAX:
                return "\n".join(lignes)
    return "\n".join(lignes)


def lire_fichier(nom: str, donnees: bytes) -> dict:
    """Une piece : {"piece", "format", "texte", "nb_pages", "statut"}.
    statut : "ok", "vide" (PDF scanne ou fichier sans texte), "non_lu" (format non pris en charge,
    trop gros) ou "erreur" (fichier abime)."""
    extension = PurePosixPath(nom.lower()).suffix
    piece = {"piece": nom, "format": extension.lstrip(".") or "?", "texte": "", "nb_pages": None, "statut": "ok"}
    if extension not in LISIBLES:
        piece["statut"] = "non_lu"
        return piece
    if len(donnees) > TAILLE_MAX_PIECE:
        piece["statut"] = "non_lu"
        return piece
    try:
        if extension == ".pdf":
            piece["texte"], piece["nb_pages"] = texte_pdf(donnees)
        elif extension == ".docx":
            piece["texte"] = texte_docx(donnees)
        elif extension in (".xlsx", ".xlsm"):
            piece["texte"] = texte_xlsx(donnees)
        else:
            piece["texte"] = donnees.decode("utf-8", errors="replace")
    except Exception as erreur:
        piece["statut"] = "erreur"
        piece["erreur"] = repr(erreur)[:200]
        return piece
    piece["texte"] = " ".join(piece["texte"].split())[:TEXTE_MAX]  # espaces et retours a la ligne compactes
    if sum(c.isalnum() for c in piece["texte"]) < 10:  # rien d'exploitable : souvent un PDF scanne (une image)
        piece["statut"] = "vide"
    return piece


def lire_zip(donnees: bytes, prefixe: str = "", profondeur: int = 0) -> list:
    """Toutes les pieces d'un zip (et d'un zip dans le zip, un niveau)."""
    pieces = []
    with zipfile.ZipFile(io.BytesIO(donnees)) as archive:
        for info in archive.infolist():
            if info.is_dir() or len(pieces) >= PIECES_MAX:
                continue
            nom = prefixe + nom_zip(info)
            if info.file_size > TAILLE_MAX_PIECE * (4 if nom.lower().endswith(".zip") else 1):
                pieces.append({"piece": nom, "format": PurePosixPath(nom.lower()).suffix.lstrip("."),
                               "texte": "", "nb_pages": None, "statut": "non_lu"})
                continue
            contenu = archive.read(info)
            if nom.lower().endswith(".zip") and profondeur == 0:
                try:
                    pieces.extend(lire_zip(contenu, nom + "/", profondeur + 1))
                except zipfile.BadZipFile:
                    pieces.append({"piece": nom, "format": "zip", "texte": "", "nb_pages": None, "statut": "erreur"})
            else:
                pieces.append(lire_fichier(nom, contenu))
    return pieces


def extraire(chemin, nom_affiche: str = None) -> list:
    """Les pieces d'un fichier telecharge (un seul fichier, ou tout le contenu d'un zip)."""
    donnees = chemin.read_bytes()
    nom = nom_affiche or chemin.name
    if nom.lower().endswith(".zip"):
        try:
            return lire_zip(donnees)
        except zipfile.BadZipFile:
            return [{"piece": nom, "format": "zip", "texte": "", "nb_pages": None, "statut": "erreur"}]
    return [lire_fichier(nom, donnees)]
