"""Service 3 - chercher dans les annonces depuis le terminal.

Exemples :
    python -m service3_recherche.chercher "construction lycee"
    python -m service3_recherche.chercher "route" --type AO --depuis 2026-12-01
    python -m service3_recherche.chercher "travaux" --acheteur "commune" --avec-dce
    python -m service3_recherche.chercher --type PV            (les derniers PV, sans mot-cle)

La recherche ignore les accents, les majuscules, les pluriels et les mots comme
"de", "la", "les" ; elle tolere une faute de frappe par mot.
"""
import argparse
from datetime import datetime

import logging

from service3_recherche.connexion import INDEX, connecter

logging.getLogger("opensearch").setLevel(logging.WARNING)  # pas une ligne par requete

CHAMPS = ["objet^3", "reference^2", "acheteur^2", "lieu_execution", "detail", "noms_documents"]


def construire_requete(texte: str = "", types=None, depuis=None, jusqu=None,
                       acheteur=None, avec_dce=False, taille=10) -> dict:
    """La requete OpenSearch (separee de l'affichage pour pouvoir la tester et la reutiliser
    plus tard dans l'application web)."""
    filtres = []
    if types:
        filtres.append({"terms": {"type": [t.upper() for t in types]}})
    if depuis or jusqu:
        periode = {}
        if depuis:
            periode["gte"] = depuis
        if jusqu:
            periode["lte"] = f"{jusqu}||/d"  # jusqu'a la fin de ce jour
        filtres.append({"range": {"premiere_vue": periode}})
    if acheteur:
        filtres.append({"match": {"acheteur": {"query": acheteur, "operator": "and"}}})
    if avec_dce:
        filtres.append({"term": {"a_dce": True}})

    if texte.strip():
        recherche = {"bool": {"should": [
            # 1) tous les mots, repartis dans les champs (ex. "lycee" dans l'objet, "Casablanca" dans le lieu)
            {"multi_match": {"query": texte, "fields": CHAMPS, "type": "cross_fields",
                             "operator": "and", "boost": 2}},
            # 2) tolerance aux fautes de frappe ; les 2 premieres lettres doivent etre justes
            #    (sinon "route" trouverait "tout" : une seule lettre de difference)
            {"multi_match": {"query": texte, "fields": CHAMPS, "type": "best_fields",
                             "fuzziness": "AUTO", "prefix_length": 2,
                             "minimum_should_match": "2<75%"}},
            # 3) reference exacte tapee telle quelle (ex. 45/2026/ABC) : en premier
            {"term": {"reference.exacte": {"value": texte.strip().lower(), "boost": 20}}},
        ], "minimum_should_match": 1}}
        tri = ["_score", {"premiere_vue": "desc"}]
    else:
        recherche = {"match_all": {}}
        tri = [{"premiere_vue": "desc"}]

    return {
        "size": taille,
        "query": {"bool": {"must": [recherche], "filter": filtres}},
        "sort": tri,
        "track_total_hits": True,
        "highlight": {"pre_tags": ["«"], "post_tags": ["»"],
                      "fields": {"objet": {"number_of_fragments": 0}}},
        "aggs": {"par_type": {"terms": {"field": "type", "size": 10}}},
    }


def date_courte(texte):
    if not texte:
        return "-"
    try:
        return datetime.fromisoformat(texte).astimezone().strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return texte[:16]


def afficher(reponse: dict):
    total = reponse["hits"]["total"]["value"]
    repartition = ", ".join(f"{b['key']} {b['doc_count']}"
                            for b in reponse["aggregations"]["par_type"]["buckets"])
    print(f"\n{total} annonce(s) trouvee(s)" + (f" : {repartition}" if repartition else "")
          + f"  ({reponse['took']} ms)\n")
    for i, h in enumerate(reponse["hits"]["hits"], 1):
        a = h["_source"]
        objet = h.get("highlight", {}).get("objet", [a.get("objet") or ""])[0]
        print(f"{i:>2}. [{a['type']}] {a.get('reference') or '-'}   detectee le {date_courte(a.get('premiere_vue'))}")
        print(f"    {objet[:300]}")
        print(f"    Acheteur : {a.get('acheteur') or '-'}")
        infos = []
        if a.get("lieu_execution"):
            infos.append(f"Lieu : {a['lieu_execution']}")
        if a.get("estimation"):
            infos.append(f"Estimation : {a['estimation']:,.2f} MAD".replace(",", " "))
        if a.get("date_limite"):
            infos.append(f"Date limite : {date_courte(a['date_limite'])}")
        infos.append(f"{a.get('nb_documents', 0)} fichier(s)" + (" dont DCE" if a.get("a_dce") else ""))
        print("    " + " | ".join(infos))
        print(f"    {a.get('lien') or ''}\n")


def main():
    parser = argparse.ArgumentParser(description="Chercher dans les annonces indexees")
    parser.add_argument("texte", nargs="?", default="", help='mots a chercher, ex. "construction lycee"')
    parser.add_argument("--type", action="append", choices=["AO", "PV", "RD", "DR", "RA"],
                        help="categorie (repeter pour plusieurs : --type AO --type PV)")
    parser.add_argument("--depuis", help="detectees depuis AAAA-MM-JJ")
    parser.add_argument("--jusqu", help="detectees jusqu'au AAAA-MM-JJ")
    parser.add_argument("--acheteur", help='mots du nom de l\'acheteur, ex. "commune Agadir"')
    parser.add_argument("--avec-dce", action="store_true", help="seulement les annonces avec un DCE")
    parser.add_argument("--nombre", type=int, default=10, help="nombre de resultats affiches")
    args = parser.parse_args()

    requete = construire_requete(args.texte, args.type, args.depuis, args.jusqu,
                                 args.acheteur, args.avec_dce, args.nombre)
    afficher(connecter().search(index=INDEX, body=requete))


if __name__ == "__main__":
    main()