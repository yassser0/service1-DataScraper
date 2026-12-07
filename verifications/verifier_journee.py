"""Verification d'une journee : le temps reel a-t-il capte toutes les annonces ?

Compare l'export du jour (annonces_<CAT>_du_<jour>.xlsx, la reference relue sur le
portail le lendemain matin) avec les annonces enregistrees dans MongoDB par le temps reel.

Usage :
    python -m verifications.verifier_journee --jour 2026-12-02 --depuis 12:02
Elle est aussi lancee automatiquement par le service 1 apres l'export du matin,
avec le resultat envoye sur Telegram (voir resume_telegram).
"""
import argparse
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median

from openpyxl import load_workbook

from commun.mongo import connecter

CATEGORIES = ["AO", "PV", "RD", "DR", "RA"]


def lire_export(fichier: Path) -> list:
    """Lignes de l'export : lien (cible du lien 'Ouvrir'), reference, objet, mise en ligne."""
    feuille = load_workbook(fichier).active
    entetes = [c.value for c in feuille[1]]
    col = {nom: i for i, nom in enumerate(entetes)}
    lignes = []
    for ligne in feuille.iter_rows(min_row=2):
        cellule_lien = ligne[col["Lien"]]
        lien = cellule_lien.hyperlink.target if cellule_lien.hyperlink else cellule_lien.value
        if not lien:
            continue
        mise = None
        if "Mise en ligne (estimée)" in col:
            valeur = ligne[col["Mise en ligne (estimée)"]].value
            if isinstance(valeur, datetime):
                mise = valeur
            elif valeur:
                mise = datetime.fromisoformat(str(valeur))
        lignes.append({
            "lien": lien,
            "reference": ligne[col["Référence"]].value,
            "objet": str(ligne[col["Objet"]].value or "")[:70],
            "mise_en_ligne": mise,
        })
    return lignes


def minutes(d: timedelta) -> float:
    return d.total_seconds() / 60


def analyser(db, jour: date, depuis: datetime) -> dict:
    """Compare l'export du jour et la base. Retourne un resultat par categorie :
    {t: {"introuvable": bool, "export", "temps_reel", "par_export", "absentes",
         "delais": [...], "manquantes": [...], "rattrapees": [...]}}"""
    fin_du_jour = datetime.combine(jour + timedelta(days=1), datetime.min.time())
    resultats = {}
    for t in CATEGORIES:
        fichier = Path("outputs") / t / f"annonces_{t}_du_{jour.isoformat()}.xlsx"
        if not fichier.exists():
            resultats[t] = {"introuvable": True, "fichier": str(fichier)}
            continue
        export = lire_export(fichier)

        # Annonces en base pour ces liens (un lien peut avoir plusieurs lignes : PV, RD...)
        liens = list({e["lien"] for e in export})
        en_base = {}
        for doc in db.annonces.find({"type": t, "lien": {"$in": liens}},
                                    {"lien": 1, "premiere_vue": 1}):
            en_base.setdefault(doc["lien"], []).append(doc["premiere_vue"])

        besoin = Counter(e["lien"] for e in export)
        vus, manquantes = Counter(), []
        for e in export:
            manque = besoin[e["lien"]] - len(en_base.get(e["lien"], []))
            if manque > 0:
                vus[e["lien"]] += 1
                if vus[e["lien"]] <= manque:
                    manquantes.append(e)

        # L'export enregistre aussi en base ce qu'il lit : une annonce vue pour la premiere
        # fois APRES la fin du jour a ete rattrapee par l'export, pas par le temps reel.
        def locale(d):
            return d.astimezone().replace(tzinfo=None)
        rattrapees = [e for e in export if e["lien"] in en_base
                      and locale(min(en_base[e["lien"]])) >= fin_du_jour]

        # Delai = premiere detection - mise en ligne estimee (PV, RD, DR, RA),
        # seulement pour les paires sures (un lien = une ligne = une annonce en base).
        delais = []
        for e in export:
            if (e["mise_en_ligne"] and e["mise_en_ligne"] >= depuis
                    and besoin[e["lien"]] == 1 and len(en_base.get(e["lien"], [])) == 1):
                vue = locale(en_base[e["lien"]][0])
                if vue < fin_du_jour:
                    delais.append(minutes(vue - e["mise_en_ligne"]))

        resultats[t] = {
            "introuvable": False, "export": len(export),
            "temps_reel": len(export) - len(manquantes) - len(rattrapees),
            "par_export": len(rattrapees), "absentes": len(manquantes),
            "delais": delais, "manquantes": manquantes, "rattrapees": rattrapees,
        }
    return resultats


def resume_telegram(resultats: dict, jour: date) -> str:
    """Message court pour Telegram."""
    introuvables = [t for t, r in resultats.items() if r["introuvable"]]
    faits = {t: r for t, r in resultats.items() if not r["introuvable"]}
    total = sum(r["export"] for r in faits.values())
    temps_reel = sum(r["temps_reel"] for r in faits.values())
    ratees = sum(r["par_export"] + r["absentes"] for r in faits.values())
    delais = [d for r in faits.values() for d in r["delais"]]
    detail = ", ".join(f"{t} {r['temps_reel']}/{r['export']}" for t, r in faits.items())
    delai = f", delai median {median(delais):.1f} min" if delais else ""
    if introuvables:
        return f"⚠️ Verification du {jour:%d/%m/%Y} incomplete : export absent pour {', '.join(introuvables)}."
    if ratees == 0:
        return (f"✅ Verification du {jour:%d/%m/%Y} : {temps_reel}/{total} annonces captees en temps reel "
                f"({detail}){delai}.")
    return (f"⚠️ Verification du {jour:%d/%m/%Y} : {ratees} annonce(s) ratee(s) par le temps reel "
            f"(rattrapees par l'export). {temps_reel}/{total} en temps reel ({detail}){delai}. "
            f"Detail : python -m verifications.verifier_journee --jour {jour.isoformat()}")


def main():
    hier = date.today() - timedelta(days=1)
    parser = argparse.ArgumentParser()
    parser.add_argument("--jour", default=hier.isoformat(), help="AAAA-MM-JJ (defaut : hier)")
    parser.add_argument("--depuis", default="00:00",
                        help="HH:MM : mesurer le delai seulement pour les annonces publiees apres")
    args = parser.parse_args()
    jour = date.fromisoformat(args.jour)
    depuis = datetime.combine(jour, datetime.strptime(args.depuis, "%H:%M").time())

    db = connecter()
    resultats = analyser(db, jour, depuis)
    print(f"Verification du {jour:%d/%m/%Y} - base {db.name} - delais mesures apres {args.depuis}\n")
    print(f"{'Cat.':<5}{'Export':>8}{'Temps reel':>12}{'Par export':>12}{'Absentes':>10}"
          f"{'Delai median':>15}{'Delai max':>12}")
    for t, r in resultats.items():
        if r["introuvable"]:
            print(f"{t:<5}  export introuvable : {r['fichier']}")
            continue
        med = f"{median(r['delais']):.1f} min" if r["delais"] else "-"
        mx = f"{max(r['delais']):.1f} min" if r["delais"] else "-"
        print(f"{t:<5}{r['export']:>8}{r['temps_reel']:>12}{r['par_export']:>12}"
              f"{r['absentes']:>10}{med:>15}{mx:>12}")

    introuvables = [t for t, r in resultats.items() if r["introuvable"]]
    manquantes = [(t, e) for t, r in resultats.items() if not r["introuvable"] for e in r["manquantes"]]
    rattrapees = [(t, e) for t, r in resultats.items() if not r["introuvable"] for e in r["rattrapees"]]
    if introuvables:
        print(f"\nVERIFICATION IMPOSSIBLE pour {', '.join(introuvables)} : export du jour absent."
              f"\nL'export d'un jour est cree le LENDEMAIN matin (vers 7h40) : relancez demain."
              f"\nVerifiez aussi que vous etes sur le PC du service (la ou sont la base et les exports).")
    if manquantes:
        print("\nAnnonces de l'export absentes de la base :")
        for t, e in manquantes[:30]:
            print(f"  {t}  {e['reference']}  {e['objet']}\n      {e['lien']}")
    if rattrapees:
        print(f"\nRatees par le temps reel, rattrapees par l'export : {len(rattrapees)}")
        for t, e in rattrapees[:30]:
            print(f"  {t}  {e['reference']}  {e['objet']}\n      {e['lien']}")
    if not introuvables and not manquantes and not rattrapees:
        print("\nAucune annonce manquante : le temps reel a tout capte.")
    print("\nRappel : le delai AO n'est pas mesurable (pas de date de mise en ligne pour les AO).")


if __name__ == "__main__":
    main()