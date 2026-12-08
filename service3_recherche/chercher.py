"""Service 3 - chercher dans les annonces depuis le terminal.

Exemples :
    python -m service3_recherche.chercher "construction lycee"
    python -m service3_recherche.chercher "route" --type AO --depuis 2026-12-01
    python -m service3_recherche.chercher "travaux" --acheteur "commune" --avec-dce
    python -m service3_recherche.chercher --type PV            (les derniers PV, sans mot-cle)
    python -m service3_recherche.chercher "eau potable" --lieu Tata --ouvertes
    python -m service3_recherche.chercher --procedure "ouvert" --estimation-min 1000000 --limite-avant 2026-12-31
    python -m service3_recherche.chercher --reference "45/2026"
    python -m service3_recherche.chercher "بناء مدرسة"                 (en arabe)

La recherche ignore les accents, les majuscules, les pluriels et les mots comme
"de", "la", "les". Tous les mots doivent etre presents ; si rien n'est trouve, elle
recommence en tolerant une faute de frappe par mot (resultats "approchants").
Syntaxe :  "route provinciale"  -> ces mots dans cet ordre
           travaux -entretien   -> sans le mot "entretien"
"""
import sys
import argparse
import re
from datetime import datetime

import logging

from service3_recherche.connexion import INDEX, connecter

logging.getLogger("opensearch").setLevel(logging.WARNING)  # pas une ligne par requete

CHAMPS = ["objet^3", "reference^2", "acheteur^2", "lieu_execution", "detail", "noms_documents",
          # les memes textes analyses en arabe (une annonce peut etre redigee en arabe)
          "objet.arabe^3", "acheteur.arabe^2", "lieu_execution.arabe", "detail.arabe"]
CHAMPS_OBJET = ["objet^3", "objet.arabe^3"]
SYNTAXE = re.compile(r'"|(?:^|\s)-\S')  # guillemets ou -mot : recherche avec syntaxe


def avec_syntaxe(texte: str) -> bool:
    return bool(SYNTAXE.search(texte or ""))


def construire_requete(texte: str = "", types=None, depuis=None, jusqu=None,
                       acheteur=None, avec_dce=False, taille=10, reference=None, lieu=None,
                       procedure=None, estimation_min=None, estimation_max=None,
                       limite_apres=None, limite_avant=None, ouvertes=False,
                       debut=0, tri="pertinence", balises=("«", "»"),
                       comptes_toutes_categories=False, tolerance=False,
                       objet_seulement=False, cles_documents=None) -> dict:
    """La requete OpenSearch (separee de l'affichage pour pouvoir la tester et la reutiliser
    plus tard dans l'application web). Chaque filtre correspond a une colonne de l'Excel.
    tri : "pertinence" (defaut), "recent" (detectees en dernier) ou "limite" (date limite
    la plus proche d'abord). debut : pour afficher les resultats suivants.
    tolerance : accepter une faute de frappe par mot (a utiliser si la recherche exacte ne
    trouve rien, voir chercher_avec_repli). objet_seulement : chercher seulement dans l'objet.
    cles_documents : annonces dont les FICHIERS contiennent les mots (recherche dans les documents) ;
    elles sont ajoutees aux resultats, apres celles dont l'annonce elle-meme contient les mots."""
    filtres = []
    filtre_types = {"terms": {"type": [t.upper() for t in types]}} if types else None
    # Reference : tous les morceaux tapes (ex. "45/2026" -> 45 et 2026) doivent y etre
    if reference:
        filtres.append({"match": {"reference": {"query": reference, "operator": "and"}}})
    # Lots - Lieu d'execution
    if lieu:
        filtres.append({"match": {"lieu_execution": {"query": lieu, "operator": "and"}}})
    # Procedure (ex. "ouvert", "restreint", "negocie")
    if procedure:
        filtres.append({"match": {"procedure": {"query": procedure, "operator": "and"}}})
    # Estimation TTC (DH)
    if estimation_min is not None or estimation_max is not None:
        bornes = {}
        if estimation_min is not None:
            bornes["gte"] = estimation_min
        if estimation_max is not None:
            bornes["lte"] = estimation_max
        filtres.append({"range": {"estimation": bornes}})
    # Date limite de remise des plis (AO seulement)
    if limite_apres or limite_avant or ouvertes:
        bornes = {}
        if limite_apres:
            bornes["gte"] = limite_apres
        if ouvertes:
            bornes["gte"] = "now"  # date limite pas encore passee : on peut encore repondre
        if limite_avant:
            bornes["lte"] = f"{limite_avant}||/d"
        filtres.append({"range": {"date_limite": bornes}})
    if filtre_types and not comptes_toutes_categories:
        filtres.append(filtre_types)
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

    champs = CHAMPS_OBJET if objet_seulement else CHAMPS
    if texte.strip() and avec_syntaxe(texte):
        # "phrase exacte" et -mot_exclu ; tous les autres mots sont obligatoires
        recherche = {"simple_query_string": {"query": texte, "fields": champs, "default_operator": "and",
                                             "flags": "PHRASE|NOT|PRECEDENCE|WHITESPACE|AND|OR"}}
        ordre = ["_score", {"premiere_vue": "desc"}]
    elif texte.strip():
        clauses = [
            # 1) TOUS les mots, repartis dans les champs (ex. "lycee" dans l'objet, "Casablanca" dans le lieu)
            {"multi_match": {"query": texte, "fields": champs, "type": "cross_fields",
                             "operator": "and", "boost": 2}},
            # 2) reference exacte tapee telle quelle (ex. 45/2026/ABC) : en premier
            {"term": {"reference.exacte": {"value": texte.strip().lower(), "boost": 20}}},
        ]
        if tolerance:
            # 3) une faute de frappe par mot ; les 2 premieres lettres doivent etre justes
            #    (sinon "route" trouverait "tout" : une seule lettre de difference)
            clauses.append({"multi_match": {"query": texte, "fields": champs, "type": "best_fields",
                                            "fuzziness": "AUTO", "prefix_length": 2,
                                            "operator": "and"}})
        recherche = {"bool": {"should": clauses, "minimum_should_match": 1}}
        ordre = ["_score", {"premiere_vue": "desc"}]
    else:
        recherche = {"match_all": {}}
        ordre = [{"premiere_vue": "desc"}]
    if cles_documents and texte.strip():
        recherche = {"bool": {"should": [
            recherche,
            {"constant_score": {"filter": {"terms": {"cle": list(cles_documents)}}, "boost": 0.5}},
        ], "minimum_should_match": 1}}
    if tri == "recent":
        ordre = [{"premiere_vue": "desc"}]
    elif tri == "limite":
        ordre = [{"date_limite": {"order": "asc", "missing": "_last"}}, {"premiere_vue": "desc"}]

    return {
        "size": taille,
        "from": debut,
        "query": {"bool": {"must": [recherche], "filter": filtres}},
        "sort": ordre,
        "track_total_hits": True,
        "highlight": {"pre_tags": [balises[0]], "post_tags": [balises[1]],
                      "fields": {"objet": {"number_of_fragments": 0},
                                 "objet.arabe": {"number_of_fragments": 0}}},
        "aggs": {"par_type": {"terms": {"field": "type", "size": 10}}},
    } | ({"post_filter": filtre_types} if filtre_types and comptes_toutes_categories else {})
    # post_filter : les categories cochees filtrent les resultats, mais les comptes par
    # categorie restent calcules sur toutes (utile pour les cases a cocher de la page web)


def chercher_avec_repli(client, index: str, **parametres):
    """Recherche exacte d'abord ; si elle ne trouve rien, recommence en tolerant les fautes
    de frappe. Retourne (reponse, approchant) : approchant=True si on a du tolerer des fautes."""
    reponse = client.search(index=index, body=construire_requete(**parametres))
    texte = parametres.get("texte", "")
    if reponse["hits"]["total"]["value"] == 0 and texte.strip() and not avec_syntaxe(texte):
        return client.search(index=index, body=construire_requete(**parametres, tolerance=True)), True
    return reponse, False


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
        surligne = h.get("highlight", {})
        objet = (surligne.get("objet") or surligne.get("objet.arabe") or [a.get("objet") or ""])[0]
        print(f"{i:>2}. [{a['type']}] {a.get('reference') or '-'}   detectee le {date_courte(a.get('premiere_vue'))}")
        print(f"    {objet[:300]}")
        print(f"    Acheteur : {a.get('acheteur') or '-'}")
        infos = []
        if a.get("procedure"):
            infos.append(f"Procedure : {a['procedure']}")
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
    parser.add_argument("--reference", help='reference (ou un morceau), ex. "45/2026"')
    parser.add_argument("--lieu", help='lieu d\'execution, ex. "Casablanca"')
    parser.add_argument("--procedure", help='procedure, ex. "ouvert", "restreint", "negocie"')
    parser.add_argument("--estimation-min", type=float, help="estimation TTC minimum (DH)")
    parser.add_argument("--estimation-max", type=float, help="estimation TTC maximum (DH)")
    parser.add_argument("--limite-apres", help="date limite a partir du AAAA-MM-JJ")
    parser.add_argument("--limite-avant", help="date limite jusqu'au AAAA-MM-JJ")
    parser.add_argument("--ouvertes", action="store_true",
                        help="seulement les annonces dont la date limite n'est pas passee")
    parser.add_argument("--nombre", type=int, default=10, help="nombre de resultats affiches")
    parser.add_argument("--objet", action="store_true", help="chercher seulement dans l'objet")
    args = parser.parse_args()
    # affichage sans plantage quand la sortie passe dans | Select-String (cp1252 sous Windows)
    sys.stdout.reconfigure(errors="replace")

    reponse, approchant = chercher_avec_repli(
        connecter(), INDEX, texte=args.texte, types=args.type, depuis=args.depuis, jusqu=args.jusqu,
        acheteur=args.acheteur, avec_dce=args.avec_dce, taille=args.nombre, reference=args.reference,
        lieu=args.lieu, procedure=args.procedure, estimation_min=args.estimation_min,
        estimation_max=args.estimation_max, limite_apres=args.limite_apres,
        limite_avant=args.limite_avant, ouvertes=args.ouvertes, objet_seulement=args.objet)
    if approchant:
        print("\nAucun resultat exact : resultats approchants (une faute de frappe toleree par mot).")
    afficher(reponse)


if __name__ == "__main__":
    main()