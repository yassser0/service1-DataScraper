"""Verifie la chaine service 1 -> service 2 sur les dernieres annonces.

Pour chaque annonce detectee par le service 1 pendant les N dernieres minutes :
  - le service 2 a-t-il cherche ses fichiers ?
  - ses fichiers sont-ils telecharges ?
  - combien de temps entre la detection (service 1) et le fichier sur le disque (service 2) ?

Lancement :  python -m verifications.verifier_chaine --minutes 60
"""
import argparse
from datetime import datetime, timedelta, timezone
from statistics import median

from commun.mongo import connecter


def minutes(d: timedelta) -> float:
    return d.total_seconds() / 60


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--minutes", type=int, default=60, help="annonces detectees depuis N minutes")
    args = parser.parse_args()

    db = connecter()
    depuis = datetime.now(timezone.utc) - timedelta(minutes=args.minutes)
    annonces = list(db.annonces.find({"premiere_vue": {"$gte": depuis}}).sort("premiere_vue", 1))
    print(f"Annonces detectees par le service 1 depuis {args.minutes} min : {len(annonces)}\n")

    print(f"{'Cat.':<5}{'Detectees':>10}{'Traitees S2':>13}{'Avec fichier':>14}{'En attente':>12}")
    delais, attente = [], []
    for t in ["AO", "PV", "RD", "DR", "RA"]:
        liste = [a for a in annonces if a["type"] == t]
        traitees = [a for a in liste if a.get("documents_cherches_le")]
        avec_fichier = 0
        for a in traitees:
            docs = list(db.documents.find({"annonce_cle": a["cle"], "statut": "telecharge"}))
            if docs:
                avec_fichier += 1
                delais.append(minutes(min(d["telecharge_le"] for d in docs) - a["premiere_vue"]))
        attente += [a for a in liste if not a.get("documents_cherches_le")]
        print(f"{t:<5}{len(liste):>10}{len(traitees):>13}{avec_fichier:>14}{len(liste) - len(traitees):>12}")

    if delais:
        print(f"\nDelai detection (service 1) -> fichier sur le disque (service 2) :"
              f" median {median(delais):.1f} min, max {max(delais):.1f} min")
    if attente:
        print("\nPas encore traitees par le service 2 :")
        for a in attente[:15]:
            vue = a["premiere_vue"].astimezone().strftime("%H:%M:%S")
            print(f"   {a['type']} {a['reference']}  (detectee a {vue})")

    erreurs = list(db.documents.find({"statut": {"$in": ["echec", "abandon"]}}))
    print(f"\nFichiers en echec ou abandon : {len(erreurs)}")
    for d in erreurs[:10]:
        print(f"   {d['type']} {d['reference']} : {d.get('derniere_erreur')}")


if __name__ == "__main__":
    main()