"""Service 2 - annonces RETIREES du portail par l'acheteur.

Un acheteur peut supprimer une annonce (souvent pour la republier corrigee, sous un nouveau
numero de consultation). Sa page affiche alors "Aucune consultation trouvee". Sans ce
controle, l'annonce resterait chez nous comme si elle existait encore (recherche, exports,
fausses alertes "sans fichier").

Une fois par heure, le service 2 relit la page de quelques annonces SUSPECTES seulement :
  - "sans fichier" (aucun fichier trouve sur leur page) des 7 derniers jours ;
  - celles qui ont un "jumeau" plus recent (meme categorie, acheteur, reference et objet) ;
  - celles deja vues absentes une premiere fois (a confirmer).
Securites (une annonce ne doit jamais etre cachee par erreur) :
  - RIEN n'est supprime de MongoDB : l'annonce recoit seulement "retiree_le" (et "remplacee_par"
    si un jumeau existe), puis disparait de la recherche et des exports ;
  - il faut le texte exact "Aucune consultation trouvee" ; erreur reseau, blocage ou page
    bizarre -> aucune conclusion ;
  - il faut DEUX constats a au moins 30 min d'ecart ;
  - coupe-circuit : chaque passage relit aussi 2 annonces TEMOINS (recentes, avec leurs
    fichiers telecharges : elles existent forcement). Si un temoin parait absent, c'est le
    portail qui a un probleme -> on ne marque rien ;
  - une annonce retiree est relue une fois par jour pendant 7 jours : si elle reapparait,
    elle est remise automatiquement ;
  - on peut la remettre a la main : --remettre <numero de consultation> (ex. 1069410).

Lancement a la main :  python -m service2_documents.retraits                      (un passage)
                       python -m service2_documents.retraits --liste              (annonces retirees)
                       python -m service2_documents.retraits --remettre 1069410
"""
import argparse
import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone

from commun.controle import PageInattendue, controler
from commun.mongo import connecter
from commun.session import creer_session, requete

ABSENTE = re.compile(r"Aucune\s+consultation\s+trouv", re.IGNORECASE)
FENETRE = timedelta(days=7)             # on ne surveille que les annonces recentes
CONFIRMATION = timedelta(minutes=30)    # delai minimum entre les deux constats
RECONTROLE = timedelta(hours=24)        # une annonce presente est relue au plus une fois par jour
MAX_PAR_PASSAGE = 20
PAUSE_PAGE = 3
NB_TEMOINS = 2                          # annonces existantes relues a chaque passage (coupe-circuit)


def maintenant():
    return datetime.now(timezone.utc)


def utc(d):
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


def suspectes(db, limite: int = MAX_PAR_PASSAGE) -> list:
    """Les annonces a relire, les plus importantes d'abord (confirmations, puis jumeaux, puis sans fichier)."""
    t = maintenant()
    actives = {"premiere_vue": {"$gte": t - FENETRE}, "retiree_le": {"$exists": False}}

    def a_relire(a):
        if a.get("absente_le"):
            return utc(a["absente_le"]) <= t - CONFIRMATION
        verif = a.get("verif_retrait_le")
        return verif is None or utc(verif) <= t - RECONTROLE

    # 0) deja retirees, a reverifier une fois par jour (remise automatique si elles reapparaissent)
    retirees = [a for a in db.annonces.find({"retiree_le": {"$gte": t - FENETRE}})
                if utc(a.get("verif_retrait_le") or a["retiree_le"]) <= t - RECONTROLE]

    # 1) deja vues absentes une fois : a confirmer
    a_confirmer = [a for a in db.annonces.find(dict(actives, absente_le={"$exists": True})) if a_relire(a)]

    # 2) jumeaux : meme categorie, acheteur, reference et objet -> les plus anciens sont suspects
    jumeaux, remplacantes = [], {}
    groupes = db.annonces.aggregate([
        {"$match": dict(actives, reference={"$nin": [None, ""]})},
        {"$sort": {"premiere_vue": -1}},
        {"$group": {"_id": {"t": "$type", "o": "$org_acronyme", "r": "$reference", "b": "$objet"},
                    "cles": {"$push": "$cle"}, "n": {"$sum": 1}}},
        {"$match": {"n": {"$gt": 1}}},
    ])
    for g in groupes:
        recente, anciennes = g["cles"][0], g["cles"][1:]
        for cle in anciennes:
            remplacantes[cle] = recente
            jumeaux.append(cle)
    jumeaux = [a for a in db.annonces.find({"cle": {"$in": jumeaux}}) if a_relire(a)]

    # 3) sans fichier : page lue par le service 2, mais aucun fichier trouve
    lues = list(db.annonces.find(dict(actives, documents_cherches_le={"$exists": True}),
                                 {"cle": 1, "type": 1, "reference": 1, "lien": 1, "absente_le": 1,
                                  "verif_retrait_le": 1}))
    avec_fichier = set(db.documents.distinct("annonce_cle", {"annonce_cle": {"$in": [a["cle"] for a in lues]}}))
    sans_fichier = [a for a in lues if a["cle"] not in avec_fichier and a_relire(a)]

    vues, liste = set(), []
    for a in a_confirmer + jumeaux + sans_fichier + retirees:
        if a["cle"] not in vues and a.get("lien"):
            vues.add(a["cle"])
            a["_remplacee_par"] = remplacantes.get(a["cle"])
            liste.append(a)
    return liste[:limite]


def temoins(db, exclure: set, nombre: int = NB_TEMOINS) -> list:
    """Annonces qui existent forcement : detectees ces 2 derniers jours, fichiers telecharges, non suspectes."""
    t = maintenant()
    cles = db.documents.distinct("annonce_cle", {"statut": "telecharge", "telecharge_le": {"$gte": t - timedelta(days=2)}})
    candidates = [c for c in cles if c not in exclure]
    choisies = random.sample(candidates, min(nombre, len(candidates)))
    return list(db.annonces.find({"cle": {"$in": choisies}, "retiree_le": {"$exists": False},
                                  "absente_le": {"$exists": False}, "lien": {"$exists": True}}))


def lire(session, annonce: dict) -> bool:
    """Relit la page de l'annonce. Vrai si le portail dit "Aucune consultation trouvee"."""
    html = requete(session, "GET", annonce["lien"]).text
    absente = bool(ABSENTE.search(html))
    try:
        controler(html, f"retrait_{annonce['type']}")  # leve Bloque si le portail bloque
    except PageInattendue:
        if not absente:  # page bizarre sans le message "aucune consultation" : on ne conclut rien
            raise
    return absente


def appliquer(db, annonce: dict, absente: bool) -> str:
    """Enregistre le constat. Retourne 'presente', 'remise', 'absente' (1er constat) ou 'retiree'."""
    t = maintenant()
    if not absente:
        if annonce.get("retiree_le"):  # elle est revenue sur le portail : on la remet
            db.annonces.update_one({"cle": annonce["cle"]}, {"$set": {"verif_retrait_le": t, "remise_le": t},
                                   "$unset": {"retiree_le": "", "remplacee_par": "", "absente_le": ""}})
            return "remise"
        db.annonces.update_one({"cle": annonce["cle"]},
                               {"$set": {"verif_retrait_le": t}, "$unset": {"absente_le": ""}})
        return "presente"
    if annonce.get("retiree_le"):  # toujours absente : rien ne change
        db.annonces.update_one({"cle": annonce["cle"]}, {"$set": {"verif_retrait_le": t}})
        return "toujours_retiree"
    if not annonce.get("absente_le"):  # premier constat : on attend une confirmation
        db.annonces.update_one({"cle": annonce["cle"]}, {"$set": {"absente_le": t, "verif_retrait_le": t}})
        return "absente"
    champs = {"retiree_le": t, "verif_retrait_le": t}
    if annonce.get("_remplacee_par"):
        champs["remplacee_par"] = annonce["_remplacee_par"]
    db.annonces.update_one({"cle": annonce["cle"]}, {"$set": champs, "$unset": {"absente_le": ""}})
    return "retiree"


def passage(session, db, limite: int = MAX_PAR_PASSAGE) -> dict:
    """Un passage : on lit TOUTES les pages d'abord, puis on n'enregistre les constats que si
    le portail semble normal (coupe-circuit). Les erreurs de page (sauf blocage) sont ignorees."""
    bilan = {"lues": 0, "presente": 0, "absente": 0, "retiree": 0, "remise": 0, "toujours_retiree": 0,
             "retirees": [], "remises": [], "coupe_circuit": False}
    a_lire = suspectes(db, limite)
    if not a_lire:
        return bilan

    # Coupe-circuit : des annonces qui existent forcement doivent etre vues presentes
    for temoin in temoins(db, {a["cle"] for a in a_lire}):
        try:
            absent = lire(session, temoin)
        except Exception as erreur:
            if type(erreur).__name__ == "Bloque":
                raise
            absent = True  # temoin illisible : on ne prend pas de risque
        finally:
            time.sleep(PAUSE_PAGE)
        if absent:
            bilan["coupe_circuit"] = True
            logging.warning("Retraits : l'annonce temoin %s %s (qui existe) parait introuvable : "
                            "portail suspect, aucune annonce marquee.", temoin["type"], temoin["reference"])
            return bilan

    constats = []
    for annonce in a_lire:
        try:
            constats.append((annonce, lire(session, annonce)))
        except Exception as erreur:
            if type(erreur).__name__ == "Bloque":
                raise
            logging.warning("Retraits : %s %s illisible (%r)", annonce["type"], annonce["reference"], erreur)
        finally:
            time.sleep(PAUSE_PAGE)
    bilan["lues"] = len(constats)
    for annonce, absente in constats:
        resultat = appliquer(db, annonce, absente)
        bilan[resultat] += 1
        ref = f"{annonce['type']} {annonce['reference']}"
        if resultat == "retiree":
            bilan["retirees"].append(ref)
        elif resultat == "remise":
            bilan["remises"].append(ref)
    return bilan


def remettre(db, identifiant: str):
    """Remet a la main UNE annonce retiree, designee par son numero de consultation (le nombre
    "refConsultation=..." de son lien). Avec une reference (ex. 12/AM/2026), on ne remet que si
    une seule annonce retiree la porte : sinon on affiche les choix, pour ne pas en remettre trop.
    Retourne (nombre remis, message)."""
    retirees = list(db.annonces.find({"retiree_le": {"$exists": True},
                                      "$or": [{"ref_consultation": identifiant}, {"reference": identifiant}]}))
    if not retirees:
        return 0, "Aucune annonce retiree avec ce numero ou cette reference."
    if len(retirees) > 1:
        choix = "\n".join(f"  {a['ref_consultation']}  {a['type']} {a['reference']}  {a.get('lien')}" for a in retirees)
        return 0, (f"{len(retirees)} annonces retirees correspondent : relancer avec le numero de "
                   f"consultation de celle a remettre :\n{choix}")
    a = retirees[0]
    db.annonces.update_one({"cle": a["cle"]},
                           {"$set": {"remise_le": maintenant(), "verif_retrait_le": maintenant()},
                            "$unset": {"retiree_le": "", "remplacee_par": "", "absente_le": ""}})
    return 1, f"{a['type']} {a['reference']} ({a['ref_consultation']}) remise : cherchable dans 2 minutes."


def main():
    parser = argparse.ArgumentParser(description="Detecte les annonces retirees du portail")
    parser.add_argument("--limite", type=int, default=MAX_PAR_PASSAGE)
    parser.add_argument("--liste", action="store_true", help="afficher les annonces deja retirees")
    parser.add_argument("--remettre", metavar="NUMERO",
                        help="remettre a la main une annonce retiree (numero de consultation, ex. 1069410)")
    args = parser.parse_args()
    db = connecter()
    if args.remettre:
        print(remettre(db, args.remettre)[1])
        return
    if args.liste:
        for a in db.annonces.find({"retiree_le": {"$exists": True}}).sort("retiree_le", -1):
            print(f"{utc(a['retiree_le']).astimezone():%d/%m %H:%M}  {a['ref_consultation']}  {a['type']} {a['reference']}"
                  + (f"  (remplacee par une republication)" if a.get("remplacee_par") else "")
                  + f"\n      {a.get('lien')}")
        return
    print(f"{len(suspectes(db, 1000))} annonce(s) suspecte(s) a relire.")
    print(passage(creer_session(), db, args.limite))


if __name__ == "__main__":
    main()