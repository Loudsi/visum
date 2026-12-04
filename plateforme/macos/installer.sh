#!/bin/sh
# macOS : copie les agents launchd de l'assistant dans ~/Library/LaunchAgents, en y posant le chemin de
# Python 3.12+ et celui du depot. N'EN CHARGE AUCUN (meme regle que systemd/installer.sh) : l'activation est la bascule,
# decidee avec le titulaire. Apres quoi, pour chacun :
#     launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.assistant.collecte.plist
#     (puis local.assistant.teams.plist et local.assistant.sauvegarde.plist)
# Arreter : launchctl bootout gui/$(id -u)/local.assistant.collecte (idem teams, sauvegarde).
# Python : ASSISTANT_PYTHON=/chemin/python3.12 sh installer.sh pour imposer un interprete ; sinon python3.12, python3.13,
# puis python3, le premier en version 3.12 ou plus (le python3 d'Apple, en 3.9, est refuse).
set -eu
ici=$(cd "$(dirname "$0")" && pwd -P)
racine=$(cd "$ici/../.." && pwd -P)

python=${ASSISTANT_PYTHON:-}
if [ -z "$python" ]; then
    for candidat in python3.12 python3.13 python3.14 python3; do
        chemin=$(command -v "$candidat" 2>/dev/null) || continue
        if "$chemin" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
            python=$chemin
            break
        fi
    done
fi
if [ -z "$python" ] || ! "$python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
    echo "Python 3.12 ou plus introuvable : l'installer (python.org ou Homebrew), ou donner ASSISTANT_PYTHON=/chemin/python3.12" >&2
    exit 1
fi

etat="$HOME/.local/state/assistant"
journaux="$etat/journaux"
for chemin in "$racine" "$python" "$journaux"; do
    case "$chemin" in
        *'&'*|*'<'*|*'>'*|*'|'*) echo "chemin non pris en charge (caractere & < > ou |) : $chemin" >&2; exit 1 ;;
    esac
done

# dossiers de configuration et d'etat, reserves au titulaire (comme sous Linux)
mkdir -p "$HOME/.config/assistant" "$HOME/.config/m365" "$journaux" "$HOME/.local/state/m365"
chmod 700 "$HOME/.config/assistant" "$HOME/.config/m365" "$etat" "$journaux" "$HOME/.local/state/m365"

cible="$HOME/Library/LaunchAgents"
mkdir -p "$cible"
for nom in collecte teams sauvegarde; do
    f="local.assistant.$nom.plist"
    sed -e "s|@PYTHON@|$python|g" -e "s|@RACINE@|$racine|g" -e "s|@JOURNAUX@|$journaux|g" "$ici/$f" > "$cible/$f"
    chmod 644 "$cible/$f"
    if command -v plutil >/dev/null 2>&1; then
        plutil -lint -s "$cible/$f"
    fi
    echo "copie : $cible/$f"
done
echo "python : $python"
echo "agents copies ; rien n'est charge ni demarre (launchctl bootstrap gui/\$(id -u) <plist> pour activer)."
