"""Service 3 - connexion a OpenSearch et definition de l'index des annonces.

L'adresse d'OpenSearch se regle dans le .env (facultatif) :
    OPENSEARCH_URL=http://localhost:9200
"""
import os

from opensearchpy import OpenSearch

import commun.mongo  # noqa: F401  (charge le .env)

INDEX = "annonces"
URL = os.getenv("OPENSEARCH_URL", "http://localhost:9200")

# Analyseur "francais" : l'appel -> appel, lycees -> lycee, Lycée -> lycee, "de/la/les" ignores.
# asciifolding enleve les accents : "lycee" (tape sans accent) trouve "Lycée".
REGLAGES = {
    "settings": {
        "index": {"number_of_shards": 1, "number_of_replicas": 0},
        "analysis": {
            "filter": {
                "fr_elision": {"type": "elision", "articles_case": True,
                               "articles": ["l", "m", "t", "qu", "n", "s", "j", "d", "c",
                                            "jusqu", "quoiqu", "lorsqu", "puisqu"]},
                "fr_mots_vides": {"type": "stop", "stopwords": "_french_"},
                "fr_racine": {"type": "stemmer", "language": "light_french"},
            },
            "analyzer": {
                "francais": {"type": "custom", "tokenizer": "standard",
                             "filter": ["fr_elision", "lowercase", "fr_mots_vides",
                                        "asciifolding", "fr_racine"]},
                "sans_accent": {"type": "custom", "tokenizer": "standard",
                                "filter": ["lowercase", "asciifolding"]},
            },
            "normalizer": {
                "minuscule": {"type": "custom", "filter": ["lowercase", "asciifolding"]},
            },
        },
    },
    "mappings": {
        "dynamic": "strict",  # refuse un champ inconnu : evite les erreurs silencieuses
        "properties": {
            "cle": {"type": "keyword"},
            "type": {"type": "keyword"},
            "reference": {"type": "text", "analyzer": "sans_accent",
                          "fields": {"exacte": {"type": "keyword", "normalizer": "minuscule"}}},
            "objet": {"type": "text", "analyzer": "francais"},
            "detail": {"type": "text", "analyzer": "francais"},
            "acheteur": {"type": "text", "analyzer": "francais",
                         "fields": {"liste": {"type": "keyword"}}},
            "lieu_execution": {"type": "text", "analyzer": "francais",
                               "fields": {"liste": {"type": "keyword"}}},
            "procedure": {"type": "text", "analyzer": "sans_accent",
                          "fields": {"liste": {"type": "keyword"}}},
            "procedure_code": {"type": "keyword"},
            "org_acronyme": {"type": "keyword"},
            "ref_consultation": {"type": "keyword"},
            "estimation": {"type": "double"},
            "date_limite": {"type": "date"},
            "date_portail": {"type": "keyword", "index": False},
            "premiere_vue": {"type": "date"},
            "modifiee_le": {"type": "date"},
            "lien": {"type": "keyword", "index": False},
            "nb_documents": {"type": "integer"},
            "a_dce": {"type": "boolean"},
            "noms_documents": {"type": "text", "analyzer": "sans_accent"},
        },
    },
}


def connecter() -> OpenSearch:
    client = OpenSearch(hosts=[URL], http_compress=True, timeout=30)
    try:
        client.info()
    except Exception as erreur:
        raise SystemExit(f"OpenSearch ne repond pas a {URL} : est-il demarre ?\n"
                         f"  docker compose -f service3_recherche/docker-compose.yml up -d\n({erreur})")
    return client


def creer_index(client: OpenSearch, recreer: bool = False):
    """Cree l'index s'il n'existe pas. recreer=True : le supprime d'abord (toutes les donnees)."""
    if recreer and client.indices.exists(index=INDEX):
        client.indices.delete(index=INDEX)
    if not client.indices.exists(index=INDEX):
        client.indices.create(index=INDEX, body=REGLAGES)
        return True
    return False