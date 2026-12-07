"""Service 1 - pagination : 50 resultats par page et parcours des pages."""
import argparse
import json
import random
import re
import time
from datetime import date
from pathlib import Path

from bs4 import BeautifulSoup

from commun.controle import PageInattendue, controler, sans_resultat
from commun.session import creer_session, requete
from service1_collecte.recherche import TYPES, lire_formulaire, rechercher
from service1_collecte.lecture_resultats import lire_page

R = "ctl0$CONTENU_PAGE$resultSearch$"


def envoyer(session, html: str, url: str, changements: dict) -> str:
    """Renvoie le formulaire de la page de resultats avec une action."""
    action, data = lire_formulaire(html, url)
    data.update(changements)
    time.sleep(random.uniform(0.7, 1.3))  # pause entre deux requetes
    return requete(session, "POST", action, data=data, headers={"Referer": url}).text


def etat_page(html: str) -> dict:
    """Numero de page, nombre de pages et total affiches par le portail."""
    soup = BeautifulSoup(html, "html.parser")

    def nombre(fin_id):
        e = soup.find(id=re.compile(fin_id + "$"))
        if e is None:
            return None
        brut = e.get("value", "") if e.name == "input" else e.get_text()
        chiffres = re.sub(r"\D", "", brut)
        return int(chiffres) if chiffres else None

    return {"page": nombre("numPageTop") or 1,
            "pages": nombre("nombrePageTop") or 1,
            "total": nombre("nombreElement")}


def page_suivante(session, html: str, url: str, cible: int) -> str:
    # Methode 1 : la fleche "suivant"
    suite = envoyer(session, html, url, {"PRADO_POSTBACK_TARGET": R + "PagerTop$ctl2"})
    controler(suite, f"page{cible}")
    if etat_page(suite)["page"] == cible:
        return suite
    # Methode 2 (secours) : saisir le numero de page
    suite = envoyer(session, html, url, {
        R + "numPageTop": str(cible),
        R + "DefaultButtonTop": "",
        "PRADO_POSTBACK_TARGET": R + "DefaultButtonTop",
    })
    if etat_page(suite)["page"] != cible:
        raise PageInattendue(f"impossible d'atteindre la page {cible}")
    return suite


def parcourir(session, type_annonce: str, jour: str, max_pages: int, filtrer_date=None):
    """Produit (numero, etat, annonces) page par page. max_pages=0 : toutes."""
    url = TYPES[type_annonce]
    html = rechercher(session, type_annonce, jour, filtrer_date)
    controler(html, f"{type_annonce}_recherche")
    etat = etat_page(html)
    if etat["total"] is None:
        if sans_resultat(html):  # le portail dit explicitement "aucun resultat"
            yield 1, {"page": 1, "pages": 1, "total": 0}, []
            return
        raise PageInattendue("compteur de resultats absent")

    if etat["total"] > 10:  # passer de 10 a 50 resultats par page
        html = envoyer(session, html, url, {
            R + "listePageSizeTop": "50",
            R + "listePageSizeBottom": "50",
            "PRADO_POSTBACK_TARGET": R + "listePageSizeTop",
        })
        controler(html, f"{type_annonce}_taille_page")
        if len(lire_page(html, type_annonce)) <= 10:
            raise PageInattendue("passage a 50 resultats sans effet")
        etat = etat_page(html)

    numero = 1
    while True:
        yield numero, etat, lire_page(html, type_annonce)
        if numero >= etat["pages"] or numero == max_pages:
            return
        numero += 1
        html = page_suivante(session, html, url, numero)
        controler(html, f"{type_annonce}_page{numero}")
        etat = etat_page(html)


def main():
    ap = argparse.ArgumentParser(description="Parcourir les pages d'une categorie")
    ap.add_argument("type", type=str.upper, choices=list(TYPES))
    ap.add_argument("--pages", type=int, default=2, help="nombre de pages (0 = toutes)")
    ap.add_argument("--jour", default=date.today().strftime("%d/%m/%Y"),
                    help="date de mise en ligne, pour AO seulement")
    args = ap.parse_args()

    debut = time.perf_counter()
    annonces = {}  # le dictionnaire elimine les doublons entre pages
    complet = True
    try:
        for numero, etat, lignes in parcourir(creer_session(), args.type, args.jour, args.pages):
            avant = len(annonces)
            for a in lignes:
                cle = (a["ref_consultation"], a["org_acronyme"], a["detail"], a["date_portail"])
                annonces[cle] = a
            print(f"Page {numero}/{etat['pages']} : {len(lignes)} annonces, "
                  f"{len(annonces) - avant} nouvelles (total portail : {etat['total']})")
    except Exception as e:  # on garde ce qui a deja ete lu
        complet = False
        print(f"ARRET : {e!r}")

    sortie = Path("outputs") / f"liste_{args.type}.json"
    sortie.parent.mkdir(exist_ok=True)
    sortie.write_text(json.dumps(list(annonces.values()), ensure_ascii=False, indent=2),
                      encoding="utf-8")
    etat_final = "termine" if complet else "INCOMPLET"
    print(f"{etat_final} : {len(annonces)} annonces -> {sortie} "
          f"en {time.perf_counter() - debut:.1f} s")


if __name__ == "__main__":
    main()