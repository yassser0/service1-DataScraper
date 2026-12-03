"""Verrou : empeche de lancer deux fois le meme service sur ce PC."""
import os
from pathlib import Path


def verrou_unique(nom: str):
    """Retourne le fichier verrou (a garder ouvert tant que le service tourne),
    ou None si une autre instance de ce service tourne deja.
    Le verrou est libere automatiquement quand le processus s'arrete (meme en cas de plantage)."""
    chemin = Path("outputs") / f"{nom}.lock"
    chemin.parent.mkdir(parents=True, exist_ok=True)
    fichier = open(chemin, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            fichier.seek(0)
            msvcrt.locking(fichier.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fichier, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fichier.close()
        return None
    return fichier