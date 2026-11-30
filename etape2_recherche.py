"""Etape 2 : obtenir la premiere page de resultats de chaque type."""
import re
import sys
import time
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from etape1_session import creer_session, requete

OUTPUT_DIR = Path("outputs")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

BASE = ("https://www.marchespublics.gov.ma/index.php"
        "?page=entreprise.EntrepriseAdvancedSearch")
TYPES = {
    "AO": BASE + "&searchAnnCons",            # annonces de consultation
    "PV": BASE + "&AvisExtraitPV",            # extraits de PV
    "RD": BASE + "&AvisAttribution",          # resultats definitifs
    "DR": BASE + "&AvisdecisionResiliation",  # decisions de resiliation
    "RA": BASE + "&AvisRapportAchevement",    # rapports d'achevement
}
P = "ctl0$CONTENU_PAGE$AdvancedSearch$"


def lire_formulaire(html: str, url: str):
    """Reprend les champs de la page comme le navigateur -> (adresse, champs)."""
    soup = BeautifulSoup(html, "html.parser")
    etat = soup.find("input", {"name": "PRADO_PAGESTATE"})
    if etat is None:
        raise RuntimeError("PRADO_PAGESTATE introuvable")
    form = etat.find_parent("form")
    data = {}
    for champ in form.find_all(["input", "select", "textarea"]):
        nom = champ.get("name")
        if not nom or champ.has_attr("disabled"):
            continue
        if champ.name == "select":
            option = champ.find("option", selected=True) or champ.find("option")
            if option:
                data[nom] = option.get("value", "")
        elif champ.name == "textarea":
            data[nom] = champ.get_text().strip()  # vide = vraiment vide
        else:
            genre = champ.get("type", "text").lower()
            if genre in ("submit", "button", "image", "file", "reset"):
                continue
            if genre in ("radio", "checkbox") and not champ.has_attr("checked"):
                continue
            data[nom] = champ.get("value", "")
    return urljoin(url, form.get("action") or url), data


def rechercher(session, type_annonce: str, jour: str) -> str:
    """Retourne le HTML de la page 1 des resultats.

    PV, RD, DR, RA : l'adresse affiche directement la liste (pas de filtre date).
    AO : l'adresse affiche un formulaire, qu'on envoie avec la date.
    """
    url = TYPES[type_annonce]
    html = requete(session, "GET", url).text
    if type_annonce != "AO":
        return html

    action, data = lire_formulaire(html, url)
    debut = P + "dateMiseEnLigneCalculeStart"
    fin = P + "dateMiseEnLigneCalculeEnd"
    if debut not in data or fin not in data:
        raise RuntimeError("champs 'date de mise en ligne' absents")
    # La page AO pre-remplit la date limite de remise des plis : on la vide
    for nom in (P + "dateMiseEnLigneStart", P + "dateMiseEnLigneEnd"):
        if nom in data:
            data[nom] = ""
    data[debut] = data[fin] = jour

    bouton = P + "lancerRecherche"
    data[bouton] = "Lancer la recherche"
    data["PRADO_POSTBACK_TARGET"] = bouton
    time.sleep(1)
    return requete(session, "POST", action, data=data, headers={"Referer": url}).text


def resumer(html: str):
    """Retourne (total annonce par le portail, references de la page)."""
    soup = BeautifulSoup(html, "html.parser")
    total = None
    compteur = soup.find(id=re.compile(r"nombreElement$"))
    if compteur:
        chiffres = re.sub(r"\D", "", compteur.get_text())
        total = int(chiffres) if chiffres else None
    refs = [s.get_text(strip=True) for s in soup.select('span[id$="_referencem"]')]
    return total, refs


def main():
    types = [sys.argv[1].upper()] if len(sys.argv) > 1 else list(TYPES)
    jour = sys.argv[2] if len(sys.argv) > 2 else date.today().strftime("%d/%m/%Y")
    for t in types:
        titre = f"AO - mise en ligne le {jour}" if t == "AO" else f"{t} - liste complete"
        print(f"\n{titre}")
        try:
            html = rechercher(creer_session(), t, jour)  # une session par type
        except Exception as e:  # un type en echec n'arrete pas les autres
            print(f"  ECHEC : {e!r}")
            continue
        fichier = OUTPUT_DIR / f"resultats_{t}.html"
        fichier.write_text(html, encoding="utf-8")
        total, refs = resumer(html)
        print(f"  Total annonce par le portail : {total}")
        print(f"  References reconnues page 1  : {len(refs)} {refs[:3]}")
        print(f"  Page enregistree             : {fichier}")
        time.sleep(1)


if __name__ == "__main__":
    main()