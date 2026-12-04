"""Service 2 - etape 12 : la collection MongoDB "documents".

Un document = un fichier d'une annonce. Elle sert aussi de file d'attente :
statut a_telecharger -> telecharge, ou echec (reessaye plus tard) -> abandon.
"""
from datetime import datetime, timedelta, timezone

from pymongo import ASCENDING, DESCENDING

from service2_documents.etape11_stockage import RACINE, cle_stockage

ESSAIS_MAX = 5
ATTENTE_ECHEC = timedelta(minutes=10)  # cahier des charges : reprise toutes les 10 min


def maintenant():
    return datetime.now(timezone.utc)


def preparer(db):
    db.documents.create_index("url", unique=True)          # un fichier n'est ajoute qu'une fois
    db.documents.create_index([("statut", ASCENDING), ("prochain_essai", ASCENDING)])
    db.documents.create_index("annonce_cle")                # retrouver les fichiers d'une annonce
    db.documents.create_index("sha256")                     # detecter les doublons
    db.documents.create_index([("statut", ASCENDING), ("annonce_vue", DESCENDING)])


def ajouter(db, annonce: dict, url: str, nom: str, mode: str = "direct") -> bool:
    """Ajoute un fichier a telecharger. Retourne True s'il est nouveau.
    mode : "direct" (simple lien) ou "dce" (retrait avec formulaire)."""
    resultat = db.documents.update_one(
        {"url": url},
        {"$setOnInsert": {
            "annonce_cle": annonce["cle"], "type": annonce["type"],
            "reference": annonce["reference"], "url": url, "nom": nom, "mode": mode,
            "org_acronyme": annonce.get("org_acronyme"),
            "ref_consultation": annonce.get("ref_consultation"),
            "annonce_vue": annonce.get("premiere_vue"),  # pour telecharger les plus recentes d'abord
            "statut": "a_telecharger", "essais": 0,
            "cree_le": maintenant(), "prochain_essai": maintenant(),
        }},
        upsert=True,
    )
    return resultat.upserted_id is not None


def a_traiter(db, limite: int = 20, mode: str = None) -> list:
    """Fichiers a telecharger maintenant (nouveaux + echecs dont l'attente est finie).
    mode : "dce" -> seulement les DCE ; "direct" -> tout sauf les DCE ; None -> tout."""
    filtre = {"statut": {"$in": ["a_telecharger", "echec"]}, "prochain_essai": {"$lte": maintenant()}}
    if mode == "dce":
        filtre["mode"] = "dce"
    elif mode == "direct":
        filtre["mode"] = {"$ne": "dce"}  # les anciens fichiers sans champ "mode" sont directs
    return list(db.documents.find(filtre, sort=[("prochain_essai", ASCENDING)], limit=limite))


RESERVATION = timedelta(minutes=30)  # un fichier pris par un telechargeur est reserve 30 min


def prendre(db, mode: str = None):
    """Prend UN fichier a telecharger et le reserve, en une seule operation MongoDB (atomique).
    Deux telechargeurs en parallele ne peuvent donc jamais prendre le meme fichier.
    La reservation repousse "prochain_essai" de 30 min : si le programme s'arrete en plein
    telechargement, le fichier redevient disponible tout seul 30 min plus tard.
    Retourne le document (tel qu'avant la reservation) ou None si la file est vide."""
    filtre = {"statut": {"$in": ["a_telecharger", "echec"]}, "prochain_essai": {"$lte": maintenant()}}
    if mode == "dce":
        filtre["mode"] = "dce"
    elif mode == "direct":
        filtre["mode"] = {"$ne": "dce"}
    # Fichiers des annonces les plus RECENTES d'abord : une nouvelle annonce n'attend pas
    # derriere un retard (fichiers de la veille, reessais). Sans date : en dernier.
    return db.documents.find_one_and_update(
        filtre, {"$set": {"prochain_essai": maintenant() + RESERVATION}},
        sort=[("annonce_vue", DESCENDING), ("prochain_essai", ASCENDING)])


def marquer_ok(db, doc: dict, cle: str, taille: int, sha256: str, type_fichier: str):
    doublon = db.documents.find_one({"sha256": sha256, "_id": {"$ne": doc["_id"]}}, {"_id": 1})
    db.documents.update_one({"_id": doc["_id"]}, {"$set": {
        "statut": "telecharge", "cle_stockage": cle, "taille": taille, "sha256": sha256,
        "type_fichier": type_fichier, "doublon_de": doublon["_id"] if doublon else None,
        "telecharge_le": maintenant(), "derniere_erreur": None, "pannes": 0,
    }, "$inc": {"essais": 1}})


def marquer_echec(db, doc: dict, erreur: str, temporaire: bool = False):
    """temporaire=True : panne du portail (503, coupure reseau...). Elle ne compte pas dans les
    5 essais : on reessaie sans jamais abandonner, de plus en plus espace (10, 20, 40, 60 min).
    Sinon (404, fichier vide, zip abime...) : apres 5 essais, le fichier est abandonne."""
    if temporaire:
        pannes = doc.get("pannes", 0) + 1
        attente = timedelta(minutes=min(10 * 2 ** (pannes - 1), 60))
        db.documents.update_one({"_id": doc["_id"]}, {"$set": {
            "statut": "echec", "pannes": pannes, "derniere_erreur": erreur[:300],
            "prochain_essai": maintenant() + attente,
        }})
        return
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


def supprimer_liens_vides(db) -> int:
    """Supprime de la file les liens d'avis sans numero (idAvis= vide) : ce ne sont pas des fichiers."""
    return db.documents.delete_many({"url": {"$regex": r"[?&]idAvis=(&|$)"},
                                     "statut": {"$ne": "telecharge"}}).deleted_count


def infos_annonce(db, doc: dict) -> tuple:
    """(acheteur, numero de consultation) du fichier ; pris dans l'annonce pour les anciens fichiers."""
    if doc.get("org_acronyme") or doc.get("ref_consultation"):
        return doc.get("org_acronyme") or "", doc.get("ref_consultation") or ""
    annonce = db.annonces.find_one({"cle": doc.get("annonce_cle")},
                                   {"org_acronyme": 1, "ref_consultation": 1}) or {}
    return annonce.get("org_acronyme") or "", annonce.get("ref_consultation") or ""


def ranger_dossiers(db) -> int:
    """Deplace les fichiers deja telecharges dans les nouveaux dossiers uniques
    (reference + acheteur + numero de consultation) et met a jour la base."""
    deplaces = 0
    for doc in db.documents.find({"statut": "telecharge", "cle_stockage": {"$ne": None}}):
        ancien = RACINE / doc["cle_stockage"]
        org, ref_c = infos_annonce(db, doc)
        nom = ancien.name
        nouvelle = cle_stockage(doc["type"], doc["reference"], nom, org, ref_c)
        if nouvelle == doc["cle_stockage"] or not ancien.exists():
            continue
        cible = RACINE / nouvelle
        cible.parent.mkdir(parents=True, exist_ok=True)
        ancien.replace(cible)
        db.documents.update_one({"_id": doc["_id"]}, {"$set": {
            "cle_stockage": nouvelle, "org_acronyme": org, "ref_consultation": ref_c}})
        deplaces += 1
        try:
            ancien.parent.rmdir()  # supprime l'ancien dossier s'il est vide
        except OSError:
            pass
    return deplaces


def refaire_absents(db, avec_dce: bool) -> int:
    """Remet dans la file les fichiers "telecharge" dont le fichier n'est plus sur le disque.
    avec_dce=False : on ne refait pas les DCE (chaque DCE = un nouveau retrait)."""
    n = 0
    for doc in db.documents.find({"statut": "telecharge"}):
        if doc.get("cle_stockage") and (RACINE / doc["cle_stockage"]).exists():
            continue
        if doc.get("mode") == "dce" and not avec_dce:
            continue
        db.documents.update_one({"_id": doc["_id"]}, {"$set": {
            "statut": "a_telecharger", "essais": 0, "prochain_essai": maintenant(),
            "cle_stockage": None}})
        n += 1
    return n


def verifier_doublons(db):
    """Affiche : fichiers identiques (meme SHA-256), fichiers absents du disque,
    fichiers du disque inconnus de la base."""
    groupes = list(db.documents.aggregate([
        {"$match": {"statut": "telecharge"}},
        {"$group": {"_id": "$sha256", "n": {"$sum": 1}, "fichiers": {"$addToSet": "$cle_stockage"},
                    "taille": {"$first": "$taille"}}},
        {"$match": {"n": {"$gt": 1}}}]))
    partages = [g for g in groupes if len(g["fichiers"]) == 1]
    copies = [g for g in groupes if len(g["fichiers"]) > 1]
    print(f"\n1) Doublons : {len(partages)} fichier(s) partage(s) par plusieurs annonces (stockes une seule fois)")
    for g in partages[:10]:
        print(f"      - {g['fichiers'][0]}  ({g['n']} annonces)")
    print(f"   Copies identiques stockees plusieurs fois : {len(copies)} groupe(s)")
    for g in copies:
        print(f"   {len(g['fichiers'])} copies de {(g['taille'] or 0) / 1024 ** 2:.1f} Mo :")
        for f in g["fichiers"]:
            print(f"      - {f}")

    connus = {d["cle_stockage"] for d in db.documents.find({"statut": "telecharge"}, {"cle_stockage": 1})}
    absents = sorted(c for c in connus if c and not (RACINE / c).exists())
    print(f"\n2) En base mais absents du disque : {len(absents)}")
    for c in absents[:20]:
        print(f"      - {c}")

    sur_disque = {p.relative_to(RACINE).as_posix() for p in RACINE.rglob("*")
                  if p.is_file() and "_en_cours" not in p.parts}
    inconnus = sorted(sur_disque - connus)
    print(f"\n3) Sur le disque mais inconnus de la base : {len(inconnus)}")
    for c in inconnus[:20]:
        print(f"      - {c}")


if __name__ == "__main__":
    import argparse
    from commun.etape8_mongo import connecter
    parser = argparse.ArgumentParser()
    parser.add_argument("--reessayer-echecs", action="store_true",
                        help="remettre les echecs a telecharger tout de suite")
    parser.add_argument("--tout-refaire", action="store_true",
                        help="remettre TOUS les fichiers a telecharger")
    parser.add_argument("--nettoyer", action="store_true",
                        help="supprimer les liens d'avis vides (idAvis=) de la file")
    parser.add_argument("--ranger-dossiers", action="store_true",
                        help="deplacer les fichiers deja telecharges dans les dossiers uniques")
    parser.add_argument("--refaire-absents", action="store_true",
                        help="retelecharger les fichiers supprimes du disque")
    parser.add_argument("--avec-dce", action="store_true",
                        help="avec --refaire-absents : refaire aussi les DCE (nouveaux retraits)")
    parser.add_argument("--doublons", action="store_true",
                        help="verifier les fichiers en double ou manquants")
    args = parser.parse_args()

    db = connecter()
    preparer(db)
    if args.nettoyer:
        print(f"{supprimer_liens_vides(db)} lien(s) vide(s) supprime(s) de la file.")
    if args.tout_refaire or args.reessayer_echecs:
        n = remettre_en_file(db, tout=args.tout_refaire)
        print(f"{n} fichier(s) remis dans la file.")
    if args.refaire_absents:
        n = refaire_absents(db, args.avec_dce)
        print(f"{n} fichier(s) absent(s) remis dans la file"
              f"{'' if args.avec_dce else ' (DCE non compris)'}.")
    if args.ranger_dossiers:
        print(f"{ranger_dossiers(db)} fichier(s) deplace(s) dans les dossiers uniques.")
    if args.doublons:
        verifier_doublons(db)
    print(f"Base {db.name} - collection documents. Bilan :", bilan(db) or "vide")