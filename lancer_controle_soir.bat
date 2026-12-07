@echo off
rem Controle du soir du service 2 : resultat envoye sur Telegram (tache planifiee a 23:30)
cd /d "%~dp0"
python -m verifications.verifier_fichiers --telegram >> outputs\controle_soir.log 2>&1
