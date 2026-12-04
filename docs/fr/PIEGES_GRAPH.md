> 🇬🇧 [English version](../../GRAPH_GOTCHAS.md)

# Pièges de Microsoft Graph et du tenant

Constatés à l'usage. Le code les contourne déjà : ce fichier sert à **ne pas les redécouvrir**, et à lire un
avertissement de `visum etat` sans s'inquiéter à tort. Source : la docstring de
`assistant/connecteurs/m365/connecteur.py`.

## Chats Teams

- **`lastUpdatedDateTime` des chats est faux** (un chat actif peut afficher une date vieille de plusieurs mois).
  On lit `lastMessagePreview` via `$expand=lastMessagePreview,members&$top=50`, liste paginée (30 pages au plus).
- **Un `$select` combiné sur `/me/chats` casse** (BadRequest) : URL minimale, sans `$select`.
- **L'aperçu ne garde que le dernier message** d'un chat : s'il est du titulaire, il masque celui d'autrui juste avant.
  Dès qu'un chat a bougé, on relit tous ses messages postérieurs au curseur.
- **Certains chats répondent 403** : ignorés, comptés en avertissement, la collecte continue.
- Sur certains chats, le `$select` des messages répond 400 ou 500 : repli sur un appel nu.
- **Lien « page suivante » fantôme du chat de notes** : Graph rend un `@odata.nextLink` alors que la page est incomplète,
  et cette page suivante répond **500**. Corrigé : une page plus courte que `$top` est la dernière ; un 5xx sur une page
  suivante clôt la lecture sur ce qui est lu (avertissement). Un chat illisible plusieurs passes de suite lève une alerte `sante`.
- **Le chat de notes n'est pas un chat ordinaire** : `/members` y répond 400 ; il est collecté à part, par son
  identifiant `48:notes`.
- Pièces jointes de chat : ce sont des liens de partage ; un fichier non partagé avec le titulaire répond 403/404, dit tel quel.

## Canaux d'équipe et réunions

- **Canaux d'équipe Teams : 403** sur ce type de tenant. Non couverts ; limite signalée une fois en avertissement.
- **Transcriptions de réunion : désactivées par le tenant** (403). Non utilisées.

## Qui a écrit

- **Graph signe du nom du titulaire même un message posté par l'agent** avec son jeton.
  L'application ne reconnaît que ses propres envois (id gardé en base), la marque « 🤖 Assistant », et en présumé les
  écritures de `ecritures.log`. Toujours lire `emetteur`, jamais le nom affiché.

## Mails et agenda

- Mails : `/me/messages` (tous dossiers), pas `/mailFolders/inbox` : certaines notifications vivent hors de la boîte de réception.
- Agenda demandé avec `Prefer: outlook.timezone="UTC"` : Graph rend des heures **sans fuseau** mais en UTC.
- Une réponse à une invitation donnée dans Outlook n'est vue qu'à la collecte suivante.

## Débit

- Sur un **429** (trop de requêtes), la collecte recule seule ; ne pas relancer à la main en boucle.
- Une écriture (POST, PATCH, DELETE) n'est **jamais rejouée** après un résultat incertain : vérifier dans Teams ou Outlook,
  puis `visum envoi resoudre`.

## Droits et consentement

- **Le tenant interdit le consentement utilisateur** : un droit manquant ou un utilisateur non autorisé se règle par
  l'administrateur Entra (consentement administrateur), jamais par un contournement.
- Une erreur `AADSTS…` à la connexion : la noter **mot pour mot** et la porter à l'administrateur.
- Les droits réels se lisent dans le jeton (`visum connexion --etat`, `visum etat`), pas par des essais d'API.
