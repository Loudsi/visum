#!/bin/sh
# Copie les unites systemd user dans ~/.config/systemd/user/ et recharge systemd.
# N'ACTIVE ET NE DEMARRE RIEN : l'activation est la bascule, decidee avec l'Assistant personnel
# (apres quoi : systemctl --user enable --now assistant-collecte.timer assistant-teams.timer assistant-sauvegarde.timer).
set -eu
ici=$(dirname "$(readlink -f "$0")")
cible="$HOME/.config/systemd/user"
mkdir -p "$cible"
for u in assistant-collecte.service assistant-collecte.timer assistant-teams.service assistant-teams.timer assistant-sauvegarde.service assistant-sauvegarde.timer; do
    cp "$ici/$u" "$cible/$u"
    echo "copie : $cible/$u"
done
systemctl --user daemon-reload
echo "unites copiees et systemd recharge ; rien n'est active ni demarre."
