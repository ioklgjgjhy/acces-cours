#!/bin/bash
# À lancer UNE SEULE FOIS, avant la première ouverture de l'application.
# macOS marque tout ce qui sort d'une archive et lance alors l'application
# depuis une copie temporaire, coupée de son dossier : elle ne trouve plus
# ses fichiers. Cet outil enlève cette marque.
cd "$(dirname "$0")" || exit 1
echo ""
echo "Déblocage de : $(pwd)"
xattr -dr com.apple.quarantine . 2>/dev/null
chmod +x "Accès Cours.app/Contents/MacOS/lancer" 2>/dev/null
chmod +x *.command 2>/dev/null
echo ""
echo "C'est fait."
echo "Ferme cette fenêtre et double-clique sur « Accès Cours »."
echo ""
