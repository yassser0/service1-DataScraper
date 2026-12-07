"""Service 1 - recherche : obtenir la premiere page de resultats de chaque type."""
import re
import sys
import time
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from commun.session import creer_session, requete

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
# Code du "Type d'annonce" attendu dans le formulaire de chaque categorie
CODES = {"AO": "3", "PV": "5", "RD": "4", "DR": "8", "RA": "6"}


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


def cible_lien(html: str, texte: str):
    """Cible PRADO du lien dont le texte est donne (ex. 'Modifier ma recherche')."""
    soup = BeautifulSoup(html, "html.parser")
    for lien in soup.find_all("a", id=True):
        if texte.lower() in " ".join(lien.get_text().split()).lower():
            m = re.search(r"'ID':\"%s\",'EventTarget':\"([^\"]+)\"" % re.escape(lien["id"]), html)
            if m:
                return m.group(1)
    return None


def rechercher(session, type_annonce: str, jour: str, filtrer_date=None) -> str:
    """Retourne le HTML de la page 1 des resultats.

    filtrer_date=True : seulement les annonces mises en ligne le jour donne (jj/mm/aaaa).
    Par defaut : filtre pour AO ; liste complete pour PV, RD, DR, RA.
    """
    if filtrer_date is None:
        filtrer_date = type_annonce == "AO"
    url = TYPES[type_annonce]
    html = requete(session, "GET", url).text
    if not filtrer_date:
        return html

    total_sans_filtre = None
    if type_annonce != "AO":
        # PV, RD, DR, RA : l'adresse affiche la liste ; on clique "Modifier ma recherche"
        total_sans_filtre = resumer(html)[0]
        cible = cible_lien(html, "Modifier ma recherche")
        if cible is None:
            raise RuntimeError("lien 'Modifier ma recherche' introuvable")
        action, data = lire_formulaire(html, url)
        data["PRADO_POSTBACK_TARGET"] = cible
        time.sleep(1)
        html = requete(session, "POST", action, data=data, headers={"Referer": url}).text

    action, data = lire_formulaire(html, url)
    type_choisi = data.get(P + "annonceType")
    if type_choisi is not None and type_choisi != CODES[type_annonce]:
        raise RuntimeError(f"formulaire du type {type_choisi}, attendu {CODES[type_annonce]}")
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
    resultat = requete(session, "POST", action, data=data, headers={"Referer": url}).text
    # Controle : avec le filtre, le total doit etre plus petit que la liste complete
    if total_sans_filtre and resumer(resultat)[0] == total_sans_filtre:
        raise RuntimeError(f"filtre par date ignore par le portail ({total_sans_filtre} resultats)")
    return resultat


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
        fichier = Path(f"resultats_{t}.html")
        fichier.write_text(html, encoding="utf-8")
        total, refs = resumer(html)
        print(f"  Total annonce par le portail : {total}")
        print(f"  References reconnues page 1  : {len(refs)} {refs[:3]}")
        print(f"  Page enregistree             : {fichier}")
        time.sleep(1)


if __name__ == "__main__":
    main()