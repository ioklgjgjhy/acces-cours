"""Accès Cours — mise à jour par GitHub. Version 1.3

Au lancement, puis de temps en temps quand l'application ne fait rien : si le dépôt
est en avance, sa version est installée et l'application redémarre. Rien n'est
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
API = "https://api.github.com"
FICHIERS = {"app.py": "Programme/app.py", "ui.html": "Programme/ui.html", "synchro.py": "Programme/synchro.py",
            "maj.py": "Programme/maj.py", "LISEZ-MOI.md": "README.md"}
FICHE = "version.json"
ETAT = {"message": "", "ok": True, "phase": "cherche"}
REF = {"v": BRANCHE}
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


def choisir_version():
    """Vise l'envoi exact le plus récent : l'adresse générale peut rendre d'anciens fichiers pendant 5 minutes."""
    REF["v"] = BRANCHE
    try:
        r = requests.get(f"{API}/repos/{DEPOT}/commits/{BRANCHE}", timeout=6,
                         headers={"Accept": "application/vnd.github.sha"})
        if r.status_code == 200 and re.fullmatch(r"[0-9a-f]{40}", r.text.strip()):
            REF["v"] = r.text.strip()
    except requests.RequestException:
        pass


def lire_depot(chemin, delai=30):
    r = requests.get(f"{BRUT}/{DEPOT}/{REF['v']}/{chemin}", timeout=delai, headers={"Cache-Control": "no-cache"})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.content


# ---------- Recevoir ----------

def besoins(f):
    """La liste des outils demandés, en tête d'app.py."""
    m = re.match(r"# /// script\n(?:#.*\n)*?# ///\n", Path(f).read_text(encoding="utf-8"))
    return m[0] if m else None


def essayer(dossier):
    """Démarre la nouvelle version à blanc : elle doit se charger entièrement avant d'être installée."""
    uv = LOURD / "uv"
    # Mêmes outils qu'aujourd'hui : on essaie avec l'environnement en place, en quelques secondes.
    pareil = (SOURCE / "app.py").exists() and besoins(dossier / "app.py") == besoins(SOURCE / "app.py")
    cmd = [sys.executable] if pareil or not uv.exists() else [str(uv), "run", "--python", "3.12", "--managed-python"]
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
    dire("version %s installée, elle sert dès le prochain démarrage." % v)


def nouveaute():
    """Regarde sans rien installer ni rien afficher si le dépôt est en avance."""
    try:
        choisir_version()
        b = lire_depot("Programme/" + FICHE, 8)
        return bool(b) and numero(json.loads(b).get("version")) > numero(fiche_locale().get("version"))
    except (requests.RequestException, ValueError):
        return False


def au_lancement():
    """ETAT["phase"] suit le travail : cherche, installe, prete (à redémarrer), puis finie."""
    phase = "finie"
    try:
        ici = fiche_locale()
        choisir_version()
        b = lire_depot("Programme/" + FICHE, 8)
        la = json.loads(b) if b else {}
        vi, vl = numero(ici.get("version")), numero(la.get("version"))
        if vl > vi:
            dire("version %s en cours d'installation…" % la["version"])
            ETAT.update(phase="installe", nouvelle=la["version"])
            installer(la)
            phase = "prete"
        else:
            dire("à jour, version %s." % ici.get("version", "?"))
    except requests.RequestException:
        dire("GitHub injoignable, nouvel essai au prochain lancement.", False)
    except Exception as e:
        dire(str(e), False)
    finally:
        ETAT["phase"] = phase


# ---------- Redémarrer ----------

RELANCE = """for i in $(seq 1 60); do kill -0 "$1" 2>/dev/null || break; sleep 0.5; done
for i in 1 2 3; do
  sleep 1
  if [ -n "$4" ]; then "$2" -g "$3" --args "$4"; else "$2" "$3"; fi
  sleep 8
  /usr/bin/pgrep -f 'source/[a]pp.py' >/dev/null && exit 0
done"""


def lanceur_en_cours():
    """Le numéro du lanceur : l'application n'est vraiment fermée que quand lui aussi a fini."""
    pid = os.getpid()
    for _ in range(4):
        r = subprocess.run(["/bin/ps", "-o", "ppid=", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
        parent, _, commande = r.stdout.strip().partition(" ")
        if "MacOS/lancer" in commande:
            return pid
        if not parent.isdigit() or int(parent) <= 1:
            break
        pid = int(parent)
    return os.getpid()


def preparer_redemarrage(app, ouvrir="/usr/bin/open", place=""):
    """Programme la réouverture de l'application. Une seule fois par version : jamais de boucle.
    « place » : vide pour revenir devant, sinon --derriere ou --reduite."""
    v = fiche_locale().get("version")
    trace = DONNEES / "maj-redemarrage.json"
    try:
        if json.loads(trace.read_text(encoding="utf-8")).get("version") == v:
            return False
    except (OSError, ValueError):
        pass
    trace.write_text(json.dumps({"version": v}), encoding="utf-8")
    subprocess.Popen(["/bin/bash", "-c", RELANCE, "relance", str(lanceur_en_cours()), ouvrir, str(app), place],
                     start_new_session=True, cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    log.info("Mise à jour : redémarrage avec la version %s", v)
    return True
