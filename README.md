# Service 1 — Collecte des annonces des marchés publics

Collecte automatique des annonces du portail **marchespublics.gov.ma** pour 5 catégories :

| Code | Catégorie |
|---|---|
| AO | Appels d'offres (annonces de consultation) |
| PV | Extraits de procès-verbaux |
| RD | Résultats définitifs |
| DR | Décisions de résiliation |
| RA | Rapports d'achèvement |

## Fonctionnement

```
Portail  ->  Scraping (50 annonces/page)  ->  Nettoyage (clé unique + empreinte)  ->  MongoDB (sans doublon)  ->  Excel
```

- **Temps réel** : un cycle toutes les 2 minutes (tous les AO du jour + 2 premières pages des autres catégories).
- **Export du jour** : liste complète des annonces mises en ligne un jour donné, un Excel par catégorie.
  Produit automatiquement après minuit pour la veille.
- **Date de mise en ligne** : AO = filtre du portail ; PV, RD, DR, RA = date affichée par le portail − 1095 jours
  (vérifié : écart < 5 min).

## Installation

1. Python 3.13 et MongoDB Community Server (installé en service Windows).
2. Bibliothèques :
   ```
   pip install -r requirements.txt
   ```
3. Configuration : copier `.env.example` en `.env` et l'adapter (nom de la base MongoDB, etc.).

## Commandes

| Commande | Rôle |
|---|---|
| `lancer_scraping.bat` | **Utilisation normale** : temps réel de 7h30 à 00h30, relance automatique en cas de plantage |
| `python temps_reel.py` | Temps réel sans fin (`--cycles N`, `--arret 00:30`, `--details`, `--pages N`, `--workers N`) |
| `python export_jour.py` | Excel complets de la veille (`--jour jj/mm/aaaa` pour une autre date) |
| `python collecte.py` | Une collecte unique des 5 catégories (`--pages N`, `--categories AO,PV`) |
| `python tester_temps_reel.py` | Test : complétude, détection, doublons |
| `python verifier_estimation.py --debut "jj/mm/aaaa hh:mm" --fin "..."` | Vérifie la date de mise en ligne estimée |

Démarrage automatique chaque jour à 7h30 (Windows) :
```
schtasks /create /tn "Scraping marches publics" /sc daily /st 07:30 /tr "C:\chemin\lancer_scraping.bat"
```

## Fichiers produits (`outputs/`)

| Fichier | Contenu |
|---|---|
| `AO/nouveautes_AO_2026-12-02.xlsx` | Annonces détectées par le temps réel ce jour-là |
| `AO/annonces_AO_du_2026-12-02.xlsx` | **Liste complète** des annonces mises en ligne ce jour-là (à transmettre) |
| `journal_temps_reel.log` | Journal du service (un fichier par jour, 30 jours) |
| `lanceur.log` | Démarrages et arrêts du `.bat` |
| `erreurs/` | Pages du portail en cas de blocage ou de page inattendue |

## Base MongoDB

| Collection | Contenu |
|---|---|
| `annonces` | Une ligne par annonce (clé unique), avec `premiere_vue` (date de détection) |
| `versions` | Anciennes versions des annonces modifiées |
| `collectes` | Historique des collectes (nouvelles, modifiées, inchangées) |

## Organisation du code

| Fichier | Rôle |
|---|---|
| `etape1_session.py` | Session HTTP, reprises en cas d'erreur |
| `etape2_recherche.py` | Recherche par catégorie (formulaire PRADO, filtre par date) |
| `etape3_parse.py` | Lecture des annonces d'une page |
| `etape4_pagination.py` | 50 résultats par page et parcours des pages |
| `etape5_nettoyage.py` | Montants, dates, clé unique, empreinte |
| `etape8_mongo.py` | Enregistrement MongoDB sans doublon |
| `etape9_export_excel.py` | Mise en forme Excel |
| `controle.py` | Détection des blocages et des pages inattendues |
| `collecte.py` | Collecte des 5 catégories en parallèle |
| `temps_reel.py` | Boucle temps réel |
| `export_jour.py` | Export complet d'un jour |

## Limites connues

- Le portail n'a ni API ni flux : interrogation toutes les 2 minutes (*near real-time*).
- PV, RD, DR, RA : le filtre par date du portail n'est pas appliqué aux requêtes du script ;
  la date est déduite de la date affichée.
- Un changement de structure du portail peut casser la collecte (voir `outputs/erreurs/`).