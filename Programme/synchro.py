"""Accès Cours — synchronisation avec le NAS. Version 1.5

Copie dans les deux sens entre « Enregistrements » et le dossier du NAS.
Règle absolue : aucun fichier de cours n'est jamais supprimé ni écrasé.
"""
import errno, fcntl, hashlib, json, logging, os, re, shutil, subprocess, sys, time, unicodedata, uuid
from collections import namedtuple
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import quote, unquote

VERSION = "1.5"
MAC = sys.platform == "darwin"
SOURCE = Path(__file__).resolve().parent
LOURD = Path(os.environ.get("ACCES_COURS_LOURD") or SOURCE.parent)
PROG = Path(os.environ.get("ACCES_COURS_PROG") or LOURD.parent)
RACINE = PROG.parent
ENREG = RACINE / "Enregistrements"
ERREURS = "Transfert erreur"
VERSIONS = "Anciennes versions"
CACHE = ".synchro"
DONNEES = LOURD / "donnees"
REGLAGES = DONNEES / "synchro.json"
ETAT = DONNEES / "synchro-etat.json"
MEMOIRE = DONNEES / "synchro-memoire.json"
VERROU = DONNEES / "synchro.verrou"
JOURNAL = DONNEES / "synchro-journal.txt"
DEMANDE = DONNEES / "synchro-maintenant.json"

PAUSE = 60               # secondes entre deux passages quand tout est à jour
PAUSE_COURTE = 15        # quand un fichier attend d'être stable
REPOS = 120              # un fichier touché depuis moins longtemps est peut-être en cours d'écriture
SESSION_FINIE = -6600   # macOS ne laisse plus ce processus monter un partage : sa session est fermée
RESERVE = 5_000_000_000  # place toujours laissée libre
ATTENTE_ICLOUD = 900
BLOC = 1 << 20
DATALESS = 0x40000000    # marque posée par macOS sur un fichier déchargé par iCloud
COUPURES = {errno.ENOTCONN, errno.ETIMEDOUT, errno.ESTALE, errno.EHOSTDOWN, errno.EHOSTUNREACH,
            errno.ENETDOWN, errno.ENETUNREACH, errno.ENXIO, errno.ENODEV, errno.ECONNRESET, errno.EPIPE}

Fiche = namedtuple("Fiche", "cle chemin taille mtime parti")
log = logging.getLogger("synchro")


class NasPerdu(Exception):
    """Le NAS n'est plus joignable : on reprendra, ce n'est pas l'échec d'un fichier."""


class Arret(Exception):
    pass


class PlusTard(Exception):
    """Le fichier n'est pas prêt : on le reprendra au passage suivant."""


class Interdit(Exception):
    """macOS refuse l'accès au dossier."""


# ---------- Noms et accents ----------
# « ç » s'écrit en un signe ou en deux selon le système. On compare toujours la forme
# normalisée, et on ouvre toujours un fichier par le nom que le disque donne lui-même.

def nfc(s):
    return unicodedata.normalize("NFC", s)


def cle_nom(s):
    return nfc(nfc(s).casefold())


def mots(s):
    s = unicodedata.normalize("NFKD", s)
    return re.findall(r"[a-z0-9]+", "".join(c for c in s if not unicodedata.combining(c)).lower())


def vrai_nom(parent, nom):
    """Le chemin réel de « nom » dans « parent », quels que soient ses accents. None s'il n'existe pas."""
    with os.scandir(parent) as it:
        vus = [e.name for e in it if cle_nom(e.name) == cle_nom(nom)]
    for n in vus:
        for forme in dict.fromkeys((n, nfc(n), unicodedata.normalize("NFD", n))):
            p = Path(parent) / forme
            if os.path.lexists(p):
                return p
    if vus:
        raise OSError(errno.EIO, "visible mais impossible à ouvrir", nom)
    return None


def dossier_pour(racine, morceaux):
    """Descend dans les dossiers en réutilisant ceux qui existent, et crée les manquants."""
    d = Path(racine)
    for m in morceaux:
        p = vrai_nom(d, m)
        if p is None:
            (d / nfc(m)).mkdir(exist_ok=True)
            p = vrai_nom(d, m)      # le NAS peut avoir changé l'écriture des accents
            if p is None:
                raise OSError(errno.EIO, "le dossier n'apparaît pas après sa création", m)
        d = p
    return d


def a_ignorer(nom):
    return nom.startswith((".", "~", "#", "@")) or nom.lower().endswith((".part", ".tmp", ".crdownload")) \
        or nom.lower() in ("desktop.ini", "thumbs.db", "icon\r")


# ---------- Fichiers de travail ----------

def lire(f, defaut):
    try:
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        return d if isinstance(d, type(defaut)) else defaut
    except (OSError, ValueError):
        return defaut


def ecrire(f, d):
    f = Path(f)
    tmp = f.with_name(f"~{f.name}.{os.getpid()}")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, f)


def reglages():
    return {"actif": False, "dossier": "Enregistrement Accès Cours", "id": "", "url": "", **lire(REGLAGES, {})}


def regler(**k):
    ecrire(REGLAGES, {**reglages(), **k})


# ---------- Trouver le NAS ----------

def montages():
    """[(adresse, dossier)] des partages réseau montés. Un disque USB n'en fait jamais partie."""
    try:
        t = subprocess.run(["/sbin/mount"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [(m[1], Path(m[2])) for m in re.finditer(r"^(\S+) on (/.+) \((?:smbfs|afpfs|nfs)\b.*\)$", t, re.M)]


def ressemble(nom, voulu):
    """Tolère les accents, les majuscules et les pluriels."""
    a, b = mots(nom), mots(voulu)
    return len(a) == len(b) > 0 and all(x.rstrip("s") == y.rstrip("s") for x, y in zip(a, b))


def trouver_nas(cfg):
    """(dossier, adresse, message). Le partage n'est jamais écrit en dur : on regarde ceux qui sont montés."""
    par_id, par_nom, refus = [], [], None
    monts = montages()
    for url, racine in monts:
        try:
            with os.scandir(racine) as it:
                candidats = [racine] + [Path(e.path) for e in it if e.is_dir() and not a_ignorer(e.name)]
        except PermissionError as e:
            refus = e
            continue
        except OSError:
            continue
        for d in candidats:
            if cfg["id"] and lire(d / CACHE / "identite.json", {}).get("id") == cfg["id"]:
                par_id.append((d, url))
            elif ressemble(d.name, cfg["dossier"]):
                par_nom.append((d, url))
    bons = par_id or par_nom
    if len(bons) == 1:
        return bons[0][0], bons[0][1], ""
    if len(bons) > 1:
        return None, "", "Plusieurs dossiers « %s » trouvés : je ne choisis pas à ta place." % cfg["dossier"]
    if refus:
        raise Interdit("macOS refuse l'accès au partage réseau")
    if monts:
        return None, "", "NAS branché, mais dossier « %s » introuvable." % cfg["dossier"]
    return None, "", "NAS non connecté : la synchronisation reprendra toute seule."


def remonter(url):
    """Reconnecte le partage sans ouvrir de fenêtre, avec le mot de passe déjà gardé par le Finder."""
    if not (MAC and url.startswith("//")):
        return
    try:
        import objc
        from Foundation import NSBundle, NSMutableDictionary, NSURL
        f = {}
        objc.loadBundleFunctions(NSBundle.bundleWithPath_("/System/Library/Frameworks/NetFS.framework"), f,
                                 [("NetFSMountURLSync", b"i@@@@@@o^@")])
        adresse = NSURL.URLWithString_("smb:" + quote(unquote(url), safe="/@:;"))
        r = f["NetFSMountURLSync"](adresse, None, None, None,
                                   NSMutableDictionary.dictionaryWithDictionary_({"UIOption": "NoUI"}), None, None)
        r = r[0] if isinstance(r, tuple) else r
        log.info("Reconnexion au NAS : code %s", r)
        return r
    except Exception as e:
        log.info("Reconnexion au NAS impossible : %s", e)


# ---------- Lecture des dossiers ----------

def decharge(st):
    """Vrai si iCloud n'a laissé sur le disque que le nom du fichier."""
    return bool(getattr(st, "st_flags", 0) & DATALESS)


def inventaire(racine):
    """{clé: Fiche}. La moindre erreur interrompt tout : on ne travaille jamais sur une liste incomplète."""
    out = {}

    def aller(d, prefixe):
        with os.scandir(d) as it:
            entrees = sorted(it, key=lambda e: e.name)
        for e in entrees:
            if a_ignorer(e.name) or (not prefixe and cle_nom(e.name) in (cle_nom(ERREURS), cle_nom(VERSIONS))):
                continue
            if e.is_symlink():
                continue
            if e.is_dir():
                aller(e.path, prefixe + (e.name,))
            elif e.is_file():
                st = os.stat(e.path)
                f = Fiche("/".join(cle_nom(x) for x in prefixe + (e.name,)), Path(e.path),
                          st.st_size, st.st_mtime, decharge(st))
                # deux écritures du même nom côte à côte : la plus récente fait foi, l'autre reste en place
                if f.cle not in out or f.mtime > out[f.cle].mtime:
                    out[f.cle] = f
    aller(racine, ())
    return out


def pareils(a, b):
    return a.taille == b.taille and abs(a.mtime - b.mtime) <= 4


JOUR = re.compile(r"—\s*(\w+ \d+ \S+?)(?: \(\d+\))?$")


def jour_de(f):
    m = JOUR.search(nfc(f.chemin.stem))
    return m[1] if m else None


# ---------- Copie et vérification ----------

class Moteur:
    def __init__(self, stop=lambda: False):
        self.stop = stop
        self.perime = lambda: False
        self.nas = None
        self.mem = lire(MEMOIRE, {})
        self.mem.setdefault("ok", {})
        self.mem.setdefault("echecs", {})
        self.mem.setdefault("jumeaux", {})
        self.vus = {}
        self.etat = {"version": VERSION, "phase": "demarrage", "message": "", "nas": False}
        self._dernier = 0

    # --- état affiché dans l'application ---
    def dire(self, forcer=True, **k):
        self.etat.update(k)
        if forcer or time.time() - self._dernier > 2:
            self._dernier = time.time()
            self.etat.update(quand=time.time(), pid=os.getpid())
            try:
                ecrire(ETAT, self.etat)
            except OSError:
                pass

    def battre(self):
        if self.stop():
            raise Arret()
        self.dire(forcer=False)

    def retenir(self):
        ecrire(MEMOIRE, self.mem)

    # --- lecture ---
    def empreinte(self, chemin):
        """SHA-256 du fichier entier, relu sur le disque et non dans la mémoire du Mac."""
        h = hashlib.sha256()
        with open(chemin, "rb", buffering=0) as f:
            if MAC:
                fcntl.fcntl(f.fileno(), 48, 1)   # F_NOCACHE
            while b := f.read(BLOC):
                h.update(b)
                self.battre()
        return h.hexdigest()

    def rapatrier(self, f):
        """Demande à iCloud de rendre le fichier, et attend qu'il soit vraiment là."""
        if not decharge(os.stat(f.chemin)):
            return False
        self.place(ENREG, f.taille)
        log.info("iCloud : téléchargement de %s", f.chemin.name)
        self.dire(message="Téléchargement depuis iCloud : " + nfc(f.chemin.name))
        subprocess.run(["/usr/bin/brctl", "download", str(f.chemin)], capture_output=True, timeout=60)
        t0, lecteur = time.time(), None
        try:
            while decharge(os.stat(f.chemin)):
                if time.time() - t0 > ATTENTE_ICLOUD:
                    raise PlusTard("iCloud n'a pas rendu le fichier")
                if lecteur is None and time.time() - t0 > 2:
                    # brctl n'a pas suffi : lire le fichier oblige aussi macOS à le télécharger
                    lecteur = subprocess.Popen(["/bin/cat", str(f.chemin)], stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL)
                self.battre()
                time.sleep(1)
        finally:
            if lecteur and lecteur.poll() is None:
                lecteur.kill()
        return True

    def place(self, dossier, taille):
        if shutil.disk_usage(dossier).free < taille + RESERVE:
            raise PlusTard("plus assez de place libre sur " + ("le Mac" if dossier == ENREG else "le NAS"))

    def nas_vivant(self):
        try:
            return lire(self.nas / CACHE / "identite.json", {}).get("id") == reglages()["id"]
        except OSError:
            return False

    # --- où ranger ---
    def racine_annexe(self, cote):
        return self.nas if cote == "nas" else RACINE

    def ecarter(self, chemin, dossier, cote, sous=()):
        """Déplace un fichier sans jamais en recouvrir un autre."""
        d = dossier_pour(self.racine_annexe(cote), (dossier,) + tuple(sous))
        p = Path(chemin)
        base, n = nfc(p.stem), 1
        nom = nfc(p.name)
        while vrai_nom(d, nom) is not None:
            n += 1
            nom = "%s %d%s" % (base, n, p.suffix)
        sans_ecraser(p, d / nom)
        return vrai_nom(d, nom) or d / nom

    # --- copie ---
    def copier(self, src, racine, cote, ancien=None):
        """Copie, vérifie deux fois (trois au moindre doute), puis seulement met le fichier à sa place."""
        noms = src.chemin.relative_to(ENREG if cote == "nas" else self.nas).parts
        doute = self.rapatrier(src) if cote == "nas" else False
        self.place(racine, src.taille)
        cache = (self.nas if cote == "nas" else DONNEES) / CACHE
        cache.mkdir(exist_ok=True)
        tmp = cache / ("%s-%s.part" % (hashlib.sha256(src.cle.encode()).hexdigest()[:20], machine()))
        avant = os.stat(src.chemin)
        if (avant.st_size, avant.st_mtime) != (src.taille, src.mtime):
            raise PlusTard("en cours d'écriture")
        try:
            h = hashlib.sha256()
            with open(src.chemin, "rb") as a, open(tmp, "wb") as b:
                while bloc := a.read(BLOC):
                    h.update(bloc)
                    b.write(bloc)
                    self.battre()
                b.flush()
                os.fsync(b.fileno())
            sha = h.hexdigest()
            os.utime(tmp, (avant.st_atime, avant.st_mtime))

            def controle(relire_source=False):
                attendu = self.empreinte(src.chemin) if relire_source else sha
                return attendu == sha and os.stat(tmp).st_size == avant.st_size and self.empreinte(tmp) == sha
            bons = [controle(), controle(True)]
            if doute or not all(bons):
                log.info("Troisième vérification : %s", src.chemin.name)
                bons.append(controle(True))
            apres = os.stat(src.chemin)
            if (apres.st_size, apres.st_mtime_ns) != (avant.st_size, avant.st_mtime_ns):
                raise PlusTard("modifié pendant la copie")
            if not bons[-1] or sum(bons) < 2:
                raise OSError(errno.EIO, "la copie est différente de l'original (%d contrôle(s) sur %d)"
                              % (sum(bons), len(bons)))
            final = self.mettre_en_place(tmp, racine, noms, cote, ancien, sha)
        except OSError as e:
            if e.errno in COUPURES or not self.nas_vivant():
                raise NasPerdu(str(e))
            if e.errno == errno.EEXIST:
                raise PlusTard("le fichier vient d'arriver de l'autre côté")
            if e.errno == errno.EDEADLK:
                raise PlusTard("iCloud n'a pas rendu le fichier")
            if os.path.lexists(tmp):
                try:
                    e.depose = self.ecarter_rate(tmp, noms, cote)
                except OSError as e2:
                    log.warning("Dépôt dans « %s » impossible : %s", ERREURS, e2)
            raise
        st = os.stat(final)
        return Fiche(src.cle, final, st.st_size, st.st_mtime, False), sha

    def ecarter_rate(self, tmp, noms, cote):
        p = Path(noms[-1])
        d = dossier_pour(self.racine_annexe(cote), (ERREURS,))
        nom, n = nfc(p.name), 1
        while vrai_nom(d, nom) is not None:
            n += 1
            nom = "%s (essai %d)%s" % (nfc(p.stem), n, p.suffix)
        sans_ecraser(tmp, d / nom)
        return d / nom

    def mettre_en_place(self, tmp, racine, noms, cote, ancien, sha):
        d = dossier_pour(racine, noms[:-1])
        la = vrai_nom(d, noms[-1])
        range_ = None
        if la is not None:
            st = os.stat(la)
            if ancien is None or (st.st_size, st.st_mtime) != (ancien.taille, ancien.mtime):
                raise PlusTard("le fichier vient d'arriver ou de changer de l'autre côté")
            range_ = self.ecarter(la, VERSIONS, cote, [time.strftime("%Y-%m-%d")] + [nfc(x) for x in noms[:-1]])
            log.info("Ancienne version gardée : %s", range_)
        final, taille = d / nfc(noms[-1]), os.stat(tmp).st_size
        try:
            sans_ecraser(tmp, final)
            # On relit le nom tel que le NAS l'a écrit : « é » peut y avoir changé de forme.
            vu = vrai_nom(d, noms[-1])
            if vu is None or os.stat(vu).st_size != taille:
                raise OSError(errno.EIO, "le fichier n'apparaît pas après la copie")
        except OSError:
            if range_ is not None and vrai_nom(d, noms[-1]) is None:
                sans_ecraser(range_, la)
            raise
        if cote == "mac":
            os.chmod(vu, 0o644)
        return vu

    # --- un passage ---
    def decider(self, loc, nas):
        """Rend (à envoyer, à recevoir, à contrôler). Chaque élément : (source, version remplacée ou None)."""
        envoyer, recevoir, controler = [], [], []
        for k in loc.keys() & nas.keys():
            a, b = loc[k], nas[k]
            if self.mem["ok"].get(k) == signature(a, b):
                continue
            if pareils(a, b) or a.taille == b.taille:
                controler.append((a, b))
            elif a.mtime > b.mtime:
                envoyer.append((a, b))
            else:
                recevoir.append((b, a))
        seuls_l = [loc[k] for k in loc.keys() - nas.keys()]
        seuls_n = [nas[k] for k in nas.keys() - loc.keys()]
        # Un cours renommé d'un seul côté n'est pas un nouveau cours : même jour, même contenu.
        renommes = set()
        for a in seuls_l:
            for b in seuls_n:
                if b.cle in renommes or a.taille != b.taille or a.chemin.suffix.lower() != b.chemin.suffix.lower() \
                        or not jour_de(a) or jour_de(a) != jour_de(b):
                    continue
                if self.jumeaux(a, b):
                    renommes |= {a.cle, b.cle}
                    break
        envoyer += [(f, None) for f in seuls_l if f.cle not in renommes]
        recevoir += [(f, None) for f in seuls_n if f.cle not in renommes]
        return envoyer, recevoir, controler

    def jumeaux(self, a, b):
        c = a.cle + "|" + b.cle
        s = signature(a, b)
        vu = self.mem["jumeaux"].get(c)
        if vu and vu[0] == s:
            return vu[1]
        if a.parti:
            return pareils(a, b)
        r = self.empreinte(a.chemin) == self.empreinte(b.chemin)
        self.mem["jumeaux"][c] = [s, r]
        if r:
            log.info("Même cours sous deux noms, non recopié : « %s » et « %s »", a.chemin.name, b.chemin.name)
        return r

    def pret(self, f):
        """Un fichier n'est touché que s'il n'a pas bougé depuis le passage précédent."""
        s = [f.taille, f.mtime]
        stable = self.vus.get((f.cle, str(f.chemin))) == s and f.taille > 0
        return stable and time.time() - f.mtime > REPOS

    def en_pause(self, f):
        e = self.mem["echecs"].get(f.cle)
        return bool(e and e["sig"] == [f.taille, round(f.mtime)] and time.time() < e["apres"])

    def echec(self, f, sens, e):
        x = self.mem["echecs"].get(f.cle) or {}
        n = x.get("n", 0) + 1 if x.get("sig") == [f.taille, round(f.mtime)] else 1
        attente = {1: 300, 2: 3600}.get(n, 86400)
        self.mem["echecs"][f.cle] = {"n": n, "sig": [f.taille, round(f.mtime)], "apres": time.time() + attente,
                                     "nom": nfc(f.chemin.name), "raison": str(e.strerror or e)}
        log.error("ÉCHEC %s « %s » : %s", sens, f.chemin.name, e)
        ligne = "%s — %s — %s — %s\n" % (datetime.now().strftime("%d/%m/%Y %Hh%M"), sens,
                                       nfc("/".join(f.chemin.parts[-2:])), e.strerror or e)
        try:
            d = dossier_pour(self.racine_annexe("nas" if sens == "envoi" else "mac"), (ERREURS,))
            with open(d / "LIRE - liste des erreurs.txt", "a", encoding="utf-8") as t:
                t.write(ligne)
        except OSError:
            pass

    def ouvrir(self):
        """Trouve le NAS. Rend vrai s'il est là."""
        cfg = reglages()
        d, url, msg = trouver_nas(cfg)
        self.nas = d
        if d is None:
            self.dire(phase="absent", nas=False, message=msg)
            return False
        self.url = url
        return True

    def marquer(self):
        cfg = reglages()
        c = self.nas / CACHE
        c.mkdir(exist_ok=True)
        vu = lire(c / "identite.json", {}).get("id")
        if not vu:
            vu = uuid.uuid4().hex
            ecrire(c / "identite.json", {"id": vu, "par": "Accès Cours"})
        if cfg["id"] != vu or cfg["url"] != self.url:
            regler(id=vu, url=self.url)

    def passage(self, copier=True):
        """Compare les deux côtés, puis copie ce qui manque. Rend vrai s'il reste du travail proche."""
        if not self.ouvrir():
            return False
        try:
            loc = inventaire(ENREG)
        except PermissionError as e:
            raise Interdit("macOS refuse l'accès au dossier Enregistrements") from e
        try:
            nas = inventaire(self.nas)
            if copier:
                self.marquer()
        except PermissionError as e:
            raise Interdit("macOS refuse l'accès au NAS") from e
        except OSError as e:
            raise NasPerdu(str(e))
        try:
            envoyer, recevoir, controler = self.decider(loc, nas)
        except OSError as e:
            raise PlusTard(str(e)) if self.nas_vivant() else NasPerdu(str(e))
        travail = [("envoi", s, v) for s, v in envoyer] + [("réception", s, v) for s, v in recevoir]
        travail.sort(key=lambda t: -t[1].mtime)
        self.dire(phase="copie" if copier and travail else "a_jour", nas=True, dossier=str(self.nas), message="",
                  envoyer=len(envoyer), recevoir=len(recevoir), identiques=len(loc.keys() & nas.keys()) -
                  sum(1 for _, v in envoyer + recevoir if v),
                  remplaces=sum(1 for _, v in envoyer + recevoir if v),
                  octets=sum(t[1].taille for t in travail),
                  icloud=sum(1 for s, _ in envoyer if s.parti),
                  octets_icloud=sum(s.taille for s, _ in envoyer if s.parti),
                  faits=0, total=len(travail), reste=None, attente=[], echecs=self.liste_echecs())
        if not copier:
            return False
        reste, attente = False, []
        for a, b in controler:
            reste |= self.controler(a, b)
        debut, passes, copies = time.time(), 0, 0
        a_faire = sum(t[1].taille for t in travail)
        for i, (sens, f, vieux) in enumerate(travail):
            if self.perime():
                reste = True
                break
            passes += f.taille
            if self.en_pause(f):
                continue
            if not self.pret(f) or (vieux and not self.pret(vieux)):
                reste = True
                continue
            if vieux and f.taille < vieux.taille * 0.5 and f.chemin.suffix.lower() in (".m4a", ".pdf"):
                attente.append(nfc(f.chemin.name) + " : la version récente est deux fois plus petite, à vérifier")
                self.dire(attente=attente)
                continue
            nom = nfc(f.chemin.name)
            self.dire(message="%s %d sur %d : %s" % (sens.capitalize(), i + 1, len(travail), nom))
            try:
                if sens == "envoi":
                    neuf, sha = self.copier(f, self.nas, "nas", vieux)
                    a, b = f, neuf
                else:
                    neuf, sha = self.copier(f, ENREG, "mac", vieux)
                    a, b = neuf, f
                self.mem["ok"][f.cle] = signature(a, b)
                self.mem["echecs"].pop(f.cle, None)
                log.info("%s vérifié : %s", sens.capitalize(), nom)
                copies += f.taille
            except PlusTard as e:
                log.info("Remis à plus tard : %s (%s)", nom, e)
                attente.append("%s : %s" % (nom, e))
            except OSError as e:
                self.echec(f, sens, e)
            temps = round((time.time() - debut) / copies * (a_faire - passes)) if copies else None
            self.dire(faits=i + 1, reste=temps, attente=attente, echecs=self.liste_echecs())
            self.retenir()
        self.vus = {(f.cle, str(f.chemin)): [f.taille, f.mtime] for f in [*loc.values(), *nas.values()]}
        self.retenir()
        self.dire(phase="attente" if reste or attente else "a_jour", message="", derniere=time.time())
        return reste

    def controler(self, a, b):
        """Même taille des deux côtés : on compare le contenu avant de les dire identiques."""
        if not (self.pret(a) and self.pret(b)):
            return True
        if a.parti:
            if pareils(a, b):
                self.mem["echecs"].pop(a.cle, None)
                return False     # inutile de tirer le fichier d'iCloud : taille et date concordent
            self.rapatrier(a)
        self.dire(message="Contrôle : " + nfc(a.chemin.name))
        try:
            meme = self.empreinte(a.chemin) == self.empreinte(b.chemin)
        except OSError as e:
            if e.errno in COUPURES or not self.nas_vivant():
                raise NasPerdu(str(e))
            log.info("Contrôle remis à plus tard : %s (%s)", a.chemin.name, e)
            return False
        if not meme:
            # Même taille, contenu différent : la date tranche, l'autre version est gardée.
            sens, f, v, r, c = ("envoi", a, b, self.nas, "nas") if a.mtime >= b.mtime else ("réception", b, a, ENREG, "mac")
            log.warning("Contenus différents pour « %s » : %s de la plus récente", a.chemin.name, sens)
            try:
                neuf, _ = self.copier(f, r, c, v)
                a, b = (f, neuf) if c == "nas" else (neuf, f)
            except PlusTard:
                return False
            except OSError as e:
                self.echec(f, sens, e)
                return False
        self.mem["ok"][a.cle] = signature(a, b)
        self.mem["echecs"].pop(a.cle, None)
        self.retenir()
        return False

    def liste_echecs(self):
        return [{"nom": e["nom"], "raison": e["raison"]} for e in self.mem["echecs"].values()][-20:]


def signature(a, b):
    return [a.taille, round(a.mtime), b.taille, round(b.mtime)]


def sans_ecraser(src, dst):
    """Renomme, et refuse si la place est déjà prise."""
    if MAC:
        import ctypes
        c = ctypes.CDLL(None, use_errno=True)
        if c.renamex_np(os.fsencode(src), os.fsencode(dst), 4) == 0:   # RENAME_EXCL
            return
        e = ctypes.get_errno()
        if e not in (errno.ENOTSUP, errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            raise OSError(e, os.strerror(e), str(dst))
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, "la place est déjà prise", str(dst))
    os.rename(src, dst)


def machine():
    return hashlib.sha256(str(uuid.getnode()).encode()).hexdigest()[:8]


# ---------- Tâche de fond ----------

def prendre_verrou():
    """Une seule synchronisation à la fois sur ce Mac."""
    DONNEES.mkdir(parents=True, exist_ok=True)
    f = open(VERROU, "a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def tourne():
    f = prendre_verrou()
    if f is None:
        return True
    f.close()
    return False


def journal():
    if not log.handlers:
        h = RotatingFileHandler(JOURNAL, maxBytes=3_000_000, backupCount=1, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
        log.addHandler(h)
        log.setLevel(logging.INFO)
        log.propagate = False


def demander():
    """Réclame un passage immédiat, sans attendre la minute suivante."""
    ecrire(DEMANDE, {"quand": time.time()})


def demande():
    return lire(DEMANDE, {}).get("quand", 0)


def boucle(stop=lambda: False):
    """Tourne jusqu'à ce que la synchronisation soit coupée. Rend « interdit » si macOS refuse l'accès."""
    verrou = prendre_verrou()
    if verrou is None:
        return "deja"
    journal()
    code = os.stat(__file__).st_mtime
    fin = lambda: stop() or not reglages()["actif"]
    m = Moteur(fin)
    m.perime = lambda: os.stat(__file__).st_mtime != code
    log.info("=== Synchronisation %s démarrée ===", VERSION)
    essai_montage, vue, depart = 0, demande(), time.time()
    try:
        while not fin():
            attente = PAUSE
            if demande() != vue:
                vue, essai_montage = demande(), 0
                for x in m.mem["echecs"].values():
                    x["apres"] = 0
                log.info("Sauvegarde immédiate demandée")
            try:
                if m.passage():
                    attente = PAUSE_COURTE
                elif m.nas is None and time.time() - essai_montage > 600 \
                        and reglages()["url"] not in [u for u, _ in montages()]:
                    essai_montage = time.time()
                    if remonter(reglages()["url"]) == SESSION_FINIE and time.time() - depart > 300:
                        log.info("Session fermée : je laisse la place à un nouveau processus")
                        return "session"
            except Interdit as e:
                log.error("%s", e)
                m.dire(phase="interdit", message=str(e))
                return "interdit"
            except NasPerdu as e:
                log.info("NAS perdu en route (%s) : reprise plus tard", e)
                m.dire(phase="absent", nas=False, message="NAS perdu en route : la copie reprendra toute seule.")
            except Arret:
                break
            except Exception as e:
                log.exception("Passage interrompu")
                m.dire(phase="attente", message="Passage interrompu, nouvel essai dans une minute (%s)" % e)
            for _ in range(attente):
                if fin() or m.perime() or demande() != vue:
                    break
                time.sleep(1)
                m.dire(forcer=False)
            if m.perime():
                log.info("Programme mis à jour : redémarrage")
                return "relancer"
    finally:
        m.retenir()
        verrou.close()
    log.info("=== Synchronisation arrêtée ===")
    m.dire(phase="arret", message="")
    return "arret"


def lancer_fond():
    """Démarre la tâche de fond, détachée : fermer la fenêtre ne l'arrête pas."""
    if reglages()["actif"] and not tourne():
        subprocess.run([sys.executable, str(SOURCE / "synchro.py"), "--lancer"], timeout=20)


def apercu():
    """Ce qui serait copié, sans rien écrire ni sur le NAS ni dans les cours."""
    m = Moteur()
    m.dire = lambda forcer=True, **k: m.etat.update(k)
    try:
        m.passage(copier=False)
    except (Interdit, NasPerdu, PlusTard) as e:
        m.etat.update(phase="absent", nas=False, message=str(e))
    return m.etat


if __name__ == "__main__":
    if "--lancer" in sys.argv:
        subprocess.Popen([sys.executable, __file__, "--fond"], start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd="/")
    elif "--fond" in sys.argv:
        os.nice(10)
        if boucle() == "relancer":
            os.execv(sys.executable, [sys.executable, __file__, "--fond"])
    elif "--apercu" in sys.argv:
        print(json.dumps(apercu(), ensure_ascii=False))
