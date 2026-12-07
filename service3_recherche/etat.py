"""Service 3 - etat du moteur de recherche, lu par la supervision
(surveillance, bilan de sante, tableau de bord).

L'indexeur ecrit outputs/service3_etat.json a chaque passage. La supervision interroge aussi
OpenSearch directement, avec requests : elle n'a pas besoin de la bibliotheque opensearch-py.
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import requests

import commun.mongo  # noqa: F401  (charge le .env)

FICHIER = Path("outputs") / "service3_etat.json"
URL = os.getenv("OPENSEARCH_URL", "http://localhost:9200")
INDEX = "annonces"
SILENCE_MAX_MIN = 10   # l'indexeur passe toutes les 2 min : 10 min sans passage = arrete
RETARD_MAX = 20        # plus de 20 annonces de MongoDB absentes de l'index = probleme


def ecrire(total_index, indexees: int = 0, erreur: str = None):
    """Appele par l'indexeur a chaque passage."""
    FICHIER.parent.mkdir(parents=True, exist_ok=True)
    FICHIER.write_text(json.dumps({
        "dernier_passage": datetime.now(timezone.utc).isoformat(),
        "total_index": total_index, "indexees": indexees, "erreur": erreur,
    }), encoding="utf-8")


def installe() -> bool:
    return FICHIER.exists()


def compter_index():
    """(nombre d'annonces dans l'index, None) ou (None, message d'erreur)."""
    try:
        r = requests.get(f"{URL}/{INDEX}/_count", timeout=5)
        if r.status_code == 404:
            return None, f"index '{INDEX}' absent : python -m service3_recherche.indexer"
        r.raise_for_status()
        return r.json()["count"], None
    except requests.RequestException as e:
        return None, f"OpenSearch ne repond pas ({URL}) : Docker Desktop est-il demarre ?"


def bilan(db) -> dict:
    """Tout ce que la supervision doit savoir du service 3."""
    if not installe():
        return {"installe": False}
    try:
        etat = json.loads(FICHIER.read_text(encoding="utf-8"))
        passage = datetime.fromisoformat(etat["dernier_passage"])
    except (ValueError, KeyError, OSError):
        etat, passage = {}, None
    minutes = (datetime.now(timezone.utc) - passage).total_seconds() / 60 if passage else None
    index, erreur_os = compter_index()
    base = db.annonces.estimated_document_count() if db is not None else None
    return {
        "installe": True,
        "en_marche": minutes is not None and minutes <= SILENCE_MAX_MIN,
        "dernier_passage": passage,
        "minutes": minutes,
        "opensearch_ok": index is not None,
        "erreur_opensearch": erreur_os,
        "erreur_indexation": etat.get("erreur"),
        "index": index,
        "base": base,
        "retard": (base - index) if (base is not None and index is not None) else None,
    }
