"""Service 2 - etape 12 : la collection MongoDB "documents".

Un document = un fichier d'une annonce. Elle sert aussi de file d'attente :
statut a_telecharger -> telecharge, ou echec (reessaye plus tard) -> abandon.
"""
from datetime import datetime, timedelta, timezone

from pymongo import ASCENDING

ESSAIS_MAX = 5
ATTENTE_ECHEC = timedelta(minutes=10)  # cahier des charges : reprise toutes les 10 min


def maintenant():
    return datetime.now(timezone.utc)


def preparer(db):
    db.documents.create_index("url", unique=True)          # un fichier n'est ajoute qu'une fois
    db.documents.create_index([("statut", ASCENDING), ("prochain_essai", ASCENDING)])
    db.documents.create_index("annonce_cle")                # retrouver les fichiers d'une annonce
    db.documents.create_index("sha256")                     # detecter les doublons


def ajouter(db, annonce: dict, url: str, nom: str, mode: str = "direct") -> bool:
    """Ajoute un fichier a telecharger. Retourne True s'il est nouveau.
    mode : "direct" (simple lien) ou "dce" (retrait avec formulaire)."""
    resultat = db.documents.update_one(
        {"url": url},
        {"$setOnInsert": {
            "annonce_cle": annonce["cle"], "type": annonce["type"],
            "reference": annonce["reference"], "url": url, "nom": nom, "mode": mode,
            "statut": "a_telecharger", "essais": 0,
            "cree_le": maintenant(), "prochain_essai": maintenant(),
        }},
        upsert=True,
    )
    return resultat.upserted_id is not None


def a_traiter(db, limite: int = 20) -> list:
    """Fichiers a telecharger maintenant (nouveaux + echecs dont l'attente est finie)."""
    return list(db.documents.find(
        {"statut": {"$in": ["a_telecharger", "echec"]}, "prochain_essai": {"$lte": maintenant()}},
        sort=[("prochain_essai", ASCENDING)], limit=limite))


def marquer_ok(db, doc: dict, cle: str, taille: int, sha256: str, type_fichier: str):
    doublon = db.documents.find_one({"sha256": sha256, "_id": {"$ne": doc["_id"]}}, {"_id": 1})
    db.documents.update_one({"_id": doc["_id"]}, {"$set": {
        "statut": "telecharge", "cle_stockage": cle, "taille": taille, "sha256": sha256,
        "type_fichier": type_fichier, "doublon_de": doublon["_id"] if doublon else None,
        "telecharge_le": maintenant(), "derniere_erreur": None,
    }, "$inc": {"essais": 1}})


def marquer_echec(db, doc: dict, erreur: str):
    essais = doc["essais"] + 1
    statut = "abandon" if essais >= ESSAIS_MAX else "echec"
    db.documents.update_one({"_id": doc["_id"]}, {"$set": {
        "statut": statut, "essais": essais, "derniere_erreur": erreur[:300],
        "prochain_essai": maintenant() + ATTENTE_ECHEC,
    }})


def bilan(db) -> dict:
    return {r["_id"]: r["n"] for r in db.documents.aggregate(
        [{"$group": {"_id": "$statut", "n": {"$sum": 1}}}])}


def remettre_en_file(db, tout: bool = False) -> int:
    """Remet des fichiers a telecharger tout de suite.
    tout=False : seulement les echecs et abandons ; tout=True : tous les fichiers."""
    filtre = {} if tout else {"statut": {"$in": ["echec", "abandon"]}}
    return db.documents.update_many(filtre, {"$set": {
        "statut": "a_telecharger", "essais": 0, "prochain_essai": maintenant()}}).modified_count


if __name__ == "__main__":
    import argparse
    from commun.etape8_mongo import connecter
    parser = argparse.ArgumentParser()
    parser.add_argument("--reessayer-echecs", action="store_true",
                        help="remettre les echecs a telecharger tout de suite")
    parser.add_argument("--tout-refaire", action="store_true",
                        help="remettre TOUS les fichiers a telecharger")
    args = parser.parse_args()

    db = connecter()
    preparer(db)
    if args.tout_refaire or args.reessayer_echecs:
        n = remettre_en_file(db, tout=args.tout_refaire)
        print(f"{n} fichier(s) remis dans la file.")
    print(f"Base {db.name} - collection documents. Bilan :", bilan(db) or "vide")