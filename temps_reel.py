"""Collecte quasi temps reel : un cycle toutes les N minutes, sans chevauchement.

Chaque cycle : 5 categories en parallele -> MongoDB -> Excel des NOUVELLES annonces.
Arret propre : Ctrl+C.
"""
import argparse
import io
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo
from openpyxl import Workbook

from collecte import collecter
from controle import classer
from etape2_recherche import TYPES
from etape8_mongo import connecter, enregistrer
from etape9_export_excel import ajouter_feuille

PAUSE_MAX = 30 * 60  # en cas de blocage, on espace les cycles jusqu'a 30 min
log = logging.getLogger("temps_reel")
MAROC = ZoneInfo("Africa/Casablanca")
def configurer_journal():
    Path("outputs").mkdir(exist_ok=True)
    format_ = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    fichier = TimedRotatingFileHandler("outputs/journal_temps_reel.log", when="midnight",
                                       backupCount=30, encoding="utf-8")
    fichier.setFormatter(format_)
    fichier.setLevel(logging.DEBUG)  # le fichier garde aussi le detail des pages
    console = logging.StreamHandler()
    console.setFormatter(format_)
    console.setLevel(logging.INFO)
    log.addHandler(fichier)
    log.addHandler(console)
    log.setLevel(logging.DEBUG)


def exporter_nouveautes(db, debut_cycle: datetime, horodatage: str) -> dict:
    """Un seul Excel par categorie et par jour : nouveautes_AO_2026-12-01.xlsx.

    Il est reecrit a chaque cycle qui trouve du nouveau et contient toutes les
    annonces detectees depuis minuit (les plus recentes en haut).
    """
    maintenant = datetime.now(MAROC)
    minuit = maintenant.replace(hour=0, minute=0, second=0, microsecond=0)
    compte = {}
    for t in TYPES:
        nouvelles = db.annonces.count_documents({"type": t, "premiere_vue": {"$gte": debut_cycle}})
        if not nouvelles:
            continue
        compte[t] = nouvelles
        du_jour = list(db.annonces.find({"type": t, "premiere_vue": {"$gte": minuit}}, {"_id": 0})
                       .sort("premiere_vue", -1))
        classeur = Workbook()
        classeur.remove(classeur.active)
        ajouter_feuille(classeur, t, du_jour)
        dossier = Path("outputs") / t
        dossier.mkdir(parents=True, exist_ok=True)
        sortie = dossier / f"nouveautes_{t}_{maintenant:%Y-%m-%d}.xlsx"
        try:
            classeur.save(sortie)
            log.info(f"   {t} : {nouvelles} nouvelle(s), {len(du_jour)} depuis minuit -> {sortie}")
        except PermissionError:  # fichier ouvert dans Excel : on reessaiera au prochain cycle
            log.warning(f"   {t} : {sortie} est ouvert dans Excel, mis a jour au prochain cycle")
    return compte

def cycle(db, taches: list, workers: int) -> tuple[dict, bool]:
    """Collecte toutes les taches (categorie, jour, pages). Retourne (nouvelles, bloque)."""
    debut_cycle = datetime.now(timezone.utc)
    horodatage = f"{datetime.now():%Y-%m-%d_%Hh%M}"
    bloque = False

    detail = io.StringIO()  # les lignes "page x/y" vont dans le fichier journal seulement
    with redirect_stdout(detail), ThreadPoolExecutor(max_workers=workers) as pool:
        futurs = {pool.submit(collecter, t, jour, pages): (t, jour) for t, jour, pages in taches}
    log.debug(detail.getvalue().rstrip())

    for futur, (t, jour) in futurs.items():
        annonces, total, attendues, erreur = futur.result()
        etat = classer(erreur)
        if annonces:
            stats = enregistrer(db, annonces, t)
        else:
            stats = {"nouvelles": 0}
        if etat == "OK" and attendues is not None and len(annonces) < attendues:
            etat = f"MANQUANTES ({attendues - len(annonces)})"
        niveau = logging.DEBUG if etat == "OK" else logging.WARNING
        log.log(niveau, f"   {t} ({jour}) : {len(annonces)} lues, "
                        f"{stats['nouvelles']} nouvelles, etat {etat}"
                        + (f" - {erreur!r}" if erreur else ""))
        bloque = bloque or etat.startswith("BLOQUE")

    return exporter_nouveautes(db, debut_cycle, horodatage), bloque


def main():
    ap = argparse.ArgumentParser(description="Collecte quasi temps reel")
    ap.add_argument("--intervalle", type=float, default=2, help="minutes entre deux cycles")
    ap.add_argument("--pages", type=int, default=2, help="pages lues pour PV, RD, DR, RA")
    ap.add_argument("--workers", type=int, default=4, help="1 a 5")
    ap.add_argument("--cycles", type=int, default=0, help="nombre de cycles (0 = sans fin)")
    args = ap.parse_args()

    configurer_journal()
    intervalle = args.intervalle * 60
    pause = intervalle
    jour_precedent = None
    db = None  # connexion MongoDB ouverte une fois, reutilisee a chaque cycle
    numero = 0
    log.info(f"Demarrage : un cycle toutes les {args.intervalle:g} min, "
             f"{args.workers} workers, {args.pages} pages pour PV/RD/DR/RA. Ctrl+C pour arreter.")
    try:
        while True:
            numero += 1
            debut = time.monotonic()
            aujourdhui = date.today()
            jour = aujourdhui.strftime("%d/%m/%Y")
            taches = [(t, jour, 0 if t == "AO" else args.pages) for t in TYPES]
            # Passage de minuit : on relit une derniere fois les AO de la veille
            if jour_precedent is not None and jour_precedent != aujourdhui:
                veille = (aujourdhui - timedelta(days=1)).strftime("%d/%m/%Y")
                taches.append(("AO", veille, 0))
                log.info(f"Nouveau jour : relecture des AO du {veille}")

            try:
                if db is None:
                    db = connecter()
                nouvelles, bloque = cycle(db, taches, args.workers)
                jour_precedent = aujourdhui  # seulement si le cycle a abouti
                total = sum(nouvelles.values())
                resume = ", ".join(f"{t} {n}" for t, n in nouvelles.items()) or "aucune"
                log.info(f"Cycle {numero} : {total} nouvelle(s) ({resume}) "
                         f"en {time.monotonic() - debut:.0f} s")
            except Exception as e:  # ex. MongoDB arrete : on reessaie au cycle suivant
                bloque = False
                db = None  # on se reconnectera au cycle suivant
                if jour_precedent is None:
                    jour_precedent = aujourdhui
                log.error(f"Cycle {numero} en echec : {e!r}")

            if bloque:  # le portail refuse : on ralentit
                pause = min(pause * 2, PAUSE_MAX)
                log.warning(f"Portail bloquant : prochain cycle dans {pause / 60:.0f} min")
            else:
                pause = intervalle

            if args.cycles and numero >= args.cycles:
                break
            # Attendre la fin de l'intervalle (jamais de chevauchement)
            time.sleep(max(0, pause - (time.monotonic() - debut)))
    except KeyboardInterrupt:
        log.info("Arret demande (Ctrl+C).")
    log.info(f"Fin apres {numero} cycle(s).")


if __name__ == "__main__":
    main()