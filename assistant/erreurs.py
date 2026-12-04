"""Erreurs métier de l'application : chacune a un code de sortie stable de la CLI."""

CODE_USAGE = 2
CODE_REFUS = 3
CODE_EXTERNE = 4


class ErreurUsage(Exception):
    """Mauvais appel (argument manquant, objet introuvable) -> code 2."""


class Refus(Exception):
    """Un garde-fou refuse -> code 3. `refus` peut porter plusieurs refus simultanés."""

    def __init__(self, code, raison, regle=None, refus=None):
        super().__init__(raison)
        self.code, self.raison, self.regle = code, raison, regle
        self.refus = refus or [{"code": code, "raison": raison, "regle": regle}]


class ErreurExterne(Exception):
    """Un système externe (connecteur, pont de contrôle) a échoué -> code 4."""
