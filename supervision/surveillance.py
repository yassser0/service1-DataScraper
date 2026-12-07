"""Surveillance des services : envoie une alerte Telegram en cas de probleme.

A lancer toutes les 10 minutes par le Planificateur de taches (lancer_surveillance.bat).
Chaque passage verifie :
  1. service 1 en marche (derniere collecte de moins de 10 min) pendant la journee
  2. erreurs graves recentes dans le journal (blocage, page inattendue, cycle en echec)
  3. export de la veille reussi apres 8 h 30 (marqueur outputs/exports_ok/export_<date>.ok)
  4. service 2 en marche (si son journal existe) et fichiers abandonnes
  5. service 3 (recherche, s'il est installe) : indexation en marche, OpenSearch repond,
     index a jour par rapport a MongoDB
Une alerte n'est renvoyee qu'au bout de 2 h si le probleme continue ;
un message "retabli" est envoye quand il disparait.

Configuration dans le .env :
    TELEGRAM_TOKEN=123456:ABC...     (donne par @BotFather)
    TELEGRAM_CHAT_ID=123456789       (voir --chat-id)

Lancement :
    python -m supervision.surveillance --test      -> envoie un message de test
    python -m supervision.surveillance --chat-id   -> affiche ton chat_id (apres avoir ecrit au bot)
    python -m supervision.surveillance             -> un passage de verification
"""
import argparse
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

from commun.mongo import connecter  # charge aussi le .env
from commun.notification import envoyer
from service3_recherche import etat as etat_s3

CATEGORIES = ["AO", "PV", "RD", "DR", "RA"]
JOURNAL_S1 = Path("outputs") / "journal_temps_reel.log"
JOURNAL_S2 = Path("outputs") / "journal_service2.log"
ETAT = Path("outputs") / "surveillance_etat.json"
JOURNEE = ("07:45", "23:59")      # heures ou le service 1 doit tourner
SILENCE_MAX = timedelta(minutes=10)
RELANCE = timedelta(hours=2)      # ne pas renvoyer la meme alerte avant 2 h
GRAVES = re.compile(r"BLOQUE|PAGE INATTENDUE|Cycle \d+ en echec|ERROR")


def en_journee() -> bool:
    maintenant = datetime.now().strftime("%H:%M")
    return JOURNEE[0] <= maintenant <= JOURNEE[1]


def lignes_recentes(fichier: Path, minutes: int) -> list:
    if not fichier.exists():
        return []
    limite = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
    lignes = fichier.read_text(encoding="utf-8", errors="replace").splitlines()[-2000:]
    return [l for l in lignes if l[:19] >= limite]


def verifier(db) -> dict:
    """Retourne {cle du probleme: message} pour les problemes en cours."""
    problemes = {}
    maintenant = datetime.now(timezone.utc)

    # 1. Service 1 en marche ?
    if en_journee():
        derniere = db.collectes.find_one(sort=[("date", -1)])
        quand = derniere["date"] if derniere else None
        if quand and quand.tzinfo is None:
            quand = quand.replace(tzinfo=timezone.utc)
        if not quand or maintenant - quand > SILENCE_MAX:
            depuis = quand.astimezone().strftime("%d/%m %H:%M") if quand else "jamais"
            recentes = lignes_recentes(JOURNAL_S1, 15)
            if any("503" in l or "RESEAU" in l for l in recentes):
                problemes["s1_arrete"] = (f"PORTAIL INDISPONIBLE (503 / reseau) : aucune collecte depuis "
                                          f"{depuis}. Le service reessaie tout seul.")
            elif not recentes:
                problemes["s1_arrete"] = (f"SERVICE 1 ARRETE : aucune activite depuis {depuis}. "
                                          f"Verifier le PC du service.")
            else:
                problemes["s1_arrete"] = (f"SERVICE 1 : aucune collecte enregistree depuis {depuis}. "
                                          f"Voir le tableau de bord.")

    # 2. Erreurs graves dans les 10 dernieres minutes
    graves = [l for l in lignes_recentes(JOURNAL_S1, 10) if GRAVES.search(l)]
    if graves:
        problemes["s1_erreurs"] = (f"SERVICE 1 : {len(graves)} erreur(s) grave(s) en 10 min. "
                                   f"Derniere :\n{graves[-1][:300]}")

    # 3. Export de la veille (fait le matin au demarrage)
    if datetime.now().strftime("%H:%M") >= "08:30":
        veille = date.today() - timedelta(days=1)
        # Le service 1 cree ce marqueur seulement si l'export a REUSSI pour les 5 categories
        # (un fichier Excel peut exister mais etre incomplet : on ne s'y fie pas)
        marqueur = Path("outputs") / "exports_ok" / f"export_{veille:%Y-%m-%d}.ok"
        if not marqueur.exists():
            problemes["export_veille"] = (f"EXPORT DU {veille:%d/%m/%Y} NON REUSSI (pas de marqueur "
                                          f"{marqueur}). Voir outputs\\journal_temps_reel.log.")

    # 4. Service 2 (seulement s'il est installe)
    if JOURNAL_S2.exists() and en_journee():
        cycles = [l for l in lignes_recentes(JOURNAL_S2, 20) if "Cycle" in l or "demarre" in l]
        if not cycles:
            problemes["s2_arrete"] = "SERVICE 2 : aucun cycle depuis 20 min. Verifier le PC du service."
        abandons = db.documents.count_documents({"statut": "abandon"})
        if abandons:
            problemes["s2_abandons"] = f"SERVICE 2 : {abandons} fichier(s) abandonne(s) apres 5 essais."

    # 5. Service 3 - moteur de recherche (seulement s'il est installe ; il tourne jour et nuit)
    s3 = etat_s3.bilan(db)
    if s3["installe"]:
        if not s3["opensearch_ok"]:
            problemes["s3_opensearch"] = f"RECHERCHE : {s3['erreur_opensearch']}"
        elif not s3["en_marche"]:
            depuis = s3["dernier_passage"].astimezone().strftime("%d/%m %H:%M") if s3["dernier_passage"] else "jamais"
            problemes["s3_arrete"] = (f"SERVICE 3 (recherche) ARRETE : aucune indexation depuis {depuis}. "
                                      f"Relancer : schtasks /Run /TN \"Service 3 recherche\"")
        elif s3["erreur_indexation"]:
            problemes["s3_erreur"] = f"SERVICE 3 : indexation en echec :\n{s3['erreur_indexation'][:300]}"
        elif s3["retard"] is not None and s3["retard"] > etat_s3.RETARD_MAX:
            problemes["s3_retard"] = (f"SERVICE 3 : {s3['retard']} annonce(s) de MongoDB absentes de la recherche "
                                      f"({s3['index']} dans l'index, {s3['base']} en base). "
                                      f"Reindexer : python -m service3_recherche.indexer")
    return problemes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true", help="envoyer un message de test")
    ap.add_argument("--chat-id", action="store_true", help="afficher le chat_id")
    args = ap.parse_args()

    if args.chat_id:
        token = os.getenv("TELEGRAM_TOKEN", "").strip()
        if not token:
            print("Mettez d'abord TELEGRAM_TOKEN dans le .env")
            return
        mises_a_jour = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20).json()
        ids = {m["message"]["chat"]["id"] for m in mises_a_jour.get("result", []) if "message" in m}
        print("chat_id trouve(s) :", ids or "aucun - ecrivez d'abord un message a votre bot")
        return
    if args.test:
        print("Envoye" if envoyer("Test : la surveillance des services marches publics fonctionne.")
              else "Echec de l'envoi")
        return

    etat = json.loads(ETAT.read_text(encoding="utf-8")) if ETAT.exists() else {}
    try:
        problemes = verifier(connecter())
    except Exception as e:  # MongoDB arrete...
        problemes = {"mongodb": f"MONGODB INACCESSIBLE : {e!r}"[:300]}

    maintenant = datetime.now()
    for cle, message in problemes.items():
        derniere = etat.get(cle)
        if derniere is None or maintenant - datetime.fromisoformat(derniere) >= RELANCE:
            if envoyer("⚠️ " + message):
                etat[cle] = maintenant.isoformat()
    for cle in [c for c in etat if c not in problemes]:
        envoyer(f"✅ Retabli : {cle.replace('_', ' ')}")
        del etat[cle]

    ETAT.parent.mkdir(parents=True, exist_ok=True)
    ETAT.write_text(json.dumps(etat), encoding="utf-8")
    print(f"{maintenant:%H:%M} - {len(problemes)} probleme(s) : {', '.join(problemes) or 'aucun'}")


if __name__ == "__main__":
    main()