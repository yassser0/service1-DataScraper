"""Verifie la regle "mise en ligne = date affichee - 1095 jours" (PV, RD, DR, RA).

Pendant le temps reel, chaque annonce est detectee peu apres sa publication.
On compare la date de detection (premiere_vue, mesuree par le service) avec la date
estimee par la regle, pour les annonces detectees pendant une periode de temps reel.

Exemple : python -m outils.verifier_estimation --debut "01/12/2026 11:15" --fin "01/12/2026 13:41"
"""
import argparse
from datetime import datetime, timedelta, timezone
from statistics import median

from service1_collecte.etape5_nettoyage import en_date
from commun.etape8_mongo import connecter

DUREE_AFFICHAGE = timedelta(days=1095)
TRANCHES = [(-10, 0), (0, 5), (5, 10), (10, 15), (15, 30), (30, 60), (60, 24 * 60), (24 * 60, float("inf"))]


def heure(texte: str) -> datetime:
    """'01/12/2026 11:15' (heure locale du PC) -> datetime UTC."""
    return datetime.strptime(texte, "%d/%m/%Y %H:%M").astimezone().astimezone(timezone.utc)


def nom(debut, fin) -> str:
    if debut < 0:
        return f"{debut:.0f} a {fin:.0f} min"
    if fin == float("inf"):
        return f"plus de {debut // 60:.0f} h"
    return f"{debut:>4.0f} a {fin:.0f} min" if fin <= 60 else f"{debut / 60:.0f} a {fin / 60:.0f} h"


def main():
    ap = argparse.ArgumentParser(description="Verifier l'estimation de la date de mise en ligne")
    ap.add_argument("--debut", required=True, help='debut du temps reel, ex. "01/12/2026 11:15"')
    ap.add_argument("--fin", required=True, help='fin du temps reel, ex. "01/12/2026 13:41"')
    args = ap.parse_args()

    db = connecter()
    periode = {"$gte": heure(args.debut), "$lte": heure(args.fin)}
    for t in ("PV", "RD", "DR", "RA"):
        ecarts = []
        for a in db.annonces.find({"type": t, "premiere_vue": periode},
                                  {"date_portail": 1, "premiere_vue": 1, "reference": 1}):
            texte = en_date(a.get("date_portail") or "")
            if not texte:
                continue
            estimee = datetime.fromisoformat(texte) - DUREE_AFFICHAGE        # heure du Maroc
            vue = a["premiere_vue"]
            if vue.tzinfo is None:
                vue = vue.replace(tzinfo=timezone.utc)
            vue = vue.astimezone().replace(tzinfo=None)  # heure locale du PC
            ecarts.append(((vue - estimee).total_seconds() / 60, a.get("reference"),
                           estimee, vue))
        print(f"\n{t} : {len(ecarts)} annonce(s) detectee(s) pendant la periode")
        if not ecarts:
            continue
        minutes = [e[0] for e in ecarts]
        print(f"   ecart detection - estimation : median {median(minutes):.1f} min, "
              f"min {min(minutes):.1f}, max {max(minutes):.1f}")
        for debut, fin in TRANCHES:
            n = sum(debut <= m < fin for m in minutes)
            if n:
                print(f"   {nom(debut, fin):>16} : {n}")
        # quelques minutes negatives = petite difference d'horloge entre le portail et le PC
        negatifs = [e for e in ecarts if e[0] < -10]
        print(f"   detectee plus de 10 min AVANT l'estimation : {len(negatifs)}  <- doit etre 0")
        print("   exemples (estimee -> detectee) :")
        for m, ref, estimee, vue in sorted(ecarts)[:: max(1, len(ecarts) // 4)][:5]:
            print(f"        {ref:<25} {estimee:%d/%m %H:%M} -> {vue:%d/%m %H:%M}  ({m:.0f} min)")


if __name__ == "__main__":
    main()