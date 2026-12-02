"""Service 2 - etape 10 : sauvegarder une page de detail par categorie.

But : voir OU se trouvent les fichiers (avis, PV, rapports...) dans la page de detail,
telle que le script la recoit (pas le navigateur).
Lancement :  python -m service2_documents.etape10_pages_detail
"""
import re
import time
from pathlib import Path

from bs4 import BeautifulSoup

from commun.controle import controler
from commun.etape1_session import creer_session, requete
from commun.etape8_mongo import connecter

CATEGORIES = ["AO", "PV", "RD", "DR", "RA"]
DOSSIER = Path("outputs") / "details"
# Mots qui indiquent souvent un lien vers un fichier
INDICES = re.compile(r"download|telecharg|t[ée]l[ée]charg|\.pdf|\.zip|\.docx?|fichier|avis|dce",
                     re.IGNORECASE)


def main():
    DOSSIER.mkdir(parents=True, exist_ok=True)
    db = connecter()
    session = creer_session()

    for t in CATEGORIES:
        annonce = db.annonces.find_one({"type": t}, sort=[("premiere_vue", -1)])
        if not annonce:
            print(f"{t} : aucune annonce en base")
            continue

        html = requete(session, "GET", annonce["lien"]).text
        controler(html, f"detail_{t}")  # s'arrete si le portail bloque
        fichier = DOSSIER / f"detail_{t}.html"
        fichier.write_text(html, encoding="utf-8")

        # Liens et boutons qui ressemblent a des fichiers
        soup = BeautifulSoup(html, "html.parser")
        candidats = []
        for balise in soup.find_all(["a", "input", "button"]):
            texte = " ".join(balise.get_text(" ", strip=True).split())[:60]
            cible = balise.get("href") or balise.get("onclick") or balise.get("name") or ""
            if INDICES.search(texte + " " + cible):
                candidats.append((texte or balise.get("value", ""), cible[:120]))

        print(f"\n{t} - {annonce['reference']} -> {fichier} ({len(html)} caracteres)")
        for texte, cible in candidats[:15]:
            print(f"   [{texte}]  {cible}")
        if not candidats:
            print("   aucun lien de fichier repere")
        time.sleep(3)  # une page toutes les 3 s : on reste poli avec le portail


if __name__ == "__main__":
    main()