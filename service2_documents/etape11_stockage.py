"""Service 2 - etape 11 : ou ranger les fichiers telecharges.

Pour l'instant : sur le disque, dans le dossier documents/.
Plus tard : Cloudflare R2 (on gardera les memes fonctions, seul l'interieur changera).
Les fichiers (souvent des .zip) peuvent etre gros : on les ecrit morceau par morceau,
sans jamais les charger entierement en memoire.
"""
import hashlib
import re
import zipfile
from pathlib import Path

RACINE = Path("documents")
EN_COURS = RACINE / "_en_cours"   # fichiers en cours de telechargement
TAILLE_MAX = 2 * 1024 ** 3        # 2 Go : au-dela on abandonne


class TropGros(Exception):
    pass


def nom_propre(texte: str) -> str:
    """Nom utilisable sous Windows : '72/DR2/2026' -> '72_DR2_2026'."""
    return re.sub(r"[^\w.\-]+", "_", texte).strip("_")[:120] or "fichier"


def cle_stockage(type_annonce: str, reference: str, nom_fichier: str) -> str:
    """Chemin du fichier : AO/72_DR2_2026/dce.zip"""
    return f"{type_annonce}/{nom_propre(reference)}/{nom_propre(nom_fichier)}"


def recevoir(morceaux, nom_temporaire: str):
    """Ecrit les morceaux dans un fichier temporaire.
    Retourne (chemin temporaire, taille, sha256) - le SHA-256 est calcule au passage."""
    EN_COURS.mkdir(parents=True, exist_ok=True)
    temporaire = EN_COURS / f"{nom_temporaire}.part"
    sha, taille = hashlib.sha256(), 0
    try:
        with temporaire.open("wb") as fichier:
            for morceau in morceaux:
                if not morceau:
                    continue
                taille += len(morceau)
                if taille > TAILLE_MAX:
                    raise TropGros(f"plus de {TAILLE_MAX // 1024 ** 2} Mo")
                fichier.write(morceau)
                sha.update(morceau)
    except BaseException:
        temporaire.unlink(missing_ok=True)  # pas de fichier a moitie telecharge
        raise
    return temporaire, taille, sha.hexdigest()


def zip_valide(chemin: Path) -> bool:
    """Un .zip coupe en plein telechargement est detecte ici."""
    try:
        with zipfile.ZipFile(chemin) as archive:
            return archive.testzip() is None
    except zipfile.BadZipFile:
        return False


def ranger(temporaire: Path, cle: str) -> Path:
    """Deplace le fichier temporaire a sa place definitive."""
    chemin = RACINE / cle
    chemin.parent.mkdir(parents=True, exist_ok=True)
    temporaire.replace(chemin)
    return chemin


def chemin_de(cle: str) -> Path:
    return RACINE / cle


if __name__ == "__main__":
    import io
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w") as z:
        z.writestr("CPS.pdf", "%PDF test " * 1000)
    donnees = tampon.getvalue()
    morceaux = (donnees[i:i + 4096] for i in range(0, len(donnees), 4096))

    temporaire, taille, sha = recevoir(morceaux, "test")
    print("Zip valide :", zip_valide(temporaire))
    cle = cle_stockage("AO", "72/DR2/2026", "DCE test.zip")
    chemin = ranger(temporaire, cle)
    print("Fichier    :", chemin, "-", taille, "octets")
    print("SHA-256    :", sha)