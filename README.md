# Gestion des Étiquettes & du Stock Découpe

Application Docker Compose basée sur le cahier des charges joint :
interface atelier Nginx, API Flask, PostgreSQL et génération PDF.

## Démarrage

1. Copier `.env.example` vers `.env`.
2. Définir `APP_DB_PASSWORD`, `APP_SESSION_SECRET` et `APP_INITIAL_ADMIN_PASSWORD`.
3. Exécuter `docker compose up -d --build`.
4. Ouvrir `http://127.0.0.1:8091`.
5. Télécharger le guide utilisateur depuis l'écran d'authentification.

## Comptes de démonstration

- `ADMIN` : mot de passe initial `APP_INITIAL_ADMIN_PASSWORD`
- `COUPE` : mot de passe `coupe123`
- `MAG` : mot de passe `mag123`

Changez tous les mots de passe avant une utilisation industrielle.

## Fonctionnalités

- référentiel Projet / Version / Coiffe / Référence ;
- calcul du conditionnement standard et gestion du reliquat ;
- génération PDF d'étiquettes A5 paysage (210 × 148 mm), cible Kyocera 1060 ;
- identifiant unique Code128 ;
- scans Entrée / Sortie avec Poka-Yoke et journal d'audit ;
- tableau de bord par projet, tableau des quantités en stock et affichage TV ;
- page Détail avec filtres par ligne, version, coiffe, référence et seuils ;
- administration, utilisateurs, import/export Excel et ajustements tracés.
- référentiel Excel avec la colonne facultative `designation`, exportée et réimportée avec les autres paramètres.

En entrée magasin, le scan enregistre directement le statut « Complet » par défaut.
Pour une entrée « Incomplet » ou « En cours de traitement », sélectionnez le statut
avant le scan : il revient à « Complet » après une entrée réussie. En cas d'erreur,
le statut sélectionné reste disponible pour réessayer. Une description peut être
ajoutée après l'entrée avec « Modifier le statut ».
Dans l'historique des transactions, le bouton « Modifier » de la colonne Statut
permet également de corriger le statut d'une étiquette et sa description.
La modification est enregistrée dans le journal.
Le champ « Rechercher un ID unique » accepte un ID saisi ou scanné, complet
ou partiel, sans distinction de majuscules. Il recherche dans tout l'historique
et affiche les 100 dernières correspondances, combinables avec les filtres d'action.
Un ID étiquette complet saisi ou scanné dans ce champ ouvre directement la fenêtre
de modification du statut actuel. Une recherche partielle affiche seulement le tableau.

### Impression directe Kyocera / HP

Tous les utilisateurs connectés (Administrateur, Magasinier et Opérateur Coupe)
peuvent imprimer, consulter l'historique des étiquettes et réimprimer depuis
l'écran Impression. Les autres fonctions d'administration restent réservées
aux administrateurs.

Avant chaque impression directe ou réimpression, la fenêtre de confirmation
demande de choisir l'imprimante 1 (profil Magasinier) ou 2 (profil Opérateur
Coupe), avec son modèle et son adresse IP. Le choix est transmis au serveur
pour ce tirage uniquement et ne modifie pas les profils enregistrés.
Une imprimante non configurée est désactivée dans cette liste. Le téléchargement
PDF et la conservation de l'identifiant lors d'une réimpression restent inchangés.

L'application prend en charge les modèles `Kyocera 1060` et
`HP Color LaserJet Pro MFP 3303`. L'adresse réseau, le port JetDirect
`9100` et le format A5 paysage `210 × 148 mm` sont configurables.

Les nouveaux documents, duplicatas et pages de test sont générés en A5 paysage
(210 × 148 mm), une étiquette par page. Les identifiants Code128 et les quantités
complètes / reliquats sont conservés. Les anciens formats de l'historique ne sont
pas réécrits ; les anciennes dimensions personnalisées inconnues sont indiquées
« Ancien format ».

L'impression directe envoie directement les octets PCL 5/PJL sur
`192.168.9.12:9100`, au format A5 paysage `210 × 148 mm`, recto uniquement.
Il n'y a ni file CUPS ni autre modèle d'imprimante dans le chemin d'impression. Si la
configuration directe échoue, l'application affiche l'erreur réseau sans
prétendre que l'étiquette a été imprimée.

Le bouton de test imprime une page A5 directement lorsque l'impression directe
est activée. La confirmation d'impression normale envoie les étiquettes PCL 5
sans téléchargement PDF.

### Commandes sans clavier ni souris

Imprimez la [planche de codes-barres](web/guides/commandes-douchette.pdf) à taille réelle.
Depuis l'écran Stock douchette, scannez `TCMD-MODIFIER`, l'ID du chariot,
puis `TCMD-COMPLET`, `TCMD-INCOMPLET` ou `TCMD-ENCOURS` : le nouveau statut
est enregistré directement. La description existante est conservée.
`TCMD-ANNULER` annule sans modifier. `TCMD-ENTREE` et `TCMD-SORTIE`
permettent de changer de mode sans cliquer.
Après une correction ou une annulation, les scans habituels reprennent dans le mode
Entrée / Sortie choisi. En cas d'échec d'enregistrement, la fenêtre reste ouverte
pour réessayer ou annuler.

Avec une douchette USB, les codes étiquette `TC-` suivis de 12 caractères
hexadécimaux sont validés automatiquement après la lecture, sans touche Entrée.
Le mode Entrée / Sortie choisi reste actif pour les scans suivants.
Après une erreur, le code est sélectionné pour être remplacé par le prochain scan.
La saisie manuelle et la validation par Entrée restent disponibles.

### Tableau de bord TV

Sélectionnez un projet avec les boutons en haut de l'écran. Le tableau affiche
le projet, la version, la coiffe, la référence et la quantité totale actuellement
en stock. Seules les références avec du stock sont affichées ; les quantités d'une
même référence / version / coiffe sont additionnées entre les lignes de production.
Les compteurs de chariots complets, incomplets et en cours sont conservés.

Après 5 secondes sans interaction sur ce tableau de bord, les menus et commandes
sont masqués et le tableau s'agrandit, sans changer de projet, sans pagination et
sans défilement. Les caractères s'adaptent à l'espace disponible. Si beaucoup de
références sont présentes, sélectionnez un projet pour améliorer la lisibilité.
Un mouvement, un clic ou une touche réaffiche les commandes.
Les autres pages (scan, impression, etc.) ne sont pas interrompues par ce délai.
Les données sont actualisées toutes les 30 secondes.

Le bouton « Plein écran » (ou F11) masque aussi l'interface du navigateur :
ce vrai plein écran nécessite une action utilisateur. Le mode TV automatique,
activé par défaut, peut être désactivé dans Administration.

## Arrêt

```powershell
docker compose down
```

Pour supprimer aussi les données locales :

```powershell
docker compose down -v
```
