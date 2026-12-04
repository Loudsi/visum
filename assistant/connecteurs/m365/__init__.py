"""Connecteur Microsoft 365 (Graph) : voir `connecteur.py` pour le contrat, `analyse.py` pour les analyseurs purs."""
from .connecteur import (collecter, droits, envoyer_chat, envoyer_mail_titulaire, lire_chat, lire_mail,  # noqa: F401
                         lister_pieces, membres_chat, telecharger_piece, telecharger_piece_detail)
