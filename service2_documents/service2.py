"""Service 2 en continu : trouver les fichiers des nouvelles annonces puis les telecharger.

En meme temps :
  - EN FOND, en continu : les telechargeurs (2 DCE en parallele + 1 pour les avis)
    prennent les fichiers de la file "documents" des qu'ils y entrent ;
  - au premier plan, en cycles : liens_documents, pour les annonces pas encore traitees,
    cherche les fichiers -> file "documents". S'il n'y avait aucune nouvelle annonce,
    attend 1 minute ; sinon recommence tout de suite.

Le lien avec le service 1 se fait par MongoDB : chaque annonce enregistree par le
service 1 (champ premiere_vue) sans champ "documents_cherches_le" est a traiter.
Le service 1 n'est donc pas modifie.

Lancement :
    python -m service2_documents.service2 --avec-dce
    options : --intervalle 1  --limite 20  --depuis 2026-12-03  --cycles 1  --arret 00:05  --workers-dce 2
"""
import argparse
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from commun.controle import Bloque, PageInattendue
from commun.session import creer_session
from commun.mongo import connecter
from commun.notification import envoyer
from commun.verrou import verrou_unique
from service2_documents.file_documents import a_traiter, bilan, preparer
from service2_documents.liens_documents import CATEGORIES, traiter_annonce
from service2_documents.retraits import passage as controle_retraits
from service2_documents.dce import identite
from service2_documents.telechargeur import Telechargeurs

JOURNAL = Path("outputs") / "journal_service2.log"
PAUSE_PAGE = 3          # secondes entre deux pages de detail
PAUSE_BLOCAGE = 30 * 60  # 30 min si le portail bloque
INTERVALLE_RETRAITS = 60 * 60  # controle des annonces retirees du portail : une fois par heure


def configurer_journal():
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S",
                        handlers=[logging.StreamHandler(),
                                  logging.FileHandler(JOURNAL, encoding="utf-8")])


def chercher_fichiers(session, db, depuis: datetime, limite: int, avec_dce: bool) -> tuple:
    """Recherche des fichiers (liens_documents) sur les annonces vues depuis 'depuis' et pas encore traitees."""
    annonces_vues, ajoutes = 0, 0
    # Sans DCE, on ne touche pas aux AO (leur seul fichier est le DCE) :
    # ils restent "non traites" et seront pris le jour ou --avec-dce sera active
    categories = CATEGORIES if avec_dce else [c for c in CATEGORIES if c != "AO"]
    for t in categories:
        # Annonces modifiees (rectificatif) APRES la recherche de leurs fichiers : on relit leur page
        modifiees = list(db.annonces.find(
            {"type": t, "modifiee_le": {"$gte": depuis}, "documents_cherches_le": {"$exists": True},
             "$expr": {"$gt": ["$modifiee_le", "$documents_cherches_le"]}},
            sort=[("modifiee_le", -1)], limit=limite))
        for annonce in modifiees:
            try:
                ajoutes += traiter_annonce(session, db, annonce, True, avec_dce, mise_a_jour=True)
                logging.info("%s %s : annonce modifiee, fichiers recherches a nouveau", t, annonce["reference"])
            except PageInattendue as erreur:
                logging.warning("%s %s : page inattendue (%s)", t, annonce["reference"], erreur)
            annonces_vues += 1
            time.sleep(PAUSE_PAGE)
        annonces = list(db.annonces.find(
            {"type": t, "premiere_vue": {"$gte": depuis}, "documents_cherches_le": {"$exists": False},
             "retiree_le": {"$exists": False}},
            # Les plus RECENTES d'abord : une nouvelle annonce n'attend jamais derriere un retard
            # (ex. la veille). Le retard est traite avec le temps qui reste a chaque cycle.
            sort=[("premiere_vue", -1)], limit=limite))
        for annonce in annonces:
            try:
                ajoutes += traiter_annonce(session, db, annonce, True, avec_dce)
            except PageInattendue as erreur:
                logging.warning("%s %s : page inattendue (%s)", t, annonce["reference"], erreur)
            annonces_vues += 1
            time.sleep(PAUSE_PAGE)
    return annonces_vues, ajoutes


def bilan_jour(db) -> str:
    """Fichiers telecharges depuis minuit (ou depuis hier minuit avant 7 h) : DCE, avis, taille."""
    try:
        minuit = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        if datetime.now().hour < 7:
            minuit -= timedelta(days=1)
        docs = list(db.documents.find({"statut": "telecharge", "telecharge_le": {"$gte": minuit}},
                                      {"mode": 1, "taille": 1}))
        dce = sum(1 for d in docs if d.get("mode") == "dce")
        taille = sum(d.get("taille") or 0 for d in docs) / 1024 ** 2
        etat = bilan(db)
        return (f"{len(docs)} fichier(s) ({dce} DCE, {len(docs) - dce} avis), {taille:.0f} Mo. "
                f"En attente : {etat.get('a_telecharger', 0)}, en echec : {etat.get('echec', 0)}, "
                f"abandonnes : {etat.get('abandon', 0)}")
    except Exception:
        return "bilan indisponible"


def dans_la_nuit(arret: str, reprise: str) -> bool:
    maintenant = datetime.now().strftime("%H:%M")
    return arret <= maintenant < reprise if arret < reprise else (maintenant >= arret or maintenant < reprise)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--avec-dce", action="store_true", help="telecharger aussi les DCE (retraits)")
    parser.add_argument("--intervalle", type=int, default=1,
                        help="minutes d'attente quand il n'y a rien de nouveau")
    parser.add_argument("--limite", type=int, default=20, help="annonces par categorie et par cycle")
    parser.add_argument("--depuis", help="AAAA-MM-JJ : annonces vues a partir de ce jour "
                                         "(defaut : hier, pour reprendre celles laissees la veille)")
    parser.add_argument("--cycles", type=int, default=0, help="nombre de cycles (0 = sans fin)")
    parser.add_argument("--arret", help="HH:MM : s'arreter la nuit a cette heure (ex. 00:05)")
    parser.add_argument("--reprise", default="07:30", help="HH:MM : fin de la nuit")
    parser.add_argument("--workers-dce", type=int, default=2,
                        help="DCE telecharges en meme temps (2 par defaut, 3 au maximum)")
    args = parser.parse_args()
    args.workers_dce = max(1, min(args.workers_dce, 3))  # 3 DCE + 1 avis + 1 recherche = 5 connexions max

    configurer_journal()
    verrou = verrou_unique("service2")
    if verrou is None:
        logging.warning("Une autre instance du service 2 tourne deja sur ce PC : arret de celle-ci.")
        return
    if args.avec_dce:
        identite()  # s'arrete tout de suite si l'identite du retrait manque dans le .env
    # Par defaut depuis hier : une annonce non traitee la veille (panne, arret de nuit)
    # est reprise le lendemain matin au lieu d'etre oubliee.
    jour = datetime.strptime(args.depuis, "%Y-%m-%d") if args.depuis else datetime.now() - timedelta(days=1)
    depuis = jour.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)

    db = connecter()
    preparer(db)
    session = creer_session()
    logging.info("Service 2 demarre - base %s - annonces depuis %s - DCE %s",
                 db.name, depuis.astimezone().strftime("%d/%m/%Y"), "OUI" if args.avec_dce else "non")
    envoyer(f"▶️ Service 2 demarre ({datetime.now():%d/%m %H:%M}) : annonces depuis le "
            f"{depuis.astimezone():%d/%m}, DCE {'oui' if args.avec_dce else 'non'}"
            + (f", arret de nuit a {args.arret}" if args.arret else "") + ".")

    try:
        raison = boucle(args, db, session, depuis)
    except KeyboardInterrupt:
        raison = "arret manuel (fenetre fermee ou Ctrl+C)"
    logging.info("Service 2 arrete : %s", raison)
    envoyer(f"⏹ Service 2 arrete ({datetime.now():%d/%m %H:%M}) : {raison}. "
            f"Fichiers du jour : {bilan_jour(db)}.")


def boucle(args, db, session, depuis):
    """Cycles de recherche jusqu'a l'arret de nuit, avec les telechargeurs en fond."""
    equipes = [Telechargeurs(db, args.workers_dce).demarrer()]
    try:
        return _cycles(args, db, session, depuis, equipes)
    finally:
        logging.info("Arret des telechargeurs (un telechargement en cours peut prendre 2 min)...")
        equipes[-1].arreter()


def _cycles(args, db, session, depuis, equipes):
    equipe = equipes[-1]
    cycle = 0
    blocages = 0
    dernier_retraits = 0.0
    while True:
        if args.arret and dans_la_nuit(args.arret, args.reprise):
            logging.info("Arret de nuit (%s). Bilan : %s", args.arret, bilan(db))
            return "arret de nuit, relance a 7h35"
        cycle += 1
        debut = time.monotonic()
        avant = equipe.traites_depuis(0)
        du_nouveau = False
        try:
            if equipe.bloque:  # un telechargeur a ete bloque par le portail
                raise equipe.bloque
            vues, ajoutes = chercher_fichiers(session, db, depuis, args.limite, args.avec_dce)
            if equipe.bloque:
                raise equipe.bloque
            logging.info("Cycle %d : %d annonce(s) lue(s), %d fichier(s) ajoute(s), %d telecharge(s) "
                         "pendant ce temps, en %.0f s. Bilan : %s", cycle, vues, ajoutes,
                         equipe.traites_depuis(avant), time.monotonic() - debut, bilan(db))
            du_nouveau = bool(vues)
            blocages = 0
            if time.monotonic() - dernier_retraits >= INTERVALLE_RETRAITS:
                dernier_retraits = time.monotonic()
                r = controle_retraits(session, db)
                logging.info("Retraits : %d page(s) relue(s), %d presente(s), %d absente(s) a confirmer, "
                             "%d retiree(s)%s, %d remise(s)%s%s", r["lues"], r["presente"], r["absente"],
                             r["retiree"], f" : {', '.join(r['retirees'])}" if r["retirees"] else "",
                             r["remise"], f" : {', '.join(r['remises'])}" if r["remises"] else "",
                             " - COUPE-CIRCUIT : portail suspect, rien marque" if r["coupe_circuit"] else "")
        except Bloque as erreur:
            logging.error("BLOQUE par le portail : %s. Pause de 30 min (recherche ET telechargements).", erreur)
            equipe.arreter()
            blocages += 1
            if blocages == 1:  # un seul message par serie de blocages
                envoyer(f"⚠️ Service 2 bloque par le portail ({erreur}) : pause de 30 min, "
                        f"puis il reessaie tout seul.")
            time.sleep(PAUSE_BLOCAGE)
            session = creer_session()
            equipe = Telechargeurs(db, args.workers_dce).demarrer()
            equipes.append(equipe)
            continue
        except Exception as erreur:  # on note et on continue au cycle suivant
            logging.error("Cycle %d en echec : %r", cycle, erreur)
            session = creer_session()
        if args.cycles and cycle >= args.cycles:
            # mode test : on laisse les telechargeurs vider la file avant de s'arreter
            while a_traiter(db, limite=1) and not equipe.bloque:
                time.sleep(5)
            equipe.arreter(attente=3600)  # et on laisse finir ceux en cours
            return "fin des cycles demandes"
        if not du_nouveau:  # rien de nouveau : on attend (les telechargeurs, eux, continuent)
            time.sleep(args.intervalle * 60)


if __name__ == "__main__":
    main()