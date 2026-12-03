"""Service 2 en continu : trouver les fichiers des nouvelles annonces puis les telecharger.

Chaque cycle :
  1) etape 13 : pour les annonces pas encore traitees, cherche les fichiers -> file "documents"
  2) telechargeur : telecharge en parallele les DCE et les avis
  3) s'il n'y avait rien de nouveau, attend 1 minute ; sinon recommence tout de suite

Le lien avec le service 1 se fait par MongoDB : chaque annonce enregistree par le
service 1 (champ premiere_vue) sans champ "documents_cherches_le" est a traiter.
Le service 1 n'est donc pas modifie.

Lancement :
    python -m service2_documents.service2 --avec-dce
    options : --intervalle 1  --limite 20  --depuis 2026-12-03  --cycles 1  --arret 00:05
"""
import argparse
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from commun.controle import Bloque, PageInattendue
from commun.etape1_session import creer_session
from commun.etape8_mongo import connecter
from commun.verrou import verrou_unique
from service2_documents.etape12_documents_mongo import bilan, preparer
from service2_documents.etape13_liens_documents import CATEGORIES, traiter_annonce
from service2_documents.etape14_dce import identite
from service2_documents.telechargeur import telecharger_en_parallele

JOURNAL = Path("outputs") / "journal_service2.log"
PAUSE_PAGE = 3          # secondes entre deux pages de detail
PAUSE_BLOCAGE = 30 * 60  # 30 min si le portail bloque


def configurer_journal():
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S",
                        handlers=[logging.StreamHandler(),
                                  logging.FileHandler(JOURNAL, encoding="utf-8")])


def chercher_fichiers(session, db, depuis: datetime, limite: int, avec_dce: bool) -> tuple:
    """Etape 13 sur les annonces vues depuis 'depuis' et pas encore traitees."""
    annonces_vues, ajoutes = 0, 0
    # Sans DCE, on ne touche pas aux AO (leur seul fichier est le DCE) :
    # ils restent "non traites" et seront pris le jour ou --avec-dce sera active
    categories = CATEGORIES if avec_dce else [c for c in CATEGORIES if c != "AO"]
    for t in categories:
        annonces = list(db.annonces.find(
            {"type": t, "premiere_vue": {"$gte": depuis}, "documents_cherches_le": {"$exists": False}},
            sort=[("premiere_vue", 1)], limit=limite))  # les plus anciennes d'abord
        for annonce in annonces:
            try:
                ajoutes += traiter_annonce(session, db, annonce, True, avec_dce)
            except PageInattendue as erreur:
                logging.warning("%s %s : page inattendue (%s)", t, annonce["reference"], erreur)
            annonces_vues += 1
            time.sleep(PAUSE_PAGE)
    return annonces_vues, ajoutes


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
    args = parser.parse_args()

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

    cycle = 0
    while True:
        if args.arret and dans_la_nuit(args.arret, args.reprise):
            logging.info("Arret de nuit (%s). Bilan : %s", args.arret, bilan(db))
            break
        cycle += 1
        debut = time.monotonic()
        du_nouveau = False
        try:
            vues, ajoutes = chercher_fichiers(session, db, depuis, args.limite, args.avec_dce)
            telecharges = telecharger_en_parallele(db)
            logging.info("Cycle %d : %d annonce(s) lue(s), %d fichier(s) ajoute(s), %d traite(s) "
                         "en %.0f s. Bilan : %s", cycle, vues, ajoutes, telecharges,
                         time.monotonic() - debut, bilan(db))
            du_nouveau = bool(vues or telecharges)
        except Bloque as erreur:
            logging.error("BLOQUE par le portail : %s. Pause de 30 min.", erreur)
            time.sleep(PAUSE_BLOCAGE)
            session = creer_session()
            continue
        except Exception as erreur:  # on note et on continue au cycle suivant
            logging.error("Cycle %d en echec : %r", cycle, erreur)
            session = creer_session()
        if args.cycles and cycle >= args.cycles:
            break
        if not du_nouveau:  # du nouveau : on enchaine tout de suite le cycle suivant
            time.sleep(args.intervalle * 60)


if __name__ == "__main__":
    main()