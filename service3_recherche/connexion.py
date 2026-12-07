"""Service 3 - connexion a OpenSearch et definition de l'index des annonces.

L'adresse d'OpenSearch se regle dans le .env (facultatif) :
    OPENSEARCH_URL=http://localhost:9200
"""
import os
import time

from opensearchpy import OpenSearch

import commun.mongo  # noqa: F401  (charge le .env)

INDEX = "annonces"
URL = os.getenv("OPENSEARCH_URL", "http://localhost:9200")

ARABE = {"arabe": {"type": "text", "analyzer": "arabe"}}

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
                # Arabe : أ/إ/آ -> ا, ة -> ه, ى -> ي, sans voyelles (harakat) ; "المدارس" -> "مدارس"
                "ar_mots_vides": {"type": "stop", "stopwords": "_arabic_"},
                "ar_normalisation": {"type": "arabic_normalization"},
                "ar_racine": {"type": "stemmer", "language": "arabic"},
            },
            "analyzer": {
                "francais": {"type": "custom", "tokenizer": "standard",
                             "filter": ["fr_elision", "lowercase", "fr_mots_vides",
                                        "asciifolding", "fr_racine"]},
                "sans_accent": {"type": "custom", "tokenizer": "standard",
                                "filter": ["lowercase", "asciifolding"]},
                "arabe": {"type": "custom", "tokenizer": "standard",
                          "filter": ["lowercase", "decimal_digit", "ar_mots_vides",
                                     "ar_normalisation", "ar_racine"]},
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
            # Chaque texte est analyse 2 fois : en francais, et en arabe (sous-champ ".arabe")
            "objet": {"type": "text", "analyzer": "francais", "fields": ARABE},
            "detail": {"type": "text", "analyzer": "francais", "fields": ARABE},
            "acheteur": {"type": "text", "analyzer": "francais",
                         "fields": {"liste": {"type": "keyword"}, **ARABE}},
            "lieu_execution": {"type": "text", "analyzer": "francais",
                               "fields": {"liste": {"type": "keyword"}, **ARABE}},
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


def connecter(attente_max: int = 0) -> OpenSearch:
    """Se connecte a OpenSearch. attente_max (secondes) : au demarrage du PC, Docker et
    OpenSearch peuvent mettre quelques minutes a demarrer ; on les attend au lieu de planter."""
    client = OpenSearch(hosts=[URL], http_compress=True, timeout=30)
    fin = time.monotonic() + attente_max
    while True:
        try:
            client.info()
            return client
        except Exception as erreur:
            if time.monotonic() >= fin:
                raise SystemExit(f"OpenSearch ne repond pas a {URL} : est-il demarre ?\n"
                                 f"  docker compose -f service3_recherche/docker-compose.yml up -d\n({erreur})")
            print(f"OpenSearch pas encore pret ({URL}), nouvel essai dans 15 s...")
            time.sleep(15)


def creer_index(client: OpenSearch, recreer: bool = False):
    """Cree l'index s'il n'existe pas. recreer=True : le supprime d'abord (toutes les donnees)."""
    if recreer and client.indices.exists(index=INDEX):
        client.indices.delete(index=INDEX)
    if not client.indices.exists(index=INDEX):
        client.indices.create(index=INDEX, body=REGLAGES)
        return True
    return False
