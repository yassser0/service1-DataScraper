"""Collecte complete des 5 categories : portail -> nettoyage -> MongoDB -> Excel."""
import argparse
import time
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook

from etape1_session import creer_session
from etape2_recherche import TYPES
from etape4_pagination import parcourir
from etape5_nettoyage import nettoyer
from etape8_mongo import connecter, enregistrer
from etape9_export_excel import ajouter_feuille


def collecter(type_annonce: str, jour: str, max_pages: int):
    """Lit les pages du portail. Retourne (annonces nettoyees, erreur ou None)."""
    annonces = {}
    try:
        for numero, etat, lignes in parcourir(creer_session(), type_annonce, jour, max_pages):
            for brute in lignes:
                propre = nettoyer(brute)
                annonces[propre["cle"]] = propre  # sans doublon
            print(f"   page {numero}/{etat['pages']} : {len(annonces)} annonces "
                  f"(total portail : {etat['total']})")
        return list(annonces.values()), None
    except Exception as e:  # on garde ce qui a deja ete lu
        return list(annonces.values()), repr(e)


def exporter(db, type_annonce: str, cles: list, horodatage: str):
    """Excel des annonces de cette collecte, avec leur date de detection."""
    annonces = list(db.annonces.find({"cle": {"$in": cles}}, {"_id": 0})
                    .sort("premiere_vue", -1))
    classeur = Workbook()
    classeur.remove(classeur.active)
    ajouter_feuille(classeur, type_annonce, annonces)
    dossier = Path("outputs") / type_annonce
    dossier.mkdir(parents=True, exist_ok=True)
    sortie = dossier / f"annonces_{type_annonce}_{horodatage}.xlsx"
    classeur.save(sortie)
    return sortie


def main():
    ap = argparse.ArgumentParser(description="Collecte des 5 categories")
    ap.add_argument("--pages", type=int, default=2,
                    help="pages lues pour PV, RD, DR, RA (AO : toutes les pages du jour)")
    ap.add_argument("--jour", default=date.today().strftime("%d/%m/%Y"),
                    help="date de mise en ligne des AO (jj/mm/aaaa)")
    ap.add_argument("--categories", default=",".join(TYPES),
                    help="ex. AO,PV (par defaut : toutes)")
    args = ap.parse_args()
    categories = [c.strip().upper() for c in args.categories.split(",") if c.strip()]
    inconnues = set(categories) - set(TYPES)
    if inconnues:
        ap.error(f"categories inconnues : {sorted(inconnues)}")

    debut = time.perf_counter()
    db = connecter()  # verifie MongoDB AVANT de lancer le scraping
    horodatage = f"{datetime.now():%Y-%m-%d_%Hh%M}"
    bilan = []
    for t in categories:
        print(f"\n=== {t} ===")
        t0 = time.perf_counter()
        annonces, erreur = collecter(t, args.jour, 0 if t == "AO" else args.pages)
        stats = {"nouvelles": 0, "modifiees": 0, "inchangees": 0}
        fichier = "-"
        if annonces:
            stats = enregistrer(db, annonces, t)
            fichier = exporter(db, t, [a["cle"] for a in annonces], horodatage)
            print(f"   MongoDB : {stats}")
            print(f"   Excel   : {fichier}")
        if erreur:
            print(f"   ARRET : {erreur}")
        bilan.append((t, len(annonces), stats, time.perf_counter() - t0, erreur))
        time.sleep(2)  # pause entre deux categories

    print("\n=========== BILAN ===========")
    print(f"{'Cat.':5}{'lues':>7}{'nouv.':>7}{'modif.':>8}{'inch.':>7}{'durée':>8}  état")
    for t, n, s, duree, erreur in bilan:
        etat = "OK" if not erreur else "INCOMPLET"
        print(f"{t:5}{n:>7}{s['nouvelles']:>7}{s['modifiees']:>8}{s['inchangees']:>7}"
              f"{duree:>7.0f}s  {etat}")
    print(f"Durée totale : {time.perf_counter() - debut:.0f} s")
    print(f"Total en base : {db.annonces.count_documents({})} annonces")


if __name__ == "__main__":
    main()