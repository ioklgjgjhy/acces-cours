#!/bin/bash
# Accès Cours — installation et mise à jour depuis le Terminal. Version 1.0
# Une seule ligne à coller :
#   curl -fsSL https://raw.githubusercontent.com/ioklgjgjhy/acces-cours/main/installer.sh | bash
# Les cours, les réglages et les mots de passe ne sont jamais touchés. L'ancienne version est gardée.

DEPOT="ioklgjgjhy/acces-cours"
FICHIERS="app.py ui.html synchro.py maj.py LISEZ-MOI.md"

dire() { printf '%s\n' "$@"; }
arret() { printf '\nArrêt : %s\n' "$*"; exit 1; }

version_de() { sed -n 's/.*"version"[^"]*"\([0-9.]*\)".*/\1/p' "$1" 2>/dev/null | head -1; }

empreinte_voulue() { sed -n "s/.*\"$2\"[^\"]*\"\([0-9a-f]\{64\}\)\".*/\1/p" "$1" | head -1; }
empreinte() { shasum -a 256 "$1" 2>/dev/null | cut -d' ' -f1; }

plus_recent() {   # vrai si $1 est un numéro plus grand que $2
  local IFS=. i a b
  a=($1); b=($2)
  for i in 0 1 2 3; do
    [ "${a[i]:-0}" -gt "${b[i]:-0}" ] && return 0
    [ "${a[i]:-0}" -lt "${b[i]:-0}" ] && return 1
  done
  return 1
}

version_installee() {
  local v
  v=$(version_de "$1/Programme/.outils.nosync/source/version.json")
  [ -n "$v" ] || v=$(version_de "$1/Programme/version.json")
  echo "${v:-0}"
}

nom_version() { [ "$1" = 0 ] && echo "ancienne, sans numéro" || echo "version $1"; }

chercher() {      # un dossier par ligne, sans fouiller dans les cours
  local lieu f d
  for lieu in "$HOME/Desktop" "$HOME/Documents" "$HOME/Downloads" "$HOME" /Applications; do
    find "$lieu" -maxdepth 4 \( -name Library -o -name Pictures -o -name Music -o -name Movies -o -name Enregistrements -o -name '.?*' \) -prune \
      -o -path '*/Programme/app.py' -print 2>/dev/null
  done | sort -u | while IFS= read -r f; do
    d=$(dirname "$(dirname "$f")")
    [ -d "$d/Accès Cours.app" ] || [ -d "$d/Transcription des cours.app" ] || continue
    printf '%s\n' "$d"
  done
}

principal() {
  local ref neuf fiche nouvelle trouves n choix dossier actuelle source garde f ok

  [ "$(uname -s)" = Darwin ] || arret "ce programme ne marche que sur Mac."
  [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ] || arret "il faut un Mac avec une puce Apple (M1 ou plus récente)."

  dire "" "Accès Cours" "==========="
  dire "Je cherche le programme sur ce Mac. Si macOS demande l'accès au Bureau, clique sur « Autoriser »."
  if [ -n "$1" ]; then trouves="${1%/}"; [ -d "$trouves/Programme" ] || arret "pas de programme dans « $1 »."
  else trouves=$(chercher); fi

  tmp=$(mktemp -d) || arret "impossible de préparer un dossier temporaire."
  trap 'rm -rf "$tmp"' EXIT
  ref=$(curl -fsSL -m 10 -H "Accept: application/vnd.github.sha" "https://api.github.com/repos/$DEPOT/commits/main" 2>/dev/null)
  case "$ref" in *[!0-9a-f]*|"") ref=main;; esac
  curl -fsSL "https://codeload.github.com/$DEPOT/tar.gz/$ref" -o "$tmp/neuf.tgz" || arret "téléchargement impossible, vérifie ta connexion."
  mkdir "$tmp/neuf" && tar -xzf "$tmp/neuf.tgz" -C "$tmp/neuf" --strip-components 1 || arret "le fichier reçu est abîmé, recommence."
  neuf="$tmp/neuf"; fiche="$neuf/Programme/version.json"
  cp "$neuf/README.md" "$neuf/Programme/LISEZ-MOI.md"
  for f in $FICHIERS; do
    [ -n "$(empreinte_voulue "$fiche" "$f")" ] && [ "$(empreinte "$neuf/Programme/$f")" = "$(empreinte_voulue "$fiche" "$f")" ] \
      || arret "« $f » n'est pas complet sur GitHub. Réessaie dans quelques minutes."
  done
  nouvelle=$(version_de "$fiche")
  dire "Dernière version publiée : $nouvelle"

  if [ -z "$trouves" ]; then
    dossier="$HOME/Transcription Cours"
    [ -e "$dossier" ] && arret "« $dossier » existe déjà mais le programme n'y est pas. Je n'y touche pas."
    dire "Aucune version trouvée : je l'installe dans « $dossier »."
    mkdir -p "$dossier/Programme/.outils.nosync/source" || arret "impossible de créer le dossier."
    cp -R "$neuf/Accès Cours.app" "$neuf/Sortir d'iCloud.command" "$dossier/" && cp "$neuf/Programme/"* "$dossier/Programme/" \
      && cp "$neuf/Programme/"*.py "$neuf/Programme/ui.html" "$neuf/Programme/LISEZ-MOI.md" "$fiche" "$dossier/Programme/.outils.nosync/source/" \
      || arret "la copie a échoué."
    chmod +x "$dossier/Accès Cours.app/Contents/MacOS/lancer"
    dire "Version $nouvelle installée. Le premier démarrage prend dix à vingt minutes."
    open "$dossier/Accès Cours.app"
    return 0
  fi

  n=$(printf '%s\n' "$trouves" | wc -l | tr -d ' ')
  dire "" "Trouvé sur ce Mac :"
  choix=1; f=0
  while IFS= read -r dossier; do f=$((f + 1)); dire "  $f. $dossier ($(nom_version "$(version_installee "$dossier")"))"; done <<< "$trouves"
  if [ "$n" -gt 1 ]; then
    printf 'Lequel mettre à jour ? Tape son numéro puis Entrée : '
    read -r choix < /dev/tty || arret "aucun choix."
    case "$choix" in *[!0-9]*|"") arret "« $choix » n'est pas un numéro.";; esac
    [ "$choix" -ge 1 ] && [ "$choix" -le "$n" ] || arret "il n'y a pas de numéro $choix."
  fi
  dossier=$(printf '%s\n' "$trouves" | sed -n "${choix}p")
  actuelle=$(version_installee "$dossier")
  source="$dossier/Programme/.outils.nosync/source"

  if plus_recent "$actuelle" "$nouvelle"; then
    dire "" "Ta version ($actuelle) est plus récente que celle publiée : je ne change rien."; return 0
  fi
  ok=1
  for f in $FICHIERS; do [ "$(empreinte "$source/$f")" = "$(empreinte "$neuf/Programme/$f")" ] || ok=0; done
  cmp -s "$neuf/Accès Cours.app/Contents/MacOS/lancer" "$dossier/Accès Cours.app/Contents/MacOS/lancer" || ok=0
  if [ "$ok" = 1 ] && [ "$actuelle" = "$nouvelle" ]; then
    dire "" "Tout est déjà à jour ($nouvelle)."; return 0
  fi

  garde="$dossier/Programme/.outils.nosync/donnees/anciens-programmes/$actuelle du $(date '+%Y-%m-%d %Hh%M%S')"
  mkdir -p "$source" "$garde" || arret "impossible d'écrire dans « $dossier »."
  for f in $FICHIERS version.json; do
    if [ -e "$source/$f" ]; then cp -p "$source/$f" "$garde/" || arret "l'ancienne version n'a pas pu être gardée, je ne change rien."; fi
  done
  if [ -d "$dossier/Accès Cours.app" ]; then
    cp -p "$dossier/Accès Cours.app/Contents/MacOS/lancer" "$garde/lancer" || arret "l'ancien lanceur n'a pas pu être gardé, je ne change rien."
  else
    cp -R "$neuf/Accès Cours.app" "$dossier/" || arret "la copie a échoué."
  fi

  # version.json en dernier : tant qu'il n'est pas là, l'ancienne version reste la version officielle
  for f in $FICHIERS version.json; do
    cp "$neuf/Programme/$f" "$source/~$f" && mv -f "$source/~$f" "$source/$f" || ok=rate
  done
  f="$dossier/Accès Cours.app/Contents/MacOS"
  cp "$neuf/Accès Cours.app/Contents/MacOS/lancer" "$f/~lancer" && chmod +x "$f/~lancer" && mv -f "$f/~lancer" "$f/lancer" || ok=rate
  if [ "$ok" = rate ]; then
    for f in $FICHIERS version.json; do [ -e "$garde/$f" ] && cp -p "$garde/$f" "$source/$f"; done
    [ -e "$garde/lancer" ] && cp -p "$garde/lancer" "$dossier/Accès Cours.app/Contents/MacOS/lancer"
    arret "la copie a échoué, l'ancienne version est remise."
  fi

  dire "" "C'est fait : $(nom_version "$actuelle") → version $nouvelle." "Tes cours et tes réglages n'ont pas bougé. L'ancienne version est gardée."
  if pgrep -f 'source/[a]pp.py' >/dev/null 2>&1; then
    dire "Accès Cours est ouvert : ferme-le puis rouvre-le pour avoir la nouvelle version."
  else
    open "$dossier/Accès Cours.app"
  fi
}

principal "$@"
