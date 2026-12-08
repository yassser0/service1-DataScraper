"""Test complet du moteur de recherche (service 3), sur les VRAIES annonces de la base.

Lancement (sur le PC serveur) :  python -m verifications.tester_recherche
                                 python -m verifications.tester_recherche --echantillon 50

Controles :
  1. Complet      : l'index contient autant d'annonces que MongoDB
  2. A jour       : les dernieres annonces detectees sont deja cherchables
  3. Par reference: chaque annonce d'un echantillon est retrouvee par sa reference
  4. Par l'objet  : chaque annonce de l'echantillon est retrouvee par 2-3 mots de son objet
  5. Fautes       : avec une faute de frappe dans un mot, l'annonce est quand meme retrouvee
  6. Filtres      : categorie, "encore ouverts", estimation et lieu respectent leur regle
  7. Arabe        : une annonce en arabe est retrouvee meme ecrite sans hamza (أ/إ -> ا)
  8. Vitesse      : temps de reponse median
Lecture seule : ne modifie ni la base, ni l'index.
"""
import argparse
import random
import re
import statistics
import unicodedata
from datetime import datetime, timedelta, timezone

from commun.mongo import connecter as connecter_mongo
from service3_recherche.chercher import chercher_avec_repli, construire_requete
from service3_recherche.connexion import INDEX, connecter

resultats = []
MOTS_VIDES = {"pour", "avec", "dans", "les", "des", "aux", "une", "sur", "par", "relatif", "relative",
              "travaux", "achat", "province", "commune", "prefecture", "marche", "lot", "lots"}


def controle(nom, ok, detail=""):
    resultats.append(bool(ok))
    print(f"  [{'OK' if ok else 'ECHEC'}]  {nom}" + (f" : {detail}" if detail else ""))


def sans_accent(texte):
    return unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode().lower()


def mots_utiles(objet, n=3):
    """Quelques mots distinctifs de l'objet (assez longs, pas trop courants)."""
    mots = [m for m in re.findall(r"[A-Za-zÀ-ÿ]{5,}", objet or "") if sans_accent(m) not in MOTS_VIDES]
    return mots[:n]


def avec_faute(mot):
    """Echange deux lettres au milieu du mot (garde les 2 premieres, comme la tolerance)."""
    if len(mot) < 6:
        return None
    i = len(mot) // 2
    return mot[:i] + mot[i + 1] + mot[i] + mot[i + 2:] if mot[i] != mot[i + 1] else None


def ids(reponse):
    return [h["_id"] for h in reponse["hits"]["hits"]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--echantillon", type=int, default=30, help="nombre d'annonces tirees au hasard")
    args = ap.parse_args()
    db, client = connecter_mongo(), connecter()
    temps = []

    def chercher(**p):
        reponse, approchant = chercher_avec_repli(client, INDEX, **p)
        temps.append(reponse["took"])
        return reponse, approchant

    print(f"Test du moteur de recherche - {datetime.now():%d/%m/%Y %H:%M}\n")

    print("1) Complet")
    base = db.annonces.count_documents({"retiree_le": {"$exists": False}})  # sans les annonces retirees
    index = client.count(index=INDEX)["count"]
    controle("L'index contient toutes les annonces", abs(base - index) <= 20, f"{index} dans l'index / {base} en base")
    retirees = list(db.annonces.find({"retiree_le": {"$exists": True}}, {"cle": 1}).limit(50))
    restantes = [a["cle"] for a in retirees if client.exists(index=INDEX, id=a["cle"])]
    controle("Aucune annonce retiree du portail n'est cherchable", not restantes,
             f"{len(retirees)} retiree(s) verifiee(s)")

    print("\n2) A jour")
    limite = datetime.now(timezone.utc) - timedelta(minutes=5)  # l'indexeur passe toutes les 2 min
    recentes = list(db.annonces.find({"premiere_vue": {"$lt": limite}, "retiree_le": {"$exists": False}},
                                     {"cle": 1, "type": 1, "reference": 1})
                    .sort("premiere_vue", -1).limit(10))
    absentes = [f"{a['type']} {a['reference']}" for a in recentes if not client.exists(index=INDEX, id=a["cle"])]
    controle("Les 10 dernieres annonces (detectees il y a plus de 5 min) sont cherchables", not absentes,
             f"absentes : {', '.join(absentes)}" if absentes else "")

    echantillon = list(db.annonces.aggregate([{"$match": {"objet": {"$nin": [None, ""]},
                                                          "retiree_le": {"$exists": False}}},
                                              {"$sample": {"size": args.echantillon}}]))

    print(f"\n3) Par reference ({len(echantillon)} annonces au hasard)")
    ratees = []
    for a in echantillon:
        if not a.get("reference"):
            continue
        reponse, _ = chercher(reference=a["reference"], types=[a["type"]], taille=50)
        if a["cle"] not in ids(reponse):
            ratees.append(f"{a['type']} {a['reference']}")
    controle("Chaque annonce est retrouvee par sa reference", not ratees,
             f"{len(ratees)} ratee(s) : {', '.join(ratees[:5])}" if ratees else "")

    print("\n4) Par des mots de l'objet")
    trouvees, total, ratees = 0, 0, []
    for a in echantillon:
        mots = mots_utiles(a.get("objet"))
        if len(mots) < 2:
            continue
        total += 1
        # dans la categorie de l'annonce : un PV ou un RD reprend souvent l'objet de son AO
        reponse, _ = chercher(texte=" ".join(mots), types=[a["type"]], taille=50)
        if a["cle"] in ids(reponse):
            trouvees += 1
        else:
            ratees.append(f"{a['type']} {a['reference']} (« {' '.join(mots)} »)")
    taux = trouvees / total * 100 if total else 0
    controle("Retrouvee dans les 50 premiers resultats avec 2-3 mots de son objet", taux >= 90,
             f"{trouvees}/{total} ({taux:.0f} %)")
    for r in ratees[:3]:
        print(f"           a regarder : {r}")

    print("\n5) Fautes de frappe")
    trouvees, total = 0, 0
    for a in echantillon:
        mots = mots_utiles(a.get("objet"), 2)
        fautif = avec_faute(mots[0]) if mots else None
        if not fautif:
            continue
        total += 1
        reponse, _ = chercher(texte=" ".join([fautif] + mots[1:]), types=[a["type"]], taille=50)
        trouvees += a["cle"] in ids(reponse)
    taux = trouvees / total * 100 if total else 0
    controle("Retrouvee malgre une faute de frappe", taux >= 80, f"{trouvees}/{total} ({taux:.0f} %)")

    print("\n6) Filtres")
    reponse, _ = chercher(texte="travaux", types=["AO"], taille=100)
    mauvaises = [h["_source"]["type"] for h in reponse["hits"]["hits"] if h["_source"]["type"] != "AO"]
    controle("Categorie AO : que des AO", not mauvaises, f"{len(reponse['hits']['hits'])} resultats verifies")
    reponse, _ = chercher(ouvertes=True, taille=100)
    maintenant = datetime.now()
    closes = [h["_source"]["reference"] for h in reponse["hits"]["hits"]
              if not h["_source"].get("date_limite")
              or datetime.fromisoformat(h["_source"]["date_limite"]) < maintenant - timedelta(hours=1)]
    controle("Encore ouverts : date limite pas encore passee", not closes,
             f"{len(reponse['hits']['hits'])} verifies" + (f", fautifs : {closes[:3]}" if closes else ""))
    reponse, _ = chercher(estimation_min=1_000_000, estimation_max=5_000_000, taille=100)
    hors = [h["_source"]["estimation"] for h in reponse["hits"]["hits"]
            if not 1_000_000 <= (h["_source"].get("estimation") or 0) <= 5_000_000]
    controle("Estimation entre 1 et 5 millions DH", not hors, f"{len(reponse['hits']['hits'])} verifies")
    reponse, _ = chercher(lieu="Casablanca", taille=100)
    hors = [h["_source"].get("lieu_execution") for h in reponse["hits"]["hits"]
            if "casablanca" not in sans_accent(h["_source"].get("lieu_execution"))]
    controle("Lieu Casablanca : le lieu contient Casablanca", not hors,
             f"{len(reponse['hits']['hits'])} verifies" + (f", fautifs : {hors[:3]}" if hors else ""))

    print("\n7) Arabe")
    arabe = db.annonces.find_one({"objet": {"$regex": "[أإآ]"}})
    if not arabe:
        print("  (aucune annonce en arabe avec hamza dans la base : controle saute)")
    else:
        mot = next((m for m in arabe["objet"].split() if re.search("[أإآ]", m) and len(m) >= 4), None)
        sans_hamza = re.sub("[أإآ]", "ا", mot)
        reponse, _ = chercher(texte=sans_hamza, taille=50)
        controle(f"« {sans_hamza} » (ecrit sans hamza) retrouve « {mot} »", arabe["cle"] in ids(reponse),
                 f"{arabe['type']} {arabe['reference']}")

    print("\n8) Vitesse")
    median = statistics.median(temps) if temps else 0
    controle("Temps de reponse median < 300 ms", median < 300,
             f"median {median:.0f} ms, max {max(temps, default=0)} ms sur {len(temps)} recherches")

    print(f"\nResultat : {sum(resultats)}/{len(resultats)} controles OK")


if __name__ == "__main__":
    main()
