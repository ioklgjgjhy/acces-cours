# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = [
#   "faster-whisper>=1.2.0",
#   "python-docx>=1.1.0",
#   "pywebview>=5.3",
#   "nvidia-cublas-cu12",
#   "nvidia-cudnn-cu12>=9.0",
# ]
# ///
"""Transcription des cours — version Windows, carte graphique NVIDIA.

Lit les enregistrements du disque, en fait des documents Word, et ne supprime
jamais rien. Un son ou un PDF n'est jamais touché ; un Word déjà présent est
laissé en place.
"""

import ctypes
import json
import os
import re
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

ICI = Path(__file__).resolve().parent
RACINE = ICI.parent
OUTILS = RACINE / "outils"
OUTILS.mkdir(exist_ok=True)
JOURNAL = OUTILS / "journal.txt"
ETAT = OUTILS / "etat.json"

EXT_SON = {".m4a", ".mp3", ".wav", ".m4v", ".mp4", ".webm"}
MINI_DOCX = 2000          # en dessous, le document est vide ou raté
ECART_TOLERE = 30         # secondes de décalage acceptées entre son et texte

HALLUCINATIONS = re.compile(
    r"sous-titr|radio-canada|amara\.org|merci d'avoir regardé|abonnez-vous|"
    r"sous titres|st'? ?501|transcription par", re.I)


def noter(*m):
    ligne = "%s  %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), " ".join(str(x) for x in m))
    print(ligne, flush=True)
    try:
        with open(JOURNAL, "a", encoding="utf-8") as f:
            f.write(ligne + "\n")
    except OSError:
        pass


# ---------- Les bibliothèques NVIDIA doivent être trouvables ----------

def preparer_cuda():
    """faster-whisper a besoin des DLL de NVIDIA. Elles arrivent avec les
    paquets Python, mais Windows ne les cherche pas tout seul."""
    if os.name != "nt":
        return
    import site
    for base in site.getsitepackages() + [site.getusersitepackages()]:
        for sous in ("nvidia/cublas/bin", "nvidia/cudnn/bin"):
            d = Path(base) / sous
            if d.is_dir():
                try:
                    os.add_dll_directory(str(d))
                except OSError:
                    pass
                os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")


def carte_graphique():
    """Nom de la carte NVIDIA, ou rien si on n'en trouve pas."""
    try:
        import subprocess
        p = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total",
                            "--format=csv,noheader"],
                           capture_output=True, text=True, timeout=15)
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.strip().splitlines()[0].strip()
    except Exception:
        pass
    return ""


# ---------- Trouver les cours ----------

def dossiers_candidats():
    """Où chercher les enregistrements : à côté du programme, puis en
    remontant, puis à la racine du disque qui nous porte."""
    vus, out = set(), []
    def ajouter(p):
        try:
            p = Path(p).resolve()
        except OSError:
            return
        if p.is_dir() and str(p) not in vus:
            vus.add(str(p))
            out.append(p)
    ajouter(RACINE)
    for parent in list(RACINE.parents)[:4]:
        ajouter(parent)
    return out


def chercher_enregistrements():
    """Les dossiers « Enregistrements » trouvés autour du programme."""
    trouves = []
    for base in dossiers_candidats():
        for p in [base] + sorted(x for x in base.iterdir() if x.is_dir()):
            if p.name.lower() in ("enregistrements", "enregistrement", "cours"):
                trouves.append(p)
            else:
                for sous in ("Enregistrements", "Enregistrement"):
                    q = p / sous
                    if q.is_dir():
                        trouves.append(q)
        if trouves:
            break
    # on garde les dossiers qui contiennent vraiment du son
    gardes = []
    for d in trouves:
        try:
            if any(f.suffix.lower() in EXT_SON for f in d.rglob("*") if f.is_file()):
                gardes.append(d)
        except OSError:
            pass
    return gardes


def cours_du_dossier(racine):
    """La liste des cours : un son, et le Word correspondant s'il existe."""
    out = []
    for f in sorted(racine.rglob("*")):
        if not f.is_file() or f.suffix.lower() not in EXT_SON or f.name.startswith("."):
            continue
        docx = f.with_suffix(".docx")
        fait = False
        try:
            fait = docx.exists() and docx.stat().st_size >= MINI_DOCX
        except OSError:
            pass
        try:
            taille = f.stat().st_size
        except OSError:
            taille = 0
        out.append({
            "son": str(f),
            "nom": f.stem,
            "matiere": f.parent.name if f.parent != racine else "",
            "octets": taille,
            "fait": fait,
            "etat": "fait" if fait else "a faire",
        })
    return out


# ---------- Écrire le document ----------

def nom_libre(chemin):
    """Ne jamais écraser : « cours.docx » devient « cours 2.docx »."""
    p = Path(chemin)
    if not p.exists():
        return p
    i = 2
    while True:
        q = p.with_name("%s %d%s" % (p.stem, i, p.suffix))
        if not q.exists():
            return q
        i += 1


def hms(s):
    s = int(s or 0)
    h, reste = divmod(s, 3600)
    m, r = divmod(reste, 60)
    return ("%d h %02d min %02d s" % (h, m, r)) if h else ("%d min %02d s" % (m, r))


def ecrire_docx(segments, titre, sortie, duree_son):
    from docx import Document
    from docx.shared import Pt, RGBColor

    doc = Document()
    doc.add_heading(titre, level=1)
    note = doc.add_paragraph()
    r = note.add_run("Les passages que la transcription n'a pas bien compris sont "
                     "en gris italique : à vérifier (souvent des noms propres).")
    r.italic = True
    r.font.size = Pt(9)
    r.font.color.rgb = RGBColor(0x80, 0x80, 0x80)

    def ecrire(morceaux, debut):
        p = doc.add_paragraph()
        p.add_run("[%s] " % hms(debut))
        for txt, doux in morceaux:
            run = p.add_run(txt + " ")
            if doux:
                run.italic = True
                run.font.color.rgb = RGBColor(0x88, 0x88, 0x88)

    morceaux, debut, fin, ecartes, doutes, total = [], None, 0, 0, 0, 0
    for seg in segments:
        txt = (seg.text or "").strip()
        if not txt:
            continue
        total += 1
        if HALLUCINATIONS.search(txt):
            ecartes += 1
            continue
        doux = (getattr(seg, "avg_logprob", 0) or 0) < -0.85 or \
               (getattr(seg, "compression_ratio", 1) or 1) > 2.4
        doutes += 1 if doux else 0
        if morceaux and (seg.start - fin > 2.5 or seg.start - debut > 60):
            ecrire(morceaux, debut)
            morceaux = []
        if not morceaux:
            debut = seg.start
        morceaux.append((txt, doux))
        fin = seg.end
    if morceaux:
        ecrire(morceaux, debut)

    sortie = nom_libre(sortie)
    doc.save(str(sortie))
    return {
        "fichier": str(sortie),
        "couvert": fin,
        "duree": duree_son,
        "manque": max(0.0, (duree_son or 0) - fin),
        "segments": total,
        "ecartes": ecartes,
        "doutes": doutes,
    }


# ---------- Le travail ----------

class Travail:
    def __init__(self):
        self.modele = None
        self.en_cours = False
        self.stop = False
        self.fil = None
        self.liste = []
        self.dossier = None
        self.gpu = ""
        self.compteur = self.vide()

    def vide(self):
        return {
            "total": 0, "faits": 0, "restants": 0, "echecs": 0,
            "cours": "", "pct": 0.0,
            "minutes_faites": 0.0, "minutes_total": 0.0,
            "vitesse": 0.0, "mots": 0, "mots_min": 0.0,
            "reste_s": None, "depuis_s": 0,
            "message": "", "fini": False,
        }

    # -- chargement du modèle --
    def charger(self, dire):
        if self.modele is not None:
            return self.modele
        preparer_cuda()
        from faster_whisper import WhisperModel
        self.gpu = carte_graphique()
        taille = "deepdml/faster-whisper-large-v3-turbo-ct2"
        essais = [("cuda", "float16"), ("cuda", "int8_float16"), ("cpu", "int8")]
        dernier = None
        for appareil, precision in essais:
            try:
                dire("Chargement du modèle (%s, %s)…" % (appareil, precision))
                self.modele = WhisperModel(taille, device=appareil, compute_type=precision)
                noter("Modèle chargé :", taille, appareil, precision, "|", self.gpu or "pas de carte vue")
                self.appareil, self.precision = appareil, precision
                return self.modele
            except Exception as e:
                dernier = e
                noter("Échec du chargement (%s/%s) : %s" % (appareil, precision, str(e)[:200]))
        raise RuntimeError("Le modèle n'a pas pu être chargé : %s" % dernier)

    # -- un cours --
    def un_cours(self, c, dire):
        chemin = Path(c["son"])
        t0 = time.time()
        segments, info = self.modele.transcribe(
            str(chemin), language="fr", beam_size=5,
            vad_filter=True, vad_parameters={"min_silence_duration_ms": 500},
        )
        duree = float(getattr(info, "duration", 0) or 0)
        liste, mots = [], 0
        for seg in segments:
            if self.stop:
                raise KeyboardInterrupt()
            liste.append(seg)
            mots += len((seg.text or "").split())
            fait = min(duree, float(seg.end or 0))
            self.compteur["cours"] = c["nom"]
            self.compteur["pct"] = (fait / duree * 100) if duree else 0
            self.compteur["mots"] = mots
            passe = time.time() - t0
            self.compteur["vitesse"] = (fait / passe) if passe > 1 else 0
            self.compteur["mots_min"] = (mots / passe * 60) if passe > 1 else 0
            self.maj_reste(fait / 60 if duree else 0)
        r = ecrire_docx(liste, chemin.stem, chemin.with_suffix(".docx"), duree)
        r["secondes"] = time.time() - t0
        r["vitesse"] = (duree / r["secondes"]) if r["secondes"] else 0
        return r

    def maj_reste(self, minutes_en_cours=0.0):
        c = self.compteur
        faites = c["minutes_faites"] + minutes_en_cours
        passe = time.time() - self.debut
        c["depuis_s"] = int(passe)
        if faites > 0.5 and passe > 10:
            par_minute = passe / faites
            c["reste_s"] = int(max(0.0, c["minutes_total"] - faites) * par_minute)
        c["minutes_faites_vue"] = round(faites, 1)

    # -- la série --
    def demarrer(self, chemins):
        if self.en_cours:
            return {"erreur": "Un travail est déjà en cours."}
        self.stop = False
        self.compteur = self.vide()
        self.fil = threading.Thread(target=self._aller, args=(chemins,), daemon=True)
        self.fil.start()
        return {"ok": True}

    def _aller(self, chemins):
        self.en_cours = True
        self.debut = time.time()
        c = self.compteur
        try:
            choisis = [x for x in self.liste if x["son"] in set(chemins) and not x["fait"]]
            c["total"] = len(choisis)
            c["restants"] = len(choisis)
            c["minutes_total"] = round(sum(x["octets"] for x in choisis) / 1e6 * 2.0, 1)
            noter("=== Début : %d cours ===" % len(choisis))

            def dire(m):
                c["message"] = m
                noter(m)

            if not choisis:
                c["message"] = "Rien à faire : tous les cours ont déjà leur document."
                c["fini"] = True
                return
            self.charger(dire)
            c["message"] = "Transcription en cours."

            for i, x in enumerate(choisis, 1):
                if self.stop:
                    break
                c["cours"] = x["nom"]
                c["pct"] = 0
                x["etat"] = "en cours"
                try:
                    r = self.un_cours(x, dire)
                    x["etat"] = "fait"
                    x["fait"] = True
                    c["faits"] += 1
                    c["minutes_faites"] += (r["duree"] or 0) / 60
                    manque = r["manque"]
                    if manque > ECART_TOLERE:
                        x["etat"] = "à vérifier"
                        noter("À VÉRIFIER : %s — le texte couvre %s sur %s"
                              % (x["nom"], hms(r["couvert"]), hms(r["duree"])))
                    noter("Fait : %s | %s de cours en %s | x%.1f | %d passage(s) peu sûr(s)"
                          % (x["nom"], hms(r["duree"]), hms(r["secondes"]),
                             r["vitesse"], r["doutes"]))
                except KeyboardInterrupt:
                    x["etat"] = "arrêté"
                    noter("Arrêt demandé pendant :", x["nom"])
                    break
                except Exception as e:
                    x["etat"] = "échec"
                    c["echecs"] += 1
                    noter("ÉCHEC sur %s : %s" % (x["nom"], str(e)[:300]))
                    noter(traceback.format_exc()[:1500])
                c["restants"] = c["total"] - c["faits"] - c["echecs"]
                self.maj_reste()
            c["fini"] = True
            c["message"] = ("Terminé : %d document(s) écrit(s), %d échec(s)."
                            % (c["faits"], c["echecs"]))
            noter("=== Fin : %d fait(s), %d échec(s) ===" % (c["faits"], c["echecs"]))
        except Exception as e:
            c["message"] = "Erreur : %s" % str(e)[:300]
            c["fini"] = True
            noter("ERREUR GÉNÉRALE :", traceback.format_exc()[:2000])
        finally:
            self.en_cours = False


T = Travail()


# ---------- Ce que l'interface peut demander ----------

class Api:
    def demarrage(self):
        dossiers = chercher_enregistrements()
        T.dossier = str(dossiers[0]) if dossiers else ""
        T.liste = cours_du_dossier(Path(T.dossier)) if T.dossier else []
        return {
            "dossier": T.dossier,
            "dossiers": [str(d) for d in dossiers],
            "gpu": carte_graphique(),
            "cours": T.liste,
            "version": self.version(),
        }

    def version(self):
        try:
            return json.loads((ICI / "version.json").read_text(encoding="utf-8")).get("version", "?")
        except Exception:
            return "?"

    def relire(self, dossier=None):
        if dossier:
            T.dossier = dossier
        if not T.dossier:
            return {"erreur": "Aucun dossier d'enregistrements trouvé."}
        T.liste = cours_du_dossier(Path(T.dossier))
        return {"cours": T.liste, "dossier": T.dossier}

    def choisir_dossier(self):
        import webview
        r = webview.windows[0].create_file_dialog(webview.FOLDER_DIALOG)
        if r:
            return self.relire(r[0])
        return {"cours": T.liste, "dossier": T.dossier}

    def lancer(self, chemins):
        return T.demarrer(chemins)

    def arreter(self):
        T.stop = True
        return {"ok": True}

    def etat(self):
        c = dict(T.compteur)
        c["en_cours"] = T.en_cours
        c["cours_liste"] = [{"son": x["son"], "etat": x["etat"]} for x in T.liste]
        return c

    def ouvrir_dossier(self):
        if T.dossier:
            os.startfile(T.dossier) if os.name == "nt" else None
        return {"ok": True}

    def ouvrir_journal(self):
        if JOURNAL.exists() and os.name == "nt":
            os.startfile(str(JOURNAL))
        return {"ok": True}


if __name__ == "__main__":
    noter("=== Démarrage ===", sys.version.split()[0], "|", carte_graphique() or "carte non détectée")
    import webview
    api = Api()
    fen = webview.create_window("Transcription des cours", str(ICI / "interface.html"),
                                js_api=api, width=1150, height=780, min_size=(900, 600))
    webview.start()
    noter("=== Fermeture ===")
