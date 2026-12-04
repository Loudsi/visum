"""Pure tests for the `visum` CLI entrypoint, launchers, and PEP 621 packaging."""
import os
import pathlib
import subprocess
import sys
import tomllib
import unittest

import visum
from assistant import cli

RACINE = pathlib.Path(__file__).resolve().parents[1]


class TestVisumPackagingEtCli(unittest.TestCase):
    def test_pyproject_valide_et_zero_dependance(self):
        data = tomllib.loads((RACINE / "pyproject.toml").read_text(encoding="utf-8"))
        proj = data["project"]
        self.assertEqual(proj["name"], "visum")
        self.assertEqual(proj["version"], visum.__version__)
        self.assertEqual(proj["dependencies"], [])
        self.assertEqual(proj["scripts"]["visum"], "visum.cli:main")
        self.assertIn("locales/*.json", data["tool"]["setuptools"]["package-data"]["assistant"])

    def test_parseur_prog_visum(self):
        p = cli.construire_parseur(cli.charger_commandes())
        self.assertEqual(p.prog, "visum")

    def test_module_visum_help(self):
        r = subprocess.run(
            [sys.executable, "-m", "visum", "--help"],
            cwd=RACINE, capture_output=True, text=True, check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("usage: visum", r.stdout)

    @unittest.skipIf(os.name == "nt", "POSIX shell launcher (Windows uses bin/visum.cmd)")
    def test_lanceur_bin_visum_help(self):
        lanceur = RACINE / "bin" / "visum"
        self.assertTrue(lanceur.is_file())
        r = subprocess.run(
            [str(lanceur), "--help"],
            cwd=RACINE, capture_output=True, text=True, check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("usage: visum", r.stdout)

    def test_notice_et_workflows_presents(self):
        self.assertTrue((RACINE / "NOTICE").is_file())
        self.assertTrue((RACINE / ".github" / "workflows" / "ci.yml").is_file())
        self.assertTrue((RACINE / ".github" / "workflows" / "pages.yml").is_file())


if __name__ == "__main__":
    unittest.main()
