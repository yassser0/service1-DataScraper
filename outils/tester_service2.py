"""Petit test du service 2 : 1 annonce par categorie, de bout en bout.

  1) prend 1 annonce pas encore traitee par categorie (AO, PV, RD, DR, RA)
  2) cherche ses fichiers (etape 13) et les telecharge (telechargeur)
  3) verifie 8 points et affiche OK / ECHEC

Lancement :
    python -m outils.tester_service2              (sans DCE : aucun retrait)
    python -m outils.tester_service2 --avec-dce   (avec DCE : 1 retrait pour l'AO)
"""
import argparse
import hashlib
import time

from commun.etape1_session import creer_session
from commun.etape8_mongo import connecter
from service2_documents.etape11_stockage import EN_COURS, chemin_de, zip_valide
from service2_documents.etape12_documents_mongo import preparer
from service2_documents.etape13_liens_documents import CATEGORIES, traiter_annonce
from service2_documents.telechargeur import telecharger_en_parallele


def sha256_fichier(chemin) -> str:
    sha = hashlib.sha256()
    with open(chemin, "rb") as f:
        for morceau in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(morceau)
    return sha.hexdigest()


def resultat(nom: str, ok: bool, detail: str = ""):
    print(f"  [{'OK' if ok else 'ECHEC'}]  {nom}" + (f"  -> {detail}" if detail else ""))
    return ok


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--avec-dce", action="store_true", help="tester aussi le DCE (1 retrait)")
    args = parser.parse_args()

    db = connecter()
    preparer(db)
    session = creer_session()
    debut = time.monotonic()

    # 1) Une annonce par categorie, pas encore traitee
    print("1) Recherche des fichiers (etape 13)")
    annonces = []
    # Sans DCE, on ne teste pas les AO : leur seul fichier est le DCE
    # (et on les laisse "non traites" pour le jour ou les DCE seront actives)
    categories = CATEGORIES if args.avec_dce else [c for c in CATEGORIES if c != "AO"]
    for t in categories:
        annonce = db.annonces.find_one({"type": t, "documents_cherches_le": {"$exists": False}},
                                       sort=[("premiere_vue", -1)])
        if annonce:
            traiter_annonce(session, db, annonce, True, args.avec_dce)
            annonces.append(annonce)
            time.sleep(3)
        else:
            print(f"\n{t} : aucune annonce non traitee en base (lancez le service 1)")

    # 2) Telechargement
    print("\n2) Telechargement (DCE et avis en parallele)")
    telecharger_en_parallele(db)

    # 3) Verifications
    print("\n3) Verifications")
    cles = [a["cle"] for a in annonces]
    docs = list(db.documents.find({"annonce_cle": {"$in": cles}}))
    succes = []

    sans_fichier = [f"{a['type']} {a['reference']}" for a in annonces
                    if not any(d["annonce_cle"] == a["cle"] for d in docs)]
    succes.append(resultat("Chaque annonce a au moins un fichier", not sans_fichier,
                           ", ".join(sans_fichier)))

    pas_ok = [f"{d['type']} {d['reference']} ({d.get('derniere_erreur')})"
              for d in docs if d["statut"] != "telecharge"]
    succes.append(resultat(f"Tous les fichiers sont telecharges ({len(docs)})", not pas_ok,
                           "; ".join(pas_ok)))

    ok_docs = [d for d in docs if d["statut"] == "telecharge"]
    absents = [d["cle_stockage"] for d in ok_docs if not chemin_de(d["cle_stockage"]).exists()]
    succes.append(resultat("Les fichiers sont sur le disque", not absents, ", ".join(absents)))

    presents = [d for d in ok_docs if chemin_de(d["cle_stockage"]).exists()]
    abimes = [d["cle_stockage"] for d in presents
              if sha256_fichier(chemin_de(d["cle_stockage"])) != d["sha256"]
              or chemin_de(d["cle_stockage"]).stat().st_size != d["taille"]]
    succes.append(resultat("Contenu intact (SHA-256 et taille identiques a la base)", not abimes,
                           ", ".join(abimes)))

    zips = [d for d in presents if d["cle_stockage"].lower().endswith(".zip")]
    mauvais_zip = [d["cle_stockage"] for d in zips if not zip_valide(chemin_de(d["cle_stockage"]))]
    succes.append(resultat(f"Les .zip s'ouvrent ({len(zips)} DCE)", not mauvais_zip,
                           ", ".join(mauvais_zip)))

    non_uniques = [d["cle_stockage"] for d in ok_docs if "__" not in d["cle_stockage"].split("/")[1]]
    succes.append(resultat("Dossiers uniques (reference__acheteur_consultation)", not non_uniques,
                           ", ".join(non_uniques)))

    # Doublons dans toute la base : un meme contenu ne doit etre stocke qu'une fois
    copies = list(db.documents.aggregate([
        {"$match": {"statut": "telecharge"}},
        {"$group": {"_id": "$sha256", "chemins": {"$addToSet": "$cle_stockage"}}},
        {"$match": {"chemins.1": {"$exists": True}}}]))
    partages = db.documents.count_documents({"statut": "telecharge", "doublon_de": {"$ne": None}})
    succes.append(resultat(f"Aucun fichier stocke en double ({partages} doublon(s) partage(s))",
                           not copies, "; ".join(", ".join(c["chemins"]) for c in copies)))

    restes = list(EN_COURS.glob("*.part")) if EN_COURS.exists() else []
    succes.append(resultat("Aucun fichier a moitie telecharge", not restes,
                           ", ".join(p.name for p in restes)))

    print(f"\nResultat : {sum(succes)}/{len(succes)} verifications OK "
          f"en {time.monotonic() - debut:.0f} s")
    for d in ok_docs:
        print(f"   {d['type']} {d['reference']:<25} {d['cle_stockage']}")


if __name__ == "__main__":
    main()