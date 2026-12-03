@echo off
cd /d "%~dp0"
if not exist outputs mkdir outputs
title Scraping marches publics
:boucle
echo [%date% %time%] Demarrage du service >> outputs\lanceur.log
python -m service1_collecte.temps_reel --arret 00:05
if %errorlevel%==0 goto fin
echo [%date% %time%] Plantage (code %errorlevel%), redemarrage dans 60 s >> outputs\lanceur.log
python -m commun.notification "⚠️ Service 1 a plante (code %errorlevel%) : redemarrage automatique dans 60 s"
timeout /t 60 /nobreak >nul
goto boucle
:fin
echo [%date% %time%] Arret normal, relance par la tache planifiee a 7h30 >> outputs\lanceur.log