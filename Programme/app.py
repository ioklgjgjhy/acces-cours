# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = [
#   "mlx-whisper",
#   "python-docx",
#   "pymupdf",
#   "imageio-ffmpeg",
#   "requests",
#   "keyring",
#   "pyobjc-framework-ScreenCaptureKit",
#   "pyobjc-framework-AVFoundation",
#   "pyobjc-framework-CoreMedia",
#   "pyobjc-framework-libdispatch",
#   "pyobjc-framework-Quartz",
#   "pyobjc-framework-LocalAuthentication",
#   "pywebview",
# ]
# ///
import os, re, sys, time, json, queue, shutil, hashlib, logging, plistlib, threading, subprocess, traceback, unicodedata
from logging.handlers import RotatingFileHandler
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

# Le lanceur ne met en place qu'app.py et ui.html : les autres fichiers suivent le même chemin ici.
for _nom in ("synchro.py", "maj.py", "version.json"):
    try:
        _la = Path(__file__).resolve().parent / _nom
        _neuf = Path(os.environ.get("ACCES_COURS_PROG") or _la.parent) / _nom
        if _neuf != _la and _neuf.stat().st_blocks and (
                not _la.exists() or _neuf.stat().st_mtime > _la.stat().st_mtime):
            shutil.copy2(_neuf, _la)
    except OSError:
        pass
try:
    import synchro
except ImportError:
    synchro = None      # synchro.py absent : tout le reste fonctionne
try:
    import maj
except ImportError:
    maj = None

# Le code peut tourner depuis une copie hors d'iCloud : le dossier des cours
# est alors indiqué par le lanceur. Sans cela, c'est celui du fichier.
SOURCE = Path(__file__).resolve().parent
PROG = Path(os.environ.get("ACCES_COURS_PROG") or SOURCE)
RACINE = PROG.parent
ENREG = RACINE / "Enregistrements"
ENREG.mkdir(exist_ok=True)
# Les cours de l'École du Louvre vivent à part, pour que personne ne se mélange.
POUR_MAMAN = RACINE / "Pour maman"


def enreg():
    """Le dossier où ranger : celui du lycée, ou celui de l'École du Louvre."""
    if au_louvre():
        POUR_MAMAN.mkdir(exist_ok=True)
        return POUR_MAMAN
    return ENREG
# Deux emplacements, pour deux raisons :
#  - OUTILS, dans le dossier du programme : petits fichiers (journaux, état, ffmpeg),
#    là où on peut les lire facilement ;
#  - LOURD, hors du Bureau : cache uv, Python et modèles, plusieurs gigaoctets.
#    Le Bureau est synchronisé par iCloud, qui décharge les gros fichiers et casse l'environnement.
OUTILS = PROG / ".outils"
OUTILS.mkdir(parents=True, exist_ok=True)
# iCloud ne synchronise pas ce qui porte l'extension « .nosync » : le cache Python et les
# modèles y restent donc locaux, sans encombrer l'espace iCloud ni risquer d'être déchargés.
LOURD = Path(os.environ.get("ACCES_COURS_LOURD") or (PROG / ".outils.nosync"))
# Les fichiers de travail vivent hors d'iCloud : un journal ou un index
# déchargé bloquait le démarrage. Ceux qui existaient déjà sont repris.
DONNEES = LOURD / "donnees"
DONNEES.mkdir(parents=True, exist_ok=True)


def a_demeure(nom):
    """Le fichier, hors d'iCloud. S'il n'existe que dans l'ancien dossier, on
    l'y recopie une fois, sans jamais perdre ce qui était là."""
    neuf = DONNEES / nom
    if not neuf.exists():
        vieux = PROG / nom
        try:
            if vieux.exists() and vieux.stat().st_blocks:
                shutil.copy2(vieux, neuf)
        except OSError:
            pass
    return neuf
try:
    LOURD.mkdir(parents=True, exist_ok=True)
except OSError:
    LOURD = OUTILS
REGLAGES = a_demeure("reglages.json")
ORIGINES = a_demeure("origines.json")
INDEX = a_demeure("cours.json")
A_NOMMER = PROG / "a-nommer.json"   # cours enregistrés en direct dont le site n'a pas encore donné le libellé
A_PDF = PROG / "pdf-manquants.json"  # cours dont les diapositives n'ont pas encore pu être récupérées
ETAT_AUTO = OUTILS / "etat-auto.json"
TZ = ZoneInfo("Europe/Paris")

SITE = "https://maclasse.baac-to-school.fr"
# Le lycée a une seconde adresse, de secours. Même salle, même connexion :
# si la première ne répond plus, on passe à l'autre sans rien demander.
SITE_SECOURS = "https://ma-classe.baac-to-school.fr"
SALLE = "baa-csg-1no-fsb"
MODELES = {
    "turbo": ("mlx-community/whisper-large-v3-turbo", 1.62e9, "large-v3-turbo (le plus précis)"),
    "medium": ("mlx-community/whisper-medium-mlx", 1.53e9, "medium"),
    "small": ("mlx-community/whisper-small-mlx", 0.49e9, "small (le plus léger)"),
}


def materiel():
    def sysctl(c):
        try:
            return subprocess.run(["sysctl", "-n", c], capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:
            return ""
    ram = int(sysctl("hw.memsize") or 0) / 1e9
    return (sysctl("machdep.cpu.brand_string") or "Mac"), round(ram)


def choisir_modele():
    choix = lire_reglages().get("modele", "auto")
    if choix in MODELES:
        return choix
    puce, ram = materiel()
    if ram >= 8:
        return "turbo"
    return "small" if ram < 6 else "medium"
AGENT = "fr.transcription-cours.auto"
PLIST = Path.home() / "Library/LaunchAgents" / f"{AGENT}.plist"
AGENT_ESSAI = AGENT + ".essai"
PLIST_ESSAI = Path.home() / "Library/LaunchAgents" / f"{AGENT_ESSAI}.plist"

NOMS = {"M": "Maths", "F": "Français", "PC": "Physique-Chimie", "HG-EMC": "Histoire-Géo",
        "ES": "Enseignement scientifique", "M-ES": "Maths-Enseignement scientifique",
        "A": "Anglais"}
EDT = {
    (0, 10): "PC", (0, 12): "PC", (0, 14): "M", (0, 15): "F",
    (1, 10): "A", (1, 14): "M", (1, 15): "HG-EMC", (1, 16): "M-ES",
    (2, 9): "F", (2, 10): "M", (2, 12): "M", (2, 14): "ES",
    (3, 10): "PC", (3, 11): "PC", (3, 12): "A", (3, 14): "ES", (3, 15): "F", (3, 16): "M-ES",
    (4, 11): "HG-EMC", (4, 12): "A", (4, 14): "HG-EMC", (4, 15): "F",
}
CODES = {v: k for k, v in NOMS.items()}
ANCIENS = {"Histoire-Géo-EMC": "Histoire-Géo"}
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
        "novembre", "décembre"]
MOIS_C = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]
JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
HALLUCINATIONS = re.compile(r"sous-titr|radio-canada|amara\.org|merci d'avoir regardé|abonnez-vous|"
                            r"sous titres|st'? ?501|transcription par", re.I)

_h = RotatingFileHandler(DONNEES / "journal.txt", maxBytes=5_000_000, backupCount=1, encoding="utf-8")
_h.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
log = logging.getLogger("cours")
log.setLevel(logging.INFO)
log.addHandler(_h)


def bloc_cours(debut):
    """(début, fin théorique, code) du bloc de cours de même matière qui se suivent."""
    code = EDT.get((debut.weekday(), debut.hour))
    if not code:
        return debut, debut + timedelta(minutes=45), None
    d = debut
    while EDT.get((d.weekday(), d.hour - 1)) == code:
        d -= timedelta(hours=1)
    f = debut
    while EDT.get((f.weekday(), f.hour + 1)) == code:
        f += timedelta(hours=1)
    return d, f + timedelta(minutes=45), code


def matiere(dt):
    h = (dt + timedelta(minutes=30)).hour
    code = EDT.get((dt.weekday(), h))
    return NOMS[code] if code else None


def dossier_mat(mat):
    if au_louvre():
        d = enreg()
    else:
        d = enreg() / (mat or "Autres").replace("/", "-")
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------- Nom des cours et index ----------
# Le nom d'un fichier est fait pour être lu : « CSVT1-1 — jeu 26 nov ».
# Il ne porte donc plus toute l'information. La vérité est dans cours.json,
# qui associe chaque nom à sa date exacte, sa matière, son libellé et son origine.
# Si cours.json disparaît, on sait encore retrouver l'essentiel : le dossier donne
# la matière, le nom donne le jour et le mois, la date du fichier donne l'année.

JOURS_C = ["lun", "mar", "mer", "jeu", "ven", "sam", "dim"]
MOIS_N = ["janv", "févr", "mars", "avr", "mai", "juin", "juil", "août", "sept", "oct", "nov", "déc"]
_INDEX = {"d": None}


def lire_index():
    """Si cours.json est abîmé, on se rabat sur la sauvegarde avant de repartir
    de zéro : perdre la mémoire des cours serait pire que tout."""
    if _INDEX["d"] is None:
        for f in (INDEX, INDEX.with_name(INDEX.stem + ".sauvegarde" + INDEX.suffix)):
            try:
                if f.exists():
                    d = json.loads(f.read_text())
                    if isinstance(d, dict) and d:
                        if f is not INDEX:
                            log.warning("cours.json abîmé : repris depuis la sauvegarde (%d cours)", len(d))
                        _INDEX["d"] = d
                        return _INDEX["d"]
            except Exception:
                log.warning("Lecture de %s impossible", f.name)
        _INDEX["d"] = {}
    return _INDEX["d"]


_ECRITURE = threading.Lock()


def ecrire_sur(chemin, texte, garder=0):
    """Écrit sans jamais abîmer ce qui existe : on écrit à côté, on vérifie,
    puis on remplace d'un coup. Une coupure de courant au mauvais moment laisse
    l'ancien fichier intact. Avec « garder », on conserve des sauvegardes."""
    chemin = Path(chemin)
    # Plusieurs tâches écrivent en même temps : chacune son tour, et un nom propre à ce processus.
    tmp = chemin.with_name("~%d-%s" % (os.getpid(), chemin.name))
    with _ECRITURE:
        tmp.write_text(texte, encoding="utf-8")
        if tmp.stat().st_size != len(texte.encode("utf-8")):
            tmp.unlink(missing_ok=True)
            raise OSError("écriture incomplète de %s" % chemin.name)
        if garder and chemin.exists():
            try:
                vieux = chemin.with_name(chemin.stem + ".sauvegarde" + chemin.suffix)
                shutil.copy2(chemin, vieux)
            except OSError:
                pass
        os.replace(tmp, chemin)


def ecrire_index():
    """cours.json est la mémoire du programme : date, matière et libellé de
    chaque cours. On ne l'écrase jamais à moitié, et on en garde une copie."""
    try:
        d = lire_index()
        if not d:
            log.warning("cours.json vide : écriture refusée pour ne rien perdre")
            return
        ecrire_sur(INDEX, json.dumps(d, ensure_ascii=False, indent=1, sort_keys=True), garder=1)
    except OSError as e:
        log.warning("Écriture de cours.json : %s", e)


def noter_cours(base, dt=None, mat=None, libelle=None, origine=None, rid=None, duree=None):
    e = lire_index().setdefault(base, {})
    if dt is not None:
        e["dt"] = dt.isoformat()
    if mat is not None:
        e["mat"] = mat
    if libelle is not None:
        e["libelle"] = libelle
    if origine is not None:
        e["origine"] = origine
    if rid is not None:
        e["id"] = rid
    if duree is not None:
        e["duree_prevue"] = duree
    ecrire_index()
    return e


def oublier_cours(base):
    if lire_index().pop(base, None) is not None:
        ecrire_index()


def renommer_index(ancien, neuf):
    """Déplace l'entrée et garde la trace de l'ancien nom, pour retrouver les copies déjà archivées."""
    d = lire_index()
    if ancien in d:
        e = d.pop(ancien)
        alias = [a for a in e.get("alias", []) if a != neuf]
        if ancien != neuf:
            alias.append(ancien)
        e["alias"] = alias[-5:]
        d[neuf] = e
        ecrire_index()


def propre(t):
    """Rend un texte utilisable comme nom de fichier."""
    t = re.sub(r"[\\/:*?\"<>|\n\r\t]", "-", (t or ""))
    t = re.sub(r"\s+", " ", t).strip(" .-")
    return t[:70]


def libelle_site(titre):
    """Le libellé du cours tel que le site le nomme, sans le préfixe de classe (« 1ère - »)."""
    t = re.sub(r"^\s*\d+\s*(?:ère|ere|re|nde|ème|eme|e)?\s*[-–—:]\s*", "", (titre or "").strip(), flags=re.I)
    return propre(t)


def jour_court(dt):
    return "%s %d %s" % (JOURS_C[dt.weekday()], dt.day, MOIS_N[dt.month - 1])


def nom_cours(dt, mat, libelle="", eviter=None):
    """« CSVT1-1 — jeu 26 nov », ou « Physique-Chimie — jeu 26 nov » sans libellé."""
    tete = propre(libelle) or (mat or "Cours")
    base = "%s — %s" % (tete, jour_court(dt))
    quand = dt.isoformat()[:16]
    d = lire_index()
    n, k = base, 2
    while True:
        e = d.get(n)
        # occupé par un AUTRE cours : même nom, mais pas la même heure
        occupe = e is not None and e.get("dt", "")[:16] != quand
        if not occupe and (eviter is None or n not in eviter):
            return n
        n = "%s (%d)" % (base, k)
        k += 1


ANCIEN_NOM = re.compile(r"^(\d{4})-(\d{2})-(\d{2})_(\d{2})h(\d{2})_(.+)$")
NOM_JOUR = re.compile(r"—\s*(?:%s)\s+(\d{1,2})\s+(%s)" % ("|".join(JOURS_C), "|".join(MOIS_N)))


def matiere_de(base):
    """Matière d'un cours : l'index d'abord, puis le dossier, puis l'ancien nom."""
    e = lire_index().get(base)
    if e and e.get("mat"):
        return e["mat"]
    for d in enreg().iterdir() if enreg().exists() else []:
        if d.is_dir() and any(d.glob(base + ".*")):
            nom = d.name
            return ANCIENS.get(nom, nom) if nom != "Autres" else None
    m = ANCIEN_NOM.match(base)
    if m:
        slugs = {v.replace(" ", "-"): v for v in NOMS.values()}
        slugs.update({k.replace(" ", "-"): v for k, v in ANCIENS.items()})
        nom = slugs.get(m.group(6), m.group(6).replace("-", " "))
        return None if nom in ("Cours", "Autres") else nom
    return None


def date_de(base, fichier=None):
    """Date et heure d'un cours, au mieux de ce qu'on sait."""
    e = lire_index().get(base)
    if e and e.get("dt"):
        try:
            return datetime.fromisoformat(e["dt"])
        except Exception:
            pass
    m = ANCIEN_NOM.match(base)
    if m:
        a, mo, j, h, mi, _ = m.groups()
        return datetime(int(a), int(mo), int(j), int(h), int(mi), tzinfo=TZ)
    m = NOM_JOUR.search(base)
    if m:
        jour, mois = int(m.group(1)), MOIS_N.index(m.group(2)) + 1
        an = datetime.now(TZ).year
        if fichier is not None:
            try:
                an = datetime.fromtimestamp(fichier.stat().st_mtime, TZ).year
            except OSError:
                pass
        for essai in (an, an - 1):
            try:
                return datetime(essai, mois, jour, 12, 0, tzinfo=TZ)
            except ValueError:
                continue
    if fichier is not None:
        try:
            return datetime.fromtimestamp(fichier.stat().st_mtime, TZ)
        except OSError:
            pass
    return None


def chemin_cours(base, ext, mat=None, creer=False):
    """Chemin d'un fichier de cours, où qu'il soit (dossier de matière ou ancien rangement à plat)."""
    nom = "%s.%s" % (base, ext)
    if mat is None:
        mat = matiere_de(base)
    attendu = (enreg() / nom) if au_louvre() else (
        enreg() / (mat or "Autres").replace("/", "-") / nom)
    if attendu.exists():
        return attendu
    if (enreg() / nom).exists():
        return enreg() / nom
    for d in enreg().iterdir() if enreg().exists() else []:
        if d.is_dir() and (d / nom).exists():
            return d / nom
    return (dossier_mat(mat) / nom) if creer else attendu


def ranger_existants():
    """Remet dans le dossier de sa matière tout fichier resté à la racine."""
    n = 0
    for f in list(enreg().glob("*")):
        if not f.is_file() or f.suffix.lower() not in (".m4a", ".docx", ".pdf") or f.name.startswith("."):
            continue
        d = dossier_mat(matiere_de(f.stem)) / f.name
        if d == f or d.exists():
            continue
        try:
            f.rename(d)
            n += 1
        except OSError as e:
            log.warning("Rangement de %s : %s", f.name, e)
    if n:
        log.info("%d fichier(s) rangé(s) par matière", n)
    return n


def base_nom(dt, mat, libelle="", eviter=None):
    return nom_cours(dt, mat, libelle, eviter)


def lire_origines():
    """Compatibilité : les origines viennent maintenant de l'index."""
    return {b: (e.get("origine") or "") for b, e in lire_index().items() if e.get("origine")}


def noter_origine(base, origine):
    noter_cours(base, origine=origine)


def lisible(f):
    try:
        os.chmod(f, 0o644)
    except OSError:
        pass
    return f


def titre_fichier(base):
    """Titre mis en tête du document Word."""
    e = lire_index().get(base) or {}
    dt = date_de(base)
    mat = matiere_de(base)
    lib = e.get("libelle") or ""
    if dt is None:
        return base
    t = titre_doc(dt, mat)
    return ("%s — %s" % (lib, t)) if lib and lib != mat else t


def titre_doc(dt, mat):
    return f"{mat or 'Cours'} — {JOURS[dt.weekday()]} {dt:%d/%m/%Y} à {dt:%Hh%M}"


def ffmpeg():
    import imageio_ffmpeg
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    bindir = LOURD / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    lien = bindir / "ffmpeg"
    # Un lien laissé par un ancien environnement peut pointer dans le vide : exists()
    # suit le lien et répond non, alors que le lien, lui, est bien là.
    if lien.is_symlink() or lien.exists():
        try:
            bon = lien.is_symlink() and os.readlink(str(lien)) == exe
        except OSError:
            bon = False
        if not bon:
            try:
                lien.unlink()
            except OSError:
                return exe
    if not lien.exists():
        try:
            lien.symlink_to(exe)
        except OSError:
            return exe
    if str(bindir) not in os.environ["PATH"]:
        os.environ["PATH"] = f"{bindir}:{os.environ['PATH']}"
    return str(lien)


# ---------- Réglages ----------

DEFAUT = {"auto": False, "archive": "", "modele": "auto", "doute": True, "vocabulaire": "", "vacances": False, "avance": 2, "app_audio": "com.apple.Safari",
          "matieres": {"M": False, "M-ES": False, "F": True, "PC": True, "HG-EMC": True, "ES": True},
          "avance_mat": {"PC": 5}, "autres": False, "theme": "sombre", "taille": 2,
          "louvre_cours": "https://lms.ecoledulouvre.fr/course/view.php?id=11870"}


REGLABLES = ("modele", "vocabulaire", "doute", "vacances", "app_audio", "nas_lien", "nas_id", "nas_nom", "matieres", "avance_mat")


def lire_reglages():
    r = json.loads(json.dumps(DEFAUT))
    try:
        r.update(json.loads(REGLAGES.read_text()))
    except FileNotFoundError:
        pass
    except Exception:
        log.exception("reglages.json illisible")
    return r


def ecrire_reglages(r):
    ecrire_sur(REGLAGES, json.dumps(r, indent=2, ensure_ascii=False), garder=1)


# ---------- Application UGREEN ----------

UGREEN_ID = "com.ugreen.pro.client"
UGREEN_PAGE = "https://nas.ugreen.com/pages/app-download"
TROUSSEAU_NAS = "acces-cours-nas"


def ugreen_installee():
    """Le chemin de l'application UGREEN pour ordinateur, ou None. Celle de l'iPad ne compte pas."""
    from AppKit import NSWorkspace
    u = NSWorkspace.sharedWorkspace().URLForApplicationWithBundleIdentifier_(UGREEN_ID)
    return str(u.path()) if u else None


def puce_apple():
    """Vrai sur M1, M2, M3 et suivantes, même si Python tourne en mode Intel."""
    try:
        return subprocess.run(["sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True,
                              timeout=5).stdout.strip() == "1"
    except (OSError, subprocess.SubprocessError):
        return False


AGENT_RESEAU = "fr.transcription-cours.reseau"
PLIST_RESEAU = Path.home() / "Library/LaunchAgents" / f"{AGENT_RESEAU}.plist"
ETAT_RESEAU = Path.home() / "Library/Application Support/Acces Cours/reseau"

# Le réseau est reconnu à l'adresse physique de sa box : deux box peuvent avoir le même numéro.
RELANCE_UGREEN = r"""
D="$0"; mkdir -p "$D"
note() { echo "$(date +%H:%M:%S) $*" >> "$D/trace.txt"; }
[ "$(wc -l < "$D/trace.txt" 2>/dev/null || echo 0)" -gt 200 ] && : > "$D/trace.txt"
# Dix secondes au plus : une commande bloquée ne doit jamais retenir la relance.
js() { /usr/bin/perl -e 'alarm 10; exec @ARGV' /usr/bin/osascript -l JavaScript -e "$1" 2>> "$D/trace.txt"; }
F=""; [ -e "$D/force" ] && { F=1; rm -f "$D/force"; }
note "départ $F"
reseau() {
  G=$(/sbin/route -n get default 2>/dev/null | /usr/bin/awk '/gateway:/{print $2}')
  [ -n "$G" ] || return 1
  /sbin/ping -c 1 -t 2 "$G" >/dev/null 2>&1
  M=$(/usr/sbin/arp -n "$G" 2>/dev/null | /usr/bin/awk '/:.*:/{print $4; exit}')
  case "$M" in *:*) echo "$G $M";; *) return 1;; esac
}
# Une fenêtre réduite ou masquée n'est pas à l'écran : elle ne doit pas réapparaître après la relance.
visible() {
  js 'ObjC.import("CoreGraphics");
    const l = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(1, 0)));
    l.some(w => w.kCGWindowOwnerPID == '"$1"' && w.kCGWindowLayer == 0 && w.kCGWindowBounds.Height > 100) ? "oui" : "non"'
}
cacher() {
  js 'ObjC.import("AppKit");
    const l = $.NSRunningApplication.runningApplicationsWithBundleIdentifier("com.ugreen.pro.client").js;
    l.forEach(a => a.hide); l.length' >/dev/null
}
ugreen() { /usr/bin/lsappinfo info -only pid -app com.ugreen.pro.client 2>/dev/null | /usr/bin/tr -cd 0-9; }
for tour in 1 2 3; do
  N=""
  for essai in 1 2 3 4 5 6 7 8 9 10 11 12; do
    [ -n "$F" ] && { N=$(reseau); break; }
    sleep "$PAUSE"
    N=$(reseau) && break
    N=""
  done
  note "réseau ${N:-aucun}"
  [ -n "$N" ] || [ -n "$F" ] || exit 0
  A=$(cat "$D/dernier" 2>/dev/null)
  [ "$N" = "$A" ] && [ -z "$F" ] && exit 0
  [ -n "$N" ] && echo "$N" > "$D/dernier"
  [ -n "$A" ] || [ -n "$F" ] || exit 0
  P=$(ugreen)
  [ -n "$P" ] || { note "UGREEN fermée"; exit 0; }
  V=$(visible "$P")
  note "UGREEN $P, fenêtre visible : ${V:-inconnu}"
  js 'ObjC.import("AppKit");
    const l = $.NSRunningApplication.runningApplicationsWithBundleIdentifier("com.ugreen.pro.client").js;
    l.forEach(a => a.terminate); l.length' >/dev/null
  for essai in 1 2 3 4 5 6 7 8 9 10; do [ -n "$(ugreen)" ] || break; sleep 1; done
  [ -z "$(ugreen)" ] || { date "+%d/%m/%Y à %Hh%M : UGREEN ne s'est pas fermée" >> "$D/relances.txt"; exit 0; }
  sleep "$PAUSE"
  if [ "$V" = non ]; then
    /usr/bin/open -g -j -b com.ugreen.pro.client
    for essai in 1 2 3 4 5 6 7 8 9 10 11 12; do cacher; sleep 1; done
    date "+%d/%m/%Y à %Hh%M, restée cachée" >> "$D/relances.txt"
  else
    /usr/bin/open -g -b com.ugreen.pro.client && date "+%d/%m/%Y à %Hh%M" >> "$D/relances.txt"
  fi
  note "UGREEN rouverte : $(ugreen)"
  [ -z "$F" ] || exit 0
done
"""


def surveiller_reseau(actif):
    """macOS lance ce petit script quand le réseau change, et seulement là : rien ne tourne entre-temps."""
    if sys.platform != "darwin":
        return
    plist = {"Label": AGENT_RESEAU, "ProgramArguments": ["/bin/bash", "-c", RELANCE_UGREEN, str(ETAT_RESEAU)],
             "EnvironmentVariables": {"PAUSE": "5"}, "RunAtLoad": True, "ThrottleInterval": 10,
             "WatchPaths": ["/private/var/run/resolv.conf",
                            "/Library/Preferences/SystemConfiguration/com.apple.airport.preferences.plist"]}
    if actif:
        try:
            with open(PLIST_RESEAU, "rb") as f:
                if plistlib.load(f) == plist:
                    return
        except Exception:
            pass
    elif not PLIST_RESEAU.exists():
        return
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{AGENT_RESEAU}"], capture_output=True)
    PLIST_RESEAU.unlink(missing_ok=True)
    if not actif:
        return
    PLIST_RESEAU.parent.mkdir(parents=True, exist_ok=True)
    with open(PLIST_RESEAU, "wb") as f:
        plistlib.dump(plist, f)
    p = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(PLIST_RESEAU)],
                       capture_output=True, text=True)
    log.info("Relance de l'application UGREEN au changement de réseau : %s", p.stderr.strip() or "OK")


def trace_relance():
    try:
        l = (ETAT_RESEAU / "trace.txt").read_text(encoding="utf-8").splitlines()
        return " | ".join(x for x in l if re.match(r"\d\d:\d\d:\d\d UGREEN", x))[-160:] or "aucune"
    except OSError:
        return "aucune"


def derniere_relance():
    try:
        return (ETAT_RESEAU / "relances.txt").read_text(encoding="utf-8").split("\n")[-2]
    except (OSError, IndexError):
        return ""


def passer_a_ugreen():
    """Une seule fois : l'application UGREEN prend le relais, l'ancienne synchronisation est coupée mais gardée."""
    r = lire_reglages()
    if synchro is None or "nas_ancien" in r:
        return
    synchro.regler(actif=False)
    installer_synchro(False)
    ecrire_reglages({**r, "nas_ancien": False})
    log.info("Synchronisation NAS d'Accès Cours coupée et cachée : l'application UGREEN s'en charge")


# ---------- Compte du site ----------

def trousseau():
    """Chaque espace a son propre compte : l'un n'écrase jamais l'autre."""
    return "cours-louvre" if au_louvre() else "transcription-cours"


def compte():
    import keyring
    s = trousseau()
    return keyring.get_password(s, "email"), keyring.get_password(s, "mdp")


def enregistrer_compte(email, mdp):
    import keyring
    s = trousseau()
    keyring.set_password(s, "email", email)
    keyring.set_password(s, "mdp", mdp)


def salle_url():
    return f"{SITE}/rooms/{SALLE}/join"


SALLE_URL = salle_url()

JS_REMPLIR = """(function(){const set=(el,v)=>{Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(el,v);
el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}))};
const e=document.querySelector('input[type=email],input[name*=email i]'),m=document.querySelector('input[type=password]');
if(!e||!m)return 'formulaire absent';set(e,%s);set(m,%s);
const b=[...document.querySelectorAll('button')].find(x=>/authentifier|connexion|se connecter|sign in/i.test(x.textContent));
if(b){b.click();return 'connexion envoyée'}return 'bouton absent'})()"""

JS_REJOINDRE = """(function(){
const a=[...document.querySelectorAll('a,button')].find(x=>/s.authentifier|se connecter|sign in/i.test(x.textContent));
if(a&&/authentifier pour rejoindre|vous devez vous authentifier/i.test(document.body.innerText)){a.click();return 'connexion demandée'}
const c=[...document.querySelectorAll('input[type=checkbox]')];
c.forEach(x=>{if(!x.checked)x.click()});
const b=[...document.querySelectorAll('button')].find(x=>/rejoindre/i.test(x.textContent));
if(b&&!b.disabled){b.click();return 'rejoindre cliqué ('+c.length+' case)'}
return (document.body.innerText.match(/pas encore commenc|n'a pas commenc|attente/i)||['bouton absent'])[0]})()"""

JS_AUDIO = """(function(){
if(document.querySelector('[data-test=leaveAudio],[data-test=muteMicButton],[data-test=unmuteMicButton]'))return 'audio ok';
return 'audio non'})()"""

# L'ordre compte : on cherche « Écoute seule » AVANT de fermer quoi que ce soit.
# Sinon la fenêtre de choix audio, qui contient justement ce bouton, se fait fermer,
# le programme reclique sur « Rejoindre l'audio », et ça tourne en rond.
# L'ordre compte : on cherche « Écoute seule » AVANT de fermer quoi que ce soit.
# Sinon la fenêtre de choix audio, qui contient justement ce bouton, se fait fermer,
# le programme reclique sur « Rejoindre l'audio », et ça tourne en rond.
# On ne regarde que les boutons réellement visibles : un bouton caché donne un faux positif.
JS_ECOUTE = r"""(function(){
const vu=e=>!!(e&&e.offsetParent!==null&&e.getClientRects().length);
const T=e=>((e.getAttribute('aria-label')||'')+' '+(e.textContent||''));
const un=(sel,re)=>{const a=[...document.querySelectorAll(sel)].filter(vu);if(a.length)return a[0];
  return [...document.querySelectorAll('button,[role=button],a')].filter(x=>vu(x)&&!x.disabled&&re.test(T(x)))[0]};
if([...document.querySelectorAll('[data-test=leaveAudio],[data-test=muteMicButton],[data-test=unmuteMicButton]')].some(vu))
  return 'audio ok';
const e1=un('[data-test=listenOnlyBtn],[data-test=listenOnlyButton]',/\u00e9coute seule|ecoute seule|listen only|listenonly/i);
if(e1){e1.click();return 'ecoute cliquée'}
const j=un('[data-test=joinAudio]',/rejoindre l.audio|join audio/i);
if(j){j.click();return 'ouverture du choix audio'}
const x=un('[data-test=modalBaseCloseButton],[data-test=closeModal]',/^\s*(fermer|close)\s*$/i);
if(x){x.click();return 'fenêtre fermée'}
return 'absent'})()"""


JS_FIN = """(function(){const t=document.body?document.body.innerText:'';
return /réunion est terminée|meeting has ended|a été terminée|vous avez été (retiré|expulsé)|retour à l'accueil|revenir/i.test(t)?'fin':'cours'})()"""


def osa(*lignes, args=(), timeout=30):
    cmd = ["osascript"]
    for l in lignes:
        cmd += ["-e", l]
    p = subprocess.run(cmd + list(args), capture_output=True, text=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError(p.stderr.strip())
    return p.stdout.strip()


def autorisation_safari():
    try:
        safari_js("1+1")
        return True
    except Exception:
        return False


def safari_js(code):
    try:
        return osa("on run argv",
                   'tell application "Safari" to do JavaScript (item 1 of argv) in current tab of front window',
                   "end run", args=[code])
    except Exception as e:
        if "Apple Events" in str(e):
            raise SafariBloque(AIDE_JS)
        raise


AIDE_JS = ("Safari n'autorise pas encore le programme à cliquer à ta place. "
           "Suis les 4 étapes affichées dans Réglages › Dépannage.")
ETAPES_JS = [
    "Ouvre Safari, puis le menu « Safari » › « Réglages… » (ou ⌘ + virgule).",
    "Onglet « Avancés » : coche « Afficher les fonctionnalités pour les développeurs web ».",
    "Un onglet « Développeur » apparaît en haut : clique dessus.",
    "Coche « Autoriser JavaScript à partir des évènements Apple », puis ferme la fenêtre.",
]


class SafariBloque(Exception):
    pass


class Annulation(Exception):
    pass


def safari_url():
    return osa('tell application "Safari" to get URL of current tab of front window')


def onglet_cours():
    """(fenêtre, onglet, url) d'un onglet Safari déjà ouvert sur le site, ou None."""
    try:
        r = osa("on run argv",
                'tell application "Safari"',
                "repeat with w from 1 to (count of windows)",
                "repeat with t from 1 to (count of tabs of window w)",
                "set u to URL of tab t of window w",
                "if u is not missing value and u contains (item 1 of argv) then "
                'return (w as text) & "|" & (t as text) & "|" & u',
                "end repeat", "end repeat", "end tell",
                'return ""', "end run", args=[SITE.split("//")[1]])
    except Exception as e:
        log.warning("Lecture des onglets Safari : %s", e)
        return None
    if not r or "|" not in r:
        return None
    f, t, u = r.split("|", 2)
    return int(f), int(t), u


def activer_onglet(f, t):
    osa(f'tell application "Safari" to set current tab of window {f} to tab {t} of window {f}',
        f'tell application "Safari" to set index of window {f} to 1',
        'tell application "Safari" to activate')


def rejoindre_safari(limite, etat=None, stop=None):
    if au_louvre():
        raise RuntimeError("Dans l'espace de l'École du Louvre, les cours "
                           "du lycée ne sont pas touchés.")
    def dire(t):
        log.info("%s", t)
        if etat:
            etat(t)

    if stop and stop():
        dire("Tentative interrompue")
        return False
    deja = onglet_cours()
    if deja:
        f, t, u = deja
        dire("Onglet du site déjà ouvert : je le réutilise")
        activer_onglet(f, t)
        time.sleep(1)
    else:
        subprocess.run(["open", "-a", "Safari", SALLE_URL])
        time.sleep(3)
    dernier = ""
    while datetime.now(TZ) < limite:
        if stop and stop():
            dire("Tentative interrompue")
            return False
        try:
            try:
                url = safari_url()
            except Exception as e:
                # Safari ouvert sans aucune fenêtre : on rouvre la salle au lieu de tourner en rond.
                if "1719" in str(e) or "window 1" in str(e) or "Index non valable" in str(e):
                    dire("Safari n'a plus de fenêtre ouverte : je rouvre la salle")
                    subprocess.run(["open", "-a", "Safari", SALLE_URL])
                    time.sleep(4)
                    continue
                raise
            if "html5client" in url:
                r = safari_js(JS_ECOUTE)
                if r != dernier:
                    dire("Dans le cours : " + r)
                    dernier = r
                if r == "audio ok":
                    return True
                if r == "ecoute cliquée":
                    time.sleep(2)
                    if safari_js(JS_AUDIO) == "audio ok":
                        return True
            elif "signin" in url or "login" in url or "sign_in" in url:
                email, mdp = compte()
                if not email:
                    dire("Le site demande la connexion, mais aucun compte n'est enregistré (onglet Réglages)")
                    return False
                r = safari_js(JS_REMPLIR % (json.dumps(email), json.dumps(mdp)))
                dire("Page de connexion : " + r)
                time.sleep(2)
            elif SITE.split("//")[1] not in url:
                dire("L'onglet n'est plus sur le site, je rouvre la salle")
                subprocess.run(["open", "-a", "Safari", SALLE_URL])
                time.sleep(3)
            else:
                r = safari_js(JS_REJOINDRE)
                if r != dernier:
                    dire("Page de la salle : " + r)
                    dernier = r
        except SafariBloque as e:
            dire(str(e))
            raise
        except Exception as e:
            dire("Pilotage de Safari : %s" % e)
        time.sleep(1.5)
    dire("Le cours n'a pas été rejoint dans le temps imparti")
    return False


def cours_fini():
    try:
        if not onglet_cours() or "html5client" not in safari_url():
            return True
        return safari_js(JS_FIN) == "fin"
    except Exception as e:
        log.warning("Vérification de fin : %s", e)
        return False


# ---------- Replay ----------

def lire_site(site, page, delai=20):
    """Les replays d'une des adresses du lycée. Chacun garde la sienne : c'est
    là qu'il faudra aller chercher son enregistrement."""
    r = requests.get(f"{site}/api/v1/rooms/{SALLE}/public_recordings.json",
                     params={"search": "", "page": page},
                     headers={"Accept": "application/json"}, timeout=delai)
    r.raise_for_status()
    j = r.json()
    out = []
    for x in j["data"]:
        dt = datetime.fromisoformat(x["recorded_at"].replace("Z", "+00:00")).astimezone(TZ)
        out.append({"id": x["record_id"], "titre": x["name"], "dt": dt,
                    "libelle": libelle_site(x["name"]), "site": site,
                    "duree": x["length"], "mat": matiere(dt)})
    return out, j.get("meta", {}).get("pages", page)


def liste_replays(page):
    """Les deux adresses du lycée ne publient pas les mêmes cours : certains
    ne sont que sur l'une. On lit donc les deux et on réunit, sans doublon."""
    try:
        out, pages = lire_site(SITE, page)
    except Exception as e:
        log.info("Le site %s ne répond pas (%s)", SITE, str(e)[:120])
        out, pages = [], page
    # Le site de secours ne publie qu'une poignée de cours : on ne l'interroge
    # qu'une fois, et sans attendre longtemps — il ne doit jamais retarder
    # l'affichage de la liste principale.
    autres = []
    if page == 1:
        try:
            autres, _ = lire_site(SITE_SECOURS, 1, delai=6)
        except Exception as e:
            log.info("Le site de secours ne répond pas (%s)", str(e)[:120])
    vus = {x["id"] for x in out}
    ajouts = [x for x in autres if x["id"] not in vus]
    if ajouts:
        log.info("Site de secours : %d cours en plus", len(ajouts))
        out += ajouts
        out.sort(key=lambda x: x["dt"], reverse=True)
    if not out and not autres:
        raise RuntimeError("Aucune des deux adresses du lycée ne répond.")
    return out, pages


def nom_du_replay(rec):
    """Nom de base d'un cours du site : même cours, même nom, à chaque appel."""
    for b, e in lire_index().items():
        if e.get("id") == rec["id"]:
            return b
    b = nom_cours(rec["dt"], rec["mat"], rec.get("libelle", ""))
    noter_cours(b, dt=rec["dt"], mat=rec["mat"], libelle=rec.get("libelle", ""),
                rid=rec["id"], duree=rec.get("duree"))
    return b


SESSION = requests.Session()
SESSION.headers["User-Agent"] = "Acces-Cours"
try:
    from requests.adapters import HTTPAdapter
    SESSION.mount("https://", HTTPAdapter(pool_connections=8, pool_maxsize=16))
except Exception:
    pass


def telecharger(rec, prog, annule=None):
    b = nom_du_replay(rec)
    audio = chemin_cours(b, "m4a", rec["mat"], creer=True)
    base = audio.with_suffix("")
    if audio.exists():
        log.info("Audio déjà présent : %s", audio.name)
        return audio
    tmp = base.with_suffix(".webm.part")
    url = source_audio(rec)
    log.info("Téléchargement : %s", url)
    t0 = time.time()
    with requests.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length", 0)) or 1
        fait = 0
        with open(tmp, "wb") as f:
            for bloc in r.iter_content(1 << 20):
                if annule and annule():
                    raise Annulation()
                f.write(bloc)
                fait += len(bloc)
                part = fait / total
                prog("Téléchargement du son" + reste_dit(t0, part), part)
    log.info("Téléchargé %.0f Mo en %.0f s", fait / 1e6, time.time() - t0)
    prog("Téléchargement du son — préparation du fichier", None)
    subprocess.run([ffmpeg(), "-y", "-loglevel", "error", "-i", str(tmp), "-vn", "-ac", "1",
                    "-c:a", "aac", "-b:a", "64k", str(audio)], check=True)
    tmp.unlink()
    lisible(audio)
    noter_cours(base.name, dt=rec["dt"], mat=rec["mat"], libelle=rec.get("libelle", ""),
                origine="site", rid=rec["id"], duree=rec.get("duree"))
    return audio


def source_audio(rec):
    """L'adresse la plus légère qui porte le son du cours.

    La vidéo de la webcam contient l'image, qu'on jette aussitôt. Si le
    serveur publie aussi le son seul, on le prend : c'est beaucoup moins
    lourd à télécharger. Sinon on reprend la vidéo, comme avant."""
    racine = f"{rec.get('site') or SITE}/presentation/{rec['id']}"
    for bout in ("audio/audio.webm", "audio/audio.ogg", "audio/audio.m4a",
                 "video/podcast.webm"):
        try:
            r = SESSION.head(f"{racine}/{bout}", timeout=12, allow_redirects=True)
            if r.status_code == 200:
                taille = int(r.headers.get("content-length", 0))
                log.info("Son seul disponible (%s, %.0f Mo) : on évite la vidéo",
                         bout, taille / 1e6)
                return f"{racine}/{bout}"
        except Exception:
            pass
    return f"{racine}/video/webcams.webm"


def telecharger_pdf(rec, prog, annule=None, base=None):
    import pymupdf
    sortie = chemin_cours(base or nom_du_replay(rec), "pdf", rec["mat"], creer=True)
    if sortie.exists():
        log.info("PDF déjà présent : %s", sortie.name)
        return sortie
    racine = f"{rec.get('site') or SITE}/presentation/{rec['id']}"
    prog("Téléchargement du PDF", None)
    t = requests.get(f"{racine}/shapes.svg", timeout=60).text
    vus, liens = set(), []
    for m in re.finditer(r'xlink:href="(presentation/[^"]+?slide(\d+)\.svg)"', t):
        if m.group(1) not in vus:
            vus.add(m.group(1))
            liens.append((m.group(1).rsplit("/", 2)[0], int(m.group(2)), m.group(1)))
    liens.sort(key=lambda x: (x[0], x[1]))
    if not liens:
        log.info("Aucun document projeté dans %s", rec["id"])
        return None
    # Les pages étaient récupérées une par une, chacune avec une nouvelle
    # connexion. On garde une seule connexion et on les demande en parallèle :
    # c'est le réseau qui attendait, pas la machine.
    from concurrent.futures import ThreadPoolExecutor
    t0 = time.time()
    pages = [None] * len(liens)

    def une_page(i_lien):
        i, lien = i_lien
        try:
            r = SESSION.get(f"{racine}/{lien}", timeout=60)
            return i, (r.content if len(r.content) >= 400 else None)
        except Exception as e:
            log.warning("Page %s ignorée : %s", lien.rsplit("/", 1)[-1], e)
            return i, None

    faites = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        for i, contenu in pool.map(une_page, [(i, l) for i, (_, _, l) in enumerate(liens)]):
            if annule and annule():
                raise Annulation()
            pages[i] = contenu
            faites += 1
            prog("Téléchargement du PDF", faites / len(liens))
    log.info("PDF : %d page(s) récupérée(s) en %.1f s", len(liens), time.time() - t0)

    doc = pymupdf.open()
    gardees = 0
    prog("Téléchargement du PDF — assemblage", None)
    for svg in pages:
        if svg is None:
            continue
        try:
            page = pymupdf.open("svg", svg)
            doc.insert_pdf(pymupdf.open("pdf", page.convert_to_pdf()))
            gardees += 1
        except Exception as e:
            log.warning("Page illisible, ignorée : %s", e)
    if not gardees:
        doc.close()
        log.info("Toutes les pages projetées étaient vides")
        return None
    doc.save(sortie)
    doc.close()
    lisible(sortie)
    log.info("PDF écrit : %s (%d page(s) sur %d)", sortie.name, gardees, len(liens))
    return sortie


# ---------- Transcription ----------

def hms(s):
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def taille_dossier(p):
    return sum(f.stat().st_size for f in Path(p).rglob("*") if f.is_file()) if Path(p).exists() else 0


def preparer_modele(prog, cle=None):
    os.environ.setdefault("HF_HOME", str(LOURD / "modeles"))
    from huggingface_hub import snapshot_download
    cle = cle or choisir_modele()
    MODELE, TAILLE_MODELE, nom = MODELES[cle]
    try:
        return snapshot_download(MODELE, local_files_only=True)
    except Exception:
        pass
    puce, ram = materiel()
    log.info("Téléchargement du modèle %s (%s, %s Go de mémoire)", nom, puce, ram)
    fin = threading.Event()
    dossier = Path(os.environ["HF_HOME"])

    def suivre():
        depart = taille_dossier(dossier)
        while not fin.wait(1):
            prog("Téléchargement du modèle (une seule fois)", min(0.99, (taille_dossier(dossier) - depart) / TAILLE_MODELE))
    threading.Thread(target=suivre, daemon=True).start()
    try:
        return snapshot_download(MODELE)
    finally:
        fin.set()


def mmss(s):
    s = int(s or 0)
    return "%d min %02d s" % (s // 60, s % 60) if s >= 60 else "%d s" % s


def reste_dit(t0, part):
    """« encore 2 min 30 s », d'après ce qui est déjà fait."""
    if not part or part <= 0.02:
        return ""
    return "  —  encore %s" % mmss((time.time() - t0) / part * (1 - part))


def deja_transcrit(audio):
    """Le texte de ce cours existe-t-il déjà ? On ne refait pas sept minutes
    de travail pour réécrire le même document."""
    f = Path(audio).with_suffix(".docx")
    try:
        return f.exists() and f.stat().st_size >= 2_000
    except OSError:
        return False


def transcrire(audio, titre, prog, annule=None):
    ffmpeg()
    chemin_modele = preparer_modele(prog)
    import mlx.core as mx
    import mlx_whisper
    import mlx_whisper.transcribe
    T = sys.modules["mlx_whisper.transcribe"]
    from docx import Document
    from docx.shared import Pt, RGBColor

    try:
        metal = mx.metal.is_available()
    except Exception:
        metal = "?"
    log.info("Transcription de %s | appareil MLX : %s | Metal (GPU) : %s", Path(audio).name, mx.default_device(), metal)

    class Barre:
        def __init__(self, total=None, **k):
            self.total, self.n, self.t0 = total or 1, 0, time.time()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def update(self, n=1):
            if annule and annule():
                raise Annulation()
            self.n += n
            part = min(1.0, self.n / self.total)
            prog("Transcription" + reste_dit(self.t0, part), part)

    class FauxTqdm:
        tqdm = Barre
    ancien = T.tqdm
    T.tqdm = FauxTqdm
    prog("Transcription", 0.0)
    t0 = time.time()
    try:
        voc = (lire_reglages().get("vocabulaire") or "").strip()
        res = mlx_whisper.transcribe(str(audio), path_or_hf_repo=chemin_modele, language="fr", verbose=False,
                                     **({"initial_prompt": voc} if voc else {}))
    finally:
        T.tqdm = ancien
    duree = time.time() - t0
    longueur = res["segments"][-1]["end"] if res["segments"] else 0
    try:
        pic = mx.get_peak_memory() / 1e9
    except Exception:
        try:
            pic = mx.metal.get_peak_memory() / 1e9
        except Exception:
            pic = 0
    log.info("Transcrit %.0f min d'audio en %.0f s (x%.1f temps réel), mémoire GPU max %.1f Go",
             longueur / 60, duree, longueur / duree if duree else 0, pic)
    noter_vitesse(longueur, duree)

    reg = lire_reglages()
    marquer = reg.get("doute", True)
    doc = Document()
    doc.add_heading(titre, level=1)
    if marquer:
        note = doc.add_paragraph()
        r = note.add_run("Les passages que la transcription n'a pas bien compris sont en gris italique : "
                         "à vérifier (souvent des noms propres).")
        r.italic = True
        r.font.size = Pt(9)
        r.font.color.rgb = RGBColor(0x80, 0x80, 0x80)

    def ecrire(morceaux, debut):
        p = doc.add_paragraph()
        p.add_run(f"[{hms(debut)}] ")
        for txt, doux in morceaux:
            r = p.add_run(txt + " ")
            if doux and marquer:
                r.italic = True
                r.font.color.rgb = RGBColor(0x88, 0x88, 0x88)

    morceaux, debut, fin, ecartes, doutes = [], None, 0, 0, 0
    for seg in res["segments"]:
        txt = seg["text"].strip()
        if not txt:
            continue
        if HALLUCINATIONS.search(txt):
            ecartes += 1
            continue
        doux = seg.get("avg_logprob", 0) < -0.85 or seg.get("compression_ratio", 1) > 2.4
        doutes += doux
        if morceaux and (seg["start"] - fin > 2.5 or seg["start"] - debut > 60):
            ecrire(morceaux, debut)
            morceaux = []
        if not morceaux:
            debut = seg["start"]
        morceaux.append((txt, doux))
        fin = seg["end"]
    if morceaux:
        ecrire(morceaux, debut)
    if ecartes:
        log.info("%d segment(s) inventé(s) écarté(s)", ecartes)
    log.info("%d passage(s) peu sûr(s) sur %d", doutes, len(res["segments"]))
    # Contrôle : le texte doit couvrir tout le cours, pas la moitié.
    total = 0
    try:
        total = duree_audio(Path(audio))
    except Exception:
        pass
    if total and longueur and total - longueur > 30:
        log.error("Transcription incomplète : %s sur %s de cours — il manque %s",
                  hms(longueur), hms(total), hms(total - longueur))
        raise RuntimeError("La transcription s'est arrêtée à %s sur %s. "
                           "Relance-la : rien n'a été écrit à moitié."
                           % (hms(longueur), hms(total)))
    if total and longueur:
        log.info("Contrôle du texte : %s couverts sur %s de cours", hms(longueur), hms(total))
    sortie = Path(audio).with_suffix(".docx")
    doc.save(sortie)
    lisible(sortie)
    log.info("Document écrit : %s", sortie.name)
    return sortie, duree


# ---------- Direct (son du Mac uniquement) ----------

_SORTIE = None


_FORME = {"dit": False}


def _rms(a):
    """Niveau 0..1 à partir d'échantillons normalisés."""
    import math
    n = len(a)
    if not n:
        return None
    pas = max(1, n // 1500)
    somme = c = 0
    for i in range(0, n, pas):
        v = a[i]
        if -4.0 < v < 4.0:
            somme += v * v
            c += 1
    if not c:
        return None
    db = 20 * math.log10(max(math.sqrt(somme / c), 1e-6))
    return max(0.0, min(1.0, (db + 55.0) / 50.0))


def _plausible(a):
    """Vrai si la suite ressemble à de l'audio normalisé : des valeurs entre -1 et 1, pas que des zéros."""
    n = len(a)
    if n < 8:
        return False
    pas = max(1, n // 400)
    vus = [a[i] for i in range(0, n, pas)]
    if not any(abs(v) > 1e-7 for v in vus):
        return False
    bons = sum(1 for v in vus if -2.0 < v < 2.0)
    return bons >= 0.97 * len(vus)


def _echantillons(suite, total):
    """Rend (array('f'), description) à partir de ce que CoreMedia a donné pour un bloc audio.

    Sur ce Mac, PyObjC renvoie une suite (tuple) d'octets signés, pas un pointeur.
    Chaque interprétation est vérifiée : on ne garde que celle qui donne des valeurs
    plausibles pour de l'audio, sinon le niveau affiché serait faux.
    """
    import array, struct as _struct

    def flottants_de(b):
        a = array.array("f")
        a.frombytes(b[:len(b) // 4 * 4])
        return a

    essais = [
        ("octets", lambda: flottants_de(bytes(suite[:total]))),
        ("octets", lambda: flottants_de(bytes(bytearray(suite)))),
        ("octets", lambda: flottants_de(bytes(memoryview(suite)[:total]))),
        ("octets", lambda: flottants_de(suite.tobytes()[:total])),
        ("octets", lambda: flottants_de(bytes(suite.as_buffer(total)))),
        ("octets", lambda: flottants_de(bytes(bytearray(suite.as_tuple(total))))),
        # une suite d'octets signés (-128..127) : on les remet en octets avant de lire les flottants
        ("octets signés", lambda: flottants_de(bytes((v & 0xFF) for v in suite))),
        # des échantillons déjà décodés
        ("flottants", lambda: array.array("f", suite)),
        ("entiers 16 bits", lambda: array.array("f", [v / 32768.0 for v in suite])),
        ("entiers 32 bits", lambda: array.array("f", [v / 2147483648.0 for v in suite])),
        # des entiers larges qui contiennent chacun plusieurs octets du bloc
        ("mots de 8 octets", lambda: flottants_de(_struct.pack("<%dQ" % len(suite), *(v & 0xFFFFFFFFFFFFFFFF for v in suite)))),
        ("mots de 4 octets", lambda: flottants_de(_struct.pack("<%dI" % len(suite), *(v & 0xFFFFFFFF for v in suite)))),
        ("mots de 2 octets", lambda: flottants_de(_struct.pack("<%dH" % len(suite), *(v & 0xFFFF for v in suite)))),
        ("flottants 64 bits", lambda: array.array("f", array.array("d", _struct.pack("<%dQ" % len(suite), *(v & 0xFFFFFFFFFFFFFFFF for v in suite))))),
    ]
    premier = None
    for nom, essai in essais:
        try:
            a = essai()
        except Exception:
            continue
        if a is None or not len(a):
            continue
        if premier is None:
            premier = (a, nom + " (non vérifié)")
        if _plausible(a):
            return a, nom
    return (None, "aucune interprétation plausible") if premier is None else (None, premier[1])


def niveau_buffer(sbuf):
    """Niveau sonore 0..1 d'un bloc audio, ou None si illisible."""
    import CoreMedia
    bb = CoreMedia.CMSampleBufferGetDataBuffer(sbuf)
    if bb is None:
        return None
    # D'abord la voie propre : demander une COPIE des octets, plutôt qu'un pointeur
    # que PyObjC ne sait pas toujours lire (il rend alors des entiers qui n'ont rien à voir).
    try:
        taille = CoreMedia.CMBlockBufferGetDataLength(bb)
    except Exception:
        taille = 0
    if taille:
        for essai in (lambda: CoreMedia.CMBlockBufferCopyDataBytes(bb, 0, taille, None),
                      lambda: CoreMedia.CMBlockBufferCopyDataBytes(bb, 0, taille, bytearray(taille))):
            try:
                res = essai()
            except Exception:
                continue
            bloc = None
            for x in (res if isinstance(res, (tuple, list)) else (res,)):
                if isinstance(x, (bytes, bytearray, memoryview)) and len(x) >= 8:
                    bloc = bytes(x)
                    break
            if bloc:
                a, forme = _echantillons(bloc, taille)
                if a is not None:
                    if not _FORME["dit"]:
                        _FORME["dit"] = True
                        log.info("Mesure du niveau active : %d échantillons par bloc, copiés (%s)",
                                 len(a), forme)
                    return _rms(a)
    r = CoreMedia.CMBlockBufferGetDataPointer(bb, 0, None, None, None)
    if not isinstance(r, (tuple, list)):
        r = (r,)
    plat = []

    def aplatir(x, prof=0):
        if isinstance(x, (tuple, list)) and prof < 3 and len(x) <= 8:
            for y in x:
                aplatir(y, prof + 1)
        else:
            plat.append(x)
    aplatir(r)
    if not plat or (isinstance(plat[0], int) and plat[0] != 0):
        return None
    entiers = [x for x in plat if isinstance(x, int)]
    autres = [x for x in plat if not isinstance(x, int)]
    total = max(entiers) if entiers else 0
    a = forme = None
    for ptr in autres:
        a, forme = _echantillons(ptr, total or 1 << 16)
        if a is not None:
            break
    if a is None:
        if not _FORME["dit"]:
            _FORME["dit"] = True
            detail = ""
            if autres:
                try:
                    x = autres[-1]
                    n = len(x)
                    ech = [x[i] for i in range(0, n, max(1, n // 60))][:60]
                    detail = (" ; longueur=%d ; min=%r max=%r ; début=%r"
                              % (n, min(ech), max(ech), list(x[:8])))
                except Exception as err:
                    detail = " ; contenu illisible (%s)" % err
            log.warning("Lecture du son impossible : formes reçues %s, total=%s, raison=%s%s",
                        [type(x).__name__ for x in plat], total, forme, detail)
        return None
    if not _FORME["dit"]:
        _FORME["dit"] = True
        log.info("Mesure du niveau active : %d échantillons par bloc, lus comme %s", len(a), forme)
    return _rms(a)


def classe_sortie():
    global _SORTIE
    if _SORTIE is None:
        import objc, Foundation, CoreMedia, ScreenCaptureKit

        class SortieAudio(Foundation.NSObject, protocols=[objc.protocolNamed("SCStreamOutput")]):
            def stream_didOutputSampleBuffer_ofType_(self, stream, sbuf, typ):
                if typ != 1 or self.fini:
                    return
                self.blocs += 1
                self.vu = time.time()
                try:
                    n = niveau_buffer(sbuf)
                    if n is not None:
                        self.niveau = n
                        self.mesure = True
                except Exception as e:
                    if not self.averti:
                        self.averti = True
                        log.warning("Mesure du niveau impossible : %r", e)
                if not self.lance:
                    self.w.startWriting()
                    self.w.startSessionAtSourceTime_(CoreMedia.CMSampleBufferGetPresentationTimeStamp(sbuf))
                    self.lance = True
                if self.e.isReadyForMoreMediaData():
                    self.e.appendSampleBuffer_(sbuf)

        _SORTIE = SortieAudio
    return _SORTIE


class Capture:
    def __init__(self):
        self.stream = None
        self.sortie = None

    def flux(self):
        """(blocs audio reçus, secondes depuis le dernier) ou None."""
        if not self.stream or not self.sortie:
            return None
        mort = (time.time() - self.sortie.vu) if self.sortie.vu else 999
        return self.sortie.blocs, mort, (0.0 if mort > 0.6 else self.sortie.niveau), self.sortie.mesure

    def demarrer(self, chemin, bundle=""):
        import objc, Foundation, AVFoundation as AVF, ScreenCaptureKit as SCK, CoreMedia, libdispatch

        ev, res = threading.Event(), {}

        def recu(contenu, err):
            res["c"], res["e"] = contenu, err
            ev.set()

        SCK.SCShareableContent.getShareableContentWithCompletionHandler_(recu)
        if not ev.wait(15) or res.get("e") is not None or not res["c"].displays():
            raise PermissionError

        url = Foundation.NSURL.fileURLWithPath_(str(chemin))
        writer, err = AVF.AVAssetWriter.alloc().initWithURL_fileType_error_(url, AVF.AVFileTypeAppleM4A, None)
        reglages = {AVF.AVFormatIDKey: 1633772320, AVF.AVSampleRateKey: 48000,
                    AVF.AVNumberOfChannelsKey: 2, AVF.AVEncoderBitRateKey: 96000}
        entree = AVF.AVAssetWriterInput.alloc().initWithMediaType_outputSettings_(AVF.AVMediaTypeAudio, reglages)
        entree.setExpectsMediaDataInRealTime_(True)
        writer.addInput_(entree)

        sortie = classe_sortie().alloc().init()
        sortie.w, sortie.e, sortie.lance, sortie.fini = writer, entree, False, False
        sortie.blocs, sortie.vu = 0, 0.0
        sortie.niveau, sortie.mesure, sortie.averti = 0.0, False, False

        ecran = res["c"].displays()[0]
        filtre = None
        if bundle:
            for a in res["c"].applications():
                if a.bundleIdentifier() == bundle:
                    filtre = SCK.SCContentFilter.alloc().initWithDisplay_includingApplications_exceptingWindows_(
                        ecran, [a], [])
                    log.info("Capture limitée à %s", a.applicationName())
                    break
            if filtre is None:
                log.warning("Application %s introuvable : capture de tout le son", bundle)
        if filtre is None:
            filtre = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(ecran, [])
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setCapturesAudio_(True)
        cfg.setExcludesCurrentProcessAudio_(True)
        cfg.setSampleRate_(48000)
        cfg.setChannelCount_(2)
        cfg.setWidth_(2)
        cfg.setHeight_(2)
        cfg.setMinimumFrameInterval_(CoreMedia.CMTimeMake(1, 1))
        stream = SCK.SCStream.alloc().initWithFilter_configuration_delegate_(filtre, cfg, None)
        file_ = libdispatch.dispatch_queue_create(b"cours.audio", None)
        ok, err = stream.addStreamOutput_type_sampleHandlerQueue_error_(sortie, 1, file_, None)
        if not ok:
            raise RuntimeError(str(err))
        ev2, res2 = threading.Event(), {}

        def lance(err):
            res2["e"] = err
            ev2.set()

        stream.startCaptureWithCompletionHandler_(lance)
        ev2.wait(15)
        if res2.get("e") is not None:
            raise PermissionError
        self.stream, self.sortie, self.file_ = stream, sortie, file_

    def arreter(self):
        if not self.stream:
            return
        ev = threading.Event()
        self.stream.stopCaptureWithCompletionHandler_(lambda e: ev.set())
        ev.wait(10)
        self.sortie.fini = True
        if self.sortie.lance:
            self.sortie.e.markAsFinished()
            ev2 = threading.Event()
            self.sortie.w.finishWritingWithCompletionHandler_(lambda: ev2.set())
            ev2.wait(30)
        self.stream = None


# ---------- Démarrage automatique (Mac, launchd) ----------

def bundle_app():
    """Dossier .app de l'application, quel que soit son nom."""
    for n in ("Accès Cours.app", "Transcription des cours.app"):
        if (RACINE / n).exists():
            return RACINE / n
    return RACINE / "Accès Cours.app"


def lanceur_app():
    """Script de lancement utilisé par launchd."""
    f = bundle_app() / "Contents" / "MacOS" / "lancer"
    return f if f.exists() else (PROG / "Lancer.command")


def creneaux_auto(r):
    out = []
    for (j, h), code in EDT.items():
        if not r["matieres"].get(code):
            continue
        av = int(r["avance_mat"].get(code, r["avance"]))
        t = datetime(2026, 1, 5 + j, h, 0) - timedelta(minutes=av)
        out.append({"Weekday": t.isoweekday() % 7, "Hour": t.hour, "Minute": t.minute})
    return out


def installer_auto(r):
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{AGENT}"], capture_output=True)
    if PLIST.exists():
        PLIST.unlink()
    if not r["auto"] or sys.platform != "darwin":
        log.info("Démarrage automatique désactivé")
        return
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    lanceur = lanceur_app()
    plist = {"Label": AGENT,
             "ProgramArguments": ["/bin/bash", str(lanceur), "--auto"],
             "StartCalendarInterval": creneaux_auto(r),
             "StandardOutPath": str(OUTILS / "auto.log"),
             "StandardErrorPath": str(OUTILS / "auto.log")}
    with open(PLIST, "wb") as f:
        plistlib.dump(plist, f)
    p = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(PLIST)], capture_output=True, text=True)
    log.info("Démarrage automatique installé (%d créneaux) : %s", len(plist["StartCalendarInterval"]),
             p.stderr.strip() or "OK")


def verifier_auto():
    """Remet le démarrage automatique à jour si le dossier de l'application a été renommé ou déplacé."""
    if au_louvre():
        return
    r = lire_reglages()
    if not r.get("auto"):
        return
    attendu = str(lanceur_app())
    try:
        with open(PLIST, "rb") as f:
            vu = plistlib.load(f)["ProgramArguments"][1]
    except Exception:
        vu = None
    if vu == attendu:
        return
    log.info("Chemin du lanceur changé (%s -> %s) : réinstallation du démarrage automatique", vu, attendu)
    try:
        installer_auto(r)
    except Exception as e:
        log.warning("Réinstallation du démarrage automatique : %s", e)


def ecrire_etat_auto(d):
    try:
        OUTILS.mkdir(parents=True, exist_ok=True)
        if d is None:
            ETAT_AUTO.unlink(missing_ok=True)
        else:
            ETAT_AUTO.write_text(json.dumps(d))
    except OSError:
        pass


AGENT_SYNCHRO = "fr.transcription-cours.synchro"
PLIST_SYNCHRO = Path.home() / "Library/LaunchAgents" / f"{AGENT_SYNCHRO}.plist"


def installer_synchro(actif):
    """À l'ouverture de session, puis toutes les demi-heures, relance la synchronisation si elle ne tourne plus.
    On passe par « open » : lancé directement, macOS refuse au programme l'accès au Bureau."""
    if sys.platform != "darwin":
        return
    app = bundle_app()
    ordre = ("sleep 60; /usr/bin/pgrep -f 'source/[a]pp.py|source/[s]ynchro.py' >/dev/null "
             "|| exec /usr/bin/open -g -j -a \"$0\" --args --sync")
    plist = {"Label": AGENT_SYNCHRO, "ProgramArguments": ["/bin/bash", "-c", ordre, str(app)],
             "RunAtLoad": True, "StartInterval": 1800}
    if actif:
        try:
            with open(PLIST_SYNCHRO, "rb") as f:
                if plistlib.load(f) == plist:
                    return
        except Exception:
            pass
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{AGENT_SYNCHRO}"], capture_output=True)
    PLIST_SYNCHRO.unlink(missing_ok=True)
    if not actif:
        return
    PLIST_SYNCHRO.parent.mkdir(parents=True, exist_ok=True)
    with open(PLIST_SYNCHRO, "wb") as f:
        plistlib.dump(plist, f)
    p = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(PLIST_SYNCHRO)],
                       capture_output=True, text=True)
    log.info("Relance automatique de la synchronisation : %s", p.stderr.strip() or "OK")


_VEILLE_SYNCHRO = {"on": False}


def veiller_synchro():
    """Tant que l'application est ouverte, garde la synchronisation en marche."""
    if synchro is None or _VEILLE_SYNCHRO["on"]:
        return
    _VEILLE_SYNCHRO["on"] = True

    def veiller():
        ici = False
        while True:
            try:
                if synchro.reglages()["actif"] and not synchro.tourne():
                    # Si macOS refuse les dossiers au programme détaché, l'application s'en charge elle-même.
                    ici = ici or synchro.lire(synchro.ETAT, {}).get("phase") == "interdit"
                    if ici:
                        log.info("Synchronisation tenue par l'application elle-même")
                        synchro.boucle()
                    else:
                        synchro.lancer_fond()
            except Exception:
                log.exception("Veille de la synchronisation")
            time.sleep(20)
    threading.Thread(target=veiller, daemon=True).start()


STOP_AUTO = "stop-auto"


def demander_arret_auto():
    try:
        OUTILS.mkdir(parents=True, exist_ok=True)
        (OUTILS / STOP_AUTO).write_text(str(time.time()))
    except OSError as e:
        log.warning("Demande d'arrêt : %s", e)


def arret_auto_demande():
    return (OUTILS / STOP_AUTO).exists()


def oublier_arret_auto():
    try:
        (OUTILS / STOP_AUTO).unlink(missing_ok=True)
    except OSError:
        pass


def lire_etat_auto():
    try:
        d = json.loads(ETAT_AUTO.read_text())
        if time.time() - d.get("vu", 0) > 60:
            return None
        return d
    except Exception:
        return None


def programmer_essai(minutes=3):
    lanceur = lanceur_app()
    quand = datetime.now(TZ) + timedelta(minutes=minutes)
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{AGENT_ESSAI}"], capture_output=True)
    PLIST_ESSAI.parent.mkdir(parents=True, exist_ok=True)
    with open(PLIST_ESSAI, "wb") as f:
        plistlib.dump({"Label": AGENT_ESSAI,
                       "ProgramArguments": ["/bin/bash", str(lanceur), "--auto", "--essai"],
                       "StartCalendarInterval": [{"Hour": quand.hour, "Minute": quand.minute}],
                       "StandardOutPath": str(OUTILS / "essai.log"),
                       "StandardErrorPath": str(OUTILS / "essai.log")}, f)
    p = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(PLIST_ESSAI)],
                       capture_output=True, text=True)
    log.info("Essai programmé à %s : %s", quand.strftime("%Hh%M"), p.stderr.strip() or "OK")
    return quand


def effacer_essai(decharger=True):
    try:
        PLIST_ESSAI.unlink()
    except OSError:
        pass
    if decharger:
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{AGENT_ESSAI}"], capture_output=True)


def mode_auto(essai=False):
    r = lire_reglages()
    log.info("=== Lancement automatique%s ===", " (ESSAI)" if essai else "")
    if essai:
        effacer_essai(decharger=False)
    elif r["vacances"]:
        log.info("Mode vacances : rien à faire")
        return
    oublier_arret_auto()
    deja = lire_etat_auto()
    if deja and deja.get("actif"):
        log.info("Un enregistrement automatique est déjà en cours (%s) : rien à faire", deja.get("fichier"))
        return
    maintenant = datetime.now(TZ)
    creneau = (maintenant + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
    code = EDT.get((creneau.weekday(), creneau.hour))
    if not essai and (not code or not r["matieres"].get(code)):
        log.info("Pas de cours coché à %s", creneau.strftime("%Hh%M"))
        return
    debut, fin, _ = bloc_cours(creneau)
    mat = NOMS.get(code) if code else None
    if essai:
        debut, fin, mat = maintenant, maintenant + timedelta(minutes=10), (mat or "Essai")
    bloc = fin - debut > timedelta(minutes=50)
    log.info("Cours prévu : %s de %s à %s%s", mat, debut.strftime("%Hh%M"), fin.strftime("%Hh%M"),
             " (bloc de 2 cours, pause comprise)" if bloc else "")

    try:
        dedans = rejoindre_safari(debut + timedelta(minutes=15))
    except SafariBloque as e:
        log.error("%s", e)
        dedans = False
    if dedans:
        log.info("Dans le cours en écoute seule : j'enregistre tout de suite")
    else:
        attente = (debut - datetime.now(TZ)).total_seconds()
        log.warning("Écoute seule non confirmée : j'enregistre quand même (%.0f s d'attente)", max(0, attente))
        if attente > 0:
            time.sleep(attente)

    base = nom_cours(debut, mat)
    chemin = chemin_cours(base, "m4a", mat, creer=True)
    cap = Capture()
    try:
        cap.demarrer(chemin, r.get("app_audio", ""))
    except Exception as e:
        log.error("Enregistrement impossible : %r", e)
        return
    noter_cours(chemin.stem, dt=debut, mat=mat, origine="direct")
    a_nommer_ajouter(chemin.stem, debut, mat)
    pdf_noter(chemin.stem, debut, mat)
    t0 = time.time()
    log.info("Enregistrement démarré : %s", chemin.name)
    silence_max = 20 * 60 if bloc else 150
    limite = fin + timedelta(minutes=5)
    plafond = (limite - datetime.now(TZ)).total_seconds() + 15 * 60
    raison = ""
    # Boucle d'une seconde : l'application voit le niveau sonore en direct et l'arrêt
    # est pris en compte tout de suite. Les contrôles coûteux restent toutes les 10 s.
    tour = 0
    while True:
        time.sleep(1)
        tour += 1
        ecoule = time.time() - t0
        f = cap.flux()
        silence = f[1] if f else 0
        ecrire_etat_auto({"actif": True, "fichier": chemin.name, "matiere": mat or "", "debut": t0,
                          "fin": limite.timestamp(), "bloc": bloc, "vu": time.time(),
                          "mesure": bool(f and f[3]),
                          "niveau": round(f[2], 3) if f else 0})
        if arret_auto_demande():
            raison = "arrêt demandé depuis l'application"
        elif datetime.now(TZ) > limite:
            raison = f"fin du cours dépassée de 5 min ({fin:%Hh%M})"
        elif ecoule > plafond:
            raison = "durée maximale atteinte"
        elif ecoule > 180 and silence > silence_max:
            raison = f"plus de son depuis {silence_max // 60} min"
        elif tour % 10 == 0 and not bloc and ecoule > 90 and cours_fini():
            raison = "le cours est terminé"
        if raison:
            break
    log.info("Arrêt automatique après %.0f min : %s", (time.time() - t0) / 60, raison)
    cap.arreter()
    ecrire_etat_auto(None)
    oublier_arret_auto()
    log.info("Enregistrement terminé : %s (%.1f Mo)", chemin.name,
             chemin.stat().st_size / 1e6 if chemin.exists() else 0)
    if chemin.exists():
        lisible(chemin)
        log.info("Contrôle : %s", verdict_son(chemin) or "analyse impossible")
    if dossier_archive():
        try:
            copier_archive()
        except Exception as e:
            log.warning("Archivage : %s", e)


_DUREES = {}


def sur_place(f):
    """Vrai si le fichier est vraiment sur le disque. iCloud garde en ligne ce
    qu'on n'a pas ouvert depuis longtemps : y toucher le ferait revenir, et
    attendre quatre gigaoctets pour afficher une durée n'a pas de sens."""
    try:
        st = f.stat()
        return st.st_size == 0 or st.st_blocks * 512 >= st.st_size * 0.5
    except OSError:
        return False


def duree_connue(base, f):
    """La durée d'un cours, mesurée une seule fois puis retenue."""
    e = lire_index().get(base) or {}
    if e.get("secondes"):
        return e["secondes"]
    if f is None or not f.exists() or not sur_place(f):
        return 0
    d = duree_audio(f)
    if d:
        e = noter_cours(base)
        e["secondes"] = round(d, 1)
        ecrire_index()
    return d


def duree_audio(f):
    """Durée en secondes d'un fichier audio, 0 si inconnue."""
    cle = (str(f), f.stat().st_mtime_ns, f.stat().st_size)
    if cle in _DUREES:
        return _DUREES[cle]
    d = 0
    try:
        # iCloud peut avoir déchargé le fichier : le rapatrier prend du temps.
        p = subprocess.run([ffmpeg(), "-hide_banner", "-i", str(f)],
                           capture_output=True, text=True, timeout=180)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+)\.(\d+)", p.stderr)
        if m:
            h, mi, se, ce = (int(x) for x in m.groups())
            d = h * 3600 + mi * 60 + se + ce / 100
    except Exception as e:
        log.warning("Durée de %s : %s", f.name, e)
    _DUREES[cle] = d
    return d


def origine_auto(f):
    """Déduit l'origine d'un .m4a : le site produit du mono 64 kb/s, le direct du stéréo."""
    try:
        p = subprocess.run([ffmpeg(), "-hide_banner", "-i", str(f)], capture_output=True, text=True, timeout=20)
        m = re.search(r"Audio:.*?,\s*(mono|stereo)", p.stderr)
        if m:
            return "site" if m.group(1) == "mono" else "direct"
    except Exception as e:
        log.warning("Origine de %s : %s", f.name, e)
    return ""


def niveau_sonore(chemin):
    """(moyenne dB, maximum dB) du fichier, via ffmpeg."""
    p = subprocess.run([ffmpeg(), "-hide_banner", "-i", str(chemin), "-af", "volumedetect",
                        "-f", "null", "-"], capture_output=True, text=True, timeout=300)
    moy = re.search(r"mean_volume:\s*(-?[\d.]+) dB", p.stderr)
    mx = re.search(r"max_volume:\s*(-?[\d.]+) dB", p.stderr)
    return (float(moy.group(1)) if moy else None, float(mx.group(1)) if mx else None)


def verdict_son(chemin):
    try:
        moy, mx = niveau_sonore(chemin)
    except Exception as e:
        log.warning("Analyse du son : %s", e)
        return ""
    if moy is None:
        return ""
    log.info("Niveau de %s : moyenne %.1f dB, maximum %.1f dB", Path(chemin).name, moy, mx)
    if mx is None or mx < -50:
        return "⚠ Aucun son dans l'enregistrement : vérifie l'application choisie dans Réglages."
    if moy < -45:
        return f"⚠ Son très faible (moyenne {moy:.0f} dB) : monte le volume du Mac avant le prochain cours."
    return f"Son correct : moyenne {moy:.0f} dB, pointe {mx:.0f} dB."


def diagnostic_son():
    """Écoute 6 s et écrit dans le journal ce que macOS renvoie pour le niveau sonore."""
    log.info("=== Diagnostic du son ===")
    f = enreg() / ".diagnostic.m4a"
    cap = Capture()
    try:
        cap.demarrer(f, lire_reglages().get("app_audio", ""))
    except Exception as e:
        log.error("Diagnostic : capture impossible : %r", e)
        return
    vu = {}
    t0 = time.time()
    while time.time() - t0 < 6:
        time.sleep(0.3)
        fl = cap.flux()
        if fl:
            vu = {"blocs": fl[0], "niveau": fl[2], "mesure": fl[3]}
    log.info("Diagnostic : %s", vu or "aucun bloc reçu")
    cap.arreter()
    try:
        if f.exists():
            log.info("Diagnostic : %s", verdict_son(f) or "analyse impossible")
            f.unlink()
    except OSError:
        pass
    log.info("=== Fin du diagnostic ===")


def autorisation_ecran():
    try:
        import Quartz
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception as e:
        log.warning("Vérification de l'autorisation : %s", e)
        return True


def demander_ecran():
    """Affiche la demande d'autorisation macOS. True si accordée."""
    try:
        import Quartz
        if Quartz.CGPreflightScreenCaptureAccess():
            return True
        log.info("Demande d'autorisation d'enregistrement affichée")
        Quartz.CGRequestScreenCaptureAccess()
        time.sleep(1)
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception as e:
        log.warning("Demande d'autorisation : %s", e)
        return False


def ouvrir_reglages_ecran():
    subprocess.run(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"])


def applications_audio():
    import ScreenCaptureKit as SCK
    ev, res = threading.Event(), {}

    def recu(contenu, err):
        res["c"], res["e"] = contenu, err
        ev.set()
    SCK.SCShareableContent.getShareableContentWithCompletionHandler_(recu)
    if not ev.wait(15) or res.get("e") is not None:
        return []
    navigateurs = ("safari", "chrome", "chromium", "brave", "firefox", "edge", "opera", "vivaldi", "arc", "orion")
    vus, out = set(), []
    for a in res["c"].applications():
        b, n = a.bundleIdentifier(), a.applicationName()
        if not b or b in vus:
            continue
        cle = (b + " " + (n or "")).lower()
        if not any(x in cle for x in navigateurs) or "helper" in cle:
            continue
        vus.add(b)
        out.append({"id": b, "nom": n})
    out.sort(key=lambda x: x["nom"].lower())
    return out


# ---------- Archive (disque externe ou NAS) ----------

def empreinte(f, taille=1 << 20):
    h = hashlib.sha256()
    with open(f, "rb") as fh:
        h.update(fh.read(taille))
        if f.stat().st_size > 2 * taille:
            fh.seek(-taille, os.SEEK_END)
            h.update(fh.read(taille))
    h.update(str(f.stat().st_size).encode())
    return h.hexdigest()


def dossier_archive():
    """Dossier d'archive s'il est accessible, sinon None."""
    d = (lire_reglages().get("archive") or "").strip()
    if not d:
        return None
    p = Path(d).expanduser()
    if not p.is_dir():
        return None
    cible = p / "Enregistrements"
    try:
        cible.mkdir(exist_ok=True)
        t = cible / ".ecriture"
        t.write_text("ok")
        t.unlink()
    except OSError:
        return None
    return cible


# Pendant une copie vers le disque, la barre du bas compte les fichiers, pas
# les tâches : « 12 sur 48 » dit bien plus que « 0 sur 1 ».
COPIE = {"faits": 0, "total": 0}


def copier_archive(prog=None, annule=None):
    """Copie les fichiers absents ou plus récents. Rend (copiés, ignorés, erreurs)."""
    cible = dossier_archive()
    if cible is None:
        return None
    aligner_archive()
    fichiers = sorted(f for f in enreg().rglob("*")
                      if f.is_file() and f.suffix.lower() in (".m4a", ".docx", ".pdf")
                      and not f.name.startswith("."))
    # On regarde d'abord ce qu'il y a à faire, pour pouvoir l'annoncer avant de commencer.
    a_copier, octets, ignores = [], 0, 0
    for f in fichiers:
        d = cible / f.relative_to(enreg())
        if d.exists() and d.stat().st_size == f.stat().st_size and d.stat().st_mtime >= f.stat().st_mtime - 4:
            ignores += 1
            continue
        if d.exists() and d.stat().st_mtime > f.stat().st_mtime + 4:
            log.info("Archive plus récente, conservée : %s", f.name)
            ignores += 1
            continue
        a_copier.append(f)
        octets += f.stat().st_size
    estime = octets / 1e6 / max(1.0, debit_disque())
    log.info("Archivage : %d fichier(s) à copier (%.0f Mo), %d déjà à jour, environ %.0f s",
             len(a_copier), octets / 1e6, ignores, estime)
    if prog:
        prog("À copier : %d fichier(s), %.0f Mo" % (len(a_copier), octets / 1e6), 0.0)
    if not a_copier:
        log.info("Archivage vers %s : rien à copier, %d déjà à jour", cible, ignores)
        COPIE.update(faits=0, total=0)
        return 0, ignores, 0
    COPIE.update(faits=0, total=len(a_copier))
    copies = soucis = 0
    faits_octets, t_debut = 0, time.time()
    for i, f in enumerate(a_copier):
        if annule and annule():
            raise Annulation()
        COPIE["faits"] = i
        if prog:
            reste = (octets - faits_octets) / 1e6 / max(1.0, debit_disque())
            quand = "bient\u00f4t fini" if reste < 15 else ("encore " + hms(reste))
            prog("Copie %d sur %d : %s (%s)"
                 % (i + 1, len(a_copier), f.name, quand), faits_octets / max(1, octets))
        rel = f.relative_to(enreg())
        d = cible / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        tmp = d.parent / ("~" + f.name)
        etape = "copie"
        try:
            shutil.copyfile(f, tmp)
            etape = "vérification"
            if empreinte(tmp) != empreinte(f):
                raise OSError("copie différente de l'original")
            etape = "date"
            try:
                os.utime(tmp, (f.stat().st_atime, f.stat().st_mtime))
            except OSError:
                pass
            etape = "renommage"
            os.replace(tmp, d)
            copies += 1
            faits_octets += f.stat().st_size
        except Exception as e:
            soucis += 1
            log.warning("Archivage de %s (%s) : %s", f.name, etape, e)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    noter_debit(faits_octets, time.time() - t_debut)
    log.info("Archivage vers %s : %d copié(s), %d déjà à jour, %d échec(s)", cible, copies, ignores, soucis)
    # Un échec vient presque toujours d'un fichier qu'iCloud n'a pas rendu à
    # temps. On repasse jusqu'à trois fois : à la fin, plus rien ne manque.
    if soucis and not (annule and annule()):
        for essai in (1, 2, 3):
            log.info("Reprise des fichiers en échec (essai %d)", essai)
            time.sleep(3)
            r = copier_archive(prog, annule)
            if not r or r[2] == 0:
                break
            copies += r[0]
            soucis = r[2]
    COPIE.update(faits=0, total=0)
    return copies, ignores, soucis


def audios_liberables():
    """Audios présents sur le Mac et déjà archivés à l'identique."""
    cible = dossier_archive()
    if cible is None:
        return []
    out = []
    for f in enreg().rglob("*.m4a"):
        d = cible / f.relative_to(enreg())
        if d.exists() and d.stat().st_size == f.stat().st_size and empreinte(d) == empreinte(f):
            out.append(f)
    return out


# ---------- Vitesse de transcription (pour estimer l'attente) ----------

VITESSE = OUTILS / "vitesse.json"


def vitesse_moyenne():
    """Combien de secondes de cours sont transcrites par seconde de calcul."""
    try:
        d = json.loads(VITESSE.read_text())
        if d.get("n") and d.get("facteur"):
            return float(d["facteur"])
    except Exception:
        pass
    return 5.0          # estimation prudente avant la première mesure


def noter_vitesse(secondes_audio, secondes_calcul):
    if secondes_calcul <= 1 or secondes_audio <= 1:
        return
    f = secondes_audio / secondes_calcul
    try:
        d = json.loads(VITESSE.read_text())
        n, ancien = int(d.get("n", 0)), float(d.get("facteur", f))
    except Exception:
        n, ancien = 0, f
    n = min(n + 1, 20)
    nouveau = ancien + (f - ancien) / n
    try:
        VITESSE.write_text(json.dumps({"n": n, "facteur": round(nouveau, 3)}))
    except OSError:
        pass
    log.info("Vitesse de transcription : %.1f× le temps réel (moyenne sur %d cours : %.1f×)",
             f, n, nouveau)


# ---------- Temps réel de chaque type de tâche ----------
# Chaque type est mesuré à part, en secondes de travail par minute de cours,
# pour que l'attente annoncée corresponde au travail réellement demandé.

MESURES = OUTILS / "mesures.json"
MESURES_DEFAUT = {"tele": 1.6, "pdf": 1.2, "texte": 12.0}


def par_minute(quoi):
    try:
        e = json.loads(MESURES.read_text()).get(quoi) or {}
        if e.get("n") and e.get("s"):
            return float(e["s"])
    except Exception:
        pass
    return MESURES_DEFAUT.get(quoi, 2.0)


def noter_tache(quoi, minutes, secondes):
    """Retient le temps qu'a vraiment pris une tâche, rapporté à la durée du cours."""
    if not minutes or minutes < 1 or secondes < 2:
        return
    v = secondes / float(minutes)
    try:
        d = json.loads(MESURES.read_text())
    except Exception:
        d = {}
    e = d.get(quoi) or {}
    n, ancien = int(e.get("n", 0)), float(e.get("s", v))
    n = min(n + 1, 15)
    nouveau = ancien + (v - ancien) / n
    d[quoi] = {"n": n, "s": round(nouveau, 2)}
    try:
        MESURES.write_text(json.dumps(d))
    except OSError:
        pass
    log.info("Mesure %s : %.1f s par minute de cours (moyenne sur %d : %.1f)",
             quoi, v, n, nouveau)


DEBIT = OUTILS / "debit-disque.json"


def debit_disque():
    """Mégaoctets par seconde vers le disque d'archive, d'après les copies précédentes."""
    try:
        d = json.loads(DEBIT.read_text())
        if d.get("n") and d.get("mo_s"):
            return float(d["mo_s"])
    except Exception:
        pass
    return 40.0          # estimation prudente avant la première mesure


def noter_debit(octets, secondes):
    if secondes < 0.5 or octets < 1e6:
        return
    v = octets / 1e6 / secondes
    try:
        d = json.loads(DEBIT.read_text())
        n, ancien = int(d.get("n", 0)), float(d.get("mo_s", v))
    except Exception:
        n, ancien = 0, v
    n = min(n + 1, 10)
    nouveau = ancien + (v - ancien) / n
    try:
        DEBIT.write_text(json.dumps({"n": n, "mo_s": round(nouveau, 1)}))
    except OSError:
        pass
    log.info("Débit vers le disque : %.0f Mo/s (moyenne %.0f Mo/s)", v, nouveau)


# ---------- Renommage et rattrapage des libellés ----------

def chemin_archive(base, ext):
    """Chemin d'un fichier de cours sur le disque d'archive, ou None."""
    c = dossier_archive()
    if c is None:
        return None
    nom = "%s.%s" % (base, ext)
    mat = matiere_de(base)
    for x in (c / (mat or "Autres").replace("/", "-") / nom, c / nom):
        if x.exists():
            return x
    for d in c.iterdir():
        if d.is_dir() and (d / nom).exists():
            return d / nom
    return None


# ---------- Les cours du NAS ----------
# Lire le NAS peut durer, ou se bloquer si le réseau tombe : une tâche à part s'en charge,
# et la dernière liste vue reste affichée quand le NAS est hors de portée.

LISTE_NAS = DONNEES / "nas-liste.json"
_NAS = {"cherche": False, "fini": 0, "joignable": False, "message": "", "racine": None}
_NAS_VERROU = threading.Lock()


def nas_lu():
    """{"quand": heure de la dernière lecture, "fichiers": [[chemin, taille, date], ...]}"""
    if "lu" not in _NAS:
        d = synchro.lire(LISTE_NAS, {}) if synchro else {}
        _NAS["lu"] = d if isinstance(d.get("fichiers"), list) else {"quand": 0, "fichiers": []}
    return _NAS["lu"]


def chercher_nas(attente=30):
    """Relit le NAS en arrière-plan, au plus une fois toutes les 30 secondes."""
    with _NAS_VERROU:
        if synchro is None or _NAS["cherche"] or time.time() - _NAS["fini"] < attente:
            return
        _NAS.update(cherche=True, debut=time.time())

    def lire_nas():
        joignable, message, racine = False, "", None
        try:
            cfg = synchro.reglages()
            racine, _, message = synchro.trouver_nas(cfg)
            if racine is None and not synchro.montages():
                synchro.remonter(cfg["url"])
                racine, _, message = synchro.trouver_nas(cfg)
            if racine is None and not synchro.montages():
                message = "Le NAS n'est pas joignable d'ici."
            if racine is not None:
                vus = synchro.inventaire(racine)
                lu = {"quand": time.time(), "fichiers": [[str(f.chemin.relative_to(racine)), f.taille, f.mtime]
                                                         for f in vus.values()]}
                _NAS["lu"], joignable, message = lu, True, ""
                synchro.ecrire(LISTE_NAS, lu)
        except synchro.Interdit:
            message = ("macOS bloque l'accès au NAS. Dans Réglages Système, « Confidentialité et sécurité », "
                       "« Fichiers et dossiers », autorise « Volumes réseau » pour Accès Cours.")
        except Exception as e:
            log.warning("Lecture du NAS : %s", e)
            message = "Le NAS ne répond pas."
        if message != _NAS["message"] or joignable != _NAS["joignable"]:
            log.info("NAS dans « Mes cours » : %s", message or "%d fichiers" % len(nas_lu()["fichiers"]))
        _NAS.update(cherche=False, fini=time.time(), joignable=joignable, message=message, racine=racine)
    threading.Thread(target=lire_nas, daemon=True).start()


def chemin_nas(base, ext):
    """Le vrai chemin sur le NAS, avec les accents tels que le NAS les a écrits. None s'il n'y est pas."""
    if not _NAS["joignable"] or _NAS["racine"] is None:
        return None
    voulu = synchro.cle_nom("%s.%s" % (base, ext))
    for rel, _, _ in nas_lu()["fichiers"]:
        if synchro.cle_nom(Path(rel).name) == voulu:
            return _NAS["racine"] / rel
    return None


def aligner_archive():
    """Renomme sur le disque les cours renommés sur le Mac pendant que le disque était débranché.

    Sans ça, l'archivage recopierait les nouveaux noms à côté des anciens : des doublons
    de plusieurs gigaoctets.
    """
    cible = dossier_archive()
    if cible is None:
        return 0
    idx = lire_index()
    anciens, par_date = {}, {}
    for base, e in idx.items():
        for al in e.get("alias", []):
            anciens[al] = base
        if e.get("dt"):
            par_date[e["dt"][:16]] = base
    n = 0
    for f in list(cible.rglob("*")):
        if not f.is_file() or f.suffix.lower() not in (".m4a", ".docx", ".pdf"):
            continue
        neuf = anciens.get(f.stem)
        if not neuf:
            # fichier rest\u00e9 \u00e0 l'ancien format : on le retrouve par sa date et son heure
            m = ANCIEN_NOM.match(f.stem)
            if m:
                an, mo, j, h, mi, _ = m.groups()
                neuf = par_date.get("%s-%s-%sT%s:%s" % (an, mo, j, h, mi))
        if not neuf or neuf == f.stem:
            continue
        d = f.with_name("%s%s" % (neuf, f.suffix))
        if d.exists():
            continue
        try:
            f.rename(d)
            n += 1
        except OSError as e:
            log.warning("Renommage sur le disque de %s : %s", f.name, e)
    if n:
        log.info("%d fichier(s) renommé(s) sur le disque d'archive", n)
    return n


def renommer_cours(ancien, neuf):
    """Renomme les trois fichiers d'un cours, sur le Mac et sur le disque. Rend le nombre de fichiers déplacés."""
    if not neuf or ancien == neuf:
        return 0
    n = 0
    mat = matiere_de(ancien)
    for ext in ("m4a", "docx", "pdf"):
        src = chemin_cours(ancien, ext, mat)
        if not src.exists():
            continue
        dst = src.with_name("%s.%s" % (neuf, ext))
        if dst.exists():
            log.info("Renommage ignoré, %s existe déjà", dst.name)
            continue
        try:
            src.rename(dst)
            n += 1
        except OSError as e:
            log.warning("Renommage de %s : %s", src.name, e)
    for ext in ("m4a", "docx", "pdf"):
        src = chemin_archive(ancien, ext)
        if src is None:
            continue
        dst = src.with_name("%s.%s" % (neuf, ext))
        if dst.exists():
            continue
        try:
            src.rename(dst)
        except OSError as e:
            log.warning("Renommage sur le disque de %s : %s", src.name, e)
    if n:
        renommer_index(ancien, neuf)
    return n


# --- Bloc-notes : les cours enregistrés en direct, dont le site n'a pas encore donné le libellé ---

def a_nommer_lire():
    try:
        return json.loads(A_NOMMER.read_text()) if A_NOMMER.exists() else []
    except Exception:
        log.warning("a-nommer.json illisible")
        return []


def a_nommer_ecrire(liste):
    try:
        if liste:
            A_NOMMER.write_text(json.dumps(liste, ensure_ascii=False, indent=1))
        else:
            A_NOMMER.unlink(missing_ok=True)
    except OSError as e:
        log.warning("Écriture de a-nommer.json : %s", e)


def a_nommer_ajouter(base, dt, mat):
    """Note qu'il faudra demander au site comment ce cours s'appelle."""
    liste = a_nommer_lire()
    if any(x.get("base") == base for x in liste):
        return
    liste.append({"base": base, "dt": dt.isoformat(), "mat": mat or "",
                  "jour": JOURS[dt.weekday()], "heure": "%02dh%02d" % (dt.hour, dt.minute),
                  "note": time.time()})
    a_nommer_ecrire(liste)
    log.info("À nommer plus tard : %s (%s %s à %s)", base, mat or "cours",
             JOURS[dt.weekday()], "%02dh%02d" % (dt.hour, dt.minute))


def replays_recents(pages=4, jusqua=None):
    """Les cours du site, du plus récent au plus ancien.

    jusqua : on continue de remonter les pages tant qu'on n'a pas dépassé cette date,
    sinon on s'arrête après `pages` pages. Sans ça, un cours de septembre ne retrouve
    jamais son libellé, parce qu'il est bien au-delà des premières pages.
    """
    out = []
    limite = 40 if jusqua is not None else pages
    for page in range(1, limite + 1):
        recs, total = liste_replays(page)
        out += recs
        if page >= total:
            break
        if jusqua is not None and recs and recs[-1]["dt"].date() < jusqua:
            break
        if jusqua is None and page >= pages:
            break
    return out


FAUSSES_MAT = {"", "Cours", "Autres"}


def apparier(recs, dt, mat):
    """Le cours du site qui correspond à cet enregistrement : même jour, même heure à une heure près.

    La matière ne sert qu'à départager : certains fichiers portent « Cours » faute de mieux,
    alors que le site n'annonce aucune matière pour eux.
    """
    cands = [r for r in recs
             if r["dt"].date() == dt.date() and abs((r["dt"] - dt).total_seconds()) <= 3600]
    if not cands:
        return None
    if (mat or "") not in FAUSSES_MAT:
        exact = [r for r in cands if (r["mat"] or "") == mat]
        if exact:
            cands = exact
    return min(cands, key=lambda r: abs((r["dt"] - dt).total_seconds()))


def rattraper_noms():
    """Cherche sur le site le libellé des cours enregistrés en direct, et les renomme."""
    liste = a_nommer_lire()
    if not liste:
        return 0
    plus_vieux = None
    for item in liste:
        try:
            d = datetime.fromisoformat(item["dt"]).date()
            plus_vieux = d if plus_vieux is None else min(plus_vieux, d)
        except Exception:
            continue
    try:
        recs = replays_recents(jusqua=plus_vieux)
    except Exception as e:
        log.info("Rattrapage des noms : site injoignable (%s), on réessaiera au prochain lancement", e)
        return 0
    faits, restant = 0, []
    for item in liste:
        try:
            dt = datetime.fromisoformat(item["dt"])
        except Exception:
            continue
        trouve = apparier(recs, dt, item.get("mat") or "")
        if trouve is None:
            if time.time() - item.get("note", 0) > 30 * 86400:
                log.info("Toujours pas de replay pour %s après 30 jours : on abandonne", item["base"])
            else:
                restant.append(item)
            continue
        lib = trouve.get("libelle", "")
        noter_cours(item["base"], rid=trouve["id"], duree=trouve.get("duree"), libelle=lib)
        if not lib:
            log.info("Le replay de %s n'a pas de libellé : le nom reste tel quel", item["base"])
            faits += 1
            continue
        neuf = nom_cours(dt, item.get("mat"), lib)
        if renommer_cours(item["base"], neuf):
            log.info("Nom retrouvé : %s → %s", item["base"], neuf)
            faits += 1
        else:
            restant.append(item)
    a_nommer_ecrire(restant)
    if faits:
        log.info("%d cours renommé(s) d'après le site", faits)
    return faits


# --- Bloc-notes des PDF : les cours dont les diapositives manquent encore ---

def pdf_lire():
    try:
        return json.loads(A_PDF.read_text()) if A_PDF.exists() else []
    except Exception:
        log.warning("pdf-manquants.json illisible")
        return []


def pdf_ecrire(liste):
    try:
        if liste:
            A_PDF.write_text(json.dumps(liste, ensure_ascii=False, indent=1))
        else:
            A_PDF.unlink(missing_ok=True)
    except OSError as e:
        log.warning("Écriture de pdf-manquants.json : %s", e)


def pdf_noter(base, dt, mat):
    """Note qu'il faudra aller chercher les diapositives de ce cours."""
    if (lire_index().get(base) or {}).get("pdf") == "aucun":
        return
    liste = pdf_lire()
    if any(x.get("base") == base for x in liste):
        return
    liste.append({"base": base, "dt": dt.isoformat() if dt else "", "mat": mat or "",
                  "note": time.time()})
    pdf_ecrire(liste)


def recenser_pdf_manquants():
    """Passe en revue les cours : ceux qui ont un son mais pas de PDF entrent au bloc-notes."""
    n = 0
    for f in enreg().rglob("*.m4a"):
        if f.name.startswith("."):
            continue
        base = f.stem
        if chemin_cours(base, "pdf").exists():
            continue
        avant = len(pdf_lire())
        pdf_noter(base, date_de(base, f), matiere_de(base))
        if len(pdf_lire()) > avant:
            n += 1
    if n:
        log.info("%d cours sans diapositives, à récupérer dès que possible", n)
    return n


def rattraper_pdf(prog=None, annule=None):
    """Récupère les diapositives manquantes. Ce qui n'est pas encore publié attend le prochain lancement."""
    liste = pdf_lire()
    if not liste:
        return 0
    plus_vieux = None
    for item in liste:
        try:
            d = datetime.fromisoformat(item["dt"]).date()
            plus_vieux = d if plus_vieux is None else min(plus_vieux, d)
        except Exception:
            continue
    try:
        recs = replays_recents(jusqua=plus_vieux)
    except Exception as e:
        log.info("PDF manquants : site injoignable (%s), on réessaiera au prochain lancement", e)
        return 0
    faits, restant = 0, []
    for i, item in enumerate(liste):
        if annule and annule():
            restant += liste[i:]
            break
        base = item["base"]
        if chemin_cours(base, "pdf").exists():
            faits += 1
            continue
        e = lire_index().get(base) or {}
        rec = None
        if e.get("id"):
            rec = next((r for r in recs if r["id"] == e["id"]), None)
        if rec is None:
            try:
                dt = datetime.fromisoformat(item["dt"]) if item.get("dt") else None
            except Exception:
                dt = None
            if dt is not None:
                rec = apparier(recs, dt, item.get("mat") or "")
        if rec is None:
            if time.time() - item.get("note", 0) > 30 * 86400:
                log.info("Toujours pas de replay pour les diapositives de %s : on abandonne", base)
            else:
                restant.append(item)
            continue
        if prog:
            prog("Diapositives : %s" % base, (i + 1) / len(liste))
        try:
            r = telecharger_pdf(dict(rec, mat=matiere_de(base) or rec["mat"]),
                                prog or (lambda *a: None), annule, base=base)
        except Annulation:
            restant += liste[i:]
            break
        except Exception as ex:
            log.warning("Diapositives de %s : %s", base, ex)
            restant.append(item)
            continue
        if r is None:
            noter_cours(base, libelle=e.get("libelle"))
            lire_index()[base]["pdf"] = "aucun"
            ecrire_index()
            log.info("Aucune diapositive pour %s : on ne redemandera plus", base)
        else:
            log.info("Diapositives récupérées : %s", r.name)
        faits += 1
    pdf_ecrire(restant)
    if faits:
        log.info("%d cours traité(s) pour les diapositives, %d en attente", faits, len(restant))
    return faits


def renommer_anciens(prog=None):
    """Passe tous les fichiers déjà enregistrés au nouveau nom, en reprenant les libellés du site."""
    bases = sorted({f.stem for f in enreg().rglob("*")
                    if f.is_file() and f.suffix.lower() in (".m4a", ".docx", ".pdf")
                    and not f.name.startswith(".")})
    anciens = [b for b in bases if ANCIEN_NOM.match(b)]
    if not anciens:
        return 0
    plus_vieux = None
    for b in anciens:
        d = date_de(b, chemin_cours(b, "m4a"))
        if d is not None:
            plus_vieux = d.date() if plus_vieux is None else min(plus_vieux, d.date())
    try:
        recs = replays_recents(jusqua=plus_vieux)
        log.info("Renommage : %d cours lus sur le site, jusqu'au %s", len(recs), plus_vieux)
    except Exception as e:
        log.warning("Renommage des anciens : site injoignable (%s)", e)
        recs = []
    pris = set(bases)
    faits = 0
    for i, b in enumerate(anciens):
        if prog:
            prog("Renommage des anciens cours", (i + 1) / len(anciens))
        dt = date_de(b, chemin_cours(b, "m4a"))
        mat = matiere_de(b)
        if dt is None:
            continue
        lib = ""
        r = apparier(recs, dt, mat or "")
        if r is not None:
            lib = r.get("libelle", "")
            noter_cours(b, rid=r["id"], duree=r.get("duree"))
        noter_cours(b, dt=dt, mat=mat, libelle=lib)
        neuf = nom_cours(dt, mat, lib, eviter=pris)
        if renommer_cours(b, neuf):
            pris.discard(b)
            pris.add(neuf)
            faits += 1
        else:
            neuf = b
        if not lib:
            # le site ne nous a encore rien dit : on redemandera plus tard
            a_nommer_ajouter(neuf, dt, mat)
    if faits:
        log.info("%d ancien(s) cours renommé(s)", faits)
    return faits


# ---------- Interface ----------

# ---------- Se mettre à jour tout seul, sans déranger ----------

MAJ_CADENCE = 900        # secondes entre deux regards sur GitHub
MAJ_CALME = 180          # personne n'a touché à l'application depuis ce temps


def place_fenetre():
    """Où est la fenêtre : "" si elle est devant, --derriere ou --reduite."""
    try:
        from AppKit import NSApplication
        from webview.platforms.cocoa import BrowserView
        a = NSApplication.sharedApplication()
        if a.isHidden() or any(v.window.isMiniaturized() for v in BrowserView.instances.values()):
            return "--reduite"
        return "" if a.isActive() else "--derriere"
    except Exception as e:
        log.warning("Place de la fenêtre : %s", e)
        return "--derriere"


def rester_discret():
    """Empêche la fenêtre de passer devant les autres à l'ouverture."""
    from webview.platforms import cocoa

    class Discret:
        def __init__(self, vrai):
            self.__dict__["vrai"] = vrai

        def __getattr__(self, nom):
            return getattr(self.vrai, nom)

        def activateIgnoringOtherApps_(self, _):
            pass
    vrai = cocoa.BrowserView.app
    cocoa.BrowserView.app = Discret(vrai)
    t = threading.Timer(15, lambda: setattr(cocoa.BrowserView, "app", vrai))
    t.daemon = True
    t.start()


def veiller_maj(api):
    """Application ouverte et au repos : installe la nouvelle version et redémarre à la même place."""
    def veiller():
        while True:
            time.sleep(MAJ_CADENCE)
            try:
                if not api.au_repos() or not maj.nouveaute():
                    continue
                maj.au_lancement()
                # Un travail a pu commencer entre-temps : on attend qu'il finisse.
                while maj.ETAT.get("phase") == "prete":
                    if api.au_repos():
                        place = place_fenetre()
                        log.info("Mise à jour au repos : redémarrage (%s)", place or "devant")
                        if not api.maj_redemarrer(place).get("ok"):
                            break
                    time.sleep(60)
            except Exception:
                log.exception("Mise à jour au repos")
    threading.Thread(target=veiller, daemon=True).start()


class Api:
    def __init__(self):
        self._recs, self._etats, self._taches = {}, {}, queue.Queue()
        self._statut, self._occupe, self._prog = "Prêt", False, None
        self._capture, self._debut_direct, self._dernier = Capture(), None, None
        self._err_direct = ""
        self._etats_fichier = {}
        self._veille = False
        self._verrou = threading.Lock()
        self._annule = threading.Event()
        self._tentative = False
        self._annules = set()
        self._courant = None
        self._prepare = False
        self._choix = False
        self._attente = []            # ce qui reste à faire, pour l'afficher
        self._courant_nom = ""
        self._bases = {}              # id du cours -> (nom de fichier, matière)
        self._avoirs_sig = None       # état des dossiers, pour ne pas tout relire
        self._avoirs_val = {}
        self._lot_total = 0           # combien de cours dans la série en cours
        self._lot_faits = 0           # combien sont déjà terminés
        threading.Thread(target=self._travailleur, daemon=True).start()

    MINI = {"m4a": 200_000, "docx": 2_000, "pdf": 2_000}   # en dessous, le fichier est vide ou raté

    def _signature(self):
        """Une empreinte des dossiers d'enregistrement. Tant qu'elle ne bouge
        pas, rien n'a été ajouté ni supprimé : inutile de tout relire."""
        try:
            d = enreg()
            t = d.stat().st_mtime
            for x in d.iterdir():
                if x.is_dir():
                    t = max(t, x.stat().st_mtime)
            return round(t, 2)
        except OSError:
            return 0

    def avoirs(self):
        """Ce qui est présent sur le disque pour chaque cours affiché, relu à
        chaque changement de dossier : les repères suivent en direct."""
        sig = self._signature()
        # pendant un travail, un fichier grossit sans que son dossier change :
        # on relit à chaque fois, c'est le moment où les repères bougent
        if sig == self._avoirs_sig and not self._occupe:
            return self._avoirs_val
        out = {}
        for b, mat in list(self._bases.values()):
            if b:
                out[b] = self._presences(b, mat)
        self._avoirs_sig, self._avoirs_val = sig, out
        return out

    def _presences(self, base, mat=None):
        """Ce qui existe déjà pour ce cours : son, texte, PDF. Un fichier vide ne compte pas."""
        out = {}
        for e in ("m4a", "docx", "pdf"):
            f = chemin_cours(base, e, mat)
            try:
                out[e] = f.exists() and f.stat().st_size >= self.MINI[e]
            except OSError:
                out[e] = False
        return out

    def _trop_court(self, base, mat=None):
        """Vrai si l'audio est vide, ou bien plus court que la durée attendue du cours."""
        f = chemin_cours(base, "m4a", mat)
        if not f.exists():
            return False
        try:
            if f.stat().st_size < self.MINI["m4a"]:
                return True
        except OSError:
            return False
        prevue = (lire_index().get(base) or {}).get("duree_prevue")
        attendue = (prevue or 45) * 60
        try:
            reelle = duree_connue(base, f)
        except Exception:
            return False
        return reelle > 0 and reelle < max(300, attendue * 0.5)

    def _en_file(self, genre, x, cle, nom, quoi, secondes=0):
        """Met une tâche en file et la rend visible dans l'application."""
        self._attente.append({"cle": cle, "nom": nom, "quoi": quoi, "s": round(secondes)})
        if not self._occupe and not self._attente[:-1]:
            self._lot_total, self._lot_faits = 0, 0   # nouvelle série
        self._lot_total += 1
        self._taches.put((genre, x))

    def _hors_file(self, cle):
        self._attente = [t for t in self._attente if t["cle"] != cle]

    def _estimation(self, minutes, avec_texte, avec_tele=True, avec_pdf=True):
        """Secondes prévues, en additionnant ce que chaque type de tâche prend vraiment."""
        mn = minutes or 45
        s = 0.0
        if avec_tele:
            s += mn * par_minute("tele")
        if avec_pdf:
            s += mn * par_minute("pdf")
        if avec_texte:
            s += mn * par_minute("texte")
        return max(20, s)

    def journal(self, txt):
        log.info("[interface] %s", txt)

    def _liste_louvre(self):
        """Les séances de l'École du Louvre. La date vraie n'est connue qu'une fois
        la séance récupérée : avant, on les regroupe simplement sous un même bandeau."""
        try:
            seances = louvre_seances()
        except SafariBloque as e:
            return {"erreur": str(e)}
        except Exception as e:
            log.warning("Séances de l'École du Louvre : %s", e)
            return {"erreur": str(e)}
        d = lire_index()
        out = []
        for r in seances:
            rec = {"id": r["id"], "titre": r["titre"], "libelle": propre(r["titre"]),
                   "mat": "Architecture", "duree": None, "dt": None}
            for b, e in d.items():
                if e.get("id") == r["id"] and e.get("dt"):
                    try:
                        rec["dt"] = datetime.fromisoformat(e["dt"])
                    except ValueError:
                        pass
                    break
            self._recs[r["id"]] = rec
            dt = rec["dt"]
            b = nom_du_replay(rec) if dt else ""
            pres = self._presences(b, rec["mat"]) if b else {"m4a": False, "docx": False, "pdf": False}
            # La durée d'une séance n'est connue qu'une fois le son récupéré :
            # on la lit alors dans le fichier lui-même.
            mn = (lire_index().get(b) or {}).get("duree_prevue") if b else None
            if not mn and pres["m4a"]:
                try:
                    mn = round(duree_connue(b, chemin_cours(b, "m4a", rec["mat"])) / 60) or None
                    if mn:
                        noter_cours(b, duree=mn)
                except Exception:
                    mn = None
            rec["duree"] = mn
            self._bases[r["id"]] = (b, rec["mat"])
            # Une séance n'est bonne que si le fichier dure aussi longtemps
            # qu'elle : sinon il manque la fin, et on le dit.
            ei = (lire_index().get(b) or {}) if b else {}
            incomplet = bool(ei.get("secondes_source")
                             and ei.get("secondes") is not None
                             and ei["secondes_source"] - ei["secondes"] > 2)
            out.append({
                "id": r["id"], "code": "ARCHI", "autre": rec["libelle"],
                "secours": False,
                "sem": "louvre", "semNom": "Cours en ligne", "ecart": 0,
                "semDates": "%d séance%s" % (len(seances), "s" if len(seances) > 1 else ""),
                "jour": str(dt.date()) if dt else "",
                "jourNom": ("%s %d %s" % (JOURS[dt.weekday()].capitalize(), dt.day,
                                          MOIS[dt.month - 1])) if dt else "Date connue après récupération",
                "heure": "",
                # à la seconde près quand on l'a mesurée, sinon en minutes
                "duree": (ei["secondes"] / 60) if ei.get("secondes") else rec.get("duree"),
                "ts": dt.timestamp() if dt else 0,
                "base": b, "libelle": rec["libelle"],
                "a": pres, "court": bool(pres["m4a"] and incomplet),
                "etat": self._etats.get(r["id"]) or ("fait" if pres["docx"]
                        else ("audio" if pres["m4a"] else "")),
            })
        log.info("École du Louvre : %d séance(s) affichée(s)", len(out))
        return {"recs": out, "pages": 1}

    def liste(self, page):
        if au_louvre():
            return self._liste_louvre()
        try:
            recs, pages = liste_replays(page)
        except Exception as e:
            log.warning("Liste des replays (page %s) : %s", page, e)
            return {"erreur": str(e)}
        ref = (datetime.now(TZ) - timedelta(days=datetime.now(TZ).weekday())).date()
        out = []
        for r in recs:
            self._recs[r["id"]] = r
            dt = r["dt"]
            b = nom_du_replay(r)
            pres = self._presences(b, r["mat"])
            lundi = (dt - timedelta(days=dt.weekday())).date()
            vendredi = lundi + timedelta(days=4)
            ecart = (ref - lundi).days // 7
            nom_sem = {0: "Cette semaine", 1: "Semaine dernière"}.get(ecart, f"Il y a {ecart} semaines")
            self._bases[r["id"]] = (b, r["mat"])
            out.append({
                "id": r["id"], "code": CODES.get(r["mat"], ""),
                "autre": r.get("libelle", ""),
                "sem": str(lundi), "semNom": nom_sem, "ecart": ecart,
                "semDates": f"{lundi.day} – {vendredi.day} {MOIS_C[vendredi.month - 1]}",
                "jour": str(dt.date()),
                "jourNom": f"{JOURS[dt.weekday()].capitalize()} {dt.day} {MOIS[dt.month - 1]}",
                "heure": f"{dt:%Hh%M}", "duree": r["duree"], "ts": dt.timestamp(),
                "base": b, "libelle": r.get("libelle", ""),
                # vrai quand le cours vient de la seconde adresse du lycée
                "secours": bool(r.get("site") and r["site"] != SITE),
                "a": pres, "court": self._trop_court(b, r["mat"]) if pres["m4a"] else False,
                "etat": self._etats.get(r["id"]) or ("fait" if pres["docx"] else ("audio" if pres["m4a"] else "")),
            })
        log.info("Liste des replays page %s : %d cours", page, len(out))
        return {"recs": out, "pages": pages}

    def _nom_file(self, r):
        """Comment appeler la tâche dans la file : au Louvre, le titre de la
        séance, car son nom de fichier n'existe pas avant d'avoir sa date."""
        if au_louvre() and not r.get("dt"):
            return r.get("libelle") or r.get("titre") or "Séance"
        return nom_du_replay(r)

    def lancer(self, ids):
        for i in ids:
            r = self._recs.get(i)
            if r and self._etats.get(i) not in ("attente", "encours"):
                self._etats[i] = "attente"
                quoi = "son et texte" if au_louvre() else "son, PDF et texte"
                self._en_file("replay", i, i, self._nom_file(r), quoi,
                              self._estimation(r.get("duree"), True,
                                               avec_pdf=not au_louvre()))
                log.info("Mis en file : %s", self._nom_file(r))
        return True

    def telecharger_seul(self, ids):
        for i in ids:
            r = self._recs.get(i)
            if r and self._etats.get(i) not in ("attente", "encours", "dl"):
                self._etats[i] = "attente"
                self._en_file("audio", i, i, self._nom_file(r),
                              "son" if au_louvre() else "son et PDF",
                              self._estimation(r.get("duree"), False,
                                               avec_pdf=not au_louvre()))
                log.info("Mis en file : %s", self._nom_file(r))
        return True

    def recuperer(self, i, quoi):
        """Récupère un seul élément d'un cours du site : son, texte ou PDF."""
        r = self._recs.get(i)
        if not r:
            return {"erreur": "Ce cours n'est plus dans la liste du site."}
        if au_louvre() and not r.get("dt"):
            # La séance n'a pas encore de date : on la récupère, le nom suivra.
            if quoi == "pdf":
                return {"erreur": "Les documents ne sont pas repris ici."}
            return self.lancer([i]) if quoi == "texte" else self.telecharger_seul([i])
        base = nom_du_replay(r)
        if quoi == "pdf":
            if chemin_cours(base, "pdf", r["mat"]).exists():
                return self.ouvrir_fichier(base, "pdf")
            self._etats_fichier[base] = "pdf"
            self._en_file("pdf", base, base, base, "PDF", 25)
            return {"ok": True}
        if quoi == "texte":
            if chemin_cours(base, "docx", r["mat"]).exists():
                return self.ouvrir_fichier(base, "docx")
            if chemin_cours(base, "m4a", r["mat"]).exists():
                return self.transcrire_fichier(base)
            return self.lancer([i])
        if quoi == "son":
            if chemin_cours(base, "m4a", r["mat"]).exists():
                return self.ouvrir_fichier(base, "m4a")
            return self.telecharger_seul([i])
        return {"erreur": "Demande incomprise."}

    def ouvrir(self, i):
        r = self._recs.get(i)
        if r:
            f = chemin_cours(base_nom(r["dt"], r["mat"]), "docx", r["mat"])
            if f.exists():
                log.info("Ouverture de %s", f.name)
                subprocess.run(["open", str(f)])

    def ouvrir_dossier(self):
        subprocess.run(["open", str(enreg())])

    def ouvrir_journal(self):
        subprocess.run(["open", "-e", str(DONNEES / "journal.txt")])

    def archive(self):
        d = (lire_reglages().get("archive") or "").strip()
        cible = dossier_archive()
        n = len(list(cible.glob("*"))) if cible else 0
        libre = 0
        if cible:
            try:
                st = os.statvfs(cible)
                libre = st.f_bavail * st.f_frsize / 1e9
            except OSError:
                pass
        return {"chemin": d, "branche": cible is not None, "fichiers": n, "libreGo": round(libre, 1),
                "liberables": len(list(enreg().rglob("*.m4a"))) if cible else 0}

    def choisir_archive(self):
        """Ouvre le sélecteur dans un fil séparé : l'interface ne se fige jamais."""
        if self._choix:
            return {"ok": True}
        self._choix = True

        def aller():
            try:
                r = osa('tell application "System Events" to activate',
                        'POSIX path of (choose folder with prompt "Choisis le disque ou le dossier d\'archive")',
                        timeout=600).strip()
                if r:
                    reg = lire_reglages()
                    reg["archive"] = r.rstrip("/")
                    ecrire_reglages(reg)
                    log.info("Dossier d'archive : %s", r)
                    self._statut = f"Dossier d'archive : {r.rstrip('/')}"
                else:
                    self._statut = "Choix annulé."
            except subprocess.TimeoutExpired:
                self._statut = "Sélecteur de dossier fermé : réessaie."
            except Exception as e:
                log.info("Choix du dossier d'archive : %s", e)
                self._statut = "Choix annulé."
            finally:
                self._choix = False
        threading.Thread(target=aller, daemon=True).start()
        return {"ok": True}

    def oublier_archive(self):
        reg = lire_reglages()
        reg["archive"] = ""
        ecrire_reglages(reg)
        return {"ok": True}

    def archiver(self):
        self._en_file("archive", "archive", "archive", "Archivage", "copie vers le disque", 60)
        return {"ok": True}

    # Rien ne quitte le Mac sans toi. Les deux fonctions qui pouvaient effacer
    # un enregistrement sont tenues par ce verrou, actif par défaut.
    # --- Mise à jour par GitHub (tout le travail est dans maj.py) ---
    def maj_etat(self):
        if maj is None:
            return {"absent": True}
        return {"version": maj.fiche_locale().get("version", "?"), **maj.ETAT}

    def present(self):
        """L'interface prévient quand quelqu'un s'en sert."""
        self._vu = time.time()
        return True

    def au_repos(self):
        """Vrai si rien ne travaille, n'enregistre, ne copie ni n'attend, et que personne ne s'en sert."""
        a = lire_etat_auto()
        return not (self._debut_direct or self._occupe or self._attente or not self._taches.empty() or self._courant
                    or COPIE["total"] or (a and a.get("actif")) or au_louvre() or self._copie_nas()
                    or not getattr(self, "_entretien_fini", False)
                    or time.time() - getattr(self, "_vu", 0) < MAJ_CALME)

    def maj_redemarrer(self, place=""):
        """Ferme l'application et la rouvre avec la version qui vient d'être installée."""
        if self._debut_direct or self._occupe or maj.ETAT.get("phase") != "prete":
            return {"ok": False}
        try:
            if not maj.preparer_redemarrage(bundle_app(), place=place):
                return {"ok": False}
        except Exception as e:
            log.warning("Redémarrage : %s", e)
            return {"ok": False}
        threading.Timer(0.8, lambda: os._exit(0)).start()
        return {"ok": True}

    def maj_continuer(self):
        """La personne n'attend pas : la mise à jour servira la prochaine fois."""
        self._maj_vue = True
        return True

    # --- Application UGREEN ---
    def ugreen_etat(self):
        import keyring
        e = {"apple": puce_apple(), "puce": materiel()[0], "dossier": str(ENREG), "installee": False, "mdp_ok": False,
             "ancien": bool(lire_reglages().get("nas_ancien")), "relance": derniere_relance()}
        try:
            e["installee"] = bool(ugreen_installee())
            e["mdp_ok"] = bool(keyring.get_password(TROUSSEAU_NAS, "mdp"))
        except Exception as x:
            log.warning("Application UGREEN : %s", x)
        return e

    def ugreen_ouvrir(self):
        """Ouvre l'application si elle est là, sinon la page officielle de téléchargement."""
        try:
            app = ugreen_installee()
            subprocess.run(["open", app or UGREEN_PAGE], check=True)
            return {"ok": True, "installee": bool(app)}
        except Exception as e:
            log.exception("Application UGREEN")
            return {"erreur": str(e)}

    def ugreen_relancer(self):
        """Ferme UGREEN 5 secondes puis la rouvre, comme après un changement de Wi-Fi."""
        try:
            if not ugreen_installee():
                return {"erreur": "L'application UGREEN n'est pas installée."}
            # macOS donne au script lancé par launchd des droits que l'application n'a pas : on passe toujours par lui.
            surveiller_reseau(True)
            ETAT_RESEAU.mkdir(parents=True, exist_ok=True)
            (ETAT_RESEAU / "force").touch()
            subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{AGENT_RESEAU}"], capture_output=True, timeout=15)
            suivi = threading.Timer(50, lambda: log.info("Relance UGREEN, étapes : %s", trace_relance()))
            suivi.daemon = True
            suivi.start()
            log.info("Relance de l'application UGREEN demandée")
            return {"ok": True}
        except Exception as e:
            log.exception("Relance de l'application UGREEN")
            return {"erreur": str(e)}

    def ugreen_mdp(self, mdp):
        """Range le mot de passe du NAS dans le trousseau de ce Mac, et nulle part ailleurs."""
        try:
            import keyring
            if not mdp:
                return {"erreur": "Il manque le mot de passe."}
            keyring.set_password(TROUSSEAU_NAS, "mdp", mdp)
            return {"ok": True}
        except Exception as e:
            log.exception("Trousseau")
            return {"erreur": str(e)}

    def ugreen_copier(self, quoi):
        """Met une information dans le presse-papiers. Le mot de passe demande Touch ID et s'efface après une minute."""
        try:
            r, secret = lire_reglages(), quoi == "mdp"
            if secret:
                import keyring
                v = keyring.get_password(TROUSSEAU_NAS, "mdp")
            else:
                v = {"id": r.get("nas_id"), "nom": r.get("nas_nom"), "dossier": str(ENREG)}.get(quoi)
            if not v:
                return {"erreur": "Rien d'enregistré pour l'instant."}
            e = self._identite("copier le mot de passe du NAS") if secret else None
            if e:
                return e
            from AppKit import NSPasteboard
            pb = NSPasteboard.generalPasteboard()
            pb.clearContents()
            pb.setString_forType_(v, "public.utf8-plain-text")
            if secret:
                pb.setString_forType_("", "org.nspasteboard.ConcealedType")
                n = pb.changeCount()

                def effacer():
                    if pb.changeCount() == n:
                        pb.clearContents()
                t = threading.Timer(60, effacer)
                t.daemon = True
                t.start()
            return {"ok": True}
        except Exception as e:
            log.exception("Presse-papiers")
            return {"erreur": str(e)}

    def nas_ancien(self, montrer):
        """Remet la synchronisation d'Accès Cours à l'écran, ou la cache en la coupant."""
        try:
            if not montrer:
                r = self.synchro_basculer(False)
                if r.get("erreur"):
                    return r
            ecrire_reglages({**lire_reglages(), "nas_ancien": bool(montrer)})
            surveiller_reseau(not montrer and bool(ugreen_installee()))
            return {"ok": True}
        except Exception as e:
            log.exception("Ancienne synchronisation")
            return {"erreur": str(e)}

    # --- Synchronisation avec le NAS (tout le travail est dans synchro.py) ---
    def synchro_etat(self):
        if synchro is None:
            return {"absent": True}
        e = synchro.lire(synchro.ETAT, {})
        e.update(actif=synchro.reglages()["actif"], tourne=synchro.tourne(),
                 age=round(time.time() - e.get("quand", 0)))
        return e

    def _copie_nas(self):
        """L'avancement de la copie vers le NAS, pour le bouton du bas. None si rien ne se copie."""
        if synchro is None or not synchro.reglages()["actif"]:
            return None
        e = synchro.lire(synchro.ETAT, {})
        if e.get("phase") != "copie" or not e.get("total") or time.time() - e.get("quand", 0) > 300:
            return None
        return {"faits": e.get("faits", 0), "total": e["total"], "reste": e.get("reste"),
                "message": e.get("message") or ""}

    def synchro_basculer(self, actif):
        if synchro is None:
            return {"erreur": "Le fichier synchro.py manque dans le programme."}
        synchro.regler(actif=bool(actif))
        log.info("Synchronisation NAS : %s", "activée" if actif else "coupée")
        try:
            installer_synchro(bool(actif))
            if actif:
                veiller_synchro()
        except Exception as e:
            log.exception("Synchronisation NAS")
            return {"erreur": str(e)}
        return {"ok": True}

    def synchro_maintenant(self):
        """Lance un passage tout de suite, et retente les fichiers en échec."""
        if synchro is None:
            return {"erreur": "Le fichier synchro.py manque dans le programme."}
        if not synchro.reglages()["actif"]:
            return {"erreur": "La synchronisation est coupée : allume d'abord l'interrupteur au-dessus."}
        quand = time.time()
        try:
            synchro.demander()
            veiller_synchro()
        except Exception as e:
            log.exception("Sauvegarde immédiate")
            return {"erreur": str(e)}
        return {"ok": True, "quand": quand}

    def synchro_apercu(self):
        """Compte ce qui serait copié. Ne copie rien."""
        try:
            p = subprocess.run([sys.executable, str(SOURCE / "synchro.py"), "--apercu"],
                               capture_output=True, text=True, timeout=600)
            return json.loads(p.stdout)
        except Exception as e:
            log.warning("Aperçu de la synchronisation : %s", e)
            return {"nas": False, "message": "Vérification impossible : %s" % e}

    def synchro_ouvrir(self, quoi):
        if quoi == "journal":
            f = synchro.JOURNAL
        elif quoi == "nas":
            d = synchro.lire(synchro.ETAT, {}).get("dossier")
            f = Path(d) / synchro.ERREURS if d else Path("/introuvable")
        else:
            f = RACINE / synchro.ERREURS
        if not f.exists():
            return {"ok": "Rien à montrer : aucune erreur." if quoi != "journal" else "Le journal est encore vide."}
        subprocess.run(["open"] + (["-e"] if quoi == "journal" else []) + [str(f)])
        return {}

    def _verrou(self):
        return lire_reglages().get("jamais_supprimer", True)

    REFUS = ("L'application ne supprime aucun fichier : c'est à toi de le faire "
             "dans le Finder, dossier par dossier. (Réglages : « Autoriser "
             "l'application à supprimer » pour revenir en arrière.)")

    def liberer(self):
        if self._verrou():
            return {"erreur": self.REFUS}
        fs = audios_liberables()
        if not fs:
            return {"erreur": "Aucun audio archivé et vérifié : rien à libérer."}
        octets = sum(f.stat().st_size for f in fs)
        liste = ", ".join(f'POSIX file "{f}"' for f in fs)
        try:
            osa(f'tell application "Finder" to delete {{{liste}}}')
        except Exception as e:
            log.warning("Libération : %s", e)
            return {"erreur": str(e)}
        log.info("Libéré %.1f Go : %d audio(s) déjà archivé(s)", octets / 1e9, len(fs))
        return {"ok": f"{len(fs)} enregistrement(s) retiré(s) du Mac, {octets / 1e9:.1f} Go libérés. "
                      f"Ils restent sur le disque d'archive."}

    def nettoyer(self):
        n = 0
        for f in enreg().rglob("*.part"):
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
        if n:
            log.info("%d téléchargement(s) interrompu(s) supprimé(s)", n)
        return n

    def etat(self):
        d = int(time.time() - self._debut_direct) if self._debut_direct else None
        flux = self._capture.flux() if self._debut_direct else None
        mat = matiere(datetime.now(TZ))
        reste = sum(t["s"] for t in self._attente)
        if self._occupe and self._prog and self._prog.get("pct"):
            reste += 0
        return {"etats": self._etats, "statut": self._statut, "prog": self._prog,
                "avoirs": self.avoirs(),
                "file": [{"nom": t["nom"], "quoi": t["quoi"]} for t in self._attente[:12]],
                "restant": len(self._attente), "attenteS": round(reste),
                "lotTotal": self._lot_total, "lotFaits": self._lot_faits,
                "copie": dict(COPIE) if COPIE["total"] else None,
                "nas": self._copie_nas(),
                "espace": ESPACE,
                "courant": self._courant_nom,
                "errDirect": self._err_direct, "etatsFichier": self._etats_fichier,
                "flux": None if not flux else {"blocs": flux[0], "mort": flux[1] > 4,
                                               "niveau": round(flux[2], 3), "mesure": flux[3]},
                "autorise": autorisation_ecran(), "tentative": self._tentative,
                "autoActif": lire_reglages().get("auto", False), "autoEnCours": lire_etat_auto(),
                "occupe": self._occupe or not self._taches.empty(),
                "direct": d, "directMat": CODES.get(mat, ""), "dernier": bool(self._dernier and not self._debut_direct)}

    def espace(self):
        """Où en est-on : le lycée, ou l'École du Louvre."""
        return {"espace": ESPACE, "cours": louvre_cours_url()}

    def entrer_louvre(self):
        """Bascule vers l'espace de l'École du Louvre, le temps de cette séance.
        Fermer puis rouvrir l'application suffit à revenir comme avant."""
        global ESPACE
        if not louvre_cours_url():
            return {"erreur": "L'adresse du cours n'est pas renseignée."}
        try:
            louvre_ouvrir(louvre_cours_url(), 6)
            # La page met parfois du temps : on regarde plusieurs fois avant de
            # conclure que personne n'est connecté.
            vu = False
            for essai in range(10):
                if louvre_connecte():
                    vu = True
                    break
                if essai in (0, 4, 9):
                    log.info("Connexion au Louvre, essai %d : page=%s, utilisateur=%s",
                             essai + 1,
                             (louvre_js("location.pathname") or "?")[:60],
                             (louvre_js("String(window.M&&M.cfg?M.cfg.userId:'pas de M')") or "?"))
                time.sleep(2)
            # L'interface réessaie toutes les cinq secondes : sans ce garde,
            # chaque réessai relancerait une connexion par-dessus la
            # précédente et la fenêtre reviendrait sans cesse devant.
            if not vu and not AUTO_TENTE["fait"] and not AUTO_TENTE["en_cours"]:
                AUTO_TENTE["en_cours"] = True
                try:
                    if louvre_connexion_auto():
                        vu = True
                finally:
                    AUTO_TENTE["en_cours"] = False
                    AUTO_TENTE["fait"] = True
            if not vu:
                # Dernier recours : on montre Chrome sur la page de connexion,
                # sinon personne ne voit ce qu'on attend. Une seule fois : on
                # ne va pas ramener la fenêtre devant toutes les cinq secondes.
                if not MONTRE_CONNEXION["fait"]:
                    MONTRE_CONNEXION["fait"] = True
                    louvre_attente_clic(True)
                    louvre_ouvrir(LOUVRE + "/login/index.php", 2, montrer=True)
                    louvre_attente_clic(False)
                return {"attente": "Connecte-toi dans la fenêtre Chrome qui vient "
                                   "de s'ouvrir, puis appuie de nouveau sur "
                                   "« École du Louvre — maman »."}
        except SafariBloque as e:
            return {"erreur": str(e)}
        except Exception as e:
            return {"erreur": str(e)}
        ESPACE = "louvre"
        MONTRE_CONNEXION["fait"] = False
        AUTO_TENTE["fait"] = False
        self._recs = {}
        self._etats = {}
        try:
            if FENETRE:
                FENETRE.set_title("Cours de l'École du Louvre")
        except Exception:
            pass
        log.info("=== Espace École du Louvre ===")
        return {"ok": "Espace École du Louvre"}

    def reglages(self):
        r = lire_reglages()
        try:
            email, mdp = compte()
            r["email"], r["mdp_ok"] = email or "", bool(mdp)
        except Exception:
            r["email"], r["mdp_ok"] = "", False
        return r

    def voir_mdp(self):
        e = self._identite("afficher le mot de passe du site de cours")
        return e or {"mdp": compte()[1] or ""}

    def _identite(self, raison):
        """Touch ID ou mot de passe du Mac. Rend None si c'est bon, sinon {"erreur": ...}."""
        try:
            from LocalAuthentication import LAContext
            ev, res = threading.Event(), {}

            def reponse(ok, err):
                res["ok"] = bool(ok)
                ev.set()
            LAContext.alloc().init().evaluatePolicy_localizedReason_reply_(
                2, raison, reponse)
            ev.wait(120)
            if not res.get("ok"):
                log.info("Affichage du mot de passe : authentification refusée")
                return {"erreur": "Authentification annulée."}
            log.info("Mot de passe : accès autorisé (Touch ID / mot de passe du Mac)")
            return None
        except Exception as e:
            log.exception("Touch ID")
            return {"erreur": str(e)}

    def sauver_reglages(self, r):
        r.pop("email", None)
        r.pop("mdp_ok", None)
        ecrire_reglages(r)
        log.info("Réglages enregistrés : %s", json.dumps(r, ensure_ascii=False))
        try:
            installer_auto(r)
        except Exception as e:
            log.exception("Installation du démarrage automatique")
            return {"erreur": str(e)}
        return {"ok": True}

    def regler(self, d):
        """Enregistre seulement les réglages qui viennent de changer."""
        try:
            avant = lire_reglages()
            r = {**avant, **{k: v for k, v in d.items() if k in REGLABLES}}
            ecrire_reglages(r)
            log.info("Réglage enregistré : %s", ", ".join(k for k in d if k in REGLABLES))
            # Réinstaller le démarrage couperait un cours en cours d'enregistrement : seulement si l'horaire change.
            if r.get("auto") and creneaux_auto(r) != creneaux_auto(avant):
                installer_auto(r)
        except Exception as e:
            log.exception("Réglages")
            return {"erreur": str(e)}
        return {"ok": True}

    def sauver_vue(self, d):
        """Thème et taille du texte : simple affichage, pas de réinstallation du démarrage."""
        if au_louvre():
            return True   # l'espace de sa mère ne modifie rien de durable
        try:
            r = lire_reglages()
            r["theme"] = "clair" if str(d.get("theme")) == "clair" else "sombre"
            r["taille"] = max(1, min(4, int(d.get("taille") or 2)))
            r["police"] = "normale" if str(d.get("police")) == "normale" else "lisible"
            if "autres" in d:
                r["autres"] = bool(d.get("autres"))
            ecrire_reglages(r)
        except Exception as e:
            log.warning("Apparence : %s", e)
            return {"erreur": str(e)}
        return {"ok": True}

    def sauver_compte(self, email, mdp):
        try:
            enregistrer_compte(email.strip(), mdp)
            log.info("Compte enregistré dans le trousseau : %s", email.strip())
            return {"ok": True}
        except Exception as e:
            log.exception("Trousseau")
            return {"erreur": str(e)}

    def etapes_safari(self):
        return {"ok": autorisation_safari(), "etapes": ETAPES_JS}

    def ouvrir_safari_reglages(self):
        try:
            osa('tell application "Safari" to activate')
            time.sleep(1)
            osa('tell application "System Events" to tell process "Safari" to '
                'click menu item 1 of menu 1 of menu bar item "Safari" of menu bar 1')
            return {"ok": "Safari est ouvert sur ses réglages."}
        except Exception as e:
            subprocess.run(["open", "-a", "Safari"])
            log.info("Ouverture des réglages Safari : %s", e)
            return {"ok": "Safari est ouvert : fais ⌘ + virgule pour ses réglages."}

    def tester_safari(self):
        try:
            if not onglet_cours():
                subprocess.run(["open", "-a", "Safari", SALLE_URL])
                time.sleep(4)
            safari_js("1+1")
            return {"ok": "Safari répond : le pilotage automatique fonctionne."}
        except Exception as e:
            log.warning("Test Safari : %s", e)
            m = str(e)
            if "Apple Events" in m or isinstance(e, SafariBloque):
                m = AIDE_JS
            return {"erreur": m}

    def direct(self):
        with self._verrou:
            return self._direct()

    def _direct(self):
        if not self._debut_direct:
            a = lire_etat_auto()
            if a and a.get("actif"):
                return {"erreur": "Le démarrage automatique enregistre déjà ce cours "
                                  f"({a.get('matiere') or 'cours'}). Inutile de lancer un deuxième "
                                  "enregistrement : tu aurais deux fichiers du même cours."}
        if self._debut_direct:
            self._capture.arreter()
            self._debut_direct = None
            f = self._dernier[0]
            log.info("Direct arrêté : %s (%.1f Mo)", f.name, f.stat().st_size / 1e6 if f.exists() else 0)
            lisible(f)
            self._statut = f"Enregistré : {f.name}"
            self._err_direct = "Vérification du son…"

            def controle():
                self._err_direct = verdict_son(f)
            threading.Thread(target=controle, daemon=True).start()
            return {"ok": True}
        if not autorisation_ecran():
            demander_ecran()
        dt = datetime.now(TZ)
        mat = matiere(dt)
        chemin = chemin_cours(nom_cours(dt, mat), "m4a", mat, creer=True)
        try:
            self._capture.demarrer(chemin, lire_reglages().get("app_audio", ""))
        except PermissionError:
            log.warning("Direct : autorisation d'enregistrement refusée")
            m = ("Autorise « Terminal » dans Réglages Système › Confidentialité et sécurité › "
                 "Enregistrement de l'écran et de l'audio système, puis relance le programme.")
            self._err_direct = m
            return {"erreur": m}
        except Exception as e:
            log.exception("Direct")
            self._err_direct = str(e)
            return {"erreur": str(e)}
        noter_cours(chemin.stem, dt=dt, mat=mat, origine="direct")
        a_nommer_ajouter(chemin.stem, dt, mat)
        pdf_noter(chemin.stem, dt, mat)
        self._dernier = (chemin, titre_doc(dt, mat))
        self._debut_direct = time.time()
        try:
            o = onglet_cours()
            self._veille = bool(o and "html5client" in o[2])
        except Exception:
            self._veille = False
        log.info("Direct démarré : %s (surveillance du cours : %s)", chemin.name, "oui" if self._veille else "non")
        threading.Thread(target=self._surveiller, daemon=True).start()
        return {"ok": True}

    def apps(self):
        try:
            return applications_audio()
        except Exception as e:
            log.warning("Liste des applications : %s", e)
            return []

    # ----- Fichiers enregistrés -----

    def fichiers(self, source="mac"):
        racine = None if source == "nas" else enreg() if source == "mac" else dossier_archive()
        if racine is None and source != "nas":
            return {"erreur": "Disque d'archive introuvable : branche-le."}
        idx = lire_index()
        groupes = {}
        for rel, taille, mtime in nas_lu()["fichiers"] if source == "nas" else []:
            f = Path(rel)
            if f.suffix.lower() not in (".m4a", ".docx", ".pdf"):
                continue
            base = unicodedata.normalize("NFC", f.stem)
            g = groupes.setdefault(base, {"base": base, "m4a": 0, "docx": 0, "pdf": 0, "ts": 0})
            g[f.suffix[1:].lower()] = taille
            g["ts"] = max(g["ts"], mtime)
            g["dossier"] = unicodedata.normalize("NFC", f.parts[0]) if len(f.parts) > 1 else "Autres"
        for f in racine.rglob("*") if racine else []:
            if not f.is_file() or f.suffix.lower() not in (".m4a", ".docx", ".pdf") or f.name.startswith("."):
                continue
            g = groupes.setdefault(f.stem, {"base": f.stem, "m4a": 0, "docx": 0, "pdf": 0, "ts": 0})
            g[f.suffix[1:].lower()] = f.stat().st_size
            if f.suffix.lower() == ".m4a":
                g["rel"] = str(f.relative_to(racine))
            g["ts"] = max(g["ts"], f.stat().st_mtime)
        ref = (datetime.now(TZ) - timedelta(days=datetime.now(TZ).weekday())).date()
        out = []
        for g in groupes.values():
            base = g["base"]
            e = idx.get(base) or {}
            fich = racine / g.pop("rel") if g.get("rel") else None
            dt = date_de(base, fich)
            if dt is None and source == "nas" and g["ts"]:
                dt = datetime.fromtimestamp(g["ts"], TZ)     # comme sur le Mac : à défaut, la date du fichier
            rang = g.pop("dossier", None)
            mat = e.get("mat") or (matiere_de(base) if rang is None else None if rang == "Autres" else ANCIENS.get(rang, rang))
            g["nom"] = e.get("libelle") or mat or base
            g["fichier"] = base
            g["code"] = CODES.get(mat, "")
            g["matiere"] = mat or ""
            if dt is not None:
                lundi = (dt - timedelta(days=dt.weekday())).date()
                vendredi = lundi + timedelta(days=4)
                ecart = (ref - lundi).days // 7
                g.update({"heure": f"{dt:%Hh%M}", "tri": dt.timestamp(), "sem": str(lundi), "ecart": ecart,
                          "semNom": {0: "Cette semaine", 1: "Semaine dernière"}.get(ecart, f"Il y a {ecart} semaines"),
                          "semDates": f"{lundi.day} – {vendredi.day} {MOIS_C[vendredi.month - 1]}",
                          "jourNom": f"{JOURS[dt.weekday()].capitalize()} {dt.day} {MOIS[dt.month - 1]}"})
            else:
                g.update({"heure": "", "tri": g["ts"], "sem": "autres", "ecart": 99,
                          "semNom": "Sans date", "semDates": "", "jourNom": ""})
            g["duree"] = round(duree_connue(base, fich))
            prevue = e.get("duree_prevue")
            g["court"] = bool(g["duree"] and g["duree"] < max(300, (prevue or 45) * 60 * 0.5))
            g["origine"] = e.get("origine", "")
            if (not g["origine"] and source == "mac" and fich is not None
                    and fich.exists() and sur_place(fich)):
                o = origine_auto(fich)
                if o:
                    noter_cours(base, origine=o)
                    g["origine"] = o
            g["etat"] = self._etats_fichier.get(base, "") if source == "mac" else ""
            g["source"] = source
            g["a"] = {e: g[e] >= self.MINI[e] for e in ("m4a", "docx", "pdf")}
            g["court"] = g["court"] or g["m4a"] < self.MINI["m4a"]
            g.pop("rel", None)
            out.append(g)
        out.sort(key=lambda x: -x["tri"])
        return out

    def nom_disque(self):
        d = (lire_reglages().get("archive") or "").strip()
        if not d:
            return {"nom": "", "branche": False}
        p = Path(d)
        nom = next((x for x in p.parts if x not in ("/", "Volumes")), p.name) if "/Volumes/" in str(p) else p.name
        return {"nom": nom, "branche": dossier_archive() is not None}

    def nas_cours_etat(self, tout_de_suite=False):
        """Lance une lecture du NAS si la dernière date un peu, et dit où elle en est."""
        chercher_nas(2 if tout_de_suite else 30)
        quand = nas_lu()["quand"]
        bloque = _NAS["cherche"] and time.time() - _NAS.get("debut", 0) > 60
        return {"cherche": _NAS["cherche"] and not bloque, "joignable": _NAS["joignable"] and not bloque, "quand": quand,
                "message": "Le NAS ne répond pas." if bloque else _NAS["message"],
                "vu": datetime.fromtimestamp(quand, TZ).strftime("%d/%m à %Hh%M") if quand else ""}

    def ouvrir_dossier_nas(self):
        if not _NAS["joignable"]:
            return {"erreur": _NAS["message"] or "Le NAS n'est pas encore lu."}
        subprocess.run(["open", str(_NAS["racine"])])
        return {"ok": True}

    def ouvrir_lien(self, url):
        """Ouvre une adresse web dans le navigateur. Rien d'autre : on vérifie
        que c'est bien une adresse web avant de la passer au système."""
        u = (url or "").strip()
        if not (u.startswith("https://") or u.startswith("http://")):
            return {"erreur": "Ce n'est pas une adresse web (elle doit commencer par https)."}
        if any(c in u for c in " \t\n\r\"'"):
            return {"erreur": "Cette adresse contient des caractères qui n'ont rien à y faire."}
        try:
            subprocess.run(["open", u], check=True)
            log.info("Ouverture du lien : %s", u[:80])
            return {"ok": True}
        except Exception as e:
            return {"erreur": str(e)}

    def ouvrir_dossier_archive(self):
        c = dossier_archive()
        if c is None:
            return {"erreur": "Disque introuvable."}
        subprocess.run(["open", str(c)])
        return {"ok": True}

    def ouvrir_fichier(self, base, ext, source="mac"):
        f = self._chemin(base, ext, source)
        if f.exists():
            log.info("Ouverture de %s", f.name)
            subprocess.run(["open", str(f)])
            return {"ok": True}
        return {"erreur": "Le NAS n'est pas joignable d'ici." if source == "nas" else "Fichier introuvable."}

    def _chemin(self, base, ext, source):
        """Sur le Mac, le disque d'archive ou le NAS. À distance, le cours du Mac remplace celui du NAS."""
        if source == "nas":
            f = chemin_nas(base, ext)
            return f if f is not None else chemin_cours(base, ext)
        return chemin_cours(base, ext) if source == "mac" else self._chemin_archive(base, ext)

    def reveler_fichier(self, base, ext, source="mac"):
        """Montre le fichier dans le Finder. Un son ouvert directement partirait
        dans Apple Music, ce que personne ne demande."""
        f = self._chemin(base, ext, source)
        if not f.exists():
            return {"erreur": "Le NAS n'est pas joignable d'ici." if source == "nas" else "Fichier introuvable."}
        log.info("Dans le Finder : %s", f.name)
        subprocess.run(["open", "-R", str(f)])
        return {"ok": True}

    def _chemin_archive(self, base, ext):
        c = dossier_archive()
        if c is None:
            return Path("/introuvable")
        mat = matiere_de(base)
        for x in (c / (mat or "Autres").replace("/", "-") / f"{base}.{ext}", c / f"{base}.{ext}"):
            if x.exists():
                return x
        return x

    def supprimer(self, base, exts, source="mac"):
        if self._verrou() and source == "mac":
            return {"erreur": self.REFUS}
        if source == "nas":
            return {"erreur": "Rien n'est jamais supprimé sur le NAS depuis Accès Cours."}
        noms = []
        for e in exts:
            f = chemin_cours(base, e) if source == "mac" else self._chemin_archive(base, e)
            if f.exists():
                noms.append(str(f))
        if not noms:
            return {"erreur": "Rien à supprimer."}
        liste = ", ".join(f'POSIX file "{n}"' for n in noms)
        try:
            osa(f'tell application "Finder" to delete {{{liste}}}')
            # le Finder rend la main avant d'avoir fini : on s'assure que les
            # fichiers ont bien disparu, sinon la liste se rafraîchit pour rien
            for _ in range(20):
                if not any(Path(n).exists() for n in noms):
                    break
                time.sleep(0.1)
            log.info("Mis à la corbeille : %s", ", ".join(Path(n).name for n in noms))
            for i, r in list(self._recs.items()):
                if base_nom(r["dt"], r["mat"]) == base:
                    self._etats.pop(i, None)
            return {"ok": True}
        except Exception as e:
            log.warning("Suppression : %s", e)
            return {"erreur": str(e)}

    def _rec_pour(self, base):
        for r in self._recs.values():
            if base_nom(r["dt"], r["mat"]) == base:
                return r
        for page in range(1, 8):
            try:
                recs, pages = liste_replays(page)
            except Exception:
                return None
            for r in recs:
                self._recs[r["id"]] = r
                if base_nom(r["dt"], r["mat"]) == base:
                    return r
            if page >= pages:
                break
        return None

    def rapatrier(self, base, ext, source="archive"):
        """Recopie un fichier du disque d'archive ou du NAS vers le Mac, pour pouvoir le traiter ici."""
        local = chemin_cours(base, ext)
        if local.exists():
            return local
        source = self._chemin(base, ext, source)
        if not source.exists():
            return None
        cible = chemin_cours(base, ext, creer=True)
        cible.parent.mkdir(parents=True, exist_ok=True)
        log.info("Rapatriement vers le Mac : %s", source.name)
        tmp = cible.with_suffix(cible.suffix + ".part")
        shutil.copyfile(source, tmp)
        os.replace(tmp, cible)
        lisible(cible)
        return cible

    def pdf_fichier(self, base, source="mac"):
        if chemin_cours(base, "pdf").exists():
            return self.ouvrir_fichier(base, "pdf")
        if source != "mac" and self.rapatrier(base, "pdf", source) is not None:
            return self.ouvrir_fichier(base, "pdf")
        self._etats_fichier[base] = "pdf"
        self._en_file("pdf", base, base, base, "PDF", 25)
        log.info("Mis en file (PDF) : %s", base)
        return {"ok": True}

    def transcrire_fichier(self, base, source="mac"):
        audio = chemin_cours(base, "m4a")
        if not audio.exists() and source != "mac":
            try:
                audio = self.rapatrier(base, "m4a", source)
            except Exception as e:
                log.warning("Rapatriement de %s : %s", base, e)
                return {"erreur": "Copie depuis le disque impossible : %s" % e}
        if audio is None or not audio.exists():
            return {"erreur": "Pas de fichier audio."}
        self._etats_fichier[base] = "attente"
        mn = 0
        try:
            mn = duree_audio(audio) / 60
        except Exception:
            pass
        self._en_file("fichier", (audio, base), base, base, "texte",
                      (mn * 60) / max(1.0, vitesse_moyenne()) if mn else 300)
        log.info("Mis en file (texte) : %s", base)
        return {"ok": True}

    def reprendre(self, base):
        """Remplace un enregistrement raté par le replay du site."""
        r = self._rec_pour(base)
        if not r:
            return {"erreur": "Ce cours n'est pas (ou plus) disponible en replay sur le site."}
        noms = []
        for e in ("m4a",):
            f = chemin_cours(base, e)
            try:
                if f.exists() and f.stat().st_size < 5_000_000:
                    noms.append(str(f))
            except OSError:
                pass
        if noms:
            try:
                osa('tell application "Finder" to delete {%s}'
                    % ", ".join('POSIX file "%s"' % n for n in noms))
                log.info("Enregistrement raté mis à la corbeille : %s", ", ".join(Path(n).name for n in noms))
            except Exception as e:
                log.warning("Mise à la corbeille de %s : %s", base, e)
        self._etats_fichier[base] = "attente"
        return self.lancer([r["id"]])

    def materiel(self):
        puce, ram = materiel()
        cle = choisir_modele()
        pret = False
        try:
            os.environ.setdefault("HF_HOME", str(LOURD / "modeles"))
            from huggingface_hub import snapshot_download
            snapshot_download(MODELES[cle][0], local_files_only=True)
            pret = True
        except Exception:
            pass
        return {"puce": puce, "ram": ram, "modele": MODELES[cle][2], "cle": cle, "pret": pret,
                "go": round(MODELES[cle][1] / 1e9, 1)}

    def preparer(self):
        if self._prepare:
            return {"ok": True}
        self._prepare = True

        def aller():
            try:
                preparer_modele(lambda e, p: setattr(self, "_prog", {"id": None, "etape": e,
                                                                     "pct": None if p is None else round(p * 100, 1),
                                                                     "nom": "Préparation"}))
                self._statut = "Prêt"
            except Exception as e:
                log.exception("Préparation")
                self._statut = f"Préparation impossible : {e}"
            finally:
                self._prog = None
                self._prepare = False
        threading.Thread(target=aller, daemon=True).start()
        return {"ok": True}

    def basculer_auto(self, actif):
        r = lire_reglages()
        r["auto"] = bool(actif)
        ecrire_reglages(r)
        try:
            installer_auto(r)
        except Exception as e:
            log.exception("Démarrage automatique")
            return {"erreur": str(e)}
        return {"ok": True}

    def autorisations(self):
        return {"ecran": autorisation_ecran()}

    def demander_autorisation(self):
        if demander_ecran():
            log.info("Autorisation d'enregistrement accordée")
            return {"ok": "Autorisation accordée. Tu peux enregistrer."}
        ouvrir_reglages_ecran()
        return {"erreur": "macOS demande de l'activer à la main : dans la fenêtre qui vient de s'ouvrir, "
                          "active « Transcription des cours », puis relance l'application."}

    def niveau(self):
        f = self._capture.flux() if self._debut_direct else None
        return 0.0 if not f else f[2]

    def essai_auto(self, minutes=3):
        try:
            q = programmer_essai(int(minutes))
        except Exception as e:
            log.exception("Essai programmé")
            return {"erreur": str(e)}
        return {"ok": f"Essai programmé à {q:%Hh%M}. Ferme Safari si tu veux, et ne touche à rien : "
                      f"le Mac doit ouvrir le cours et lancer l'enregistrement tout seul."}

    def annuler_essai(self):
        effacer_essai()
        encours = self._tentative
        self._annule.set()
        log.info("Annulation : essai programmé supprimé%s", " + tentative en cours arrêtée" if encours else "")
        return {"ok": "Tentative arrêtée et essai programmé annulé." if encours else "Essai programmé annulé."}

    def tester_son(self):
        if self._debut_direct:
            return {"erreur": "Un enregistrement est déjà en cours."}
        f = enreg() / ".test-son.m4a"
        cap = Capture()
        try:
            cap.demarrer(f, lire_reglages().get("app_audio", ""))
        except PermissionError:
            return {"erreur": "Autorise « Terminal » dans Réglages Système › Confidentialité et sécurité › "
                              "Enregistrement de l'écran et de l'audio système, puis relance le programme."}
        except Exception as e:
            log.exception("Test du son")
            return {"erreur": str(e)}
        time.sleep(6)
        blocs = (cap.flux() or (0,))[0]
        cap.arreter()
        v = verdict_son(f) if f.exists() else ""
        log.info("Test du son : %d blocs audio reçus", blocs)
        try:
            f.unlink()
        except OSError:
            pass
        if not blocs:
            return {"erreur": "Aucun son reçu. Si tu as choisi une application, vérifie qu'elle joue bien du son."}
        return {"ok": v or f"{blocs} blocs audio reçus."}

    def direct_auto(self):
        if au_louvre():
            return {"erreur": "Cet espace ne gère que les cours de l'École du Louvre."}
        if self._debut_direct:
            return {"erreur": "Un enregistrement est déjà en cours."}
        a = lire_etat_auto()
        if a and a.get("actif"):
            return {"erreur": "Le démarrage automatique enregistre déjà ce cours "
                              f"({a.get('matiere') or 'cours'}). Inutile de lancer un deuxième enregistrement : "
                              "tu aurais deux fichiers du même cours."}

        self._annule.clear()
        self._tentative = True

        def aller():
            self._err_direct = ""
            self._statut = "Ouverture du cours dans Safari…"
            try:
                ok = rejoindre_safari(datetime.now(TZ) + timedelta(minutes=10),
                                      lambda t: setattr(self, "_statut", t),
                                      self._annule.is_set)
            except SafariBloque as e:
                self._tentative = False
                self._err_direct = str(e) + " — j'enregistre quand même, puisque le cours est déjà ouvert."
                self._statut = "Safari non pilotable : enregistrement direct"
                r = self.direct()
                if r.get("erreur"):
                    self._err_direct = r["erreur"]
                return
            except Exception as e:
                log.warning("Ouverture du cours : %s", e)
                ok = False
            finally:
                self._tentative = False
            if self._annule.is_set():
                self._statut = "Tentative annulée"
                return
            self._statut = "Dans le cours, enregistrement…" if ok else "Cours non rejoint, enregistrement quand même…"
            r = self.direct()
            if r.get("erreur"):
                self._statut = r["erreur"]
        threading.Thread(target=aller, daemon=True).start()
        return {"ok": True}

    def arreter_auto(self):
        """Arrête l'enregistrement lancé par le démarrage automatique."""
        a = lire_etat_auto()
        if not (a and a.get("actif")):
            return {"erreur": "Aucun enregistrement automatique en cours."}
        demander_arret_auto()
        log.info("Arrêt de l'enregistrement automatique demandé depuis l'application")
        return {"ok": "Arrêt demandé : l'enregistrement se termine dans quelques secondes."}

    def annuler_tache(self, cle):
        self._annules.add(cle)
        if cle in self._etats:
            self._etats[cle] = ""
        if cle in self._etats_fichier:
            self._etats_fichier[cle] = ""
        log.info("Annulation demandée : %s", cle)
        return {"ok": True}

    def _surveiller(self):
        t0 = time.time()
        while True:
            time.sleep(10)
            if not self._debut_direct:
                return
            ecoule = time.time() - t0
            f = self._capture.flux()
            silence = f[1] if f else 0
            if ecoule > 75 * 60:
                raison = "durée maximale de 75 min atteinte"
            elif self._veille and ecoule > 90 and cours_fini():
                raison = "le cours est terminé"
            elif ecoule > 90 and silence > 150:
                raison = "plus de son depuis 2 min 30"
            else:
                continue
            log.info("Arrêt automatique après %.0f min : %s", ecoule / 60, raison)
            self.direct()
            self._statut = f"Arrêt automatique : {raison}"
            return

    def transcrire_dernier(self):
        if self._dernier and not self._debut_direct:
            self._taches.put(("direct", self._dernier))
            self._dernier = None

    def _travailleur(self):
        while True:
            genre, x = self._taches.get()
            cle = x[1] if genre == "fichier" else x
            if not isinstance(cle, str):
                cle = None
            if cle and cle in self._annules:
                self._annules.discard(cle)
                self._etats.pop(cle, None)
                self._etats_fichier.pop(cle, None)
                self._statut = "Tâche annulée"
                log.info("Tâche annulée avant démarrage : %s", cle)
                continue
            self._courant = cle
            self._hors_file(cle)
            self._occupe = True
            try:
                if genre in ("replay", "audio"):
                    r = self._recs[x]
                    self._etats[x] = "encours"
                    nom = self._nom_file(r)
                elif genre == "archive":
                    nom = "Archivage"
                elif genre == "pdf":
                    nom = x
                elif genre == "fichier":
                    self._etats_fichier[x[1]] = "encours"
                    nom = x[1]
                else:
                    nom = Path(x[0]).stem

                self._courant_nom = nom

                def prog(etape, pct, nom=nom, x=x):
                    self._prog = {"id": x if genre in ("replay", "audio") else None, "etape": etape,
                                  "pct": None if pct is None else round(pct * 100, 1), "nom": nom}
                    self._statut = f"{nom} — {etape}" + ("" if pct is None else f" {pct * 100:.0f} %")
                if genre in ("replay", "audio"):
                    stop = (lambda c=cle: c in self._annules)
                    _t = time.time()
                    if au_louvre():
                        # Au Louvre, pas de diapositives à part : elles sont dans l'image.
                        audio = louvre_telecharger(r, prog, stop)
                        noter_tache("tele", r.get("duree"), time.time() - _t)
                        duree = 0
                        if genre == "replay":
                            if deja_transcrit(audio):
                                log.info("Texte déjà présent : %s",
                                         Path(audio).with_suffix(".docx").name)
                            else:
                                _t = time.time()
                                _, duree = transcrire(audio, titre_fichier(nom_du_replay(r)), prog, stop)
                                noter_tache("texte", r.get("duree"), time.time() - _t)
                            self._etats[x] = "fait"
                            if dossier_archive():
                                self._taches.put(("archive", "archive"))
                        else:
                            self._etats[x] = "audio"
                            self._statut = f"{nom} — son prêt, à transcrire quand tu veux"
                        self._courant_nom = ""
                        self._lot_faits += 1
                        if duree:
                            self._statut = (f"{nom} — terminé en {int(duree) // 60} min "
                                            f"{int(duree) % 60:02d} s")
                        continue
                    audio = telecharger(r, prog, stop)
                    noter_tache("tele", r.get("duree"), time.time() - _t)
                    duree = 0
                    _t = time.time()
                    try:
                        if telecharger_pdf(r, prog, stop) is None:
                            lire_index().setdefault(nom_du_replay(r), {})["pdf"] = "aucun"
                            ecrire_index()
                    except Annulation:
                        raise
                    except Exception as e:
                        log.warning("PDF du cours : %s", e)
                        pdf_noter(nom_du_replay(r), r["dt"], r["mat"])
                    noter_tache("pdf", r.get("duree"), time.time() - _t)
                    if genre == "replay":
                        if deja_transcrit(audio):
                            log.info("Texte déjà présent : %s",
                                     Path(audio).with_suffix(".docx").name)
                        else:
                            _t = time.time()
                            _, duree = transcrire(audio, titre_fichier(nom_du_replay(r)), prog, stop)
                            noter_tache("texte", r.get("duree"), time.time() - _t)
                        self._etats[x] = "fait"
                        if dossier_archive():
                            self._taches.put(("archive", "archive"))
                    else:
                        self._etats[x] = "audio"
                        self._statut = f"{nom} — audio et PDF prêts, à transcrire quand tu veux"
                elif genre == "archive":
                    duree = 0
                    r = copier_archive(prog, lambda c=cle: c in self._annules)
                    if r is None:
                        self._statut = "Disque d'archive introuvable : branche-le, puis réessaie."
                    else:
                        self._statut = (f"Archivage terminé : {r[0]} copié(s), {r[1]} déjà à jour"
                                        + (f", {r[2]} échec(s)" if r[2] else ""))
                elif genre == "pdf":
                    duree = 0
                    r = self._rec_pour(x)
                    if not r:
                        self._statut = "Ce cours n'est plus dans la liste du site : PDF impossible."
                    elif telecharger_pdf(r, prog, lambda c=cle: c in self._annules) is None:
                        self._statut = "Aucun document projeté pour ce cours."
                    else:
                        self._statut = f"PDF créé pour {x}"
                    self._etats_fichier[x] = ""
                elif genre == "fichier":
                    _, duree = transcrire(x[0], titre_fichier(x[1]), prog, lambda c=cle: c in self._annules)
                    self._etats_fichier[x[1]] = ""
                else:
                    _, duree = transcrire(x[0], x[1], prog)
                self._courant_nom = ""
                self._lot_faits += 1
                if duree:
                    self._statut = (f"{nom} — terminé en {int(duree) // 60} min "
                                    f"{int(duree) % 60:02d} s")
            except Annulation:
                log.info("Tâche interrompue : %s", cle)
                self._statut = "Tâche annulée"
                if cle:
                    self._etats.pop(cle, None)
                    self._etats_fichier.pop(cle, None)
            except Exception as e:
                log.error("Échec %s : %s\n%s", genre, e, traceback.format_exc())
                self._statut = f"Erreur : {e}"
                if genre in ("replay", "audio"):
                    self._etats[x] = "erreur"
                elif genre == "fichier":
                    self._etats_fichier[x[1]] = "erreur"
                elif genre == "pdf":
                    self._etats_fichier[x] = "erreur"
            finally:
                if cle:
                    self._annules.discard(cle)
                self._courant = None
                self._courant_nom = ""
                self._prog = None
                self._occupe = False
                if self._taches.empty() and not self._attente:
                    self._lot_total, self._lot_faits = 0, 0


# ============================================================
#  Espace École du Louvre
#  Un second site, pour les cours en replay suivis par la mère de l'utilisateur.
#  Moodle donne la liste des séances ; chaque séance est une vidéo UbiCast dont
#  on ne prend que la piste sonore, servie à part et sans authentification.
#  L'espace n'est jamais retenu : chaque lancement repart sur le lycée.
# ============================================================

LOUVRE = "https://lms.ecoledulouvre.fr"
ESPACE = "lycee"


def au_louvre():
    return ESPACE == "louvre"


def louvre_cours_url():
    return (lire_reglages().get("louvre_cours") or "").strip()


# Chrome exécute le JavaScript dans un espace isolé : il voit la page mais pas
# les variables de Moodle. On se fie donc à ce qui est affiché.
JS_LOUVRE_CONNECTE = """
(function(){
  var t = document.body ? document.body.innerText : '';
  var p = location.pathname;
  if (p.indexOf('/login/') > -1 || p.indexOf('/enrol/') > -1) return 'non';
  if (t.indexOf('visiteurs anonymes') > -1) return 'non';
  if (t.indexOf('connecté anonymement') > -1) return 'non';
  if (t.indexOf('connecte anonymement') > -1) return 'non';
  return (p.indexOf('/course/') > -1 || p.indexOf('/mod/') > -1
          || p.indexOf('/my') > -1) ? 'oui' : 'non';
})()
"""

JS_LOUVRE_MES_COURS = """
(function(){
  var o=[],v={},a=document.querySelectorAll('a[href*="/course/view.php?id="]');
  for(var i=0;i<a.length;i++){
    var u=a[i].href.split('#')[0].split('&')[0];
    var t=(a[i].textContent||'').trim().replace(/\\s+/g,' ');
    if(v[u]||!t)continue; v[u]=1; o.push({url:u,titre:t.slice(0,80)});
  }
  return JSON.stringify(o)})()
"""

JS_LOUVRE_SECTIONS = """
(function(){var o=[],v={};
var a=document.querySelectorAll('a[href*="/course/section.php?id="], a[href*="/course/view.php"][href*="section="]');
for(var i=0;i<a.length;i++){var u=a[i].href.split('#')[0];if(!v[u]){v[u]=1;o.push(u)}}
return JSON.stringify(o)})()
"""

# On ne lit que le contenu du cours : ailleurs traînent des liens qui n'en sont
# pas, comme le sélecteur de langue du pied de page.
JS_LOUVRE_TUILE_REPLAY = """
(function(){
  var c = document.querySelectorAll('.tile, .tile-clickable, [data-section], .coursesectiontile,'
        + ' .section-title, .sectionname, li.section, a, button, div[role=button]');
  for (var i = 0; i < c.length; i++) {
    var t = (c[i].innerText || '').trim();
    if (t.length < 4 || t.length > 60) continue;
    if (/replay/i.test(t)) {
      var z = c[i].querySelector('a, button') || c[i];
      z.click();
      return 'tuile « ' + t.slice(0, 40) + ' » ouverte';
    }
  }
  return 'pas de tuile replay';
})()
"""

JS_LOUVRE_SEANCES = """
(function(){
  var z=document.body,o=[],v={};
  var a=z.querySelectorAll('a[href*="/mod/ubicast/view.php"]');
  for(var i=0;i<a.length;i++){
    var id=new URL(a[i].href).searchParams.get('id');
    var t=(a[i].textContent||'').trim().replace(/\\s+/g,' ');
    if(!id||v[id]||t.length<6)continue; v[id]=1; o.push({id:id,titre:t});
  }
  return JSON.stringify(o)})()
"""

JS_LOUVRE_LECTEUR = "(function(){var i=document.querySelector('iframe');return i?i.src:''})()"

# La piste n'est demandée qu'au démarrage de la lecture. Selon le moment, il
# faut jouer la vidéo, ou cliquer le bouton de lecture qui la crée.
JS_LOUVRE_LANCER = """
(function(){
  var v = document.querySelector('video');
  if (v){ v.muted = true; try { v.play() } catch(e){} return 'video' }
  // Sans balise vidéo, on clique au milieu de la zone : c'est là que le
  // lecteur place son bouton de lecture.
  var el = document.elementFromPoint(window.innerWidth/2, window.innerHeight/2);
  if (el){
    try { el.click() } catch(e){}
    var p = el.parentElement;
    if (p) { try { p.click() } catch(e){} }
    return 'centre:' + ((el.className || el.tagName || '') + '').slice(0, 40);
  }
  return 'rien';
})()
"""

JS_LOUVRE_PISTE = """
(function(){var e=performance.getEntriesByType('resource'),p='';
for(var i=0;i<e.length;i++){var u=e[i].name;
 if(u.indexOf('audio_')>-1&&u.indexOf('.m3u8')>-1){p=u}}
return p})()
"""

JS_LOUVRE_TITRE = "(function(){return (document.title||'').trim()})()"

# Safari refuse de démarrer une lecture sans geste de la personne. Mais le code
# source de la page porte déjà l'adresse des pistes : on le relit et on y cherche
# la piste sonore. Le résultat arrive plus tard, donc on le met de côté.
JS_LOUVRE_SOURCE = """
(function(){
  if (window.__srcFait) return 'pret';
  if (window.__srcEnCours) return 'attente';
  window.__srcEnCours = 1;
  fetch(location.href).then(function(r){return r.text()}).then(function(t){
    window.__src = t; window.__srcFait = 1;
  }).catch(function(){ window.__src = ''; window.__srcFait = 1; });
  return 'lance';
})()
"""

# Le lecteur fabrique l'adresse des pistes en mémoire : on fouille ses objets.
JS_LOUVRE_MEMOIRE = """
(function(){
  var vu = [], trouve = '';
  function voir(o, prof){
    if (trouve || prof > 4 || !o) return;
    if (typeof o === 'string'){
      if (o.indexOf('.m3u8') > -1 && o.indexOf('audio') > -1) trouve = o;
      return;
    }
    if (typeof o !== 'object') return;
    if (vu.indexOf(o) > -1) return;
    vu.push(o);
    for (var k in o){
      try { voir(o[k], prof + 1); } catch(e){}
      if (trouve) return;
    }
  }
  for (var k in window){
    if (k === 'window' || k === 'self' || k === 'top' || k === 'parent'
        || k === 'document' || k === 'frames') continue;
    try { voir(window[k], 0); } catch(e){}
    if (trouve) break;
  }
  if (!trouve) return '';
  return trouve.charAt(0) === '/' ? location.origin + trouve : trouve;
})()
"""

JS_LOUVRE_CHERCHE = """
(function(){
  var h = window.__src || '';
  if (!h) return '';
  var m = h.match(/https?:[^"'\\s\\\\]*audio[^"'\\s\\\\]*\\.m3u8/);
  if (m) return m[0].replace(/\\\\u002F/g,'/');
  m = h.match(/[^"'\\s\\\\]*audio[^"'\\s\\\\]*\\.m3u8/);
  if (m) {
    var u = m[0].replace(/\\\\u002F/g,'/');
    return u.charAt(0) === '/' ? location.origin + u : u;
  }
  return '';
})()
"""


# L'espace de l'École du Louvre passe par Chrome, pas par Safari : Safari refuse
# de démarrer une vidéo sans geste de la personne, alors que Chrome autorise
# toujours la lecture en sourdine. Le lycée, lui, reste sur Safari.
NAVIGATEUR = "Google Chrome"


def louvre_ouvrir(url, pause=5, montrer=False):
    """Charge l'adresse dans l'onglet déjà ouvert, sans empiler les onglets et
    sans faire passer le navigateur devant ce que fait la personne."""
    try:
        # -g : ne pas activer l'application ; -j : la lancer masquée si besoin.
        subprocess.run(["open", "-g", "-j", "-a", NAVIGATEUR], timeout=20)
    except Exception:
        pass
    for essai in (1, 2):
        try:
            osa("on run argv",
                'tell application "%s"' % NAVIGATEUR,
                'if (count of windows) = 0 then make new window',
                'set URL of active tab of front window to (item 1 of argv)',
                "end tell",
                "end run", args=[url])
            break
        except Exception as e:
            if essai == 2:
                log.warning("%s n'a pas pris l'adresse : %s", NAVIGATEUR, e)
                subprocess.run(["open", "-g", "-a", NAVIGATEUR, url])
            else:
                time.sleep(2)
    if montrer:
        try:
            osa('tell application "%s" to activate' % NAVIGATEUR, timeout=10)
        except Exception:
            pass
    else:
        louvre_cacher()
    time.sleep(pause)


FENETRE = None          # la fenêtre de l'application, pour la renommer
ATTENTE_CLIC = {"on": False}
MONTRE_CONNEXION = {"fait": False}   # la fenêtre de connexion ne s'impose qu'une fois
AUTO_TENTE = {"fait": False, "en_cours": False}   # une seule tentative automatique par séance


def louvre_attente_clic(oui):
    """Tant qu'on attend que la personne lance la lecture, Chrome reste devant :
    sinon elle n'aurait pas le temps de cliquer."""
    ATTENTE_CLIC["on"] = bool(oui)


def louvre_cacher():
    """Chrome travaille sans se montrer : on le remet derrière après chaque action."""
    if ATTENTE_CLIC["on"]:
        return
    try:
        osa('tell application "System Events" to set visible of '
            'application process "%s" to false' % NAVIGATEUR, timeout=10)
    except Exception as e:
        log.debug("Chrome n'a pas pu être masqué : %s", e)


AIDE_CHROME = ("Chrome n'autorise pas encore le programme à lire les pages. "
               "Dans la barre de menus de Chrome : « Présentation », puis "
               "« Développeur », puis cocher « Autoriser JavaScript dans les "
               "Apple Events ». À faire une seule fois.")


def louvre_js(code, defaut=""):
    try:
        return osa("on run argv",
                   'tell application "%s" to execute front window\'s '
                   'active tab javascript (item 1 of argv)' % NAVIGATEUR,
                   "end run", args=[code])
    except Exception as e:
        m = str(e).lower()
        # Chrome dit « Executing JavaScript through AppleScript is turned off »
        if ("apple event" in m or "turned off" in m or "not allowed" in m
                or "javascript" in m):
            raise SafariBloque(AIDE_CHROME)
        if "visible" in m or "not running" in m:
            return defaut
        log.debug("Louvre, JavaScript : %s", e)
        return defaut


def louvre_connecte():
    return louvre_js(JS_LOUVRE_CONNECTE, "non") == "oui"


# Le portail de l'École du Louvre est celui de Microsoft : il demande
# l'identifiant, puis le mot de passe, sur deux écrans successifs.
JS_MS_ETAPE = """
(function(){
  if (document.querySelector('input[name=passwd]:not([type=hidden])')) return 'mdp';
  if (document.querySelector('input[name=loginfmt]:not([type=hidden])')) return 'email';
  var t = document.body ? document.body.innerText : '';
  if (/rester connect|stay signed in/i.test(t)) return 'rester';
  var pol = document.querySelector('[data-region=policy-footer] a, .policy-footer a');
  if (!pol) {
    var dl = document.querySelectorAll('a, button');
    for (var k = 0; k < dl.length; k++) {
      var dt = (dl[k].innerText || '').trim().toLowerCase();
      if (dt === 'continuer' && /politique/i.test(document.body.innerText)) { pol = dl[k]; break; }
    }
  }
  if (pol) return 'politiques';
  var ll = document.querySelectorAll('.potentialidplist a, .login-identityproviders a, a');
  for (var i = 0; i < ll.length; i++) {
    var h = (ll[i].getAttribute('href') || '').toLowerCase();
    var x = (ll[i].innerText || '').toLowerCase();
    if (h.indexOf('auth/oauth2') >= 0 || h.indexOf('auth/oidc') >= 0
        || h.indexOf('auth/saml2') >= 0 || h.indexOf('auth/cas') >= 0
        || /portail d.authentification|microsoft|office ?365|azure/.test(x)) return 'microsoft';
  }
  if (document.querySelector('input[name=username], input#username')
      && document.querySelector('input[type=password]')) return 'moodle';
  return 'rien';
})()
"""

JS_MS_POSER = """
(function(){
  var v = %s, n = %s;
  var c = document.querySelector('input[name=' + n + ']:not([type=hidden])');
  if (!c) return 'champ absent';
  c.focus(); c.value = v;
  c.dispatchEvent(new Event('input', {bubbles:true}));
  c.dispatchEvent(new Event('change', {bubbles:true}));
  var b = document.querySelector('input#idSIButton9, button#idSIButton9, '
        + 'input[type=submit], button[type=submit]');
  if (b) { b.click(); return 'envoye'; }
  if (c.form) { c.form.submit(); return 'envoye'; }
  return 'bouton absent';
})()
"""

# « Rester connecté ? » : on répond oui, sinon il faudrait tout retaper
# à chaque fois.
JS_MS_RESTER = """
(function(){
  var b = document.querySelector('input#idSIButton9, button#idSIButton9');
  if (b) { b.click(); return 'oui'; }
  return 'rien';
})()
"""

# Le formulaire ordinaire de Moodle, au cas où le portail serait contourné.
JS_LOUVRE_MICROSOFT = """
(function(){
  var liens = document.querySelectorAll('.potentialidplist a, .login-identityproviders a, a');
  for (var i = 0; i < liens.length; i++) {
    var l = liens[i];
    var h = (l.getAttribute('href') || '').toLowerCase();
    var t = (l.innerText || '').toLowerCase();
    if (h.indexOf('auth/oauth2') >= 0 || h.indexOf('auth/oidc') >= 0
        || h.indexOf('auth/saml2') >= 0 || h.indexOf('auth/cas') >= 0
        || /portail d.authentification|microsoft|office ?365|azure/.test(t)) {
      l.click(); return 'bouton « ' + (l.innerText || '?').trim().slice(0, 40) + ' » cliqué';
    }
  }
  return 'pas de bouton de portail';
})()
"""

JS_LOUVRE_POLITIQUES = """
(function(){
  var dl = document.querySelectorAll('[data-region=policy-footer] a, .policy-footer a, a, button');
  for (var k = 0; k < dl.length; k++) {
    var t = (dl[k].innerText || '').trim().toLowerCase();
    if (t === 'continuer' || t === 'accepter' || t === "j'accepte") { dl[k].click(); return 'bandeau fermé'; }
  }
  return 'pas de bandeau';
})()
"""

JS_MOODLE_REMPLIR = """
(function(){
  var a = %s, b = %s;
  var u = document.querySelector('input#username, input[name=username]');
  var m = document.querySelector('input#password, input[name=password]');
  if (!u || !m) return 'pas de formulaire';
  u.value = a; m.value = b;
  u.dispatchEvent(new Event('input', {bubbles:true}));
  m.dispatchEvent(new Event('input', {bubbles:true}));
  var c = document.querySelector('button#loginbtn, input#loginbtn, button[type=submit]');
  if (c) { c.click(); return 'envoye'; }
  if (m.form) { m.form.submit(); return 'envoye'; }
  return 'pas de bouton';
})()
"""

# La page de connexion de l'École du Louvre ne montre pas de formulaire : elle
# propose deux chemins. Le bon est « Portail d'authentification », en haut.
JS_LOUVRE_PORTAIL = """
(function(){
  var e = [].slice.call(document.querySelectorAll('a,button,input[type=submit]'));
  for (var i = 0; i < e.length; i++){
    var t = (e[i].textContent || e[i].value || '').toLowerCase();
    if (t.indexOf("portail") > -1 && t.indexOf("authentification") > -1){
      e[i].click(); return 'portail';
    }
  }
  return 'pas de portail';
})()
"""


def compte_louvre():
    """Le compte de l'École du Louvre, quel que soit l'espace en cours."""
    import keyring
    return (keyring.get_password("cours-louvre", "email"),
            keyring.get_password("cours-louvre", "mdp"))


def louvre_connexion_auto():
    """Se reconnecte seul quand la session est perdue.

    Le mot de passe vient du trousseau du Mac : il n'est ni affiché, ni écrit
    ailleurs. On suit le portail écran par écran, sans jamais deviner."""
    try:
        email, mdp = compte_louvre()
    except Exception as e:
        log.info("Trousseau indisponible : %s", e)
        return False
    if not email or not mdp:
        log.info("Pas d'identifiants enregistrés pour l'École du Louvre.")
        return False
    louvre_ouvrir(LOUVRE + "/login/index.php", 4)
    fait = {"email": False, "mdp": False, "microsoft": False, "moodle": False}
    vide = politiques = 0
    for tour in range(25):
        if louvre_connecte():
            log.info("Reconnexion au Louvre réussie.")
            return True
        etape = louvre_js(JS_MS_ETAPE, "rien")
        attente = 2
        if etape == "politiques" and politiques < 2:
            # Le bandeau des politiques recouvre les boutons : il faut le
            # fermer avant de pouvoir cliquer quoi que ce soit. Deux essais,
            # pas plus : sinon on y passerait la boucle entière.
            politiques += 1
            log.info("Portail : %s", louvre_js(JS_LOUVRE_POLITIQUES, ""))
            attente = 2
        elif etape == "microsoft" and not fait["microsoft"]:
            # Le Louvre passe par son « Portail d'authentification » : c'est
            # ce bouton qu'il faut suivre, pas la « Connexion manuelle ».
            fait["microsoft"] = True
            log.info("Portail : %s", louvre_js(JS_LOUVRE_MICROSOFT, ""))
            attente = 5
        elif etape == "email" and not fait["email"]:
            fait["email"] = True
            log.info("Portail : identifiant — %s",
                     louvre_js(JS_MS_POSER % (json.dumps(email), json.dumps("loginfmt")), ""))
            attente = 4
        elif etape == "mdp" and not fait["mdp"]:
            fait["mdp"] = True
            log.info("Portail : mot de passe — %s",
                     louvre_js(JS_MS_POSER % (json.dumps(mdp), json.dumps("passwd")), ""))
            attente = 5
        elif etape == "rester":
            log.info("Portail : rester connecté — %s", louvre_js(JS_MS_RESTER, ""))
            attente = 4
        elif etape == "moodle" and not fait["moodle"] and not fait["microsoft"]:
            # Une seule fois, et seulement faute de bouton Microsoft : renvoyer
            # ce formulaire en boucle coupe la navigation et ne mène nulle part.
            fait["moodle"] = True
            log.info("Formulaire Moodle — %s",
                     louvre_js(JS_MOODLE_REMPLIR % (json.dumps(email), json.dumps(mdp)), ""))
            attente = 5
        elif etape == "rien" and tour < 3:
            log.info("Portail : %s", louvre_js(JS_LOUVRE_PORTAIL, ""))
        else:
            # Rien à faire sur cet écran : soit la page charge, soit on tourne
            # en rond. Au bout de six tours muets, on arrête de patienter.
            vide += 1
            if vide >= 6:
                log.info("Le portail ne bouge plus (étape=%s) : on laisse la main.", etape)
                break
        time.sleep(attente)
    louvre_ouvrir(louvre_cours_url() or LOUVRE + "/my/", 4)
    for _ in range(6):
        if louvre_connecte():
            log.info("Reconnexion au Louvre réussie.")
            return True
        time.sleep(2)
    log.info("Reconnexion au Louvre refusée (page=%s).",
             louvre_js("location.host + location.pathname", "?"))
    return False


def louvre_attendre_connexion(secondes=180, dire=None):
    """La personne se connecte elle-même dans Safari ; on attend qu'elle l'ait fait."""
    for i in range(int(secondes / 2)):
        if louvre_connecte():
            return True
        if dire and i and i % 15 == 0:
            dire("En attente de la connexion au site de l'École du Louvre…")
        time.sleep(2)
    return False


def louvre_mes_cours():
    """Les cours où la personne est inscrite, lus sur sa page d'accueil.

    L'adresse d'un cours change à chaque année : on ne la devine pas, on la
    demande au site."""
    out = []
    for page in ("/", "/my/courses.php", "/my/"):
        louvre_ouvrir(LOUVRE + page, 5)
        try:
            out = json.loads(louvre_js(JS_LOUVRE_MES_COURS, "[]") or "[]")
        except Exception:
            out = []
        if out:
            break
    log.info("École du Louvre : %d cours inscrit(s) — %s", len(out),
             " | ".join(c["titre"][:40] for c in out[:6]) or "aucun")
    return out


def louvre_seances_de(url):
    """Les séances publiées sur la page d'un cours, section par section."""
    louvre_ouvrir(url, 6)
    if not louvre_connecte():
        raise RuntimeError("Chrome n'est pas connecté au site de l'École du Louvre.")
    try:
        sections = json.loads(louvre_js(JS_LOUVRE_SECTIONS, "[]") or "[]")
    except Exception:
        sections = []
    if not sections:
        sections = [url]
    out, vus = [], set()
    for sec in sections:
        louvre_ouvrir(sec, 4)
        # Les cours présentés en tuiles ne chargent leur contenu qu'au clic.
        if not json.loads(louvre_js(JS_LOUVRE_SEANCES, "[]") or "[]"):
            r = louvre_js(JS_LOUVRE_TUILE_REPLAY, "")
            if r and "ouverte" in r:
                log.info("École du Louvre : %s", r)
                time.sleep(3)
        try:
            for r in json.loads(louvre_js(JS_LOUVRE_SEANCES, "[]") or "[]"):
                if r["id"] not in vus:
                    vus.add(r["id"])
                    out.append(r)
        except Exception:
            pass
    return out


def louvre_seances():
    """Toutes les séances publiées. Si l'adresse enregistrée ne donne rien,
    on cherche tout seul dans les cours de la personne et on retient celui
    qui porte les séances : l'adresse change à chaque année scolaire."""
    url = louvre_cours_url()
    out = []
    if url:
        out = louvre_seances_de(url)
    if not out:
        if url:
            log.info("École du Louvre : rien sur le cours enregistré — titre=%s | début=%s",
                     (louvre_js("document.title", "?") or "?")[:70],
                     (louvre_js("(document.querySelector('#region-main')||document.body)"
                                ".innerText.replace(/\\s+/g,' ').slice(0,160)", "?") or "?"))
        for c in louvre_mes_cours()[:8]:
            if c["url"].split("&")[0] == (url or "").split("&")[0]:
                continue
            trouve = louvre_seances_de(c["url"])
            if trouve:
                log.info("École du Louvre : séances trouvées dans « %s » — "
                         "adresse retenue : %s", c["titre"], c["url"])
                try:
                    r = lire_reglages()
                    r["louvre_cours"] = c["url"]
                    ecrire_reglages(r)
                except Exception as e:
                    log.info("L'adresse n'a pas pu être enregistrée : %s", e)
                out = trouve
                break
    log.info("École du Louvre : %d séance(s) en ligne", len(out))
    return out


def louvre_piste(mod_id):
    """Adresse de la piste sonore d'une séance, et date du cours si le titre la donne.

    L'adresse n'est écrite nulle part dans la page : elle n'apparaît qu'au moment
    où le lecteur la demande. On lance donc la lecture en sourdine quelques
    secondes, le temps de la voir passer.
    """
    louvre_ouvrir("%s/mod/ubicast/view.php?id=%s" % (LOUVRE, mod_id), 4)
    src = ""
    for _ in range(15):
        src = louvre_js(JS_LOUVRE_LECTEUR)
        if src:
            break
        time.sleep(2)
    if not src:
        raise RuntimeError("Le lecteur de la séance ne s'est pas affiché.")
    if "autoplay" not in src:
        src += ("&" if "?" in src else "?") + "autoplay=true"
    louvre_attente_clic(True)
    louvre_ouvrir(src, 8, montrer=True)   # elle doit voir le lecteur pour cliquer
    titre = louvre_js(JS_LOUVRE_TITRE)
    log.info("Lecteur ouvert, titre : %s", (titre or "?")[:60])
    for essai in range(25):
        quoi = louvre_js(JS_LOUVRE_LANCER)   # on relance : le lecteur met du temps
        time.sleep(2)
        p = louvre_js(JS_LOUVRE_PISTE)
        if p:
            log.info("Piste sonore repérée après %d s", essai * 2)
            louvre_attente_clic(False)
            louvre_cacher()
            return p, louvre_date(titre)
        louvre_js(JS_LOUVRE_SOURCE)          # relit le code source de la page
        trouve = louvre_js(JS_LOUVRE_CHERCHE) or louvre_js(JS_LOUVRE_MEMOIRE)
        if trouve:
            log.info("Piste sonore trouvée après %d s", essai * 2)
            louvre_attente_clic(False)
            louvre_cacher()
            return trouve, louvre_date(titre)
        if essai in (0, 5, 12, 20):
            log.info("Attente de la piste (%d s) : lecture=%s, page=%s, vidéos=%s",
                     essai * 2, quoi or "?",
                     (louvre_js("location.host") or "?"),
                     (louvre_js("String(document.querySelectorAll('video').length)") or "?"))
    louvre_attente_clic(False)
    louvre_cacher()
    raise RuntimeError("La lecture n'a pas démarré. Clique sur le bouton de "
                       "lecture dans Chrome, puis redemande le cours.")


PISTES = OUTILS / "pistes-louvre.json"


def piste_connue(mod_id):
    """L'adresse retenue d'une séance déjà ouverte, pour ne pas tout refaire."""
    try:
        e = json.loads(PISTES.read_text()).get(str(mod_id)) or {}
        if e.get("piste"):
            dt = None
            if e.get("dt"):
                try:
                    dt = datetime.fromisoformat(e["dt"])
                except ValueError:
                    dt = None
            return e["piste"], dt
    except Exception:
        pass
    return None


def noter_piste(mod_id, piste, dt):
    try:
        d = json.loads(PISTES.read_text())
    except Exception:
        d = {}
    d[str(mod_id)] = {"piste": piste, "dt": dt.isoformat() if dt else None}
    try:
        PISTES.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    except OSError:
        pass


def louvre_date(titre):
    """Le titre du média porte la date du cours, par exemple « … du 2026-11-04 »."""
    m = re.search(r"(20\d\d)-(\d\d)-(\d\d)", titre or "")
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), 12, 0, tzinfo=TZ)
    except ValueError:
        return None


class _Fin:
    """Le résultat d'un ffmpeg suivi, à la façon de subprocess.run."""
    def __init__(self, code, err, total=0):
        self.returncode, self.stderr, self.total = code, err, total


def louvre_ffmpeg(piste, audio, prog, annule=None):
    """Convertit la piste en fichier audio en annonçant l'avancement.

    ffmpeg dit où il en est ; on le compare à la durée totale pour donner un
    pourcentage et un temps restant plutôt qu'une attente muette."""
    total = 0
    try:
        q = subprocess.run([ffmpeg(), "-hide_banner", "-i", piste],
                           capture_output=True, text=True, timeout=40)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+)", q.stderr)
        if m:
            h, mi, se = (int(x) for x in m.groups())
            total = h * 3600 + mi * 60 + se
    except Exception:
        pass
    cmd = [ffmpeg(), "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats",
           "-i", piste, "-vn", "-ac", "1", "-c:a", "aac", "-b:a", "64k", str(audio)]
    pr = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    t0 = time.time()
    try:
        for ligne in pr.stdout:
            if annule and annule():
                pr.kill()
                raise Annulation()
            if not ligne.startswith("out_time_ms=") or not total:
                continue
            try:
                fait = int(ligne.split("=", 1)[1]) / 1e6
            except ValueError:
                continue
            part = max(0.0, min(0.99, fait / total))
            prog("Téléchargement du son" + reste_dit(t0, part), part)
    finally:
        err = pr.stderr.read() if pr.stderr else ""
        pr.wait()
    return _Fin(pr.returncode, err, total)


def louvre_telecharger(rec, prog, annule=None):
    """Récupère la piste sonore et en fait un fichier audio, sans passer par la vidéo."""
    # On réessaie d'abord l'adresse retenue : si elle ne répond plus, on refait
    # tout le chemin par le site plutôt que de risquer un mauvais fichier.
    memo = piste_connue(rec["id"])
    piste, dt = (memo if memo else (None, None))
    if not piste:
        prog("Ouverture de la séance", None)
        piste, dt = louvre_piste(rec["id"])
        noter_piste(rec["id"], piste, dt)
    if dt and not rec.get("dt"):
        rec["dt"] = dt
    b = nom_du_replay(rec)
    audio = chemin_cours(b, "m4a", rec["mat"], creer=True)
    if audio.exists() and audio.stat().st_size >= 200_000:
        log.info("Son déjà présent : %s", audio.name)
        return audio
    prog("Téléchargement du son", 0.0)
    t0 = time.time()
    p = louvre_ffmpeg(piste, audio, prog, annule)
    if annule and annule():
        raise Annulation()
    if p.returncode and memo:
        # L'adresse retenue ne vaut plus : on reprend par le site.
        log.info("Adresse retenue périmée, on repasse par le site")
        prog("Ouverture de la séance", None)
        piste, dt2 = louvre_piste(rec["id"])
        noter_piste(rec["id"], piste, dt2)
        if dt2 and not rec.get("dt"):
            rec["dt"] = dt2
            b = nom_du_replay(rec)
            audio = chemin_cours(b, "m4a", rec["mat"], creer=True)
        t0 = time.time()
        p = louvre_ffmpeg(piste, audio, prog, annule)
    if p.returncode:
        raise RuntimeError("Téléchargement du son : %s" % (p.stderr or "")[:200])
    log.info("École du Louvre : %.1f Mo en %.0f s", audio.stat().st_size / 1e6, time.time() - t0)
    lisible(audio)
    try:
        reelle = duree_audio(audio)
    except Exception:
        reelle = 0
    source = getattr(p, "total", 0) or 0
    manque = round(source - reelle, 1) if (source and reelle) else 0
    if source and reelle:
        log.info("Contrôle de durée : séance %s, fichier %s, écart %+.1f s",
                 mmss(source), mmss(reelle), -manque)
    if manque > 2:
        log.error("Il manque %.1f s à la fin de « %s »", manque, b)
    mn = round(reelle / 60) or None if reelle else None
    e = noter_cours(b, dt=rec["dt"], mat=rec["mat"], libelle=rec.get("libelle", ""),
                    origine="louvre", rid=rec["id"], duree=mn or rec.get("duree"))
    e["secondes"] = round(reelle, 1)
    e["secondes_source"] = round(source, 1)
    ecrire_index()
    return audio


if __name__ == "__main__":
    if "--auto" in sys.argv:
        essai = "--essai" in sys.argv
        try:
            mode_auto(essai)
        except Exception:
            log.exception("Mode automatique")
        log.info("=== Fin du lancement automatique ===")
        if essai:
            effacer_essai()
        sys.exit(0)
    if "--verifier" in sys.argv:
        import webview  # noqa: F401
        if synchro is None or maj is None or not (SOURCE / "ui.html").stat().st_size:
            sys.exit(1)
        print("VERSION PRETE")
        sys.exit(0)
    if "--sync" in sys.argv:
        if synchro:
            synchro.lancer_fond()
        sys.exit(0)
    import platform
    log.info("=== Démarrage — macOS %s, %s, Python %s ===", platform.mac_ver()[0], platform.machine(),
             platform.python_version())
    log.info("Autorisation d'enregistrement du son : %s", "oui" if autorisation_ecran() else "NON")
    import webview
    api = Api()
    api.nettoyer()
    ranger_existants()
    verifier_auto()
    try:
        passer_a_ugreen()
        surveiller_reseau(bool(ugreen_installee()) and not lire_reglages().get("nas_ancien"))
        if derniere_relance():
            log.info("Dernière relance de l'application UGREEN : %s (%s)", derniere_relance(), trace_relance())
    except Exception:
        log.exception("Passage à l'application UGREEN")
    if synchro and synchro.reglages()["actif"]:
        try:
            installer_synchro(True)
        except Exception:
            log.exception("Relance automatique de la synchronisation")
        veiller_synchro()
    if maj:
        threading.Thread(target=maj.au_lancement, daemon=True).start()

    def entretien():
        """Au lancement : nommer les cours du nouveau format, puis rattraper ce que le site a publié."""
        # Rien ne démarre pendant une mise à jour : l'application va peut-être redémarrer.
        for _ in range(1200):
            if maj is None or getattr(api, "_maj_vue", False):
                break
            time.sleep(0.5)
        try:
            renommer_anciens()
        except Exception:
            log.exception("Renommage des anciens cours")
        try:
            rattraper_noms()
        except Exception:
            log.exception("Rattrapage des noms")
        try:
            recenser_pdf_manquants()
            rattraper_pdf(lambda etape, pct: setattr(api, "_statut", etape))
        except Exception:
            log.exception("Rattrapage des diapositives")
        try:
            aligner_archive()
        except Exception:
            log.exception("Alignement du disque d'archive")
        api._statut = "Prêt"
        api._entretien_fini = True
    threading.Thread(target=entretien, daemon=True).start()
    if maj:
        veiller_maj(api)
    if (OUTILS / "tester-son").exists():
        try:
            (OUTILS / "tester-son").unlink()
        except OSError:
            pass
        threading.Thread(target=diagnostic_son, daemon=True).start()
    if "--derriere" in sys.argv or "--reduite" in sys.argv:
        try:
            rester_discret()
        except Exception:
            log.exception("Ouverture discrète")
    FENETRE = webview.create_window("Accès Cours", str(SOURCE / "ui.html"), js_api=api, minimized="--reduite" in sys.argv,
                                    width=1180, height=780, min_size=(900, 600))

    def au_revoir():
        """La croix ferme l'application, point. Ce qui tournait est arrêté et
        reprendra au prochain lancement : rien n'est perdu, rien ne coince."""
        try:
            api._annule.set()
            if api._courant:
                log.info("Fermeture pendant « %s » : la tâche reprendra plus tard.",
                         api._courant_nom or api._courant)
        except Exception:
            pass
        # ffmpeg ou la transcription peuvent encore tourner : on les arrête,
        # sinon la fenêtre disparaît mais le programme reste en vie.
        try:
            subprocess.run(["pkill", "-P", str(os.getpid())], timeout=5)
        except Exception:
            pass
        log.info("=== Fermeture ===")
        threading.Timer(1.5, lambda: os._exit(0)).start()
        return True

    FENETRE.events.closing += au_revoir
    webview.start()
    log.info("=== Fermeture ===")
