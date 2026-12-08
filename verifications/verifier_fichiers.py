"""Le service 2 a-t-il rate des fichiers ? Controle complet des annonces d'un jour.

Pour chaque annonce detectee par le service 1 ce jour-la :
  1. le service 2 a-t-il cherche ses fichiers ?             (sinon : EN ATTENTE)
  2. a-t-il trouve au moins un fichier ?                    (sinon : SANS FICHIER, a regarder)
  3. tous ses fichiers sont-ils telecharges ?               (sinon : en cours / ABANDON)
  4. chaque fichier telecharge est-il bien sur le disque ?  (sinon : ABSENT DU DISQUE)
  5. l'annonce a-t-elle ete modifiee APRES la recherche ?   (rectificatif : nouveaux fichiers possibles)

Lancement :  python -m verifications.verifier_fichiers                 (aujourd'hui)
             python -m verifications.verifier_fichiers --jour 2026-12-04
             python -m verifications.verifier_fichiers --telegram      (envoie aussi le resume sur Telegram)
"""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone

from commun.mongo import connecter
from commun.notification import envoyer
from service2_documents.stockage import chemin_de

CATEGORIES = ["AO", "PV", "RD", "DR", "RA"]
MAX_LISTE = 10  # references affichees par probleme


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--jour", help="AAAA-MM-JJ (defaut : aujourd'hui)")
    parser.add_argument("--telegram", action="store_true", help="envoyer le resume sur Telegram")
    args = parser.parse_args()

    jour = datetime.strptime(args.jour, "%Y-%m-%d") if args.jour else datetime.now()
    debut = jour.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    fin = debut + timedelta(days=1)

    db = connecter()
    toutes = list(db.annonces.find({"premiere_vue": {"$gte": debut, "$lt": fin}}))
    # Les annonces retirees du portail par l'acheteur n'ont plus de fichiers a avoir : on les met a part
    retirees = [a for a in toutes if a.get("retiree_le")]
    annonces = [a for a in toutes if not a.get("retiree_le")]
    print(f"Base : {db.name} - annonces detectees le {jour:%d/%m/%Y} : {len(toutes)}"
          + (f" (dont {len(retirees)} retiree(s) du portail par l'acheteur, mises a part)" if retirees else "") + "\n")

    problemes = {k: [] for k in ("en_attente", "sans_fichier", "sans_fichier_verifie", "abandon", "absent", "modifiee")}
    lignes = []
    for t in CATEGORIES:
        c = Counter()
        for a in (x for x in annonces if x["type"] == t):
            c["detectees"] += 1
            ref = f"{t} {a['reference']}"
            cherche = a.get("documents_cherches_le")
            if not cherche:
                c["en_attente"] += 1
                problemes["en_attente"].append(ref)
                continue
            modifiee = a.get("modifiee_le")
            if modifiee and modifiee > cherche:
                c["modifiee"] += 1
                problemes["modifiee"].append(ref)
            docs = list(db.documents.find({"annonce_cle": a["cle"]},
                                          {"statut": 1, "cle_stockage": 1, "nom": 1}))
            if not docs:
                c["sans_fichier"] += 1
                # page relue par le controle des retraits : elle existe toujours, sans fichier joint
                verifiee = a.get("verif_retrait_le") and not a.get("absente_le")
                problemes["sans_fichier_verifie" if verifiee else "sans_fichier"].append(ref)
                continue
            statuts = Counter(d["statut"] for d in docs)
            if statuts.get("abandon"):
                c["abandon"] += 1
                problemes["abandon"].append(ref)
            elif statuts.get("a_telecharger") or statuts.get("echec"):
                c["en_cours"] += 1
            else:
                absents = [d for d in docs if not d.get("cle_stockage")
                           or not chemin_de(d["cle_stockage"]).exists()]
                if absents:
                    c["absent"] += 1
                    problemes["absent"].append(ref)
                else:
                    c["complete"] += 1
        lignes.append((t, c))

    entete = f"{'Cat.':<5}{'Detect.':>8}{'Completes':>10}{'En cours':>9}{'Attente':>8}" \
             f"{'Sans fich.':>11}{'Abandon':>8}{'Absent':>7}{'Modif.':>7}"
    print(entete)
    print("-" * len(entete))
    for t, c in lignes:
        print(f"{t:<5}{c['detectees']:>8}{c['complete']:>10}{c['en_cours']:>9}{c['en_attente']:>8}"
              f"{c['sans_fichier']:>11}{c['abandon']:>8}{c['absent']:>7}{c['modifiee']:>7}")

    explications = {
        "en_attente": "pas encore traitees par le service 2 (normal s'il rattrape son retard)",
        "sans_fichier": "aucun fichier trouve sur la page ; sera relue par le controle des retraits",
        "sans_fichier_verifie": "page relue : elle existe, l'acheteur n'a joint aucun fichier (normal)",
        "abandon": "un fichier abandonne apres 5 echecs : a relancer (--reessayer-echecs)",
        "absent": "telecharge d'apres la base mais absent du disque : --refaire-absents --avec-dce",
        "modifiee": "modifiee par l'acheteur APRES la recherche : le service 2 la relit (normal si recent)",
    }
    print()
    graves = 0
    for cle, refs in problemes.items():
        if not refs:
            continue
        if cle not in ("en_attente", "sans_fichier_verifie"):
            graves += len(refs)
        suite = f" (+{len(refs) - MAX_LISTE})" if len(refs) > MAX_LISTE else ""
        print(f"{cle.upper():<13}{len(refs):>4} : {explications[cle]}")
        print(f"{'':<18}{', '.join(refs[:MAX_LISTE])}{suite}")

    print()
    if graves == 0 and not problemes["en_attente"]:
        resultat = "aucun fichier rate - toutes les annonces ont leurs fichiers sur le disque."
    elif graves == 0:
        resultat = (f"rien de rate pour l'instant, {len(problemes['en_attente'])} annonce(s) "
                    f"encore en attente. Relancer ce controle plus tard.")
    else:
        resultat = f"{graves} annonce(s) a regarder (voir ci-dessus)."
    print("RESULTAT : " + resultat)

    if args.telegram:
        total = Counter()
        for _, c in lignes:
            total.update(c)
        icone = "✅" if graves == 0 and not problemes["en_attente"] else "⚠️"
        texte = (f"{icone} Controle service 2 du {jour:%d/%m} : {total['detectees']} annonces, "
                 f"{total['complete']} completes, {total['en_cours']} en cours, "
                 f"{total['en_attente']} en attente, {total['sans_fichier']} sans fichier, "
                 f"{total['abandon']} abandon, {total['absent']} absent, {total['modifiee']} modifiee(s)."
                 + (f" {len(retirees)} retiree(s) du portail par l'acheteur." if retirees else ""))
        for cle, refs in list(problemes.items()) + [("retirees", [f"{a['type']} {a['reference']}" for a in retirees])]:
            if refs:
                suite = f" (+{len(refs) - MAX_LISTE})" if len(refs) > MAX_LISTE else ""
                texte += f"\n{cle.upper()} : {', '.join(refs[:MAX_LISTE])}{suite}"
        envoyer(texte)


if __name__ == "__main__":
    main()