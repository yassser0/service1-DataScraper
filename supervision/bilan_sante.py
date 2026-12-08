"""Bilan de sante : verifie en une commande que tout est en place et fonctionne.

Lancement (sur le PC du service, a la racine du projet) :
    python -m supervision.bilan_sante              -> tous les controles
    python -m supervision.bilan_sante --telegram   -> en plus, envoie un message de test
"""
import argparse
import os
import shutil
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from commun.mongo import connecter  # charge aussi le .env
from commun.verrou import verrou_unique
from service3_recherche import etat as etat_s3

CATEGORIES = ["AO", "PV", "RD", "DR", "RA"]
TACHES = ["Scraping marches publics", "Service 2 documents", "Surveillance services", "Controle service 2"]
resultats = []


def controle(nom: str, ok: bool, detail: str = "", conseil: str = ""):
    resultats.append(ok)
    print(f"  [{'OK' if ok else 'ECHEC'}]  {nom}" + (f" : {detail}" if detail else ""))
    if not ok and conseil:
        print(f"           -> {conseil}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--telegram", action="store_true", help="envoyer aussi un message de test")
    args = ap.parse_args()
    print(f"Bilan de sante du {datetime.now():%d/%m/%Y %H:%M}\n")

    print("1) Configuration")
    for cle in ["MONGO_URI", "MONGO_DB", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID"]:
        controle(f".env : {cle}", bool(os.getenv(cle, "").strip()), "",
                 f"ajouter la ligne {cle}=... dans le .env")
    try:
        git = subprocess.run(["git", "ls-files", ".env"], capture_output=True, text=True)
        if git.returncode == 0:
            controle(".env absent de GitHub", not git.stdout.strip(), "",
                     "git rm --cached .env, puis commit et push")
    except FileNotFoundError:
        pass

    print("\n2) Base de donnees")
    db = None
    try:
        db = connecter()
        controle("MongoDB accessible", True, f"base {db.name}, {db.annonces.estimated_document_count()} annonces")
    except Exception as e:
        controle("MongoDB accessible", False, repr(e)[:120], "demarrer le service Windows MongoDB")

    print("\n3) Service 1 (collecte)")
    verrou = verrou_unique("temps_reel")
    if verrou is not None:  # on a pu prendre le verrou -> personne ne l'a -> service arrete
        verrou.close()
    nuit = datetime.now().strftime("%H:%M") < "07:30"
    controle("Service 1 en marche (une seule instance)", verrou is None or nuit,
             "arret de nuit normal" if verrou is not None and nuit else "",
             "lancer lancer_scraping.bat")
    if db is not None:
        derniere = db.collectes.find_one(sort=[("date", -1)])
        quand = derniere["date"] if derniere else None
        if quand and quand.tzinfo is None:
            quand = quand.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - quand) if quand else None
        controle("Derniere collecte recente (< 10 min)", bool(age and age < timedelta(minutes=10)) or nuit,
                 f"il y a {age.total_seconds() / 60:.0f} min" if age else "aucune",
                 "voir le journal outputs\\journal_temps_reel.log")
    journal = Path("outputs") / "journal_temps_reel.log"
    if journal.exists():
        limite = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
        erreurs = [l for l in journal.read_text(encoding="utf-8", errors="replace").splitlines()[-3000:]
                   if l[:19] >= limite and (" ERROR " in l or "BLOQUE" in l or "PAGE INATTENDUE" in l)]
        controle("Aucune erreur grave depuis 1 h", not erreurs,
                 f"{len(erreurs)} erreur(s), derniere : {erreurs[-1][:100]}" if erreurs else "")
    veille = date.today() - timedelta(days=1)
    manquants = [t for t in CATEGORIES
                 if not (Path("outputs") / t / f"annonces_{t}_du_{veille:%Y-%m-%d}.xlsx").exists()]
    controle(f"Export du {veille:%d/%m/%Y} present", not manquants or datetime.now().hour < 8,
             f"manque {', '.join(manquants)}" if manquants else "5 fichiers",
             "il est fait au demarrage du matin ; sinon : python -m service1_collecte.export_jour")

    s3 = etat_s3.bilan(db)
    if s3["installe"]:
        print("\n4) Service 3 (recherche)")
        controle("OpenSearch repond", s3["opensearch_ok"], s3["erreur_opensearch"] or etat_s3.URL,
                 "demarrer Docker Desktop, puis : docker compose -f service3_recherche/docker-compose.yml up -d")
        verrou = verrou_unique("service3")
        if verrou is not None:
            verrou.close()
        controle("Indexation continue en marche", verrou is None and s3["en_marche"],
                 f"dernier passage il y a {s3['minutes']:.0f} min" if s3["minutes"] is not None else "jamais",
                 'schtasks /Run /TN "Service 3 recherche"')
        if s3["opensearch_ok"] and s3["base"] is not None:
            controle("Index a jour (toutes les annonces sont cherchables)", s3["retard"] <= etat_s3.RETARD_MAX,
                     f"{s3['index']} dans l'index / {s3['base']} en base",
                     "python -m service3_recherche.indexer")
        from service3_recherche import ocr
        ocr_ok, ocr_message = ocr.verifier()
        controle("Tesseract (OCR des PDF scannes)", ocr_ok, ocr_message,
                 "installer Tesseract : https://github.com/UB-Mannheim/tesseract/wiki (cocher Arabic et French)")
        controle("Pas d'erreur d'indexation", not s3["erreur_indexation"],
                 (s3["erreur_indexation"] or "")[:100], "voir outputs\\journal_service3.log")

    print(f"\n{5 if s3['installe'] else 4}) Taches planifiees")
    taches = TACHES + (["Service 3 recherche"] if s3["installe"] else [])
    for tache in taches:
        sortie = subprocess.run(["schtasks", "/query", "/tn", tache], capture_output=True, text=True) \
            if os.name == "nt" else None
        controle(f"Tache « {tache} »", bool(sortie and sortie.returncode == 0), "",
                 "la creer avec schtasks /create (voir les instructions)")

    print(f"\n{6 if s3['installe'] else 5}) Disque")
    libre = shutil.disk_usage(".").free / 1024 ** 3
    controle("Espace libre suffisant (> 10 Go)", libre > 10, f"{libre:.0f} Go libres",
             "liberer de la place (les DCE prennent environ 0,8 Go par jour)")

    if args.telegram:
        print(f"\n{7 if s3['installe'] else 6}) Telegram")
        from commun.notification import envoyer
        controle("Message de test envoye", envoyer("✅ Bilan de sante : test Telegram"), "",
                 "verifier TELEGRAM_TOKEN / TELEGRAM_CHAT_ID et le pare-feu")

    print(f"\nResultat : {sum(resultats)}/{len(resultats)} controles OK")


if __name__ == "__main__":
    main()