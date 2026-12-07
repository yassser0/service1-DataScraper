"""Service 1 - nettoyage : nettoyer les annonces et leur donner une cle unique."""
import hashlib
import json
import re
import unicodedata
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

MOIS = {"jan": 1, "fev": 2, "feb": 2, "mar": 3, "avr": 4, "apr": 4, "mai": 5,
        "may": 5, "juin": 6, "jun": 6, "juil": 7, "jul": 7, "aou": 8, "aug": 8,
        "sep": 9, "oct": 10, "nov": 11, "dec": 12}


def en_montant(texte: str):
    """'360 000,00' -> '360000.00' ; None si vide ou illisible."""
    t = re.sub(r"[^\d,.]", "", texte or "")
    if "," in t:  # la virgule est la decimale, les points separent les milliers
        t = t.replace(".", "").replace(",", ".")
    try:
        return str(Decimal(t))
    except InvalidOperation:
        return None


def en_date(texte: str):
    """'Jeu 14 Jan 2027 10:00' -> '2027-01-14T10:00:00' (heure du Maroc)."""
    sans_accent = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode()
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\.?\s+(\d{4})(?:\s+(\d{1,2}):(\d{2}))?", sans_accent)
    if not m:
        return None
    jour, mois_texte, annee, heure, minute = m.groups()
    mois = next((n for nom, n in MOIS.items() if mois_texte.lower().startswith(nom)), None)
    if mois is None:
        return None
    try:
        return datetime(int(annee), mois, int(jour),
                        int(heure or 0), int(minute or 0)).isoformat()
    except ValueError:
        return None


def condenser(valeurs: list) -> str:
    return hashlib.sha256(json.dumps(valeurs, ensure_ascii=False).encode()).hexdigest()


def cle_unique(a: dict) -> str:
    """Identifie une annonce : sert a eviter les doublons."""
    parties = [a["type"], a["org_acronyme"], a["ref_consultation"]]
    if a["type"] != "AO":  # une consultation peut avoir plusieurs PV, rapports...
        parties += [a["detail"], a["date_portail"]]
    return condenser(parties)


def empreinte(a: dict) -> str:
    """Change si le contenu change : sert a detecter les modifications."""
    champs = ("reference", "procedure_code", "objet", "detail", "acheteur",
              "lieu_execution", "estimation", "date_portail")
    return condenser([a[c] for c in champs])


def nettoyer(a: dict) -> dict:
    propre = {cle: (valeur.strip() or None) for cle, valeur in a.items()}
    propre["estimation"] = en_montant(a["estimation"])
    # Seuls les AO affichent une vraie date limite de remise des plis
    propre["date_limite"] = en_date(a["date_portail"]) if a["type"] == "AO" else None
    propre["cle"] = cle_unique(a)
    propre["empreinte"] = empreinte(a)
    return propre


def main():
    fichiers = sorted(Path("outputs").glob("liste_*.json"))
    if not fichiers:
        print("Aucun fichier outputs/liste_*.json : lancez d'abord pagination.py.")
    for source in fichiers:
        brutes = json.loads(source.read_text(encoding="utf-8"))
        propres = {p["cle"]: p for p in map(nettoyer, brutes)}
        sortie = source.with_name(source.name.replace("liste_", "propre_"))
        sortie.write_text(json.dumps(list(propres.values()), ensure_ascii=False, indent=2),
                          encoding="utf-8")

        montants = sum(bool(p["estimation"]) for p in propres.values())
        dates = sum(bool(p["date_limite"]) for p in propres.values())
        rates = [a["estimation"] for a in brutes
                 if a["estimation"] and en_montant(a["estimation"]) is None]
        rates += [a["date_portail"] for a in brutes
                  if a["type"] == "AO" and a["date_portail"] and not en_date(a["date_portail"])]
        print(f"\n{source.name} -> {sortie.name}")
        print(f"   annonces : {len(brutes)} lues, {len(propres)} uniques")
        print(f"   estimations : {montants} | dates limites : {dates}")
        print(f"   valeurs non converties : {rates[:5] or 'aucune'}")


if __name__ == "__main__":
    main()
    