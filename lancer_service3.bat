@echo off
rem Service 3 : indexation continue des annonces dans OpenSearch (moteur de recherche).
rem Tache planifiee "Service 3 recherche" (7 h 40 et au demarrage du PC). OpenSearch tourne dans Docker.
cd /d "%~dp0"
if not exist outputs mkdir outputs
title Service 3 - recherche
:boucle
echo [%date% %time%] Demarrage du service 3 >> outputs\lanceur_service3.log
python -m service3_recherche.indexer --continu >> outputs\journal_service3.log 2>&1
if %errorlevel%==0 goto fin
echo [%date% %time%] Arret (code %errorlevel%), redemarrage dans 60 s >> outputs\lanceur_service3.log
python -m commun.notification "⚠️ Service 3 (recherche) s'est arrete (code %errorlevel%) : redemarrage automatique dans 60 s"
timeout /t 60 /nobreak >nul
goto boucle
:fin
echo [%date% %time%] Arret normal >> outputs\lanceur_service3.log
