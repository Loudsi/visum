"""Vérification du schéma SQLite (fonctionne autant avec les migrations complètes qu'avec le schéma initial public)."""
import sqlite3
import unittest

from assistant.noyau import depot, schema


class TestSchemaInitial(unittest.TestCase):
    def test_migrations_continues_et_integrite(self):
        cles = sorted(schema.MIGRATIONS)
        self.assertEqual(cles, list(range(1, max(cles) + 1)))
        con = sqlite3.connect(":memory:", isolation_level=None)
        con.row_factory = sqlite3.Row
        try:
            depot.migrer(con)
            self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            for attendue in (
                "personne", "identite", "canal", "message", "piece", "evenement",
                "preflight", "envoi", "proposition", "mandat", "decision", "lecon",
                "dossier", "sujet", "lien", "parole", "reglage", "historique",
                "message_reaction", "embedding", "signal_apprentissage",
            ):
                self.assertIn(attendue, tables)
            # Vérifie que la table sujet porte bien la colonne projet (publique ou compat)
            cols_sujet = {r[1] for r in con.execute("PRAGMA table_info(sujet)").fetchall()}
            self.assertTrue("projet_tracker" in cols_sujet or any(c.startswith("projet_") for c in cols_sujet))
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
