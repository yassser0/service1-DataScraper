
"""Service 1 - lecture des resultats : lire les annonces d'une page de resultats (sans reseau)."""
import json
import re
from pathlib import Path
from urllib.parse import unquote

from bs4 import BeautifulSoup

# Dossiers de stockage
OUTPUT_DIR = Path("outputs")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

DETAIL = ("https://www.marchespublics.gov.ma/index.php"
          "?page=entreprise.EntrepriseDetailsConsultation"
          "&refConsultation={ref}&orgAcronyme={org}")


def texte(bloc, selecteur: str, libelle: str = "") -> str:
    """Texte propre d'un element, sans son libelle."""
    element = bloc.select_one(selecteur)
    if element is None:
        return ""
    valeur = " ".join(element.get_text(" ").split())
    if libelle:
        valeur = re.sub(rf"^{libelle}\s*:?\s*", "", valeur)
    return valeur


def lire_annonce(bloc, type_annonce: str) -> dict:
    brut = unquote(str(bloc)).replace("&amp;", "&")
    ref = re.search(r"refConsultation=(\d+)", brut)
    org = re.search(r"orgAcronyme=(\w+)", brut)

    if not ref or not org:
        raise ValueError("identifiant de consultation introuvable")

    procedure = bloc.select_one(".verticalText span")
    gauche = texte(bloc, ".leftColumn")

    date = re.search(
        r"(?:Lun|Mar|Mer|Jeu|Ven|Sam|Dim)\w*\s+\d{1,2}\s+\S+\s+\d{4}",
        gauche
    )
    heure = re.search(r"\b\d{1,2}:\d{2}\b", gauche)

    return {
        "type": type_annonce,
        "ref_consultation": ref.group(1),
        "org_acronyme": org.group(1),
        "reference": texte(bloc, '[id$="_referencem"]'),
        "procedure_code": texte(bloc, ".verticalText span"),
        "procedure": procedure.get("title", "") if procedure else "",
        "objet": texte(bloc, ".p-objet", "Objet"),
        "detail": texte(bloc, '[id$="_infosObjet"]'),
        "acheteur": texte(bloc, ".a-card", "Acheteur public"),
        "lieu_execution": texte(bloc, '[id$="_infosLieuExecution"]'),
        "estimation": texte(bloc, '[id$="_estimationLabel"]'),
        "date_portail": (
            f"{date.group(0) if date else ''} "
            f"{heure.group(0) if heure else ''}"
        ).strip(),
        "lien": DETAIL.format(ref=ref.group(1), org=org.group(1)),
    }


def lire_page(html: str, type_annonce: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    annonces = []

    for span in soup.select('span[id$="_referencem"]'):
        bloc = span.find_parent(class_="tender_item")

        if bloc is None:
            raise ValueError(
                "cadre de l'annonce introuvable : la page a change"
            )

        annonces.append(lire_annonce(bloc, type_annonce))

    return annonces


def main():
    for t in ("AO", "PV", "RD", "DR", "RA"):

        # Lire le HTML depuis outputs/
        source = OUTPUT_DIR / f"resultats_{t}.html"

        if not source.exists():
            print(f"\n{t} : {source} absent (lancez d'abord recherche.py)")
            continue

        try:
            html = source.read_text(encoding="utf-8")
            annonces = lire_page(html, t)

        except (ValueError, OSError) as e:
            print(f"\n{t} : ECHEC - {e}")
            continue

        # Enregistrer le JSON dans outputs/
        sortie = OUTPUT_DIR / f"annonces_{t}.json"

        sortie.write_text(
            json.dumps(annonces, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )

        print(f"\n{t} : {len(annonces)} annonces -> {sortie}")

        if annonces:
            for cle, valeur in annonces[0].items():
                print(f"   {cle:17}: {str(valeur)[:90]}")

            vides = {
                c: n
                for c in annonces[0]
                if (n := sum(not a[c] for a in annonces))
            }

            print("   champs vides     :", vides or "aucun")


if __name__ == "__main__":
    main()
