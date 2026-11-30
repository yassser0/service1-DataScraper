"""Etape 9 : exporter les annonces de MongoDB dans Excel (meme style que vos fichiers)."""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from etape8_mongo import connecter

MAROC = ZoneInfo("Africa/Casablanca")  # gere aussi le changement d'heure
COULEUR_ENTETE = "7A5C00"  # brun de votre fichier
# (titre, cle, largeur) : memes colonnes et largeurs que votre fichier
COLONNES_AO = [
    ("Référence", "reference", 24),
    ("Procédure", "procedure_code", 11),
    ("Type de procédure", "procedure", 28),
    ("Objet", "objet", 70),
    ("Acheteur public", "acheteur", 45),
    ("Estimation TTC (DH)", "estimation", 20),
    ("Date limite de remise des plis", "date_limite", 20),
    ("Lieu d'exécution", "lieu_execution", 30),
    ("Lien", "lien", 16),
]
# PV, RD, DR, RA : pas d'estimation ni de date limite, mais un detail
COLONNES_AUTRES = [c for c in COLONNES_AO if c[1] not in ("estimation", "date_limite")]
COLONNES_AUTRES.insert(5, ("Détail", "detail", 45))
COLONNE_DETECTION = ("Détectée le", "premiere_vue", 18)


def ecrire(cellule, cle: str, valeur):
    """Ecrit une valeur avec le bon format."""
    cellule.alignment = Alignment(vertical="top",
                                  wrap_text=cle in ("objet", "acheteur", "detail", "lieu_execution"))
    if valeur is None:
        return
    if cle == "estimation":
        cellule.value = float(valeur)
        cellule.number_format = "#,##0.00"
    elif cle == "date_limite":
        cellule.value = datetime.fromisoformat(valeur)
        cellule.number_format = "dd/mm/yyyy hh:mm"
    elif cle == "lien":
        cellule.value = "Ouvrir"
        cellule.hyperlink = valeur
        cellule.font = Font(color="0563C1", underline="single")
    else:
        cellule.value = ILLEGAL_CHARACTERS_RE.sub("", str(valeur))
        cellule.data_type = "s"  # toujours du texte, jamais une formule


def ajouter_feuille(classeur, nom: str, annonces: list):
    colonnes = (COLONNES_AO if nom == "AO" else COLONNES_AUTRES) + [COLONNE_DETECTION]
    feuille = classeur.create_sheet(nom)
    for c, (titre, cle, largeur) in enumerate(colonnes, start=1):
        entete = feuille.cell(row=1, column=c, value=titre)
        entete.font = Font(bold=True, color="FFFFFF")
        entete.fill = PatternFill("solid", fgColor=COULEUR_ENTETE)
        entete.alignment = Alignment(vertical="center", wrap_text=True)
        feuille.column_dimensions[get_column_letter(c)].width = largeur
        for l, annonce in enumerate(annonces, start=2):
            cellule = feuille.cell(row=l, column=c)
            if cle == "premiere_vue":  # date MongoDB (UTC) -> heure du Maroc
                vue = annonce.get(cle)
                if vue:
                    cellule.value = vue.astimezone(MAROC).replace(tzinfo=None)
                    cellule.number_format = "dd/mm/yyyy hh:mm"
                continue
            ecrire(cellule, cle, annonce.get(cle))
    feuille.row_dimensions[1].height = 32
    feuille.freeze_panes = "A2"
    feuille.auto_filter.ref = feuille.dimensions


def main():
    ap = argparse.ArgumentParser(description="Export MongoDB -> Excel")
    ap.add_argument("--heures", type=float, default=0,
                    help="seulement les annonces detectees ces N dernieres heures (0 = toutes)")
    args = ap.parse_args()

    db = connecter()
    filtre = {}
    if args.heures:
        filtre["premiere_vue"] = {"$gte": datetime.now(timezone.utc) - timedelta(hours=args.heures)}

    horodatage = f"{datetime.now():%Y-%m-%d_%Hh%M}"
    suffixe = f"_{args.heures:g}h" if args.heures else ""
    for nom in ("AO", "PV", "RD", "DR", "RA"):
        annonces = list(db.annonces.find({**filtre, "type": nom}, {"_id": 0})
                        .sort("premiere_vue", -1))
        if not annonces:
            print(f"{nom} : aucune annonce, pas de fichier")
            continue
        classeur = Workbook()
        classeur.remove(classeur.active)  # feuille vide creee par defaut
        ajouter_feuille(classeur, nom, annonces)

        dossier = Path("outputs") / nom  # un dossier par categorie
        dossier.mkdir(parents=True, exist_ok=True)
        sortie = dossier / f"annonces_{nom}_{horodatage}{suffixe}.xlsx"
        classeur.save(sortie)
        print(f"{nom} : {len(annonces)} annonces -> {sortie}")


if __name__ == "__main__":
    main()