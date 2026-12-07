@echo off
rem ======================================================================
rem  gestion.bat : demarrer, arreter, mettre a jour et verifier les services
rem
rem  Double-clic           -> menu
rem  gestion.bat demarrer  -> OpenSearch (Docker) + services 1, 2, 3 + tableau de bord
rem  gestion.bat arreter   -> arrete les 3 services et le tableau de bord (OpenSearch reste allume)
rem  gestion.bat maj       -> arreter, git pull, bibliotheques, redemarrer, bilan de sante
rem  gestion.bat etat      -> bilan de sante + programmes en cours
rem
rem  Les services sont lances par les taches planifiees (en arriere-plan, comme
rem  chaque matin). Au redemarrage, le service 1 rattrape seul les annonces
rem  publiees pendant l'arret, et le service 2 reprend sa file.
rem ======================================================================
setlocal
cd /d "%~dp0"
set ACTION=%~1

if /i "%ACTION%"=="demarrer" goto demarrer
if /i "%ACTION%"=="arreter"  goto arreter
if /i "%ACTION%"=="maj"      goto maj
if /i "%ACTION%"=="etat"     goto etat

echo.
echo   Marches publics - gestion des services
echo   --------------------------------------
echo   1  Demarrer tout     (services 1, 2, 3 et tableau de bord)
echo   2  Arreter tout
echo   3  Mettre a jour     (arreter, git pull, redemarrer, verifier)
echo   4  Etat              (bilan de sante)
echo   5  Quitter
echo.
choice /c 12345 /n /m "  Ton choix (1-5) : "
if errorlevel 5 goto fin
if errorlevel 4 goto etat
if errorlevel 3 goto maj
if errorlevel 2 goto arreter
if errorlevel 1 goto demarrer
goto fin

:demarrer
call :_demarrer
goto fin

:arreter
call :_arreter
python -m commun.notification "Services 1, 2 et 3 arretes a la main (gestion.bat)"
goto fin

:maj
echo.
echo [1/5] Arret des services...
call :_arreter
echo.
echo [2/5] Recuperation du code (git pull)...
git pull
if errorlevel 1 (
    echo.
    echo   ATTENTION : git pull a echoue. Les services sont relances avec l'ancien code.
    echo   Regarde le message ci-dessus, puis corrige avant de recommencer.
)
echo.
echo [3/5] Bibliotheques (pip)...
python -m pip install -q -r requirements.txt
echo.
echo [4/5] Redemarrage...
call :_demarrer
echo.
echo [5/5] Bilan de sante dans 60 s (le temps que les services demarrent)...
ping -n 61 127.0.0.1 >nul
python -m supervision.bilan_sante
goto fin

:etat
echo.
python -m supervision.bilan_sante
echo.
echo Programmes en cours :
powershell -NoProfile -Command "$t = Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.Name -eq 'python.exe' -and $_.CommandLine -match 'service1_collecte.temps_reel|service2_documents.service2|service3_recherche.indexer|tableau_de_bord' }; if ($t) { $t | ForEach-Object { '  ' + ($_.CommandLine -replace '^.*?-m ', '') } } else { '  aucun' }"
goto fin

rem ----------------------------------------------------------------------
:_demarrer
echo Demarrage d'OpenSearch (Docker)...
docker compose -f service3_recherche/docker-compose.yml up -d >nul 2>&1
if errorlevel 1 echo   ATTENTION : Docker ne repond pas. Ouvre Docker Desktop : la recherche demarrera quand il sera pret.
echo Demarrage du service 1...
schtasks /Run /TN "Scraping marches publics" >nul
if errorlevel 1 echo   ERREUR : tache "Scraping marches publics" introuvable
ping -n 6 127.0.0.1 >nul
echo Demarrage du service 2...
schtasks /Run /TN "Service 2 documents" >nul
if errorlevel 1 echo   ERREUR : tache "Service 2 documents" introuvable
echo Demarrage du service 3 (recherche)...
schtasks /Run /TN "Service 3 recherche" >nul
if errorlevel 1 echo   ERREUR : tache "Service 3 recherche" introuvable
echo Demarrage du tableau de bord (fenetre reduite) : http://localhost:8000
start "Tableau de bord" /min cmd /k python -m uvicorn supervision.tableau_de_bord:app --port 8000
echo Fait. Messages de demarrage attendus sur Telegram.
goto :eof

:_arreter
rem 1) les taches planifiees
schtasks /End /TN "Scraping marches publics" >nul 2>&1
schtasks /End /TN "Service 2 documents" >nul 2>&1
schtasks /End /TN "Service 3 recherche" >nul 2>&1
rem 2) les fenetres lancees a la main : d'abord les .bat (sinon ils relancent le service), puis python
powershell -NoProfile -Command "$m = 'lancer_scraping|lancer_service2|lancer_service3|service1_collecte.temps_reel|service2_documents.service2|service3_recherche.indexer|tableau_de_bord'; $p = Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -match $m } | Sort-Object { if ($_.Name -eq 'cmd.exe') {0} else {1} }; foreach ($x in $p) { Write-Host ('  arret : ' + ($x.CommandLine -replace '^.*?(lancer_\w+\.bat|-m [\w.:]+).*$', '$1')); Stop-Process -Id $x.ProcessId -Force -ErrorAction SilentlyContinue }; if (-not $p) { Write-Host '  (rien a arreter)' }"
echo Services arretes.
goto :eof

:fin
echo.
rem pause seulement avec le menu (double-clic), pas quand une action est donnee
if "%ACTION%"=="" pause
endlocal
