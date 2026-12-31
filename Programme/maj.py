"""Accès Cours — mise à jour par GitHub. Version 1.1

Au lancement : si le dépôt est en avance, sa version est installée. Rien n'est
jamais envoyé d'ici, donc aucun jeton. C'est le numéro de version.json qui
décide, jamais la date des fichiers : iCloud et les copies changent les dates.
"""
import hashlib, json, logging, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

import requests

SOURCE = Path(__file__).resolve().parent
LOURD = Path(os.environ.get("ACCES_COURS_LOURD") or SOURCE.parent)
DONNEES = LOURD / "donnees"
GARDE = DONNEES / "anciens-programmes"
DEPOT = "ioklgjgjhy/acces-cours"
BRANCHE = "main"
BRUT = "https://raw.githubusercontent.com"
FICHIERS = {"app.py": "Programme/app.py", "ui.html": "Programme/ui.html", "synchro.py": "Programme/synchro.py",
            "maj.py": "Programme/maj.py", "LISEZ-MOI.md": "README.md"}
FICHE = "version.json"
ETAT = {"message": "", "ok": True}
log = logging.getLogger("cours")


def dire(message, ok=True):
    ETAT.update(message=message, ok=ok)
    (log.info if ok else log.warning)("Mise à jour : %s", message)


def numero(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "0")))


def sha(b):
    return hashlib.sha256(b).hexdigest()


def fiche_locale():
    try:
        return json.loads((SOURCE / FICHE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def lire_depot(chemin):
    r = requests.get(f"{BRUT}/{DEPOT}/{BRANCHE}/{chemin}", timeout=30, headers={"Cache-Control": "no-cache"})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.content


# ---------- Recevoir ----------

def essayer(dossier):
    """Démarre la nouvelle version à blanc : elle doit se charger entièrement avant d'être installée."""
    uv = LOURD / "uv"
    cmd = [str(uv), "run", "--python", "3.12", "--managed-python"] if uv.exists() else [sys.executable]
    p = subprocess.run(cmd + [str(dossier / "app.py"), "--verifier"], capture_output=True, text=True, timeout=1200)
    if p.returncode or "VERSION PRETE" not in p.stdout:
        raise RuntimeError("la nouvelle version ne démarre pas, l'actuelle est gardée (%s)"
                           % (p.stderr.strip().splitlines() or ["code %d" % p.returncode])[-1][:200])


def installer(fiche):
    v = fiche["version"]
    attendus = fiche.get("fichiers") or {}
    if not {"app.py", "ui.html"} <= set(attendus) or not set(attendus) <= set(FICHIERS):
        raise RuntimeError("la fiche de la version %s est incomplète" % v)
    neuf = Path(tempfile.mkdtemp(prefix="maj-", dir=DONNEES))
    try:
        for nom, s in attendus.items():
            b = lire_depot(FICHIERS[nom])
            if b is None or sha(b) != s:
                raise RuntimeError("%s n'est pas encore complet sur GitHub, nouvel essai au prochain lancement" % nom)
            (neuf / nom).write_bytes(b)
        (neuf / FICHE).write_text(json.dumps(fiche, ensure_ascii=False, indent=1), encoding="utf-8")
        essayer(neuf)
        noms = list(attendus) + [FICHE]
        garde = GARDE / ("%s du %s" % (fiche_locale().get("version", "avant"), time.strftime("%Y-%m-%d %Hh%M%S")))
        garde.mkdir(parents=True)
        for nom in noms:
            if (SOURCE / nom).exists():
                shutil.copy2(SOURCE / nom, garde / nom)
        try:
            for nom in noms:
                os.replace(neuf / nom, SOURCE / nom)
        except OSError:
            for nom in noms:
                if (garde / nom).exists():
                    shutil.copy2(garde / nom, SOURCE / nom)
            raise
    finally:
        shutil.rmtree(neuf, ignore_errors=True)
    dire("version %s installée, elle servira au prochain lancement." % v)


def au_lancement():
    try:
        ici = fiche_locale()
        b = lire_depot("Programme/" + FICHE)
        la = json.loads(b) if b else {}
        vi, vl = numero(ici.get("version")), numero(la.get("version"))
        if vl > vi:
            dire("version %s en cours d'installation…" % la["version"])
            installer(la)
        else:
            dire("à jour, version %s." % ici.get("version", "?"))
    except requests.RequestException:
        dire("GitHub injoignable, nouvel essai au prochain lancement.", False)
    except Exception as e:
        dire(str(e), False)
