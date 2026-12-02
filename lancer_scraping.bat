@echo off
REM Lance la collecte temps reel de 7h30 a 00h30.
REM - arret normal (heure d'arret ou Ctrl+C) : le .bat se termine, la tache de 7h30 relancera
REM - plantage (code d'erreur) : relance automatique apres 60 s
cd /d "%~dp0"
if not exist outputs mkdir outputs
title Scraping marches publics

:boucle
echo [%date% %time%] Demarrage du service >> outputs\lanceur.log
python -m service1_collecte.temps_reel --arret 00:30
if %errorlevel%==0 goto fin
echo [%date% %time%] Plantage (code %errorlevel%), redemarrage dans 60 s >> outputs\lanceur.log
timeout /t 60 /nobreak >nul
goto boucle

:fin
echo [%date% %time%] Arret normal, relance par la tache planifiee a 7h30 >> outputs\lanceur.log