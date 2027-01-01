# Accès Cours — version 1.10.1

Outil local pour Mac : récupère les cours en replay du lycée, en sort le son,
en fait un document Word, et range le tout par matière.

Tout se passe sur le Mac. Rien n'est envoyé ailleurs : la transcription tourne
en local avec MLX, sur le processeur graphique du Mac.

## Ce qu'il faut

- Un Mac Apple Silicon (M1, M2, M3, M4). Ne fonctionne ni sur Intel, ni sur Windows.
- macOS récent.
- Google Chrome, pour les cours de l'École du Louvre.
- Rien d'autre à installer : le programme télécharge seul ce dont il a besoin
  au premier lancement (dix à vingt minutes).

## Installation

1. Mettre le dossier dans le **dossier personnel** (Finder, menu Aller →
   Dossier de départ). Ni Documents, ni Bureau : macOS protège ces deux
   dossiers et iCloud y décharge les fichiers.
2. Double-cliquer sur **1 - Débloquer**, qui enlève la marque de quarantaine
   posée par macOS sur tout ce qui sort d'une archive.
3. Double-cliquer sur **Accès Cours**.

Si macOS refuse d'ouvrir : Réglages Système → Confidentialité et sécurité →
section Sécurité → « Ouvrir quand même », puis réessayer.

## Réglages à faire une fois

Dans l'onglet Réglages : l'adresse de la salle de classe et celle du site de
secours, le lien du cours de l'École du Louvre, le disque d'archive, les
matières suivies et l'emploi du temps.

Les identifiants sont rangés dans le trousseau du Mac, jamais dans un fichier.

## Les quatre onglets

- **Replay** : les cours publiés par le site. Trois boutons par cours : Son,
  Texte (document Word), PDF (le support du cours).
- **En direct** : enregistre le cours pendant qu'il a lieu.
- **Mes cours** : ce qui est sur le Mac, sur le disque d'archive ou sur le NAS. Hors de la maison, la dernière
  liste du NAS reste affichée. Rien ne peut être supprimé du NAS depuis l'application.
- **Réglages** : tout le reste.

Le bouton **Affichage**, en haut à droite, donne le fond clair ou sombre, la
taille du texte, une police adaptée à la dyslexie, et l'accès au second espace
(École du Louvre).

## NAS

C'est l'application UGREEN NAS qui copie les cours, même loin de la maison. Dans Réglages, partie « NAS » :
un bouton l'installe (page officielle, avec la version qui convient à la puce) ou l'ouvre, et chaque information
à saisir a son bouton « Copier ». Le mot de passe reste dans le trousseau du Mac.

Après un changement de Wi-Fi, l'envoi peut rester bloqué alors que l'application affiche « Réussi ». Accès Cours
la ferme donc, attend 5 secondes et la rouvre, même si Accès Cours est fermé. Rien ne tourne entre deux changements.
Elle ne passe jamais devant, et reste cachée si sa fenêtre était réduite. « Relancer l'envoi » fait la même chose à la main.

L'ancienne synchronisation d'Accès Cours est coupée et cachée. « Remettre l'ancienne synchronisation » la fait
revenir : elle recopie les cours dans les deux sens, ne supprime rien et garde les « Anciennes versions ».
Ne jamais faire tourner les deux en même temps.

## Tout installer ou mettre à jour d'un coup

Dans le Terminal, coller cette ligne puis Entrée :

    curl -fsSL https://raw.githubusercontent.com/ioklgjgjhy/acces-cours/main/installer.sh | bash

Elle trouve le programme sur le Mac, dit sa version et installe la dernière. Si le programme est absent,
elle l'installe. Les cours, les réglages et les mots de passe ne bougent pas, et l'ancienne version est gardée.

## Mises à jour

Le numéro dit la taille du changement : 1.9.1 pour une petite correction, 1.10 pour une nouveauté,
2.0 pour un très gros changement.

À chaque lancement, l'application compare son numéro de version à celui du dépôt et
installe la plus récente, après l'avoir démarrée à blanc, puis redémarre toute seule. L'ancienne est gardée.
« Continuer sans attendre » remet le redémarrage à la fois suivante. L'application n'envoie jamais rien sur GitHub.

Quand elle reste ouverte, elle regarde toutes les quinze minutes s'il y a du nouveau, seulement si elle ne fait rien :
ni transcription, ni téléchargement, ni enregistrement, ni copie, et personne ne s'en sert depuis trois minutes.
Elle redémarre alors à la même place : devant, derrière ou réduite.

## Sécurité

- L'application **ne supprime aucun fichier** : le verrou est actif par défaut.
  Les suppressions se font à la main, dans le Finder.
- Les copies vers le disque d'archive sont vérifiées par empreinte, et reprises
  automatiquement en cas d'échec.
- Les réglages et l'index des cours sont écrits de façon atomique, avec une
  sauvegarde : une coupure ne peut pas les abîmer.

## Ce qui ne marche pas tout seul

Pour l'École du Louvre, le lecteur vidéo ne livre l'enregistrement qu'après un
vrai clic humain sur « lecture ». Chrome s'affiche à ce moment-là, le temps
d'un clic, puis repart en arrière-plan.
