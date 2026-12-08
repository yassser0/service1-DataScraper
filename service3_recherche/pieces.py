"""Service 3 - recherche dans le TEXTE des fichiers (avis, PV, resultats, contenu des DCE).

Index OpenSearch "pieces" : un document par fichier lu (un PDF seul, ou chaque fichier d'un zip).
L'extraction tourne EN FOND dans le service 3 (avec l'indexation des annonces) : les fichiers les
plus recents d'abord, puis le retard, quelques fichiers a la fois pour ne pas surcharger le PC.

Lancement :
    python -m service3_recherche.pieces "bitume"                     chercher dans les documents
    python -m service3_recherche.pieces "bitume" --type AO
    python -m service3_recherche.pieces --bilan                      combien de fichiers sont lus
    python -m service3_recherche.pieces --extraire 20                lire 20 fichiers maintenant (test)
"""
import sys
import argparse
import copy
import logging
import time
from datetime import datetime, timezone

from opensearchpy import helpers

from commun.mongo import connecter as connecter_mongo
from service2_documents.stockage import chemin_de
from service3_recherche.connexion import REGLAGES, connecter
from service3_recherche.extraction import extraire

INDEX_PIECES = "pieces"
PAR_PASSAGE = 5          # fichiers lus par passage
PAUSE_VIDE = 60          # secondes d'attente quand il n'y a plus rien a lire
PAUSE_FICHIER = 1        # petite pause entre deux fichiers : le PC sert aussi aux services 1 et 2

REGLAGES_PIECES = {
    "settings": copy.deepcopy(REGLAGES["settings"]),  # memes analyses francais / arabe que les annonces
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "document_id": {"type": "keyword"},
            "annonce_cle": {"type": "keyword"},
            "type": {"type": "keyword"},
            "reference": {"type": "keyword"},
            "fichier": {"type": "keyword"},          # le fichier telecharge (ex. dossier_consultation.zip)
            "piece": {"type": "text", "analyzer": "sans_accent",  # le fichier lu (ex. DCE/CPS.pdf dans le zip)
                      "fields": {"exacte": {"type": "keyword"}}},
            "format": {"type": "keyword"},
            "statut": {"type": "keyword"},           # ok, vide (scanne), non_lu, erreur
            "nb_pages": {"type": "integer"},
            "texte": {"type": "text", "analyzer": "francais",
                      "fields": {"arabe": {"type": "text", "analyzer": "arabe"}}},
            "lu_le": {"type": "date"},
            "ocr": {"type": "keyword"},              # passee a l'OCR : ok, vide, absent, erreur, trop_gros
            "ocr_le": {"type": "date"},
        },
    },
}


def creer_index_pieces(client, recreer: bool = False) -> bool:
    if recreer and client.indices.exists(index=INDEX_PIECES):
        client.indices.delete(index=INDEX_PIECES)
    if not client.indices.exists(index=INDEX_PIECES):
        client.indices.create(index=INDEX_PIECES, body=REGLAGES_PIECES)
        return True
    # index deja cree avant l'OCR : on lui ajoute les nouveaux champs (sans rien effacer)
    client.indices.put_mapping(index=INDEX_PIECES, body={"properties": {
        k: REGLAGES_PIECES["mappings"]["properties"][k] for k in ("ocr", "ocr_le")}})
    return False


def a_lire(db, limite: int):
    """Fichiers telecharges pas encore lus, les plus recents d'abord (annonces retirees exclues)."""
    retirees = db.annonces.distinct("cle", {"retiree_le": {"$exists": True}})
    return list(db.documents.find({"statut": "telecharge", "texte_lu_le": {"$exists": False},
                                   "cle_stockage": {"$exists": True}, "annonce_cle": {"$nin": retirees}})
                .sort("telecharge_le", -1).limit(limite))


def lire_document(db, client, doc: dict) -> dict:
    """Lit un fichier telecharge, envoie ses pieces dans l'index, note le resultat dans MongoDB."""
    chemin = chemin_de(doc["cle_stockage"])
    fichier = chemin.name
    maintenant = datetime.now(timezone.utc)
    if not chemin.exists():
        db.documents.update_one({"_id": doc["_id"]}, {"$set": {"texte_lu_le": maintenant, "texte_statut": "absent"}})
        return {"absent": True}
    pieces = extraire(chemin, fichier)
    actions = [{
        "_index": INDEX_PIECES, "_id": f"{doc['_id']}:{i}",
        "_source": {"document_id": str(doc["_id"]), "annonce_cle": doc["annonce_cle"], "type": doc.get("type"),
                    "reference": doc.get("reference"), "fichier": fichier, "piece": p["piece"],
                    "format": p["format"], "statut": p["statut"], "nb_pages": p["nb_pages"],
                    "texte": p["texte"] or None, "lu_le": maintenant.isoformat()},
    } for i, p in enumerate(pieces)]
    if actions:  # par petits paquets : un DCE peut faire plusieurs Mo de texte
        helpers.bulk(client, actions, chunk_size=20, max_chunk_bytes=8 * 1024 ** 2, max_retries=3)
    compte = {s: sum(1 for p in pieces if p["statut"] == s) for s in ("ok", "vide", "non_lu", "erreur")}
    db.documents.update_one({"_id": doc["_id"]}, {"$set": {
        "texte_lu_le": maintenant, "texte_pieces": len(pieces), "texte_pieces_lues": compte["ok"],
        "texte_scannees": compte["vide"], "texte_statut": "ok" if compte["ok"] else "sans_texte"}})
    return compte


def passage(db, client, limite: int = PAR_PASSAGE) -> int:
    """Lit jusqu'a 'limite' fichiers. Retourne le nombre de fichiers lus."""
    docs = a_lire(db, limite)
    for doc in docs:
        try:
            compte = lire_document(db, client, doc)
            nom = chemin_de(doc["cle_stockage"]).name
            if compte.get("absent"):
                logging.warning("Texte : %s %s - %s : fichier ABSENT du disque", doc.get("type"), doc.get("reference"), nom)
            else:
                logging.info("Texte : %s %s - %s : %d piece(s) lue(s), %d scannee(s), %d format non lu, %d abimee(s)",
                             doc.get("type"), doc.get("reference"), nom, compte["ok"], compte["vide"],
                             compte["non_lu"], compte["erreur"])
        except Exception as erreur:  # un fichier abime ne bloque pas les suivants
            logging.warning("Texte : %s %s illisible (%r)", doc.get("type"), doc.get("reference"), erreur)
            db.documents.update_one({"_id": doc["_id"]}, {"$set": {
                "texte_lu_le": datetime.now(timezone.utc), "texte_statut": "erreur", "texte_erreur": repr(erreur)[:300]}})
        time.sleep(PAUSE_FICHIER)
    if docs:
        client.indices.refresh(index=INDEX_PIECES)
    return len(docs)


def boucle(db, client, arret):
    """En fond dans le service 3 : lit les fichiers au fur et a mesure (arret : threading.Event).
    Quand il n'y a plus rien a lire normalement, les pieces scannees passent a l'OCR, une a la fois."""
    from service3_recherche import ocr
    creer_index_pieces(client)
    ocr_ok, message = ocr.verifier()
    logging.info("OCR des PDF scannes : %s", ("actif - " if ocr_ok else "NON DISPONIBLE - ") + message)
    while not arret.is_set():
        try:
            lus = passage(db, client)
            if not lus and ocr_ok:  # priorite a la lecture normale (rapide) ; l'OCR (lent) ensuite
                lus = ocr.passage(db, client)
        except Exception as erreur:  # OpenSearch ou MongoDB indisponible un instant
            logging.error("Texte : passage en echec (%r), nouvel essai dans 1 min", erreur)
            lus = 0
        if not lus:
            arret.wait(PAUSE_VIDE)


def retirer_pieces(client, cles_annonces: list) -> int:
    """Enleve de l'index les pieces des annonces retirees du portail."""
    if not cles_annonces or not client.indices.exists(index=INDEX_PIECES):
        return 0
    r = client.delete_by_query(index=INDEX_PIECES, body={"query": {"terms": {"annonce_cle": cles_annonces}}},
                               conflicts="proceed")
    return r.get("deleted", 0)


def construire_requete_pieces(texte: str, types=None, taille: int = 20, tolerance: bool = False) -> dict:
    """Tous les mots doivent etre dans la piece ; extraits du texte autour des mots trouves."""
    filtres = [{"term": {"statut": "ok"}}]
    if types:
        filtres.append({"terms": {"type": [t.upper() for t in types]}})
    return {
        "size": taille, "track_total_hits": True,
        "_source": {"excludes": ["texte"]},  # le texte entier est trop gros : seulement les extraits
        "query": {"bool": {"must": [requete_texte_pieces(texte, tolerance)], "filter": filtres}},
        "highlight": {"pre_tags": ["«"], "post_tags": ["»"],
                      "fields": {"texte": {"fragment_size": 160, "number_of_fragments": 2},
                                 "texte.arabe": {"fragment_size": 160, "number_of_fragments": 2}}},
        "aggs": {"annonces": {"cardinality": {"field": "annonce_cle"}}},
    }


def requete_texte_pieces(texte: str, tolerance: bool = False) -> dict:
    """La partie "mots" de la recherche dans les pieces : tous les mots exiges ;
    avec des guillemets ou un -mot, la meme syntaxe que la recherche des annonces.
    tolerance=True : une faute de frappe par mot (les 2 premieres lettres doivent etre justes)."""
    champs = ["texte", "texte.arabe", "piece^2"]
    if tolerance:
        return {"multi_match": {"query": texte, "fields": champs, "type": "best_fields",
                                "fuzziness": "AUTO", "prefix_length": 2, "operator": "and"}}
    if avec_syntaxe(texte):
        return {"simple_query_string": {"query": texte, "fields": champs, "default_operator": "and",
                                        "flags": "PHRASE|NOT|PRECEDENCE|WHITESPACE|AND|OR"}}
    return {"multi_match": {"query": texte, "fields": champs, "type": "cross_fields", "operator": "and"}}


def avec_syntaxe(texte: str) -> bool:
    return '"' in texte or any(m.startswith("-") and len(m) > 1 for m in texte.split())


def extraits_par_annonce(client, texte: str, types=None, balises=("«", "»"), annonces_max: int = 500) -> dict:
    """Pour la page web : {cle d'annonce: {"score": ..., "extraits": [2 meilleures pieces avec extraits],
    "approchant": bool}}, les annonces dont les FICHIERS contiennent les mots. Exact d'abord ; si rien
    n'est trouve, une faute de frappe toleree par mot. Vide si l'index des pieces n'existe pas encore."""
    if not texte.strip() or not client.indices.exists(index=INDEX_PIECES):
        return {}
    resultat = _extraits(client, texte, types, balises, annonces_max, tolerance=False)
    if not resultat and not avec_syntaxe(texte):
        resultat = _extraits(client, texte, types, balises, annonces_max, tolerance=True)
        for r in resultat.values():
            r["approchant"] = True
    return resultat


def _extraits(client, texte, types, balises, annonces_max, tolerance) -> dict:
    filtres = [{"term": {"statut": "ok"}}]
    if types:
        filtres.append({"terms": {"type": [t.upper() for t in types]}})
    surlignage = {"pre_tags": [balises[0]], "post_tags": [balises[1]],
                  "fields": {"texte": {"fragment_size": 180, "number_of_fragments": 1},
                             "texte.arabe": {"fragment_size": 180, "number_of_fragments": 1}}}
    corps = {
        "size": 0,
        "query": {"bool": {"must": [requete_texte_pieces(texte, tolerance)], "filter": filtres}},
        "aggs": {"par_annonce": {
            "terms": {"field": "annonce_cle", "size": annonces_max, "order": {"meilleur": "desc"}},
            "aggs": {"meilleur": {"max": {"script": {"source": "_score"}}},
                     "pieces": {"top_hits": {"size": 2, "highlight": surlignage,
                                             "_source": {"includes": ["piece", "fichier", "document_id", "nb_pages"]}}}},
        }},
    }
    reponse = client.search(index=INDEX_PIECES, body=corps)
    resultat = {}
    for b in reponse["aggregations"]["par_annonce"]["buckets"]:
        extraits = []
        for h in b["pieces"]["hits"]["hits"]:
            s, surligne = h["_source"], h.get("highlight", {})
            extraits.append({"piece": s["piece"], "fichier": s["fichier"], "document_id": s["document_id"],
                             "nb_pages": s.get("nb_pages"),
                             "extrait": (surligne.get("texte") or surligne.get("texte.arabe") or [""])[0]})
        resultat[b["key"]] = {"score": b["meilleur"]["value"], "fichiers": b["doc_count"], "extraits": extraits,
                              "approchant": False}
    return resultat


def bilan(db) -> dict:
    total = db.documents.count_documents({"statut": "telecharge"})
    lus = db.documents.count_documents({"statut": "telecharge", "texte_lu_le": {"$exists": True}})
    avec_texte = db.documents.count_documents({"texte_statut": "ok"})
    pieces = list(db.documents.aggregate([{"$match": {"texte_lu_le": {"$exists": True}}},
                                          {"$group": {"_id": None, "p": {"$sum": "$texte_pieces"},
                                                      "l": {"$sum": "$texte_pieces_lues"},
                                                      "s": {"$sum": "$texte_scannees"}}}]))
    p = pieces[0] if pieces else {"p": 0, "l": 0, "s": 0}
    absents = db.documents.count_documents({"texte_statut": "absent"})
    return {"fichiers": total, "lus": lus, "restants": total - lus, "avec_texte": avec_texte, "absents": absents,
            "pieces": p["p"], "pieces_lues": p["l"], "pieces_scannees": p["s"]}


def main():
    ap = argparse.ArgumentParser(description="Chercher dans le texte des fichiers (avis, PV, DCE)")
    ap.add_argument("texte", nargs="?", default="")
    ap.add_argument("--type", action="append", choices=["AO", "PV", "RD", "DR", "RA"])
    ap.add_argument("--nombre", type=int, default=10)
    ap.add_argument("--bilan", action="store_true", help="avancement de la lecture des fichiers")
    ap.add_argument("--extraire", type=int, metavar="N", help="lire N fichiers maintenant (test)")
    args = ap.parse_args()
    # affichage sans plantage quand la sortie passe dans | Select-String (cp1252 sous Windows)
    sys.stdout.reconfigure(errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("opensearch").setLevel(logging.WARNING)
    db, client = connecter_mongo(), connecter()

    if args.extraire:
        creer_index_pieces(client)
        passage(db, client, args.extraire)
    if args.bilan or args.extraire:
        b = bilan(db)
        print(f"\nFichiers telecharges : {b['fichiers']} - lus : {b['lus']} - reste a lire : {b['restants']}"
              + (f" - absents du disque : {b['absents']}" if b["absents"] else ""))
        print(f"Fichiers avec du texte : {b['avec_texte']} - pieces lues : {b['pieces_lues']} sur {b['pieces']}"
              f" (scannees encore sans texte : {b['pieces_scannees']})")
        from service3_recherche import ocr
        o = ocr.bilan(client)
        print(f"OCR : {o['faites']} piece(s) passee(s) - {o['avec_texte']} avec du texte trouve - "
              f"reste a lire : {o['restantes']}  [{ocr.verifier()[1]}]")
        return
    if not args.texte.strip():
        ap.error('donner des mots a chercher, ex. : python -m service3_recherche.pieces "bitume"')

    r = client.search(index=INDEX_PIECES, body=construire_requete_pieces(args.texte, args.type, args.nombre))
    if r["hits"]["total"]["value"] == 0 and not avec_syntaxe(args.texte):
        r = client.search(index=INDEX_PIECES, body=construire_requete_pieces(args.texte, args.type, args.nombre, True))
        print("\nAucun resultat exact : resultats approchants (une faute de frappe toleree par mot).")
    print(f"\n{r['hits']['total']['value']} fichier(s) trouve(s), dans {r['aggregations']['annonces']['value']} "
          f"annonce(s) ({r['took']} ms)\n")
    for i, h in enumerate(r["hits"]["hits"], 1):
        s = h["_source"]
        dans = f"  (dans {s['fichier']})" if s["piece"] != s["fichier"] else ""
        print(f"{i:>2}. [{s['type']}] {s['reference']}   {s['piece']}{dans}"
              + (f"   {s['nb_pages']} pages" if s.get("nb_pages") else ""))
        surligne = h.get("highlight", {})
        # le texte est analyse en francais ET en arabe : on n'affiche qu'une des deux series d'extraits
        for extrait in surligne.get("texte") or surligne.get("texte.arabe") or []:
            print(f"      … {extrait} …")
        print()


if __name__ == "__main__":
    main()