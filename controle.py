"""Distinguer un blocage du portail, une page inattendue et une collecte incomplete."""
import re
from datetime import datetime
from pathlib import Path

import requests

# Textes typiques des pages de refus (pare-feu, limitation de debit, captcha)
SIGNES_BLOCAGE = re.compile(
    r"requested url was rejected|support id|access denied|acc[eè]s refus[ée]"
    r"|too many requests|captcha|request rejected", re.I)
AUCUN_RESULTAT = re.compile(r"aucun(e)?\s+(r[ée]sultat|annonce|consultation)", re.I)


class Bloque(Exception):
    """Le portail refuse nos requetes."""


class PageInattendue(Exception):
    """La page recue ne ressemble pas a une page de resultats."""


def sauvegarder(html: str, nom: str) -> Path:
    """Garde la page fautive pour pouvoir l'ouvrir dans un navigateur."""
    dossier = Path("outputs") / "erreurs"
    dossier.mkdir(parents=True, exist_ok=True)
    chemin = dossier / f"{nom}_{datetime.now():%Y-%m-%d_%Hh%Mm%S}.html"
    chemin.write_text(html, encoding="utf-8")
    return chemin


def controler(html: str, nom: str):
    """Leve Bloque ou PageInattendue si la page n'est pas normale."""
    if SIGNES_BLOCAGE.search(html):
        raise Bloque(f"page de refus du portail -> {sauvegarder(html, nom)}")
    if "PRADO_PAGESTATE" not in html:
        raise PageInattendue(f"page sans formulaire PRADO -> {sauvegarder(html, nom)}")


def sans_resultat(html: str) -> bool:
    """Vrai si le portail affiche explicitement 'aucun resultat'."""
    return bool(AUCUN_RESULTAT.search(html)) and "_referencem" not in html


def classer(erreur) -> str:
    """Etat a afficher dans le bilan pour une erreur."""
    if erreur is None:
        return "OK"
    if isinstance(erreur, Bloque):
        return "BLOQUE"
    if isinstance(erreur, requests.HTTPError):
        code = erreur.response.status_code if erreur.response is not None else None
        if code in (403, 429):
            return f"BLOQUE ({code})"
        return f"ERREUR HTTP {code}"
    if isinstance(erreur, requests.RequestException):
        return "RESEAU"
    if isinstance(erreur, PageInattendue):
        return "PAGE INATTENDUE"
    return "ERREUR"