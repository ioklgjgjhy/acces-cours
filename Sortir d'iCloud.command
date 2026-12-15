#!/bin/bash
# Sort le projet d'iCloud, une fois pour toutes. iCloud ne synchronise ni ne
# décharge jamais ce qui porte « .nosync ».
cd "$(dirname "$0")" || exit 1
ICI="$(pwd)"; PARENT="$(dirname "$ICI")"; NOM="$(basename "$ICI")"
dire() { printf '%s\n' "$*"; }
dire ""; dire "Dossier : $ICI"
case "$NOM" in
  *.nosync) dire "C'est déjà fait : ce dossier est hors d'iCloud."; exit 0 ;;
esac
if pgrep -f "managed-python .*app.py" >/dev/null 2>&1; then
  dire "L'application Accès Cours est ouverte."
  dire "Ferme-la d'abord, puis relance ce fichier."
  exit 1
fi
CIBLE="$PARENT/$NOM.nosync"
[ -e "$CIBLE" ] && { dire "Un dossier « $NOM.nosync » existe déjà. Rien n'a changé."; exit 1; }
dire "Déplacement en cours…"
if mv "$ICI" "$CIBLE" 2>/dev/null; then
  dire ""; dire "C'est fait. Le dossier s'appelle maintenant : $NOM.nosync"
  dire "iCloud ne touchera plus à rien."
else
  dire ""; dire "Échec. Renomme le dossier à la main en « $NOM.nosync »."
fi
dire ""
