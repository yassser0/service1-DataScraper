"""Diagnostic : que renvoie le portail pour chaque page ?"""
import re
from pathlib import Path

from bs4 import BeautifulSoup

from commun.etape1_session import creer_session, requete
from service1_collecte.etape2_recherche import TYPES

for t, url in TYPES.items():
    session = creer_session()  # session neuve pour chaque type
    r = requete(session, "GET", url)
    Path(f"page_{t}.html").write_text(r.text, encoding="utf-8")
    soup = BeautifulSoup(r.text, "html.parser")

    print(f"\n=== {t} ===")
    print("Adresse finale :", r.url)
    print("Titre          :", soup.title.get_text(strip=True) if soup.title else None)
    print("Taille         :", len(r.text))
    liste = soup.find("select", {"name": re.compile("annonceType$")})
    if liste is None:
        print("Liste annonceType : absente")
    else:
        choisies = [o.get("value") for o in liste.find_all("option") if o.has_attr("selected")]
        print("Liste annonceType : verrouillee =", liste.has_attr("disabled"),
              "| selection =", choisies)
    champs = soup.find_all("input", {"name": re.compile(r"\$date[^$]*$", re.I)})
    print("Champs date    :", [c["name"].split("$")[-1] for c in champs])