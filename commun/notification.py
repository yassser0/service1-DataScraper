"""Envoi d'un message Telegram (alertes et informations des services).

Configuration dans le .env : TELEGRAM_TOKEN et TELEGRAM_CHAT_ID.
Sans configuration, le message est seulement affiche. Un echec d'envoi ne fait
jamais planter le service qui l'appelle.

Depuis un .bat :  python -m commun.notification "Texte du message"
"""
import os
import sys

import requests

import commun.etape8_mongo  # noqa: F401  (charge le .env)


def envoyer(texte: str) -> bool:
    token = os.getenv("TELEGRAM_TOKEN", "").strip()
    chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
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


if __name__ == "__main__":
    envoyer(" ".join(sys.argv[1:]) or "Message de test")