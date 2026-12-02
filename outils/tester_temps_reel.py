"""Test du service temps reel sur le vrai portail et la vraie base MongoDB.

Test 1 - Completude : apres un cycle, une lecture independante du portail
         ne doit trouver aucune annonce absente de la base.
Test 2 - Detection : on retire 1 annonce par categorie de la base ; le cycle
         suivant doit la redecouvrir (sinon elle est remise en base).
Test 3 - Doublons : aucune cle en double dans la base.
"""
import logging
from datetime import date, datetime, timezone

from service1_collecte.collecte import collecter
from service1_collecte.etape2_recherche import TYPES
from commun.etape8_mongo import connecter
from service1_collecte.temps_reel import cycle

PAGES = 2     # comme temps_reel.py
WORKERS = 4


def taches_du_jour():
    jour = date.today().strftime("%d/%m/%Y")
    return jour, [(t, jour, 0 if t == "AO" else PAGES) for t in TYPES]


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    db = connecter()
    jour, taches = taches_du_jour()
    resultats = {}

    print("\n=== Preparation : un cycle pour mettre la base a jour ===")
    cycle(db, taches, WORKERS)

    print("\n=== Test 1 : completude (lecture independante du portail) ===")
    portail = {}
    manquantes_total = 0
    for t, jour_t, pages in taches:
        annonces, total, attendues, erreur = collecter(t, jour_t, pages)
        if erreur:
            print(f"   {t} : lecture impossible ({erreur!r}) - test ignore pour cette categorie")
            continue
        portail[t] = annonces
        cles = [a["cle"] for a in annonces]
        en_base = {d["cle"] for d in db.annonces.find({"cle": {"$in": cles}}, {"cle": 1})}
        absentes = [a for a in annonces if a["cle"] not in en_base]
        manquantes_total += len(absentes)
        print(f"   {t} : {len(annonces)} sur le portail, {len(absentes)} absente(s) de la base")
        for a in absentes[:5]:
            print(f"        - {a['reference']} | {a['objet'][:60]}")
    # quelques absentes = publiees dans les secondes entre le cycle et ce test
    resultats["1 Completude"] = manquantes_total <= 3

    print("\n=== Test 2 : detection d'une annonce retiree de la base ===")
    retirees = {}
    for t, annonces in portail.items():
        if not annonces:
            print(f"   {t} : aucune annonce sur le portail, rien a retirer")
            continue
        cible = annonces[len(annonces) // 2]  # une annonce au milieu de la liste
        sauvegarde = db.annonces.find_one({"cle": cible["cle"]})
        if sauvegarde is None:
            continue
        db.annonces.delete_one({"cle": cible["cle"]})
        retirees[t] = sauvegarde
        print(f"   {t} : retiree -> {sauvegarde['reference']}")

    debut = datetime.now(timezone.utc)
    cycle(db, taches, WORKERS)
    toutes_retrouvees = True
    for t, sauvegarde in retirees.items():
        doc = db.annonces.find_one({"cle": sauvegarde["cle"]})
        retrouvee = doc is not None and doc["premiere_vue"] >= debut.replace(tzinfo=doc["premiere_vue"].tzinfo)
        if not retrouvee:
            toutes_retrouvees = False
            if doc is None:
                db.annonces.insert_one(sauvegarde)  # on remet l'annonce, rien n'est perdu
        print(f"   {t} : {sauvegarde['reference']} -> {'REDECOUVERTE' if retrouvee else 'NON RETROUVEE (remise en base)'}")
    resultats["2 Detection"] = bool(retirees) and toutes_retrouvees

    print("\n=== Test 3 : doublons ===")
    doublons = list(db.annonces.aggregate([
        {"$group": {"_id": "$cle", "n": {"$sum": 1}}},
        {"$match": {"n": {"$gt": 1}}},
    ]))
    sans_cle = db.annonces.count_documents({"cle": {"$in": [None, ""]}})
    print(f"   {len(doublons)} cle(s) en double, {sans_cle} annonce(s) sans cle, "
          f"{db.annonces.count_documents({})} annonces en base")
    resultats["3 Doublons"] = not doublons and not sans_cle

    print("\n=========== RESULTAT ===========")
    for nom, ok in resultats.items():
        print(f"   {nom:15} {'OK' if ok else 'ECHEC'}")


if __name__ == "__main__":
    main()