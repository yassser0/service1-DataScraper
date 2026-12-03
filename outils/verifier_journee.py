"""Verification d'une journee : le temps reel a-t-il capte toutes les annonces ?

Compare l'export du jour (annonces_<CAT>_du_<jour>.xlsx, la reference lue sur le
portail apres minuit) avec les annonces enregistrees dans MongoDB par temps_reel.py.

Usage :
    python -m outils.verifier_journee --jour 2026-12-02 --depuis 12:02
"""
import argparse
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median

from openpyxl import load_workbook

from commun.etape8_mongo import connecter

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
    print(f"Verification du {jour:%d/%m/%Y} - base {db.name} - delais mesures apres {args.depuis}\n")
    print(f"{'Cat.':<5}{'Export':>8}{'Temps reel':>12}{'Par export':>12}{'Absentes':>10}"
          f"{'Delai median':>15}{'Delai max':>12}")
    fin_du_jour = datetime.combine(jour + timedelta(days=1), datetime.min.time())
    absentes_total, exports_manquants, rattrapees_total = [], [], []

    for t in CATEGORIES:
        fichier = Path("outputs") / t / f"annonces_{t}_du_{jour.isoformat()}.xlsx"
        if not fichier.exists():
            print(f"{t:<5}  export introuvable : {fichier}")
            exports_manquants.append(t)
            continue
        export = lire_export(fichier)

        # Annonces en base pour ces liens (un lien peut avoir plusieurs lignes : PV, RD...)
        liens = list({e["lien"] for e in export})
        en_base = {}
        for doc in db.annonces.find({"type": t, "lien": {"$in": liens}},
                                    {"lien": 1, "premiere_vue": 1}):
            en_base.setdefault(doc["lien"], []).append(doc["premiere_vue"])

        besoin = Counter(e["lien"] for e in export)
        absentes = [e for e in export if len(en_base.get(e["lien"], [])) < besoin[e["lien"]]]
        # ne compter chaque lien manquant qu'une fois par ligne manquante
        vus, manquantes = Counter(), []
        for e in absentes:
            vus[e["lien"]] += 1
            if vus[e["lien"]] <= besoin[e["lien"]] - len(en_base.get(e["lien"], [])):
                manquantes.append(e)

        # Delai = premiere detection - mise en ligne estimee (PV, RD, DR, RA).
        # Seulement quand le lien a une seule ligne et une seule annonce en base (paire sure).
        delais = []
        for e in export:
            if (e["mise_en_ligne"] and e["mise_en_ligne"] >= depuis
                    and besoin[e["lien"]] == 1 and len(en_base.get(e["lien"], [])) == 1):
                vue = en_base[e["lien"]][0].astimezone().replace(tzinfo=None)
                if vue >= fin_du_jour:
                    continue  # rattrapee par l'export : pas un delai du temps reel
                delais.append(minutes(vue - e["mise_en_ligne"]))

        med = f"{median(delais):.1f} min" if delais else "-"
        mx = f"{max(delais):.1f} min" if delais else "-"
        # Attention : l'export enregistre aussi en base les annonces qu'il lit.
        # Une annonce vue pour la premiere fois APRES la fin du jour a donc ete
        # rattrapee par l'export de nuit, pas captee par le temps reel.
        par_export = [e for e in export if e["lien"] in en_base and
                      min(en_base[e["lien"]]).astimezone().replace(tzinfo=None) >= fin_du_jour]
        temps_reel = len(export) - len(manquantes) - len(par_export)
        print(f"{t:<5}{len(export):>8}{temps_reel:>12}{len(par_export):>12}"
              f"{len(manquantes):>10}{med:>15}{mx:>12}")
        absentes_total += [(t, e) for e in manquantes]
        rattrapees_total += [(t, e) for e in par_export]

    if exports_manquants:
        print(f"\nVERIFICATION IMPOSSIBLE pour {', '.join(exports_manquants)} : export du jour absent."
              f"\nLancez ce script sur le PC du service (la ou sont la base et les exports).")
    if absentes_total:
        print("\nAnnonces de l'export absentes de la base :")
        for t, e in absentes_total[:30]:
            print(f"  {t}  {e['reference']}  {e['objet']}\n      {e['lien']}")
        if len(absentes_total) > 30:
            print(f"  ... et {len(absentes_total) - 30} autres")
    if rattrapees_total:
        print(f"\nRatees par le temps reel, rattrapees par l'export de nuit : {len(rattrapees_total)}")
        for t, e in rattrapees_total[:30]:
            print(f"  {t}  {e['reference']}  {e['objet']}\n      {e['lien']}")
    if not exports_manquants and not absentes_total and not rattrapees_total:
        print("\nAucune annonce manquante : le temps reel a tout capte.")
    print("\nRappel : le delai AO n'est pas mesurable (pas de date de mise en ligne pour les AO).")


if __name__ == "__main__":
    main()