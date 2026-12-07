@echo off
rem Surveillance des services 1 et 2 : lancee toutes les 10 min par le Planificateur de taches.
rem Alerte Telegram si un service est arrete, si l'export de la veille n'a pas reussi, etc.
cd /d "%~dp0"
if not exist outputs mkdir outputs
python -m supervision.surveillance >> outputs\surveillance.log 2>&1