"""Commun - MongoDB : enregistrer les annonces nettoyees dans MongoDB."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from pymongo import ASCENDING, DESCENDING, MongoClient, UpdateOne

load_dotenv(Path(__file__).resolve().parent.parent / ".env", encoding="utf-8-sig")
MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB = os.getenv("MONGO_DB", "marches_publics")


def connecter():
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000, tz_aware=True)
    client.admin.command("ping")  # erreur claire si MongoDB n'est pas demarre
    db = client[MONGO_DB]
    # Un index unique sur "cle" empeche les doublons, meme en cas de bug
    db.annonces.create_index("cle", unique=True)
    db.annonces.create_index([("type", ASCENDING), ("premiere_vue", DESCENDING)])
    db.versions.create_index("cle")
    return db


def enregistrer(db, annonces: list, type_annonce: str) -> dict:
    """Insere les nouvelles, met a jour les modifiees, garde l'historique."""
    maintenant = datetime.now(timezone.utc)
    cles = [a["cle"] for a in annonces]
    connues = {d["cle"]: d for d in db.annonces.find(
        {"cle": {"$in": cles}}, {"_id": 0, "premiere_vue": 0, "derniere_vue": 0})}

    operations, anciennes = [], []
    stats = {"nouvelles": 0, "modifiees": 0, "inchangees": 0}
    for a in annonces:
        ancienne = connues.get(a["cle"])
        if ancienne is None:
            stats["nouvelles"] += 1
        elif ancienne.get("empreinte") != a["empreinte"]:
            stats["modifiees"] += 1
            anciennes.append({**ancienne, "remplacee_le": maintenant})
        else:
            stats["inchangees"] += 1
            operations.append(UpdateOne({"cle": a["cle"]},
                                        {"$set": {"derniere_vue": maintenant}}))
            continue
        operations.append(UpdateOne(
            {"cle": a["cle"]},
            {"$set": {**a, "derniere_vue": maintenant, "modifiee_le": maintenant},
             "$setOnInsert": {"premiere_vue": maintenant}},
            upsert=True))

    if anciennes:
        db.versions.insert_many(anciennes)
    if operations:
        db.annonces.bulk_write(operations, ordered=False)
    db.collectes.insert_one({"type": type_annonce, "date": maintenant,
                             "lues": len(annonces), **stats})
    return stats


def main():
    fichiers = sorted(Path("outputs").glob("propre_*.json"))
    if not fichiers:
        print("Aucun fichier outputs/propre_*.json : lancez d'abord nettoyage.py.")
        return
    db = connecter()
    print(f"Connecte a {MONGO_URI} / base {MONGO_DB}")
    for source in fichiers:
        type_annonce = source.stem.replace("propre_", "")
        annonces = json.loads(source.read_text(encoding="utf-8"))
        stats = enregistrer(db, annonces, type_annonce)
        print(f"{type_annonce} : {len(annonces)} lues -> {stats}")
    print(f"\nTotal en base : {db.annonces.count_documents({})} annonces, "
          f"{db.versions.count_documents({})} anciennes versions")


if __name__ == "__main__":
    main()