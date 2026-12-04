> 🇬🇧 [English version](../../TRIGGERS.md)

# Déclenchement : comment l'agent est réveillé

La collecte est du code planifié (LaunchAgents sur Mac, tâches planifiées sous Windows). Elle lit Microsoft 365,
range tout en base, et ne réveille l'agent que pour quelques motifs :

- `titulaire` : un message du titulaire dans son chat de notes ;
- `message_entrant` : un nouveau message d'autrui (phase d'adoption) ;
- `urgent` : une règle d'urgence posée en base (`visum urgence …`) ;
- `canal_auto` : un message qu'un mandat permet de traiter seul ;
- `sujet_a_cadrer`, `point` (8h, 13h, 17h, s'il y a quelque chose), `sante` (la collecte va mal).

Le réveil ne porte **qu'un numéro et un motif** (« réveil N : motif »), jamais un résumé. L'agent lit tout à la source :
`visum reveil voir N --json`.

Hors créneau (nuit, week-end), seule une lecture du chat de notes a lieu.

Trois façons de réveiller l'agent, réglées dans `assistant.ini`, section `[notification]`.

## Mode `notes` (recommandé pour commencer)

```ini
[notification]
mode = notes

[collecte]
chats_notes = 48:notes
```

- Réveils, cartes de proposition et comptes rendus d'envoi automatique arrivent dans le **chat Teams avec soi-même**,
  marqués « 🤖 Assistant ».
- Le titulaire **répond dans ce chat**. Sa réponse :
  - réveille l'agent (motif `titulaire`) ;
  - **vaut parole** : `--parole "notes <id>"`, vérifiée en base (message du titulaire, sans la marque, postérieur à la carte
    pour décider une proposition).
- Une parole d'un autre canal est refusée (`parole_hors_mode`).
- Limite : l'agent n'est pas lancé par ce mode. Il faut qu'une session de l'agent lise le chat, ou combiner avec le mode
  `commande` ci-dessous, ou le titulaire le sollicite (« fais le point », voir plus bas).

## Mode `commande`

```ini
[notification]
mode = commande
commande_reveil = cursor-agent -p
delai_s = 30

[collecte]
chats_notes = 48:notes
```

- À chaque réveil, le code lance `commande_reveil`, avec la ligne de réveil (« réveil N : motif », 200 caractères au plus)
  en **dernier argument**.
- La commande est découpée comme un shell mais lancée **sans shell** : pas de `|`, `&&`, `$VAR`. Pour plus, pointer vers un
  petit script.
- Exemples :
  - un agent en ligne de commande : `cursor-agent -p`, la CLI de GitHub Copilot, ou un autre agent qui accepte un prompt ;
    le prompt reçu est la ligne de réveil, l'agent lit `AGENTS.md` puis `visum reveil voir N` ;
  - une simple notification du système (Mac : `terminal-notifier -message` ; Windows : un script PowerShell de toast),
    et le titulaire ouvre son agent.
- `delai_s` : durée maximum de la commande ; sa sortie est notée en base (`reveil.notify_detail`).
- Cartes de proposition et comptes rendus partent comme en mode `notes` : `chats_notes` est exigé.

## Agent dans l'éditeur, sans réveil

- Aucun réveil automatique de l'agent : la collecte tourne quand même, tout attend en base.
- Le titulaire ouvre son agent (Cursor, Copilot…) et dit **« fais le point »**.
- L'agent lance `visum accueil --court`, puis `visum a-traiter`, puis lit chaque élément à la source
  (`reveil voir`, `message voir`) avant de proposer quoi que ce soit.
- Compatible avec le mode `notes` : les cartes de proposition restent dans le chat de notes, le titulaire y répond.

## Les garde-fous (tous modes sans pont de contrôle)

La seule écriture que le code fait seul, sans agent, est la notification dans le chat de notes. Elle reste sûre :

- **un seul canal** : le chat de notes du titulaire, lu par lui seul ; aucun autre canal n'est atteignable ;
- **toujours marquée** « 🤖 Assistant » : c'est aussi la garde anti-boucle (la collecte relit ce message comme de
  l'assistant : ni parole, ni réveil) ;
- **même chemin que tout envoi** : pre-flight créé et confirmé par le code, ligne `envoi`, `ecritures.log` ;
- **plafond horaire** : `plafond_heure` (20 par défaut) ; au-delà, la notification est retenue, le réveil reste en base, et
  la notification suivante dit combien ont été retenues ;
- **interrupteur** : `visum auto suspendre` arrête tout (`visum auto etat`, `auto reprendre`).

Couper aussi les réveils `message_entrant` : `visum reveil entrants desactiver --parole "notes <id>"` (parole du titulaire).
