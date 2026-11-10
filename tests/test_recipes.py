import tempfile
import unittest
from pathlib import Path
from unittest import mock

from winbridge import recipes
from winbridge.recipes import Recipe


class ShippedRecipes(unittest.TestCase):
    def test_load_and_sane(self):
        rs = recipes.load_recipes()
        self.assertGreaterEqual(len(rs), 15)
        for r in rs:
            self.assertTrue(r.match)
            self.assertIn(r.runner, {"auto", "proton", "wine"})
            self.assertTrue(r.notes, r.match)
            for v in r.winetricks:
                self.assertRegex(v, r"^[a-z0-9_.\-]+$")

    def test_find(self):
        r = recipes.find_recipe("/home/u/Downloads/steamsetup.EXE")
        self.assertIsNotNone(r)
        self.assertIn("corefonts", r.winetricks)
        r = recipes.find_recipe("C:\\Users\\u\\EpicInstaller-15.0.msi.exe")
        self.assertIsNotNone(r)
        self.assertEqual(r.runner, "proton")
        self.assertIsNone(recipes.find_recipe("/tmp/random-thing.exe"))
        self.assertIsNone(recipes.find_recipe(""))

    def test_office_has_vendor_verbs(self):
        r = recipes.find_recipe("/x/winword.exe")
        self.assertIn("msxml6", r.winetricks)


class Custom(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.dir = Path(self.td.name)
        p = mock.patch.object(recipes, "RECIPES_DIR", self.dir)
        p.start()
        self.addCleanup(p.stop)

    def test_formats_and_validation(self):
        (self.dir / "a.toml").write_text(
            'match = "a*.exe"\nwinetricks = ["corefonts", "bad verb; rm", "vcrun2022"]\n'
            'runner = "nonsense"\n[env]\nFOO = "1"\n[overrides]\ndxgi = "n,b"\n')
        (self.dir / "b.toml").write_text('[[recipe]]\nmatch = "b.exe"\n[[recipe]]\nmatch = "bb.exe"\nrunner="wine"\n')
        (self.dir / "c.toml").write_text("this is [not toml")
        (self.dir / "d.toml").write_text('[[recipe]]\nnotes = "no match"\n')
        rs = recipes.load_recipes()
        self.assertEqual([r.match for r in rs], ["a*.exe", "b.exe", "bb.exe"])
        a = rs[0]
        self.assertEqual(a.winetricks, ["corefonts", "vcrun2022"])
        self.assertEqual(a.runner, "auto")
        self.assertEqual(a.env, {"FOO": "1"})
        self.assertEqual(a.overrides, {"dxgi": "n,b"})
        self.assertEqual(recipes.recipe_env(a), {"FOO": "1", "WINEDLLOVERRIDES": "dxgi=n,b"})

    def test_specificity(self):
        (self.dir / "x.toml").write_text(
            '[[recipe]]\nmatch = "*.exe"\nnotes="any"\n[[recipe]]\nmatch = "app*.exe"\nnotes="glob"\n'
            '[[recipe]]\nmatch = "app1.exe"\nnotes="exact"\n')
        self.assertEqual(recipes.find_recipe("APP1.exe").notes, "exact")
        self.assertEqual(recipes.find_recipe("app2.exe").notes, "glob")
        self.assertEqual(recipes.find_recipe("zzz.exe").notes, "any")

    def test_missing_dir(self):
        with mock.patch.object(recipes, "RECIPES_DIR", self.dir / "nope"):
            self.assertEqual(recipes.load_recipes(), [])


class Apply(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.prefix = Path(self.td.name)

    def test_calls_per_verb_and_never_raises(self):
        r = Recipe("x.exe", ["a", "boom", "b", "c"])
        calls = []

        def run(prefix, verbs):
            calls.append((prefix, verbs))
            if verbs == ["boom"]:
                raise RuntimeError("fail")
            if verbs == ["c"]:
                return 1
            return 0

        recipes.apply_recipe(r, self.prefix, run)
        self.assertEqual([c[1] for c in calls], [["a"], ["boom"], ["b"], ["c"]])
        self.assertEqual(calls[0][0], self.prefix)
        # successful verbs recorded, failed retried next time
        calls.clear()
        recipes.apply_recipe(r, self.prefix, run)
        self.assertEqual([c[1] for c in calls], [["boom"], ["c"]])

    def test_no_verbs(self):
        run = mock.Mock()
        recipes.apply_recipe(Recipe("x"), self.prefix, run)
        run.assert_not_called()

    def test_missing_prefix_no_marker(self):
        pfx = self.prefix / "absent"
        recipes.apply_recipe(Recipe("x", ["a"]), pfx, lambda p, v: 0)
        self.assertFalse(pfx.exists())


if __name__ == "__main__":
    unittest.main()
