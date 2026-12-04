"""Aucun nom de titulaire en dur ; le nom vient du compte (`/me`)."""
import unittest

from assistant import collecte, i18n, services_accueil


class FauxConnecteur:
    def __init__(self, moi=None, erreur=False):
        self._moi, self._erreur = moi, erreur

    def moi(self):
        if self._erreur:
            raise RuntimeError("pas de jeton")
        return self._moi


class TestTitulaire(unittest.TestCase):
    def test_nom_lu_sur_le_compte(self):
        self.assertEqual(collecte.nom_titulaire(FauxConnecteur({"nom": "  Camille Durand "})), "Camille Durand")

    def test_nom_inconnu(self):
        self.assertIsNone(collecte.nom_titulaire(FauxConnecteur({"nom": ""})))
        self.assertIsNone(collecte.nom_titulaire(FauxConnecteur(None)))
        self.assertIsNone(collecte.nom_titulaire(FauxConnecteur(erreur=True)))

    def test_role_au_nom_du_titulaire(self):
        for lang, attendu in (("en", "personal assistant of Camille Durand"),
                              ("fr", "Assistant personnel de Camille Durand")):
            i18n.configurer(lang)
            texte = " ".join(services_accueil.role("Camille Durand"))
            self.assertIn(attendu, texte)
            texte_autre = " ".join(services_accueil.role("Iris Delacroix"))
            self.assertNotIn("Camille Durand", texte_autre)
            self.assertIn("Iris Delacroix", texte_autre)
        i18n.reinitialiser()

    def test_textes_fixes_generiques(self):
        for texte in services_accueil.PREFLIGHT + list(services_accueil.PHRASE_ENVOI.values()) + \
                list(services_accueil.PHRASE_MARQUE.values()):
            self.assertTrue(texte.strip())
            self.assertNotIn("Camille Durand", texte)


if __name__ == "__main__":
    unittest.main()
