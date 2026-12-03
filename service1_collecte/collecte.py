"""Collecte complete des 5 categories : portail -> nettoyage -> MongoDB -> Excel."""
import argparse
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook

from commun.controle import classer
from commun.etape1_session import creer_session
from service1_collecte.etape2_recherche import TYPES
from service1_collecte.etape4_pagination import parcourir
from service1_collecte.etape5_nettoyage import nettoyer
from commun.etape8_mongo import connecter, enregistrer
from service1_collecte.etape9_export_excel import ajouter_feuille


def collecter(type_annonce: str, jour: str, max_pages: int, toutes_connues=None):
    """Lit les pages du portail. Retourne (annonces, total portail, attendues, erreur).

    toutes_connues (mode rattrapage) : fonction qui recoit les cles d'une page et dit si
    elles sont toutes deja en base. On lit alors jusqu'a max_pages, mais on s'arrete des
    qu'une page ne contient que des annonces deja connues : on a rejoint le point d'arret.
    """
    annonces, total, attendues = {}, None, None
    try:
        for numero, etat, lignes in parcourir(creer_session(), type_annonce, jour, max_pages):
            total = etat["total"]
            # AO : on lit tout. Autres : seulement max_pages pages de 50.
            attendues = total if not max_pages else min(total or 0, max_pages * 50)
            cles_page = []
            for brute in lignes:
                propre = nettoyer(brute)
                annonces[propre["cle"]] = propre  # sans doublon
                cles_page.append(propre["cle"])
            print(f"   [{type_annonce}] page {numero}/{etat['pages']} : {len(annonces)} annonces "
                  f"(total portail : {total})")
            if toutes_connues and cles_page and toutes_connues(cles_page):
                attendues = min(total or 0, numero * 50)  # arret volontaire, pas des manquantes
                print(f"   [{type_annonce}] rattrapage termine a la page {numero} "
                      f"(annonces deja connues)")
                break
        return list(annonces.values()), total, attendues, None
    except Exception as e:  # on garde ce qui a deja ete lu
        return list(annonces.values()), total, attendues, e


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
    ap.add_argument("--workers", type=int, default=4,
                    help="categories collectees en parallele (1 a 5, defaut 4)")
    args = ap.parse_args()
    categories = [c.strip().upper() for c in args.categories.split(",") if c.strip()]
    inconnues = set(categories) - set(TYPES)
    if inconnues:
        ap.error(f"categories inconnues : {sorted(inconnues)}")
    if not 1 <= args.workers <= 5:
        ap.error("--workers doit etre entre 1 et 5")

    debut = time.perf_counter()
    db = connecter()  # verifie MongoDB AVANT de lancer le scraping
    horodatage = f"{datetime.now():%Y-%m-%d_%Hh%M}"
    bilan = []

    def tache(t):
        t0 = time.perf_counter()
        resultat = collecter(t, args.jour, 0 if t == "AO" else args.pages)
        return (t, *resultat, time.perf_counter() - t0)

    print(f"Collecte de {', '.join(categories)} avec {args.workers} worker(s)")
    # Chaque worker a sa propre session : les categories avancent en parallele.
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futurs = []
        for i, t in enumerate(categories):
            if 0 < i < args.workers:
                time.sleep(1)  # demarrages decales : pas de rafale au debut
            futurs.append(pool.submit(tache, t))
        # MongoDB et Excel dans le fil principal, des qu'une categorie est finie
        for futur in as_completed(futurs):
            t, annonces, total, attendues, erreur, duree = futur.result()
            stats = {"nouvelles": 0, "modifiees": 0, "inchangees": 0}
            print(f"\n=== {t} termine ({len(annonces)} annonces, {duree:.0f} s) ===")
            if annonces:
                stats = enregistrer(db, annonces, t)
                fichier = exporter(db, t, [a["cle"] for a in annonces], horodatage)
                print(f"   MongoDB : {stats}")
                print(f"   Excel   : {fichier}")
            if erreur:
                print(f"   ARRET : {erreur!r}")
            etat = classer(erreur)
            if etat == "OK" and attendues is not None and len(annonces) < attendues:
                etat = f"MANQUANTES ({attendues - len(annonces)})"
            bilan.append((t, len(annonces), attendues, stats, duree, etat))
    bilan.sort(key=lambda ligne: categories.index(ligne[0]))

    print("\n=========== BILAN ===========")
    print(f"{'Cat.':5}{'lues':>7}{'attendues':>11}{'nouv.':>7}{'modif.':>8}{'inch.':>7}"
          f"{'durée':>8}  état")
    for t, n, attendues, s, duree, etat in bilan:
        attendu = "?" if attendues is None else attendues
        print(f"{t:5}{n:>7}{attendu:>11}{s['nouvelles']:>7}{s['modifiees']:>8}"
              f"{s['inchangees']:>7}{duree:>7.0f}s  {etat}")
    if any(ligne[5].startswith("BLOQUE") for ligne in bilan):
        print("\n!! Le portail refuse des requetes : reduisez --workers et attendez avant de relancer.")
    print(f"Durée totale : {time.perf_counter() - debut:.0f} s")
    print(f"Total en base : {db.annonces.count_documents({})} annonces")


if __name__ == "__main__":
    main()