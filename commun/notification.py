"""Envoi d'un message ou d'un fichier Telegram (alertes, informations, fichiers Excel).

Configuration dans le .env :
    TELEGRAM_TOKEN      le jeton du bot (secret : jamais sur GitHub ni en capture d'ecran)
    TELEGRAM_CHAT_ID    la conversation qui recoit les alertes
    TELEGRAM_CHAT_EXCEL (facultatif) la conversation ou le groupe qui recoit les Excel ;
                        absent -> les Excel vont dans TELEGRAM_CHAT_ID
Sans configuration, le message est seulement affiche. Un echec d'envoi ne fait
jamais planter le service qui l'appelle.

Depuis un .bat ou PowerShell :
    python -m commun.notification "Texte du message"
    python -m commun.notification --excels 2026-12-03     (renvoie les Excel de ce jour)
"""
import os
import sys
from datetime import date, datetime
from pathlib import Path

import requests

import commun.etape8_mongo  # noqa: F401  (charge le .env)

CATEGORIES = ["AO", "PV", "RD", "DR", "RA"]
TAILLE_MAX = 50 * 1024 ** 2  # limite d'envoi d'un fichier par un bot Telegram


def _config(chat_variable: str = "TELEGRAM_CHAT_ID"):
    token = os.getenv("TELEGRAM_TOKEN", "").strip()
    chat = os.getenv(chat_variable, "").strip() or os.getenv("TELEGRAM_CHAT_ID", "").strip()
    return token, chat


def envoyer(texte: str) -> bool:
    token, chat = _config()
    if not token or not chat:
        print("(Telegram non configure) " + texte)
        return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat, "text": texte}, timeout=20)
        r.raise_for_status()
        return True
    except Exception as e:  # jamais d'erreur bloquante pour le service
        print(f"Envoi Telegram impossible : {e}")
        return False


def envoyer_fichier(chemin: Path, legende: str = "", chat_variable: str = "TELEGRAM_CHAT_EXCEL") -> bool:
    """Envoie un fichier (document) sur Telegram. Ne leve jamais d'erreur."""
    token, chat = _config(chat_variable)
    chemin = Path(chemin)
    if not token or not chat:
        print(f"(Telegram non configure) fichier {chemin}")
        return False
    if not chemin.exists() or chemin.stat().st_size > TAILLE_MAX:
        print(f"Fichier absent ou trop gros pour Telegram : {chemin}")
        return False
    try:
        with chemin.open("rb") as f:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendDocument",
                              data={"chat_id": chat, "caption": legende[:1000]},
                              files={"document": (chemin.name, f)}, timeout=120)
        r.raise_for_status()
        return True
    except Exception as e:
        print(f"Envoi du fichier {chemin.name} sur Telegram impossible : {e}")
        return False


def envoyer_excels(jour: date) -> str:
    """Envoie les Excel du jour (un par categorie). Retourne un petit bilan en texte."""
    envoyes, absents = [], []
    for t in CATEGORIES:
        fichier = Path("outputs") / t / f"annonces_{t}_du_{jour:%Y-%m-%d}.xlsx"
        if not fichier.exists():
            absents.append(t)
            continue
        if envoyer_fichier(fichier, f"{t} - annonces du {jour:%d/%m/%Y}"):
            envoyes.append(t)
        else:
            absents.append(t)
    return (f"Excel envoyes : {', '.join(envoyes) or 'aucun'}"
            + (f" ; non envoyes : {', '.join(absents)}" if absents else ""))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--excels":
        print(envoyer_excels(datetime.strptime(sys.argv[2], "%Y-%m-%d").date()))
    else:
        envoyer(" ".join(sys.argv[1:]) or "Message de test")