"""Commun - session HTTP : ouvrir la page de recherche et recuperer le PRADO_PAGESTATE."""
import time

import requests
from bs4 import BeautifulSoup

URL = ("https://www.marchespublics.gov.ma/index.php"
       "?page=entreprise.EntrepriseAdvancedSearch&searchAnnCons")

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "fr-FR,fr;q=0.5",
    "Origin": "https://www.marchespublics.gov.ma",
    "Referer": URL,
}


def creer_session() -> requests.Session:
    """Une session garde les cookies d'une requete a l'autre."""
    session = requests.Session()
    session.headers.update(HEADERS)
    return session


def requete(session, methode: str, url: str, essais: int = 3, **kw):
    """Requete avec reprises sur coupure reseau ou erreur serveur (5xx)."""
    for essai in range(1, essais + 1):
        try:
            r = session.request(methode, url, timeout=60, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            code = getattr(e.response, "status_code", None)
            refus = code is not None and code < 500  # 403, 404, 429...
            if refus or essai == essais:
                raise
            print(f"   ! erreur reseau (essai {essai}/{essais}) : {e}")
            time.sleep(5 * essai)


def ouvrir_recherche(session) -> str:
    """GET de la page de recherche -> valeur du PRADO_PAGESTATE."""
    html = requete(session, "GET", URL).text
    champ = BeautifulSoup(html, "html.parser").find("input", {"name": "PRADO_PAGESTATE"})
    if champ is None:
        raise RuntimeError("PRADO_PAGESTATE introuvable dans la page")
    return champ["value"]


if __name__ == "__main__":
    s = creer_session()
    pagestate = ouvrir_recherche(s)
    print("GET OK")
    print("Cookies :", list(s.cookies.get_dict()))
    print("Longueur du pagestate :", len(pagestate))