"""Range le projet en dossiers (une seule fois) et corrige les imports.

    commun/              code partage par les services
    service1_collecte/   service 1 : collecte des annonces
    service2_documents/  service 2 : gestion des documents
    outils/              tests, verifications, tableau de bord

Lancement (a la racine du projet, service ARRETE sur ce PC) :
    python reorganiser.py            -> montre ce qui va changer, sans rien toucher
    python reorganiser.py --appliquer
"""
import argparse
import re
import subprocess
from pathlib import Path

DOSSIERS = {
    "commun": ["etape1_session", "controle", "etape8_mongo"],
    "service1_collecte": ["etape2_recherche", "etape3_parse", "etape4_pagination",
                          "etape5_nettoyage", "etape9_export_excel",
                          "collecte", "temps_reel", "export_jour"],
    "service2_documents": ["etape10_pages_detail"],
    "outils": ["diagnostic", "tester_temps_reel", "verifier_estimation",
               "verifier_journee", "tableau_de_bord"],
}
# module -> dossier
PAQUET = {m: d for d, modules in DOSSIERS.items() for m in modules}
RACINE = Path(".")


def corriger_imports(texte: str) -> str:
    # from etape1_session import X  ->  from commun.etape1_session import X
    texte = re.sub(r"^(\s*)from (\w+) import ",
                   lambda m: f"{m[1]}from {PAQUET[m[2]]}.{m[2]} import " if m[2] in PAQUET else m[0],
                   texte, flags=re.MULTILINE)
    # import etape5_nettoyage  ->  from service1_collecte import etape5_nettoyage
    texte = re.sub(r"^(\s*)import (\w+)\s*$",
                   lambda m: f"{m[1]}from {PAQUET[m[2]]} import {m[2]}" if m[2] in PAQUET else m[0],
                   texte, flags=re.MULTILINE)
    # Aide dans les docstrings : python temps_reel.py -> python -m service1_collecte.temps_reel
    texte = re.sub(r"python (\w+)\.py",
                   lambda m: f"python -m {PAQUET[m[1]]}.{m[1]}" if m[1] in PAQUET else m[0], texte)
    texte = texte.replace("uvicorn tableau_de_bord:app", "uvicorn outils.tableau_de_bord:app")
    # le .env reste a la racine du projet
    texte = texte.replace('Path(__file__).with_name(".env")',
                          'Path(__file__).resolve().parent.parent / ".env"')
    return texte


def deplacer(source: Path, cible: Path, git: bool):
    if git:
        subprocess.run(["git", "mv", str(source), str(cible)], check=True)
    else:
        source.rename(cible)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--appliquer", action="store_true")
    args = parser.parse_args()
    git = (RACINE / ".git").exists()

    deplacements = [(RACINE / f"{m}.py", RACINE / d / f"{m}.py")
                    for m, d in PAQUET.items() if (RACINE / f"{m}.py").exists()]
    absents = [m for m in PAQUET if not (RACINE / f"{m}.py").exists()]
    restent = sorted(p.name for p in RACINE.glob("*.py")
                     if p.stem not in PAQUET and p.name != "reorganiser.py")

    for source, cible in deplacements:
        print(f"  {source.name:<28} -> {cible.parent.name}/")
    if absents:
        print("Pas trouves (ignores) :", ", ".join(absents))
    if restent:
        print("Restent a la racine :", ", ".join(restent))
    if not args.appliquer:
        print("\nRien n'a ete modifie. Relancez avec --appliquer.")
        return

    for dossier in DOSSIERS:
        (RACINE / dossier).mkdir(exist_ok=True)
        (RACINE / dossier / "__init__.py").touch()
    for source, cible in deplacements:
        deplacer(source, cible, git)

    fichiers = [c for _, c in deplacements] + [RACINE / r for r in restent]
    for fichier in fichiers:
        ancien = fichier.read_text(encoding="utf-8")
        nouveau = corriger_imports(ancien)
        if nouveau != ancien:
            fichier.write_text(nouveau, encoding="utf-8")
            print(f"  imports corriges : {fichier}")

    bat = RACINE / "lancer_scraping.bat"
    if bat.exists():
        texte = bat.read_text(encoding="utf-8")
        nouveau = texte.replace("python temps_reel.py", "python -m service1_collecte.temps_reel")
        if nouveau != texte:
            bat.write_text(nouveau, encoding="utf-8")
            print("  lancer_scraping.bat mis a jour")
    print("\nTermine. Testez avant de faire git commit (voir les commandes de test).")


if __name__ == "__main__":
    main()