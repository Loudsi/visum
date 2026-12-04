> 🇬🇧 [English version](../GMAIL_CONNECTOR.md)

# Connecteur Gmail & Google Calendar : activation

Mails d'un compte Google par l'API Gmail **et tous les agendas Google accessibles** (agenda principal + agendas partagés) par l'API Google Calendar v3, bibliothèque standard seule. Mêmes pre-flight, mêmes paroles (`--parole`), mêmes mandats.
Aucun mail ne part seul, et **par défaut rien ne part du tout** : l'application ne crée que des brouillons.

**Jamais vérifié sur un compte Google réel** : tout est prouvé par des tests contre un double de l'API. La première
connexion est la recette.

## 1. Configuration unifiée multi-espaces / multi-comptes

Visum gère désormais **tous vos espaces, comptes et connecteurs dans UNE seule base SQLite (`assistant.db`) et un seul `assistant.ini`**, avec cloisonnement strict du Pre-Flight par espace et détection de conflits croisés entre agendas. Il n'est plus nécessaire de créer une seconde base `gmail.db` séparée.

`~/.config/assistant/assistant.ini` :

```ini
[espace.pro]
nom = Entreprise A
categorie = pro
actif = 1

[espace.perso]
nom = Personnel
categorie = perso
actif = 1

[compte.m365-pro]
espace = pro
provider = m365
identifiant = vous@entreprise-a.test
envoi_mode = direct

[compte.google-perso]
espace = perso
provider = gmail
identifiant = vous@gmail.com
envoi_mode = brouillon
; * = tous les agendas Google non masqués (principal + partagés) ; ou noms/IDs séparés par des virgules
agendas = *

[notification]
mode = notes
```

> **Rétrocompatibilité** : les configurations mono-connecteur (`[connecteur] module = gmail`) ou multi-connecteurs simples (`[connecteurs] actifs = m365, gmail`) restent 100 % prises en charge. Pour mettre en pause tout un espace (ex. pendant des congés), passez `actif = 0` sous `[espace.<slug>]`.

Cibler ou filtrer un espace, un compte ou un outil depuis la CLI :

```bash
visum connexion --compte google-perso
visum collecter --compte google-perso
visum collecter                                  # collecte tous les comptes actifs (isolation d'erreur par compte)
visum agenda lister --jours 14                   # vue unifiée + conflits croisés pro/perso
visum agenda lister --categorie perso --agenda "Famille"
```

*(Toute opération sur un objet existant — `mail fil --message ID`, `mail repondre`, `piece lire`, `agenda modifier` — route automatiquement vers le bon compte/connecteur sans avoir à préciser `--compte` ni `--connecteur`.)*

## 2. Client OAuth chez Google (une fois, par le titulaire)

1. [Google Cloud Console](https://console.cloud.google.com/) : créer un projet.
2. « API et services » → activer **Gmail API** et **Google Calendar API**.
3. Écran de consentement : type **Externe**, ajouter son adresse en utilisateur de test, droits
   `gmail.readonly`, `gmail.compose` et `https://www.googleapis.com/auth/calendar`.
4. « Identifiants » → « ID client OAuth » → type **Application de bureau**.

Ces droits sont « restreints/sensibles » chez Google : pour un usage personnel, l'avertissement « application non validée »
s'accepte. Tant que l'application reste à l'état « Test », Google fait expirer la connexion au bout de 7 jours ; la passer
« En production » l'évite.

> **Mise à jour d'un jeton existant** : si vous étiez déjà connecté avant l'ajout de Google Calendar, la collecte mails continue sans erreur (un simple avertissement signale le scope manquant). Relancez `visum connexion` une fois pour accorder le droit `calendar`.

## 3. Fichiers hors dépôt

`~/.config/assistant/gmail/app.env` (dossier en 700, fichier en 600 ; autre dossier : `ASSISTANT_GMAIL_DIR`) :

```
CLIENT_ID=…
CLIENT_SECRET=…
ENVOI=brouillon
```

Le jeton (`token.json`, 0600) s'écrit à côté. Rien de tout cela ne va dans un dépôt, un ticket ou un journal.

## 4. Connexion

```bash
assistant connexion          # affiche une adresse à ouvrir
assistant connexion --etat   # droits et mode d'envoi, sans réseau
assistant collecte amorcer   # l'existant est enregistré « clos », aucun réveil
assistant collecter          # ensuite : une passe (pas de passe --teams ici)
```

Navigateur sur un autre appareil que le poste : après l'accord, la page `http://127.0.0.1:…` ne s'affiche pas ; copier
son adresse entière et la coller dans le terminal.

Aucune unité systemd n'est livrée pour une seconde instance : copier le service et le timer de collecte (5 min) sous un
autre nom, avec les deux variables ci-dessus.

## 5. Lire et écrire

```bash
assistant mail chercher "from:paul@exemple.test newer_than:7d"   # à la source
assistant mail fil --message ID                                   # tout le fil
assistant preflight ouvrir --action mail --mail-operation repondre --message ID --sujet "…" --engagement non
assistant preflight confirmer PF-N --texte "…"
assistant mail repondre --message ID --texte "…" --preflight PF-N --parole "fil N msg M" --brouillon
```

| Geste | Exige | Effet |
|---|---|---|
| `… --simuler` | rien | montre les refus et les appels, n'écrit rien |
| `… --brouillon` | pre-flight confirmé **et** proposition validée ou parole | brouillon relu et comparé, **non envoyé** ; une seule fois par pre-flight |
| sans `--brouillon`, `ENVOI=brouillon` | — | refus `mode_brouillon` |
| sans `--brouillon`, `ENVOI=direct` | pre-flight confirmé et proposition validée ou parole | brouillon, relecture, envoi ; jamais rejoué |

`ENVOI=direct` ne se pose que sur ordre du titulaire.

### Commandes Google Calendar multi-agendas

```bash
visum agenda lister --jours 14                                   # affiche le nom de l'agenda pour les agendas partagés
visum agenda lister --agenda "Famille"                           # filtrer par nom ou identifiant d'agenda
visum preflight ouvrir --action agenda --operation creer --agenda "Famille" \
  --debut 2026-12-10T10:00 --fin 2026-12-10T11:00 --engagement oui
visum agenda confirmer PF-N --sujet "Dentiste" --agenda "Famille" \
  --debut 2026-12-10T10:00 --fin 2026-12-10T11:00
visum agenda creer --sujet "Dentiste" --agenda "Famille" \
  --debut 2026-12-10T10:00 --fin 2026-12-10T11:00 --preflight PF-N --parole "notes <id>"
```

Toutes les écritures d'agenda (`creer`, `reunion`, `modifier`, `supprimer`, `repondre`) appliquent les mêmes garde-fous `preflight` (SHA-256), mandats/engagements et `--parole` que Microsoft 365. `--agenda` vaut `primary` par défaut.

## 6. Limites

- Mails et Google Calendar seuls : ni Google Chat, ni réactions.
- Pas de rattrapage historique (`collecte historique`).
- Onglets Promotions, Réseaux sociaux, Notifications et Forums : collectés, sans réveil.
- Une boîte `gmail.com` n'a pas de domaine « interne » : tout destinataire est signalé, aucun rattachement par le nom.
- Brouillon de 5 Mo au plus, pièces comprises.
- Seule l'adresse principale du compte est connue : un mail adressé à un alias ne réveille pas.
- Un transfert cite l'original **en texte** et reprend ses pièces jointes, pas ses images affichées dans le corps.
- Une réponse ne cite pas le message d'origine ; changer l'objet la sort du fil.
- Certains messages de refus du cœur disent encore « Outlook » ou « Microsoft 365 ».
