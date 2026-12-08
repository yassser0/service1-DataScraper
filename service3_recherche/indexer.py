"""Service 3 - copie les annonces de MongoDB dans l'index de recherche OpenSearch.

MongoDB reste la base principale : l'index n'est qu'une copie organisee pour la recherche.
Si on le perd, on le reconstruit avec --recreer.

Lancement :
    python -m service3_recherche.indexer              tout indexer (cree l'index si besoin)
    python -m service3_recherche.indexer --recreer    supprimer l'index et tout reindexer
    python -m service3_recherche.indexer --continu    puis, toutes les 2 min, les nouveautes
"""
import argparse
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from opensearchpy import NotFoundError, helpers

from commun.mongo import connecter as connecter_mongo
from commun.verrou import verrou_unique
from service3_recherche import etat, pieces
from service3_recherche.connexion import INDEX, connecter, creer_index

CHAMPS = ("cle", "type", "reference", "objet", "detail", "acheteur", "lieu_execution",
          "procedure", "procedure_code", "org_acronyme", "ref_consultation",
          "date_portail", "lien")
MARGE = timedelta(minutes=5)  # on relit un peu avant le dernier passage, par prudence


def en_date(valeur):
    if valeur is None:
        return None
    if isinstance(valeur, datetime):
        return (valeur if valeur.tzinfo else valeur.replace(tzinfo=timezone.utc)).isoformat()
    return str(valeur)  # date_limite est deja un texte ISO (heure du Maroc)


def en_nombre(valeur):
    try:
        return float(valeur) if valeur not in (None, "") else None
    except (TypeError, ValueError):
        return None


def nom_fichier(doc: dict) -> str:
    chemin = (doc.get("cle_stockage") or doc.get("nom") or "").replace("\\", "/")
    return chemin.rsplit("/", 1)[-1]


def fichiers_par_annonce(db, cles: list) -> dict:
    """Pour chaque annonce : nombre de fichiers telecharges, DCE ou non, noms des fichiers."""
    resultat = {}
    for d in db.documents.find({"annonce_cle": {"$in": cles}, "statut": "telecharge"},
                               {"annonce_cle": 1, "mode": 1, "cle_stockage": 1, "nom": 1}):
        r = resultat.setdefault(d["annonce_cle"], {"nb": 0, "dce": False, "noms": []})
        r["nb"] += 1
        r["dce"] = r["dce"] or d.get("mode") == "dce"
        r["noms"].append(nom_fichier(d))
    return resultat


def document_recherche(annonce: dict, fichiers: dict = None) -> dict:
    """Une annonce MongoDB -> un document de l'index (seulement les champs utiles)."""
    fichiers = fichiers or {"nb": 0, "dce": False, "noms": []}
    doc = {c: annonce.get(c) for c in CHAMPS}
    doc.update({
        "estimation": en_nombre(annonce.get("estimation")),
        "date_limite": en_date(annonce.get("date_limite")),
        "premiere_vue": en_date(annonce.get("premiere_vue")),
        "modifiee_le": en_date(annonce.get("modifiee_le")),
        "nb_documents": fichiers["nb"],
        "a_dce": fichiers["dce"],
        "noms_documents": " ".join(fichiers["noms"]) or None,
    })
    return doc


ACTIVES = {"retiree_le": {"$exists": False}}  # les annonces retirees du portail ne sont pas cherchables


def annonces_a_indexer(db, depuis=None):
    """Toutes les annonces (depuis=None), ou celles nouvelles, modifiees ou dont un
    fichier a ete telecharge depuis 'depuis'. Jamais les annonces retirees du portail."""
    if depuis is None:
        return db.annonces.find(ACTIVES, {"_id": 0})
    cles_fichiers = db.documents.distinct("annonce_cle", {"telecharge_le": {"$gte": depuis}})
    return db.annonces.find({**ACTIVES, "$or": [{"premiere_vue": {"$gte": depuis}},
                                                {"modifiee_le": {"$gte": depuis}},
                                                {"remise_le": {"$gte": depuis}},  # retiree par erreur puis remise
                                                {"cle": {"$in": cles_fichiers}}]}, {"_id": 0})


def retirer_de_l_index(db, client, depuis=None) -> int:
    """Enleve de l'index les annonces retirees du portail (toutes, ou celles retirees depuis 'depuis')."""
    filtre = {"retiree_le": {"$gte": depuis}} if depuis else {"retiree_le": {"$exists": True}}
    n, cles = 0, []
    for a in db.annonces.find(filtre, {"cle": 1}):
        cles.append(a["cle"])
        try:
            client.delete(index=INDEX, id=a["cle"])
            n += 1
        except NotFoundError:  # deja absente de l'index
            pass
    pieces.retirer_pieces(client, cles)  # et le texte de leurs fichiers
    return n


def indexer(db, client, depuis=None, paquet: int = 500) -> int:
    """Envoie les annonces dans l'index, par paquets. Retourne le nombre indexe."""
    total, lot = 0, []

    def envoyer(lot):
        fichiers = fichiers_par_annonce(db, [a["cle"] for a in lot])
        actions = [{"_index": INDEX, "_id": a["cle"], "_source": document_recherche(a, fichiers.get(a["cle"]))}
                   for a in lot]
        helpers.bulk(client, actions, max_retries=3)
        return len(actions)

    for annonce in annonces_a_indexer(db, depuis):
        lot.append(annonce)
        if len(lot) >= paquet:
            total += envoyer(lot)
            lot = []
    if lot:
        total += envoyer(lot)
    retirees = retirer_de_l_index(db, client, depuis)
    if retirees:
        logging.info("%d annonce(s) retiree(s) du portail enlevee(s) de la recherche", retirees)
    client.indices.refresh(index=INDEX)  # rend les annonces cherchables tout de suite
    return total


def main():
    parser = argparse.ArgumentParser(description="Indexe les annonces de MongoDB dans OpenSearch")
    parser.add_argument("--recreer", action="store_true", help="supprime l'index et reindexe tout")
    parser.add_argument("--continu", action="store_true", help="puis indexe les nouveautes en continu")
    parser.add_argument("--intervalle", type=int, default=2, help="minutes entre deux passages (--continu)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    logging.getLogger("opensearch").setLevel(logging.WARNING)  # pas une ligne par requete

    db = connecter_mongo()
    client = connecter(attente_max=600 if args.continu else 0)  # en continu : attend Docker 10 min
    if creer_index(client, recreer=args.recreer):
        logging.info("Index '%s' cree.", INDEX)

    debut = time.monotonic()
    n = indexer(db, client)
    total = client.count(index=INDEX)["count"]
    logging.info("%d annonce(s) indexee(s) en %.1f s. Total dans l'index : %d", n,
                 time.monotonic() - debut, total)
    etat.ecrire(total, n)  # pour la supervision
    if not args.continu:
        return

    verrou = verrou_unique("service3")  # garde ouvert tant que le service tourne
    if verrou is None:
        raise SystemExit("Une autre instance de l'indexation continue tourne deja sur ce PC.")
    logging.info("Indexation continue : un passage toutes les %d min (Ctrl+C pour arreter).", args.intervalle)
    # En fond : lecture du texte des fichiers telecharges (avis, PV, DCE), les plus recents d'abord
    arret_texte = threading.Event()
    threading.Thread(target=pieces.boucle, args=(db, client, arret_texte), daemon=True,
                     name="lecture-texte").start()
    logging.info("Lecture du texte des fichiers demarree en fond.")
    dernier = datetime.now(timezone.utc)
    while True:
        time.sleep(args.intervalle * 60)
        maintenant = datetime.now(timezone.utc)
        try:
            n = indexer(db, client, depuis=dernier - MARGE)
            if n:
                logging.info("%d annonce(s) mise(s) a jour dans l'index", n)
            dernier = maintenant
            etat.ecrire(client.count(index=INDEX)["count"], n)  # "je suis vivant" pour la supervision
        except Exception as erreur:  # OpenSearch ou MongoDB indisponible un instant
            logging.error("Indexation en echec : %r (nouvel essai au prochain passage)", erreur)
            etat.ecrire(None, 0, repr(erreur)[:300])


if __name__ == "__main__":
    main()
