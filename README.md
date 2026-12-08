# Marchés publics — collecte des annonces et de leurs documents

Plateforme Medias24 de suivi des marchés publics du portail **marchespublics.gov.ma**.

| Service | Rôle | Programme principal |
|---|---|---|
| **Service 1** — collecte | Détecte les nouvelles annonces toutes les 2 min, les enregistre dans MongoDB, produit les Excel du jour | `service1_collecte/temps_reel.py` |
| **Service 2** — documents | Télécharge les fichiers de chaque annonce (avis, PV, résultats, DCE) et les range sur le disque | `service2_documents/service2.py` |

Catégories collectées :

| Code | Catégorie |
|---|---|
| AO | Appels d'offres (annonces de consultation) |
| PV | Extraits de procès-verbaux |
| RD | Résultats définitifs |
| DR | Décisions de résiliation |
| RA | Rapports d'achèvement |

## Fonctionnement

```
Portail ──(toutes les 2 min)──► Service 1 ──► MongoDB "annonces"
                                                   │  annonce pas encore traitée
                                                   ▼
                     Service 2 : lit la page de l'annonce, trouve ses fichiers
                                 ──► MongoDB "documents" (file d'attente)
                                 ──► téléchargeurs en continu ──► documents/<CAT>/<annonce>/
```

- Les deux services ne se parlent pas directement : **MongoDB sert de file d'attente**.
  Si l'un s'arrête, l'autre continue, et le travail reprend où il s'était arrêté.
- **Temps quasi réel** : annonce détectée environ 2 min après sa publication ; fichiers sur
  le disque moins d'une minute après la détection (mesuré le 04/12/2026).
- **Nuit** : les deux services s'arrêtent à 00 h 05 (le portail est indisponible vers minuit)
  et redémarrent seuls à 7 h 30 (service 1) et 7 h 35 (service 2).
- **Export du jour** : chaque matin, liste complète des annonces de la veille, un Excel par
  catégorie, envoyé aussi sur Telegram, puis vérification automatique (aucune annonce ratée).
- **Documents** : téléchargés en flux, vérifiés (taille, zip valide, SHA-256), stockés une
  seule fois s'ils sont identiques entre annonces. Les annonces modifiées (rectificatifs)
  sont relues et leur nouveau DCE est téléchargé.

## Organisation du code

```
commun/               utilisé par tous les services
  session.py            session HTTP, reprises en cas d'erreur réseau
  controle.py           détection des blocages (403/429) et des pages inattendues
  mongo.py              connexion MongoDB (lit le .env), enregistrement sans doublon
  notification.py       messages et fichiers Telegram
  verrou.py             une seule instance de chaque service à la fois

service1_collecte/    service 1 : collecte des annonces
  temps_reel.py         PROGRAMME PRINCIPAL : un cycle toutes les 2 min, arrêt de nuit, export du matin
  collecte.py           collecte des 5 catégories en parallèle (et rattrapage après une panne)
  recherche.py          formulaire de recherche du portail (PRADO), filtre par date
  pagination.py         50 résultats par page et parcours des pages
  lecture_resultats.py  lecture des annonces d'une page de résultats
  nettoyage.py          montants, dates, clé unique, empreinte
  export_jour.py        export complet d'un jour (un Excel par catégorie)
  export_excel.py       mise en forme Excel

service2_documents/   service 2 : documents des annonces
  service2.py           PROGRAMME PRINCIPAL : recherche des fichiers + téléchargeurs en fond
  liens_documents.py    trouve les fichiers d'une annonce (avis, PV, DCE) et les met en file
  telechargeur.py       téléchargeurs en parallèle (2 DCE + 1 avis), vérifications, doublons
  file_documents.py     la file "documents" dans MongoDB (réservation, échecs, outils de maintenance)
  dce.py                retrait et téléchargement d'un DCE
  stockage.py           où et comment ranger les fichiers sur le disque
  pages_detail.py       outil d'étude : sauvegarde une page de détail par catégorie

supervision/          surveiller les services
  surveillance.py       alertes Telegram (lancée toutes les 10 min par Windows)
  bilan_sante.py        vérifie en une commande que tout est en place
  tableau_de_bord.py    page web de suivi : http://localhost:8000

verifications/        prouver que rien n'est raté
  verifier_journee.py   service 1 : toutes les annonces d'un jour ont-elles été captées ?
  verifier_fichiers.py  service 2 : toutes les annonces d'un jour ont-elles leurs fichiers ?
  verifier_chaine.py    services 1 + 2 : délai entre détection et fichier sur le disque
  verifier_estimation.py service 1 : règle de date de mise en ligne (PV, RD, DR, RA)
  tester_service2.py    test complet du service 2 sur quelques annonces

lancer_scraping.bat         lance le service 1 (tâche planifiée 7 h 30)
lancer_service2.bat         lance le service 2 (tâche planifiée 7 h 35)
lancer_surveillance.bat     lance la surveillance (tâche planifiée toutes les 10 min)
lancer_controle_soir.bat    contrôle du service 2 envoyé sur Telegram (tâche planifiée 23 h 30)
```

## Installation

1. Python 3.13 et MongoDB Community Server (installé en service Windows, démarrage automatique).
2. Bibliothèques :
   ```
   pip install -r requirements.txt
   ```
3. **Tesseract** (OCR des PDF scannés), sur le PC serveur seulement, une fois : installateur Windows
   https://github.com/UB-Mannheim/tesseract/wiki, cocher **Arabic** et **French** dans
   « Additional language data », garder `C:\Program Files\Tesseract-OCR`. Vérifier avec
   `python -m service3_recherche.ocr --verifier`. Sans Tesseract, tout marche sauf l'OCR.
4. Configuration : copier `.env.example` en `.env` et le remplir. **Le `.env` ne va jamais sur
   GitHub** (il contient le jeton Telegram et l'identité de retrait des DCE).
5. Tâches planifiées Windows (à adapter au chemin du projet), puis dans le Planificateur,
   cocher « Exécuter même si l'utilisateur n'est pas connecté » :
   ```
   schtasks /Create /TN "Scraping marches publics" /TR "C:\service1-DataScraper\lancer_scraping.bat" /SC DAILY /ST 07:30
   schtasks /Create /TN "Service 2 documents" /TR "C:\service1-DataScraper\lancer_service2.bat" /SC DAILY /ST 07:35
   schtasks /Create /TN "Surveillance services" /TR "C:\service1-DataScraper\lancer_surveillance.bat" /SC MINUTE /MO 10
   schtasks /Create /TN "Controle service 2" /TR "C:\service1-DataScraper\lancer_controle_soir.bat" /SC DAILY /ST 23:30
   ```

## Gestion de tous les services en un fichier

Double-cliquer sur **`gestion.bat`** (ou `gestion.bat demarrer|arreter|maj|etat`) :

| Choix | Effet |
|---|---|
| 1 Démarrer tout | OpenSearch (Docker), services 1, 2, 3 (tâches planifiées), tableau de bord |
| 2 Arrêter tout | arrête les 3 services et le tableau de bord (OpenSearch reste allumé) |
| 3 Mettre à jour | arrêter, `git pull`, bibliothèques, redémarrer, bilan de santé |
| 4 État | bilan de santé et programmes en cours |

Les `lancer_*.bat` restent utilisés par les tâches planifiées : un par service.

## Commandes utiles

Toutes les commandes se lancent depuis la racine du projet.

| Commande | Rôle |
|---|---|
| `uvicorn supervision.tableau_de_bord:app --port 8000` | Tableau de bord, puis ouvrir http://localhost:8000 |
| `python -m supervision.bilan_sante` | Bilan de santé (`--telegram` : envoie aussi un message de test) |
| `python -m verifications.verifier_journee --jour AAAA-MM-JJ` | Service 1 : annonces d'un jour toutes captées ? |
| `python -m verifications.verifier_fichiers --jour AAAA-MM-JJ` | Service 2 : fichiers d'un jour tous présents ? |
| `python -m verifications.verifier_chaine --minutes 60` | Délai et annonces en attente sur la dernière heure |
| `python -m verifications.tester_service2 --avec-dce` | Test complet du service 2 |
| `python -m service2_documents.file_documents --doublons` | Base et disque cohérents ? Fichiers partagés ? |
| `python -m service2_documents.file_documents --reessayer-echecs` | Remet en file les fichiers en échec ou abandonnés |
| `python -m service1_collecte.export_jour --jour jj/mm/aaaa` | Refait l'export Excel d'un jour |
| `python -m commun.notification --excels AAAA-MM-JJ` | Renvoie les Excel d'un jour sur Telegram |
| `python -m service3_recherche.pieces --bilan` | Lecture du texte des fichiers : avancement, OCR compris |
| `python -m service3_recherche.ocr --lire 3` | OCR de 3 pièces scannées maintenant (test) |
| `schtasks /End /TN "Service 2 documents"` puis `schtasks /Run /TN "Service 2 documents"` | Redémarrer le service 2 lancé par la tâche planifiée |

### Anciennes commandes (avant le rangement du 07/12/2026)

| Avant | Maintenant |
|---|---|
| `outils.tableau_de_bord` | `supervision.tableau_de_bord` |
| `outils.surveillance`, `outils.bilan_sante` | `supervision.surveillance`, `supervision.bilan_sante` |
| `outils.verifier_*`, `outils.tester_service2` | `verifications.verifier_*`, `verifications.tester_service2` |
| `service2_documents.etape12_documents_mongo` | `service2_documents.file_documents` |
| `service2_documents.etape13_liens_documents` | `service2_documents.liens_documents` |
| `commun.etape1_session`, `commun.etape8_mongo` | `commun.session`, `commun.mongo` |
| `service1_collecte.etape2_recherche` … `etape9_export_excel` | `recherche`, `lecture_resultats`, `pagination`, `nettoyage`, `export_excel` |

## Fichiers produits (non versionnés)

| Emplacement | Contenu |
|---|---|
| `outputs/<CAT>/annonces_<CAT>_du_AAAA-MM-JJ.xlsx` | **Liste complète** des annonces d'un jour (à transmettre) |
| `outputs/<CAT>/nouveautes_<CAT>_AAAA-MM-JJ.xlsx` | Annonces détectées par le temps réel ce jour-là |
| `outputs/exports_ok/export_AAAA-MM-JJ.ok` | Marqueur : l'export de ce jour a réussi pour les 5 catégories |
| `outputs/journal_temps_reel.log`, `outputs/journal_service2.log` | Journaux des services |
| `outputs/lanceur.log`, `outputs/surveillance.log`, `outputs/controle_soir.log` | Journaux des lanceurs et contrôles |
| `outputs/erreurs/` | Pages du portail en cas de blocage ou de page inattendue |
| `documents/<CAT>/<référence>__<acheteur>_<consultation>/` | Fichiers de chaque annonce |

## Base MongoDB

| Collection | Contenu |
|---|---|
| `annonces` | Une ligne par annonce (clé unique), avec `premiere_vue`, `modifiee_le`, `documents_cherches_le` |
| `versions` | Anciennes versions des annonces modifiées |
| `collectes` | Historique des collectes du service 1 |
| `documents` | Un fichier par ligne : statut (`a_telecharger`, `telecharge`, `echec`, `abandon`), emplacement, SHA-256 |

## Limites connues

- Le portail n'a ni API ni flux : il est interrogé toutes les 2 minutes (*near real-time*),
  avec au plus 4 connexions simultanées et des pauses. Un blocage (403/429) met en pause 30 min.
- Chaque DCE téléchargé enregistre un **retrait** au nom de l'identité du `.env`.
- PV, RD, DR, RA : la date de mise en ligne est déduite de la date affichée (− 1095 jours).
- OCR : seules les 20 premières pages d'un scan sont lues ; l'écriture manuscrite et les tampons
  sont mal reconnus. Les anciens formats `.doc`, `.xls`, ainsi que `.rar` et `.dwg`, ne sont pas lus.
- Un changement de structure du portail peut casser la collecte (voir `outputs/erreurs/`).
