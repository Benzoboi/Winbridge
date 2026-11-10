"""Tests for runtime update/prune helpers and winbridge.updater. All network is mocked."""
from __future__ import annotations

import hashlib
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from winbridge import models, paths, runtime, updater
from winbridge.models import App

from test_runtime import TmpPaths, fake_urlopen, make_tar

UMU_ASSET = "umu-launcher-{tag}-zipapp.tar"


class UpdBase(TmpPaths):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(paths, "CONFIG_HOME", self.root / "config")
        p.start()
        self.addCleanup(p.stop)

    def make_umu(self, tag: str | None, body: str = "old") -> Path:
        d = paths.RUNTIMES_DIR / "umu"
        d.mkdir(parents=True)
        run = d / "umu-run"
        run.write_text(body)
        run.chmod(0o755)
        if tag:
            (d / runtime.UMU_VERSION_FILE).write_text(json.dumps({"tag": tag}))
        return run

    def umu_table(self, tag: str, digest_ok: bool = True) -> dict:
        tar = make_tar([("umu", "dir", None), ("umu/umu-run", "file", "new")], gz=False)
        name = UMU_ASSET.format(tag=tag)
        url = f"https://example.invalid/{name}"
        digest = "sha256:" + (hashlib.sha256(tar).hexdigest() if digest_ok else "0" * 64)
        rel = {"tag_name": tag, "assets": [{"name": name, "browser_download_url": url,
                                             "size": len(tar), "digest": digest}]}
        return {runtime.UMU_RELEASES_URL: json.dumps(rel).encode(), url: tar}

    def urlopen(self, table):
        return mock.patch.object(runtime.urllib.request, "urlopen", side_effect=fake_urlopen(table))

    def proton(self, name: str, base: Path | None = None) -> Path:
        d = (base or paths.RUNTIMES_DIR / "proton-ge") / name
        d.mkdir(parents=True)
        (d / "proton").write_text("")
        return d


class TestUpdateUmu(UpdBase):
    def test_updates_and_keeps_previous(self):
        self.make_umu("1.0.0")
        with self.which({}), self.urlopen(self.umu_table("1.1.0")):
            self.assertEqual(runtime.update_umu_status(lambda m: None), ("updated", "1.1.0"))
        self.assertEqual((paths.RUNTIMES_DIR / "umu" / "umu-run").read_text(), "new")
        self.assertEqual(runtime.installed_umu_tag(), "1.1.0")
        self.assertEqual((paths.RUNTIMES_DIR / "umu.previous" / "umu-run").read_text(), "old")
        self.assertEqual(sorted(p.name for p in paths.RUNTIMES_DIR.iterdir()), ["umu", "umu.previous"])

    def test_second_update_replaces_previous(self):
        self.make_umu("1.0.0")
        with self.which({}):
            with self.urlopen(self.umu_table("1.1.0")):
                runtime.update_umu(lambda m: None)
            with self.urlopen(self.umu_table("1.2.0")):
                self.assertTrue(runtime.update_umu(lambda m: None))
        prev = json.loads((paths.RUNTIMES_DIR / "umu.previous" / runtime.UMU_VERSION_FILE).read_text())
        self.assertEqual(prev["tag"], "1.1.0")

    def test_same_tag_no_download(self):
        self.make_umu("1.1.0")
        calls: list[str] = []
        table = self.umu_table("1.1.0")
        with self.which({}), mock.patch.object(
                runtime.urllib.request, "urlopen", side_effect=fake_urlopen(table, calls)):
            self.assertEqual(runtime.update_umu_status(lambda m: None), ("current", "1.1.0"))
        self.assertEqual(calls, [runtime.UMU_RELEASES_URL])
        self.assertFalse((paths.RUNTIMES_DIR / "umu.previous").exists())

    def test_bad_checksum_keeps_old(self):
        self.make_umu("1.0.0")
        with self.which({}), self.urlopen(self.umu_table("1.1.0", digest_ok=False)):
            state, _ = runtime.update_umu_status(lambda m: None)
        self.assertEqual(state, "failed")
        self.assertEqual((paths.RUNTIMES_DIR / "umu" / "umu-run").read_text(), "old")
        self.assertEqual(runtime.installed_umu_tag(), "1.0.0")
        self.assertFalse((paths.RUNTIMES_DIR / "umu.previous").exists())
        self.assertEqual([p.name for p in paths.RUNTIMES_DIR.iterdir()], ["umu"])  # no staging left

    def test_network_error_keeps_old(self):
        self.make_umu("1.0.0")
        with self.which({}), self.urlopen({}):
            state, _ = runtime.update_umu_status(lambda m: None)
        self.assertEqual(state, "failed")
        self.assertEqual((paths.RUNTIMES_DIR / "umu" / "umu-run").read_text(), "old")

    def test_system_umu_never_touched(self):
        with self.which({"umu-run": "/usr/bin/umu-run"}), mock.patch.object(
                runtime.urllib.request, "urlopen") as uo:
            self.assertEqual(runtime.update_umu_status(lambda m: None)[0], "skipped")
            self.assertFalse(runtime.umu_managed())
        uo.assert_not_called()

    def test_not_installed_skipped(self):
        with self.which({}), mock.patch.object(runtime.urllib.request, "urlopen") as uo:
            self.assertEqual(runtime.update_umu_status(lambda m: None)[0], "skipped")
        uo.assert_not_called()

    def test_fresh_install_records_tag(self):
        with self.which({}), self.urlopen(self.umu_table("1.4.4")):
            runtime.ensure_umu(lambda m: None)
        self.assertEqual(runtime.installed_umu_tag(), "1.4.4")

    def test_untagged_install_is_updated(self):
        self.make_umu(None)
        with self.which({}), self.urlopen(self.umu_table("1.1.0")):
            self.assertTrue(runtime.update_umu(lambda m: None))

    def test_rollback(self):
        self.make_umu("1.0.0")
        with self.which({}), self.urlopen(self.umu_table("1.1.0")):
            runtime.update_umu(lambda m: None)
        self.assertTrue(runtime.rollback_umu())
        self.assertEqual(runtime.installed_umu_tag(), "1.0.0")
        self.assertEqual(runtime.installed_umu_tag(), "1.0.0")
        self.assertEqual((paths.RUNTIMES_DIR / "umu.previous" / "umu-run").read_text(), "new")
        self.assertTrue(runtime.rollback_umu())  # and back
        self.assertEqual(runtime.installed_umu_tag(), "1.1.0")

    def test_rollback_without_previous(self):
        self.make_umu("1.0.0")
        self.assertFalse(runtime.rollback_umu())


class TestPruneProton(UpdBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(runtime, "_proton_proc_blobs", return_value=iter(()))
        self.procs = p.start()
        self.addCleanup(p.stop)

    def names(self):
        return sorted(p.name for p in (paths.RUNTIMES_DIR / "proton-ge").iterdir())

    def test_keeps_newest_two(self):
        for n in ("GE-Proton9-1", "GE-Proton9-10", "GE-Proton9-2", "GE-Proton10-1"):
            self.proton(n)
        removed = runtime.prune_old_proton(keep=2)
        self.assertEqual(sorted(removed), ["GE-Proton9-1", "GE-Proton9-2"])
        self.assertEqual(self.names(), ["GE-Proton10-1", "GE-Proton9-10"])

    def test_nothing_to_do(self):
        self.proton("GE-Proton9-1")
        self.assertEqual(runtime.prune_old_proton(keep=2), [])

    def test_keep_zero_still_keeps_newest(self):
        self.proton("GE-Proton9-1")
        self.proton("GE-Proton9-2")
        runtime.prune_old_proton(keep=0)
        self.assertEqual(self.names(), ["GE-Proton9-2"])

    def test_keeps_version_used_by_app(self):
        for n in ("GE-Proton8-1", "GE-Proton9-1", "GE-Proton9-2", "GE-Proton9-3"):
            self.proton(n)
        prefix = paths.PREFIXES_DIR / "game"
        prefix.mkdir(parents=True)
        (prefix / "version").write_text("1700000000 GE-Proton8-1\n")
        models.add_app(App(id="game", name="Game", exe="/x/g.exe", prefix=str(prefix)))
        removed = runtime.prune_old_proton(keep=2)
        self.assertEqual(removed, ["GE-Proton9-1"])
        self.assertIn("GE-Proton8-1", self.names())

    def test_keeps_running_version(self):
        for n in ("GE-Proton9-1", "GE-Proton9-2", "GE-Proton9-3"):
            self.proton(n)
        running = str(paths.RUNTIMES_DIR / "proton-ge" / "GE-Proton9-1").encode()
        self.procs.return_value = iter([b"PROTONPATH=" + running + b"\0X=1"])
        self.assertEqual(runtime.prune_old_proton(keep=2), [])

    def test_never_touches_steam_dirs(self):
        steam = paths.HOME / ".steam" / "root" / "compatibilitytools.d"
        for n in ("GE-Proton7-1", "GE-Proton7-2", "GE-Proton7-3"):
            self.proton(n, steam)
        for n in ("GE-Proton9-1", "GE-Proton9-2", "GE-Proton9-3"):
            self.proton(n)
        runtime.prune_old_proton(keep=1)
        self.assertEqual(sorted(p.name for p in steam.iterdir()),
                         ["GE-Proton7-1", "GE-Proton7-2", "GE-Proton7-3"])
        self.assertEqual(self.names(), ["GE-Proton9-3"])

    def test_symlink_not_followed(self):
        self.proton("GE-Proton9-2")
        self.proton("GE-Proton9-3")
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "proton").write_text("")
        (paths.RUNTIMES_DIR / "proton-ge" / "GE-Proton9-1").symlink_to(outside)
        runtime.prune_old_proton(keep=1)
        self.assertTrue((outside / "proton").is_file())


class TestUpdateProton(UpdBase):
    def table(self, tag: str):
        name = f"{tag}-x86_64.tar.gz"
        top = f"{tag}-x86_64"
        tar = make_tar([(top, "dir", None), (f"{top}/proton", "file", "#!/bin/sh\n")])
        url, sum_url = f"https://example.invalid/{name}", f"https://example.invalid/{tag}.sha512sum"
        rel = {"tag_name": tag, "assets": [
            {"name": name, "browser_download_url": url, "size": len(tar)},
            {"name": f"{tag}-x86_64.sha512sum", "browser_download_url": sum_url, "size": 10}]}
        sha = hashlib.sha512(tar).hexdigest()
        return {runtime.PROTON_RELEASES_URL: json.dumps(rel).encode(), url: tar,
                sum_url: f"{sha}  {name}\n".encode()}

    def test_new_build_installed_beside_old(self):
        old = self.proton("GE-Proton9-1")
        with self.urlopen(self.table("GE-Proton9-2")), mock.patch.object(runtime, "_machine", return_value="x86_64"):
            self.assertEqual(runtime.update_proton_status(lambda m: None), ("updated", "GE-Proton9-2"))
        self.assertTrue((old / "proton").is_file())

    def test_current(self):
        self.proton("GE-Proton9-2")
        with self.urlopen(self.table("GE-Proton9-2")):
            self.assertEqual(runtime.update_proton_status(lambda m: None), ("current", "GE-Proton9-2"))

    def test_failure(self):
        self.proton("GE-Proton9-2")
        with self.urlopen({}):
            self.assertEqual(runtime.update_proton_status(lambda m: None)[0], "failed")


class TestUpdater(UpdBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(runtime, "_proton_proc_blobs", return_value=iter(()))
        p.start()
        self.addCleanup(p.stop)

    def test_settings_defaults_and_roundtrip(self):
        self.assertTrue(updater.auto_update_enabled())
        self.assertEqual(updater.last_check(), 0)
        self.assertTrue(updater.set_auto_update(False))
        self.assertFalse(updater.auto_update_enabled())
        self.assertTrue((paths.CONFIG_HOME / "winbridge" / "settings.json").is_file())

    def test_corrupt_settings_fall_back(self):
        f = updater.settings_file()
        f.parent.mkdir(parents=True)
        f.write_text('{"auto_update": "yes", "last_check": "x"')
        self.assertTrue(updater.auto_update_enabled())
        f.write_text('{"auto_update": "yes", "last_check": "x"}')
        s = updater.load_settings()
        self.assertTrue(s["auto_update"])
        self.assertEqual(s["last_check"], 0)

    def test_due_rules(self):
        now = 1_000_000_000.0
        self.assertTrue(updater.is_due(now))
        s = updater.load_settings()
        s["last_check"] = now - 3600
        updater.save_settings(s)
        self.assertFalse(updater.is_due(now))
        self.assertTrue(updater.is_due(now + updater.CHECK_INTERVAL))
        updater.set_auto_update(False)
        self.assertFalse(updater.is_due(now + 10 * updater.CHECK_INTERVAL))

    def test_auto_skips_when_disabled_or_not_due_or_offline(self):
        with mock.patch.object(updater, "check_now") as cn, mock.patch.object(updater, "online", return_value=True):
            updater.set_auto_update(False)
            self.assertIsNone(updater.maybe_auto_update())
            updater.set_auto_update(True)
            with mock.patch.object(updater, "online", return_value=False):
                self.assertIsNone(updater.maybe_auto_update())
            cn.assert_not_called()
            self.assertEqual(updater.last_check(), 0)  # offline: try again next start

    def test_auto_runs_once_per_week(self):
        res = updater.UpdateResult([updater.ComponentResult("umu", "current")])
        with mock.patch.object(updater, "check_now", return_value=res) as cn, \
                mock.patch.object(updater, "online", return_value=True):
            now = 2_000_000_000.0
            self.assertIs(updater.maybe_auto_update(now=now), res)
            self.assertIsNone(updater.maybe_auto_update(now=now + 86400))
            self.assertIs(updater.maybe_auto_update(now=now + updater.CHECK_INTERVAL + 1), res)
        self.assertEqual(cn.call_count, 2)

    def test_auto_failure_retries_after_an_hour_not_a_week(self):
        bad = updater.UpdateResult([updater.ComponentResult("umu", "failed", detail="x")])
        with mock.patch.object(updater, "check_now", return_value=bad) as cn, \
                mock.patch.object(updater, "online", return_value=True):
            now = 2_000_000_000.0
            updater.maybe_auto_update(now=now)
            self.assertIsNone(updater.maybe_auto_update(now=now + 60))
            updater.maybe_auto_update(now=now + updater.RETRY_INTERVAL + 1)
        self.assertEqual(cn.call_count, 2)
        self.assertEqual(updater.last_check(), 0)

    def test_auto_never_raises(self):
        with mock.patch.object(updater, "online", side_effect=RuntimeError("boom")):
            self.assertIsNone(updater.maybe_auto_update())

    def test_check_only_reports_without_downloading(self):
        self.make_umu("1.0.0")
        self.proton("GE-Proton9-1")
        table = self.umu_table("1.1.0")
        table[runtime.PROTON_RELEASES_URL] = json.dumps({"tag_name": "GE-Proton9-1", "assets": []}).encode()
        calls: list[str] = []
        with self.which({}), mock.patch.object(
                runtime.urllib.request, "urlopen", side_effect=fake_urlopen(table, calls)):
            res = updater.check_now(apply=False)
        by = {c.name: c for c in res.components}
        self.assertEqual((by["umu"].status, by["umu"].old, by["umu"].new), ("available", "1.0.0", "1.1.0"))
        self.assertEqual(by["proton"].status, "current")
        self.assertEqual(sorted(calls), sorted([runtime.UMU_RELEASES_URL, runtime.PROTON_RELEASES_URL]))
        self.assertEqual((paths.RUNTIMES_DIR / "umu" / "umu-run").read_text(), "old")
        self.assertTrue(res.available and not res.failed)

    def test_check_now_applies_and_prunes(self):
        self.make_umu("1.0.0")
        for n in ("GE-Proton9-1", "GE-Proton9-2"):
            self.proton(n)
        table = self.umu_table("1.1.0")
        ptab = TestUpdateProton.table(self, "GE-Proton9-3")
        table.update(ptab)
        with self.which({}), self.urlopen(table), mock.patch.object(runtime, "_machine", return_value="x86_64"):
            res = updater.check_now()
        self.assertEqual({c.name: c.status for c in res.components}, {"umu": "updated", "proton": "updated"})
        self.assertEqual(res.pruned, ["GE-Proton9-1"])
        self.assertTrue(res.ok)

    def test_failure_reported_per_component(self):
        self.make_umu("1.0.0")
        self.proton("GE-Proton9-1")
        with self.which({}), self.urlopen({}), mock.patch.object(updater, "online", return_value=False):
            res = updater.check_now()
        self.assertEqual([c.status for c in res.components], ["failed", "failed"])
        self.assertTrue(res.offline)
        self.assertFalse(res.ok)

    def test_nothing_installed_skipped(self):
        with self.which({}), mock.patch.object(runtime.urllib.request, "urlopen") as uo:
            res = updater.check_now()
        self.assertEqual([c.status for c in res.components], ["skipped", "skipped"])
        uo.assert_not_called()

    def test_components_filter(self):
        self.make_umu("1.0.0")
        self.proton("GE-Proton9-1")
        with self.which({}), self.urlopen(self.umu_table("1.0.0")):
            res = updater.check_now(components=("umu",))
        self.assertEqual([c.name for c in res.components], ["umu"])

    def test_cli(self):
        self.make_umu("1.0.0")
        out = io.StringIO()
        with self.which({}), self.urlopen(self.umu_table("1.1.0")), mock.patch.object(
                runtime, "latest_proton", return_value=None):
            rc = updater.run_cli(check_only=True, out=out)
        self.assertEqual(rc, 0)
        self.assertIn("update available (1.0.0 -> 1.1.0)", out.getvalue())
        self.assertEqual(updater.last_check(), 0)

    def test_cli_subcommand_parses(self):
        from winbridge import cli
        args = cli.build_parser().parse_args(["update", "--check"])
        self.assertTrue(args.check)
        self.assertIs(args.fn, cli._cmd_update)


if __name__ == "__main__":
    unittest.main()
