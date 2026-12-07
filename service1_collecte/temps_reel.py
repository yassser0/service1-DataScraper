"""Collecte quasi temps reel : un cycle toutes les N minutes, sans chevauchement.

Chaque cycle : 5 categories en parallele -> MongoDB -> Excel des NOUVELLES annonces.
Apres minuit : Excel complets de la veille (un par categorie), via export_jour.py.
Option --arret 00:05 : s'arrete la nuit (entre l'heure d'arret et 07:00). Le portail etant
indisponible vers minuit, l'export de la veille est fait le matin, au demarrage de 7h30.
Arret propre : Ctrl+C.
"""
import argparse
import os
import io
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import date, datetime, time as heure, timedelta, timezone
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from openpyxl import Workbook

from service1_collecte.collecte import collecter
from commun.controle import classer
from service1_collecte.etape2_recherche import TYPES
from commun.etape8_mongo import connecter, enregistrer
from commun.notification import envoyer, envoyer_excels
from service1_collecte.etape9_export_excel import ajouter_feuille
from service1_collecte.export_jour import exporter_jour

PAUSE_MAX = 30 * 60  # en cas de blocage, on espace les cycles jusqu'a 30 min
PAGES_RATTRAPAGE = 20  # apres une panne : jusqu'a 1 000 annonces relues par categorie
log = logging.getLogger("temps_reel")


class VersJournal(io.TextIOBase):
    """Envoie chaque ligne affichee (ex. "[AO] page 2/6") dans le journal, tout de suite."""

    def write(self, texte):
        for ligne in texte.splitlines():
            if ligne.strip():
                log.debug(ligne.strip())
        return len(texte)


def configurer_journal(details: bool):
    Path("outputs").mkdir(exist_ok=True)
    format_ = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    fichier = TimedRotatingFileHandler("outputs/journal_temps_reel.log", when="midnight",
                                       backupCount=30, encoding="utf-8")
    fichier.setFormatter(format_)
    fichier.setLevel(logging.DEBUG)  # le fichier garde aussi le detail des pages
    console = logging.StreamHandler()
    console.setFormatter(format_)
    console.setLevel(logging.DEBUG if details else logging.INFO)
    log.addHandler(fichier)
    log.addHandler(console)
    log.setLevel(logging.DEBUG)


def exporter_nouveautes(db, debut_cycle: datetime, horodatage: str) -> dict:
    """Un seul Excel par categorie et par jour : nouveautes_AO_2026-12-01.xlsx.

    Il est reecrit a chaque cycle qui trouve du nouveau et contient toutes les
    annonces detectees depuis minuit (les plus recentes en haut).
    """
    maintenant = datetime.now().astimezone()  # heure locale du PC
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


def cycle(db, taches: list, workers: int, etats: dict = None) -> tuple[dict, bool]:
    """Collecte toutes les taches (categorie, jour, pages[, rattrapage]).
    Retourne (nouvelles, bloque) ; si etats est fourni, il recoit l'etat de chaque categorie."""
    debut_cycle = datetime.now(timezone.utc)
    horodatage = f"{datetime.now():%Y-%m-%d_%Hh%M}"
    bloque = False

    # Les lignes "page x/y" vont dans le journal (et a l'ecran avec --details), en direct
    with redirect_stdout(VersJournal()), ThreadPoolExecutor(max_workers=workers) as pool:
        futurs = {}
        for tache in taches:
            t, jour, pages = tache[:3]
            rattrapage = len(tache) > 3 and tache[3]
            # Rattrapage : on s'arrete des qu'une page ne contient que des annonces connues
            connues = (lambda cles: db.annonces.count_documents({"cle": {"$in": cles}}) == len(cles)) \
                if rattrapage else None
            futurs[pool.submit(collecter, t, jour, pages, connues)] = (t, jour)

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
        if etats is not None:
            etats[t] = etat

    return exporter_nouveautes(db, debut_cycle, horodatage), bloque


def produire_export_jour(db, jour: date, workers: int):
    """Excel complets d'un jour (AO, PV, RD, DR, RA). Leve une erreur si un export echoue."""
    log.info(f"Export des annonces du {jour:%d/%m/%Y}...")
    with redirect_stdout(VersJournal()):
        bilan = exporter_jour(db, jour, workers)
    for t, n, pages, etat, methode, fichier in bilan:
        niveau = logging.INFO if etat == "OK" else logging.WARNING
        log.log(niveau, f"   {t} : {n} annonce(s), {pages} page(s), {etat} [{methode}] -> {fichier}")
    if any(ligne[3] != "OK" for ligne in bilan):
        raise RuntimeError("au moins une categorie incomplete, nouvel essai au prochain cycle")
    marqueur_export(jour).parent.mkdir(parents=True, exist_ok=True)
    marqueur_export(jour).write_text(datetime.now().isoformat(), encoding="utf-8")
    detail = ", ".join(f"{t} {n}" for t, n, *_ in bilan)
    envoyer(f"📊 Service 1 : export du {jour:%d/%m/%Y} termine ({detail}). "
            f"Fichiers annonces_<CAT>_du_{jour:%Y-%m-%d}.xlsx prets.")
    envoi_excels(jour)
    verification_automatique(db, jour)


def envoi_excels(jour: date):
    """Envoie les 5 fichiers Excel du jour sur Telegram. Ne fait jamais planter le service."""
    try:
        log.info(envoyer_excels(jour))
    except Exception as e:
        log.warning(f"Envoi des Excel du {jour:%d/%m/%Y} sur Telegram impossible : {e!r}")


def verification_automatique(db, jour: date):
    """Apres l'export : compare la journee avec ce que le temps reel a capte, resultat sur Telegram.
    Ne fait jamais planter le service (simple information)."""
    try:
        from outils.verifier_journee import analyser, resume_telegram
        depuis = datetime.combine(jour, heure(7, 45))  # delais mesures apres le demarrage du matin
        message = resume_telegram(analyser(db, jour, depuis), jour)
        log.info(message)
        envoyer(message)
    except Exception as e:
        log.warning(f"Verification automatique du {jour:%d/%m/%Y} impossible : {e!r}")


def bilan_du_jour(db) -> str:
    """Nombre d'annonces detectees aujourd'hui par categorie (pour le message d'arret)."""
    try:
        minuit = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        hier_soir = minuit - timedelta(days=1) if datetime.now().hour < 7 else minuit
        comptes = {t: db.annonces.count_documents({"type": t, "premiere_vue": {"$gte": hier_soir}})
                   for t in TYPES}
        return ", ".join(f"{t} {n}" for t, n in comptes.items())
    except Exception:
        return "bilan indisponible"


def marqueur_export(jour: date) -> Path:
    return Path("outputs") / "exports_ok" / f"export_{jour:%Y-%m-%d}.ok"


def export_fait(jour: date) -> bool:
    """Vrai seulement si l'export de ce jour a REUSSI pour les 5 categories.
    On ne se fie pas a la presence des fichiers Excel : une ancienne version ou un export
    lance a la main pendant une panne peut laisser des fichiers incomplets."""
    return marqueur_export(jour).exists()


def verrou_unique():
    """Empeche deux temps_reel en meme temps sur ce PC.
    Retourne le fichier verrou (a garder ouvert) ou None si une autre instance tourne deja.
    Le verrou est libere automatiquement quand le processus s'arrete (meme en cas de plantage)."""
    chemin = Path("outputs") / "temps_reel.lock"
    chemin.parent.mkdir(parents=True, exist_ok=True)
    fichier = open(chemin, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            fichier.seek(0)
            msvcrt.locking(fichier.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fichier, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fichier.close()
        return None
    return fichier


def dans_la_nuit(arret: heure, reprise: heure) -> bool:
    """Vrai entre l'heure d'arret et l'heure de reprise (ex. 00:30 -> 07:00)."""
    return arret <= datetime.now().time() < reprise


def main():
    ap = argparse.ArgumentParser(description="Collecte quasi temps reel")
    ap.add_argument("--intervalle", type=float, default=2, help="minutes entre deux cycles")
    ap.add_argument("--pages", type=int, default=2, help="pages lues pour PV, RD, DR, RA")
    ap.add_argument("--workers", type=int, default=4, help="1 a 5")
    ap.add_argument("--cycles", type=int, default=0, help="nombre de cycles (0 = sans fin)")
    ap.add_argument("--details", action="store_true", help="afficher aussi chaque page lue")
    ap.add_argument("--arret", help="heure d'arret la nuit, ex. 00:30 (par defaut : jamais)")
    ap.add_argument("--reprise", default="07:00", help="fin de la periode d'arret (defaut 07:00)")
    args = ap.parse_args()
    arret = datetime.strptime(args.arret, "%H:%M").time() if args.arret else None
    reprise = datetime.strptime(args.reprise, "%H:%M").time()

    configurer_journal(args.details)
    verrou = verrou_unique()
    if verrou is None:
        log.warning("Une autre instance de temps_reel tourne deja sur ce PC : arret de celle-ci.")
        return
    intervalle = args.intervalle * 60
    pause = intervalle
    jour_precedent = None
    export_en_attente = None  # jour dont les Excel complets restent a produire
    # Au demarrage (relance du matin, apres un plantage...) : rattrapage pour PV, RD, DR, RA
    a_rattraper = {t for t in TYPES if t != "AO"}
    prochain_essai_export = 0.0  # en cas d'echec, on reessaie toutes les 10 min (pas a chaque cycle)
    db = None  # connexion MongoDB ouverte une fois, reutilisee a chaque cycle
    numero = 0
    log.info(f"Demarrage : un cycle toutes les {args.intervalle:g} min, "
             f"{args.workers} workers, {args.pages} pages pour PV/RD/DR/RA. Ctrl+C pour arreter.")
    envoyer(f"▶️ Service 1 demarre ({datetime.now():%d/%m %H:%M}) : un cycle toutes les "
            f"{args.intervalle:g} min" + (f", arret de nuit a {args.arret}" if args.arret else "") + ".")
    raison = "fin des cycles demandes"
    try:
        while True:
            numero += 1
            debut = time.monotonic()
            aujourdhui = date.today()
            if jour_precedent is not None and jour_precedent != aujourdhui:
                export_en_attente = jour_precedent  # minuit passe : export de la veille
                log.info(f"Nouveau jour : Excel du {jour_precedent:%d/%m/%Y} a produire")
            jour_precedent = aujourdhui
            # Excel de la veille absents (export rate la nuit, relance...) : on les produit
            veille = aujourdhui - timedelta(days=1)
            if arret and not export_en_attente and not export_fait(veille):
                export_en_attente = veille
                log.info(f"Excel du {veille:%d/%m/%Y} absents ou incomplets : export a faire")
            jour = aujourdhui.strftime("%d/%m/%Y")
            # PV, RD, DR, RA : 2 pages d'habitude ; apres une panne (ou au demarrage),
            # rattrapage jusqu'a PAGES_RATTRAPAGE pages, arrete des qu'on retrouve des annonces connues
            taches = []
            for t in TYPES:
                if t == "AO":
                    taches.append((t, jour, 0))  # AO : toujours tous les AO du jour
                elif t in a_rattraper:
                    taches.append((t, jour, PAGES_RATTRAPAGE, True))
                else:
                    taches.append((t, jour, args.pages))
            if a_rattraper:
                log.info(f"Rattrapage apres panne ou redemarrage : {', '.join(sorted(a_rattraper))}")
            log.info(f"Cycle {numero} en cours...")

            try:
                if db is None:
                    db = connecter()
                etats = {}
                nouvelles, bloque = cycle(db, taches, args.workers, etats)
                for t, etat in etats.items():
                    if t == "AO":
                        continue
                    if etat in ("OK",) or etat.startswith("MANQUANTES"):
                        a_rattraper.discard(t)   # lecture reussie : retour a 2 pages
                    elif not etat.startswith("BLOQUE"):
                        a_rattraper.add(t)       # panne (503, reseau...) : rattrapage au prochain cycle
                total = sum(nouvelles.values())
                resume = ", ".join(f"{t} {n}" for t, n in nouvelles.items()) or "aucune"
                log.info(f"Cycle {numero} : {total} nouvelle(s) ({resume}) "
                         f"en {time.monotonic() - debut:.0f} s")
                # Pas d'export entre minuit et la reprise du matin : le portail est souvent en panne
                if export_en_attente and not bloque and time.monotonic() >= prochain_essai_export \
                        and not (arret and dans_la_nuit(arret, reprise)) \
                        and datetime.now().strftime("%H:%M") >= args.reprise:
                    try:
                        produire_export_jour(db, export_en_attente, args.workers)
                        log.info(f"Export du {export_en_attente:%d/%m/%Y} termine (5 categories OK)")
                        export_en_attente = None  # reussi : on ne le refera pas
                    except Exception as e:
                        prochain_essai_export = time.monotonic() + 10 * 60
                        log.warning(f"Export du {export_en_attente:%d/%m/%Y} a refaire "
                                    f"(nouvel essai dans 10 min) : {e!r}")
            except Exception as e:  # ex. MongoDB arrete : on reessaie au cycle suivant
                bloque = False
                db = None  # on se reconnectera au cycle suivant
                log.error(f"Cycle {numero} en echec : {e!r}")

            if bloque:  # le portail refuse : on ralentit
                pause = min(pause * 2, PAUSE_MAX)
                log.warning(f"Portail bloquant : prochain cycle dans {pause / 60:.0f} min")
            else:
                pause = intervalle

            if args.cycles and numero >= args.cycles:
                break
            if arret and dans_la_nuit(arret, reprise):
                # Le portail s'arrete vers minuit (erreurs 503) : on ne tente PAS l'export la nuit.
                # On s'arrete ; l'instance du matin (tache planifiee 7h30) fera l'export de la veille.
                if export_en_attente:
                    log.info(f"Heure d'arret ({args.arret}) : export du {export_en_attente:%d/%m/%Y} "
                             f"reporte au matin (portail indisponible la nuit). Arret.")
                else:
                    log.info(f"Heure d'arret ({args.arret}) atteinte : arret jusqu'a la relance du matin.")
                raison = "arret de nuit, relance a 7h30"
                break
            # Attendre la fin de l'intervalle (jamais de chevauchement)
            time.sleep(max(0, pause - (time.monotonic() - debut)))
    except KeyboardInterrupt:
        log.info("Arret demande (Ctrl+C).")
        raison = "arret manuel (fenetre fermee ou Ctrl+C)"
    log.info(f"Fin apres {numero} cycle(s).")
    bilan = bilan_du_jour(db) if db is not None else "bilan indisponible"
    envoyer(f"⏹ Service 1 arrete ({datetime.now():%d/%m %H:%M}) : {raison}. "
            f"{numero} cycle(s). Annonces du jour : {bilan}.")


if __name__ == "__main__":
    main()