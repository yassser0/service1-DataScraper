"""Service 2 - etape 14 : telecharger le DCE (dossier de consultation).

Sur le portail, le DCE passe par un "retrait" :
  1) ouvrir le formulaire de retrait,
  2) le remplir avec l'identite du retrait et le valider,
  3) cliquer (postback PRADO) sur "Telecharger le Dossier de consultation".
Chaque telechargement ENREGISTRE UN RETRAIT au nom de l'identite du .env.

Identite a mettre dans le .env (jamais sur GitHub) :
    DCE_NOM=...            DCE_PRENOM=...        DCE_EMAIL=...
    DCE_RAISON_SOCIALE=... DCE_ICE=              DCE_ADRESSE=...
    DCE_CODE_POSTAL=...    DCE_VILLE=...         DCE_TELEPHONE=...
"""
import os

from commun.controle import sauvegarder
from commun.etape1_session import requete
import commun.etape8_mongo  # noqa: F401  (charge le .env)
from service1_collecte.etape2_recherche import lire_formulaire

BASE = "https://www.marchespublics.gov.ma/index.php"
F = "ctl0$CONTENU_PAGE$EntrepriseFormulaireDemande$"
BOUTON_TELECHARGER = "ctl0$CONTENU_PAGE$EntrepriseDownloadDce$completeDownload"
OBLIGATOIRES = ("DCE_NOM", "DCE_PRENOM", "DCE_EMAIL", "DCE_RAISON_SOCIALE")


def url_dce(ref_consultation: str, org_acronyme: str) -> str:
    return (f"{BASE}?page=entreprise.EntrepriseDemandeTelechargementDce"
            f"&refConsultation={ref_consultation}&orgAcronyme={org_acronyme}")


def identite() -> dict:
    """Lit l'identite du retrait dans le .env ; s'arrete si elle est incomplete."""
    manquants = [cle for cle in OBLIGATOIRES if not os.getenv(cle, "").strip()]
    if manquants:
        raise SystemExit(f"Identite du retrait incomplete dans le .env : {', '.join(manquants)}")
    v = lambda cle: os.getenv(cle, "").strip()  # noqa: E731
    return {
        F + "accepterConditions": "on",
        F + "nom": v("DCE_NOM"), F + "prenom": v("DCE_PRENOM"), F + "email": v("DCE_EMAIL"),
        F + "raisonSocial": v("DCE_RAISON_SOCIALE"), F + "ICE": v("DCE_ICE"),
        F + "address": v("DCE_ADRESSE"), F + "address2": "",
        F + "cp": v("DCE_CODE_POSTAL"), F + "ville": v("DCE_VILLE"),
        F + "tel": v("DCE_TELEPHONE"), F + "fax": "",
        "ctl0$CONTENU_PAGE$validateButton": "Valider",
    }


def ouvrir_telechargement_dce(session, url: str):
    """Fait le retrait et renvoie la reponse (en streaming) qui contient le fichier."""
    # 1) Formulaire de retrait
    html = requete(session, "GET", url).text
    action, champs = lire_formulaire(html, url)
    champs.update(identite())

    # 2) Validation du formulaire
    html2 = requete(session, "POST", action, data=champs, headers={"Referer": url}).text
    if "completeDownload" not in html2:
        page = sauvegarder(html2, "dce_formulaire_refuse")
        raise RuntimeError(f"formulaire de retrait refuse -> {page}")

    # 3) Clic sur "Telecharger le Dossier de consultation" (postback PRADO)
    action2, champs2 = lire_formulaire(html2, action)
    champs2["PRADO_POSTBACK_TARGET"] = BOUTON_TELECHARGER
    champs2["PRADO_POSTBACK_PARAMETER"] = ""
    return requete(session, "POST", action2, data=champs2, headers={"Referer": url}, stream=True)