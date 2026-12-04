@echo off
cd /d "%~dp0"
if not exist outputs mkdir outputs
title Service 2 - documents
:boucle
echo [%date% %time%] Demarrage du service 2 >> outputs\lanceur_service2.log
python -m service2_documents.service2 --avec-dce --arret 00:05
if %errorlevel%==0 goto fin
echo [%date% %time%] Plantage (code %errorlevel%), redemarrage dans 60 s >> outputs\lanceur_service2.log
python -m commun.notification "⚠️ Service 2 a plante (code %errorlevel%) : redemarrage automatique dans 60 s"
timeout /t 60 /nobreak >nul
goto boucle
:fin
echo [%date% %time%] Arret normal >> outputs\lanceur_service2.log