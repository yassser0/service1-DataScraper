"""Annonces mises en ligne un jour donne (par defaut : hier), un Excel par categorie.

Methode principale : le filtre "Date de mise en ligne" du portail (pour PV, RD, DR, RA,
on y accede par le lien "Modifier ma recherche").
Secours si le filtre est indisponible : la date affichee pour PV, RD, DR, RA semble etre
la fin d'affichage = mise en ligne + 1095 jours. On en deduit la date de mise en ligne
et on lit les pages jusqu'a depasser le jour demande.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from commun.controle import PageInattendue, classer
from commun.etape1_session import creer_session
from service1_collecte.etape2_recherche import TYPES
from service1_collecte.etape4_pagination import parcourir
from service1_collecte.etape5_nettoyage import en_date, nettoyer
from commun.etape8_mongo import connecter, enregistrer
from service1_collecte.etape9_export_excel import COLONNES_AO, COLONNES_AUTRES, COULEUR_ENTETE, ecrire

DUREE_AFFICHAGE = timedelta(days=1095)
PAGES_MAX = 200  # securite : on ne lit jamais plus de 10 000 annonces par categorie


def mise_en_ligne(brute: dict):
    """Date de mise en ligne deduite de la date affichee (PV, RD, DR, RA)."""
    texte = en_date(brute["date_portail"])
    return datetime.fromisoformat(texte) - DUREE_AFFICHAGE if texte else None


def par_filtre(t: str, jour: date):
    """Filtre du portail. Retourne (annonces, pages, etat, methode)."""
    annonces, total, pages, ecarts = {}, None, 0, 0
    for numero, etat, lignes in parcourir(creer_session(), t, jour.strftime("%d/%m/%Y"),
                                          PAGES_MAX, filtrer_date=True):
        total, pages = etat["total"], numero
        print(f"   [{t}] page {numero}/{etat['pages']} (total portail : {total})", flush=True)
        for brute in lignes:
            propre = nettoyer(brute)
            if t != "AO":
                date_mel = mise_en_ligne(brute)
                if date_mel:
                    propre["mise_en_ligne"] = date_mel.isoformat()
                    ecarts += date_mel.date() != jour  # controle de la regle des 1095 jours
            annonces[propre["cle"]] = propre
        # Garde-fou : une liste vraiment filtree ne contient aucune annonce plus ancienne
        # que le jour demande. Sinon le filtre est ignore -> on arrete tout de suite.
        if t != "AO" and any((d := mise_en_ligne(b)) and d.date() < jour for b in lignes):
            raise RuntimeError(f"filtre par date non applique ({total} resultats)")
    etat = "OK"
    if total is not None and len(annonces) < total:
        etat = f"MANQUANTES ({total - len(annonces)})"
    methode = "filtre portail" if t == "AO" else f"filtre portail, {ecarts} ecart(s) avec l'estimation"
    return list(annonces.values()), pages, etat, methode


def par_estimation(t: str, jour: date):
    """Secours : date deduite de la date affichee. Retourne (annonces, pages, etat, methode)."""
    annonces, pages, depasse = {}, 0, False
    # Les listes sont triees de la plus recente a la plus ancienne :
    # on s'arrete des qu'une page contient une annonce plus ancienne que le jour.
    for numero, etat, lignes in parcourir(creer_session(), t, "", PAGES_MAX):
        pages = numero
        print(f"   [{t}] page {numero} (estimation)", flush=True)
        for brute in lignes:
            date_mel = mise_en_ligne(brute)
            if date_mel is None:
                continue
            if date_mel.date() < jour:
                depasse = True
            elif date_mel.date() == jour:
                propre = nettoyer(brute)
                propre["mise_en_ligne"] = date_mel.isoformat()
                annonces[propre["cle"]] = propre
        if depasse or numero >= etat["pages"]:
            break
    etat = "OK"
    if not depasse and pages >= PAGES_MAX:
        etat = f"INCOMPLET (limite de {PAGES_MAX} pages)"
    return list(annonces.values()), pages, etat, "estimation (secours)"


def collecter_jour(t: str, jour: date):
    """Retourne (annonces du jour, pages lues, etat, methode)."""
    try:
        return par_filtre(t, jour)
    except Exception as e:
        etat = classer(e)
        # Blocage ou AO : pas de secours possible
        if t == "AO" or not isinstance(e, (RuntimeError, PageInattendue)) \
                or etat.startswith("BLOQUE"):
            return [], 0, etat, f"filtre portail ({e!r})"
    try:
        return par_estimation(t, jour)
    except Exception as e:
        return [], 0, classer(e), f"estimation ({e!r})"


def ecrire_excel(t: str, annonces: list, jour: date) -> Path:
    if t == "AO":
        colonnes = COLONNES_AO
    else:
        colonnes = COLONNES_AUTRES + [("Mise en ligne (estimée)", "mise_en_ligne", 20)]
        annonces = sorted(annonces, key=lambda a: a.get("mise_en_ligne") or "", reverse=True)
    classeur = Workbook()
    feuille = classeur.active
    feuille.title = t
    for c, (titre, cle, largeur) in enumerate(colonnes, start=1):
        entete = feuille.cell(row=1, column=c, value=titre)
        entete.font = Font(bold=True, color="FFFFFF")
        entete.fill = PatternFill("solid", fgColor=COULEUR_ENTETE)
        entete.alignment = Alignment(vertical="center", wrap_text=True)
        feuille.column_dimensions[get_column_letter(c)].width = largeur
        for l, annonce in enumerate(annonces, start=2):
            cellule = feuille.cell(row=l, column=c)
            if cle == "mise_en_ligne":
                if annonce.get(cle):
                    cellule.value = datetime.fromisoformat(annonce[cle])
                    cellule.number_format = "dd/mm/yyyy hh:mm"
            else:
                ecrire(cellule, cle, annonce.get(cle))
    feuille.row_dimensions[1].height = 32
    feuille.freeze_panes = "A2"
    feuille.auto_filter.ref = feuille.dimensions

    dossier = Path("outputs") / t
    dossier.mkdir(parents=True, exist_ok=True)
    sortie = dossier / f"annonces_{t}_du_{jour:%Y-%m-%d}.xlsx"
    classeur.save(sortie)
    return sortie


def exporter_jour(db, jour: date, workers: int = 4) -> list:
    """Collecte, enregistre et exporte les annonces du jour. Retourne le bilan."""
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futurs = {t: pool.submit(collecter_jour, t, jour) for t in TYPES}
    bilan = []
    for t, futur in futurs.items():
        annonces, pages, etat, methode = futur.result()
        if annonces and db is not None:
            enregistrer(db, annonces, t)
        fichier = ecrire_excel(t, annonces, jour)  # meme sans annonce : fichier avec les en-tetes
        bilan.append((t, len(annonces), pages, etat, methode, fichier))
    return bilan


def main():
    hier = (date.today() - timedelta(days=1)).strftime("%d/%m/%Y")
    ap = argparse.ArgumentParser(description="Excel des annonces mises en ligne un jour donne")
    ap.add_argument("--jour", default=hier, help="jj/mm/aaaa (defaut : hier)")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    jour = datetime.strptime(args.jour, "%d/%m/%Y").date()

    try:
        db = connecter()
    except Exception as e:  # l'export Excel reste possible sans MongoDB
        print(f"MongoDB indisponible ({e!r}) : export Excel seulement")
        db = None
    print(f"Annonces mises en ligne le {jour:%d/%m/%Y}...")
    bilan = exporter_jour(db, jour, args.workers)
    print(f"\n{'Cat.':5}{'annonces':>10}{'pages':>7}  état")
    for t, n, pages, etat, methode, fichier in bilan:
        print(f"{t:5}{n:>10}{pages:>7}  {etat}  [{methode}]")
        print(f"{'':22}-> {fichier}")


if __name__ == "__main__":
    main()