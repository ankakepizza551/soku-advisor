"""リプレイ録画の設定と、録画一覧の組み立てのテスト（ゲームは使わない）"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import analyzer
from replay import config
from replay.rep_parser import replay_id
from replay.reports import Recorded, detect_side, plan_reports


class ConfigTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name in ("CONFIG_FILE", "LEGACY_FILE"):
            p = mock.patch.object(config, name, self.dir / name / "c.json")
            p.start()
            self.addCleanup(p.stop)
        self.exe = self.dir / "th123.exe"
        self.exe.touch()

    def cfg(self, **kw):
        return {**config.DEFAULT_CONFIG, "th123_path": str(self.exe), "output_dir": str(self.dir), **kw}

    def rep(self, name, sub="."):
        p = self.dir / sub / name
        p.parent.mkdir(exist_ok=True)
        p.touch()
        return str(p)

    def test_legacy_settings_are_taken_over_with_live_record_on(self):
        config.LEGACY_FILE.parent.mkdir()
        config.LEGACY_FILE.write_text(json.dumps({"th123_path": "x", "crf": 15, "save_live_json": False}))
        cfg = config.load()
        self.assertEqual((cfg["th123_path"], cfg["crf"], cfg["save_live_json"]), ("x", 15, True))

    def test_own_settings_win_over_legacy(self):
        config.LEGACY_FILE.parent.mkdir()
        config.LEGACY_FILE.write_text('{"crf": 15}')
        config.save(self.cfg(crf=18, save_live_json=False))
        cfg = config.load()
        self.assertEqual((cfg["crf"], cfg["save_live_json"]), (18, False))

    def test_broken_file_falls_back_to_default(self):
        config.CONFIG_FILE.parent.mkdir()
        config.CONFIG_FILE.write_text("{")
        self.assertEqual(config.load(), config.DEFAULT_CONFIG)

    def test_output_name(self):
        out = config.output_path(self.cfg(filename_template="a:{stem}"), "C:/x/試合1.rep")
        self.assertEqual(Path(out).name, "a_試合1.mp4")
        for bad in ("{x}", "{", "{0}", "{stem.x}"):
            with self.assertRaises(ValueError):
                config.output_path(self.cfg(filename_template=bad), "a.rep")

    def test_plan_lists_existing_video_and_live_record(self):
        rep = self.rep("a.rep")
        (self.dir / "a.json").touch()
        self.assertEqual(config.plan_outputs(self.cfg(), [rep]), ([(rep, str(self.dir / "a.mp4"))], ["a.json"]))
        self.assertEqual(config.plan_outputs(self.cfg(save_live_json=False), [rep])[1], [])

    def test_plan_rejects_bad_input(self):
        a, b = self.rep("a.rep"), self.rep("a.rep", "sub")
        for cfg, reps in [
            (self.cfg(), []), (self.cfg(th123_path=""), [a]), (self.cfg(output_dir=""), [a]),
            (self.cfg(), [a, b]), (self.cfg(), [str(self.dir / "none.rep")]),
        ]:
            with self.assertRaises(ValueError):
                config.plan_outputs(cfg, reps)

    def test_plan_lists_existing_report_only_when_it_is_overwritten(self):
        rep = self.rep("a.rep")
        (self.dir / "a.html").touch()
        self.assertEqual(config.plan_outputs(self.cfg(), [rep])[1], [])
        self.assertEqual(config.plan_outputs(self.cfg(), [rep], True)[1], ["a.html"])
        self.assertEqual(config.plan_outputs(self.cfg(combine_reports=True), [rep], True)[1], [])


class ReportPlanTest(unittest.TestCase):
    def rec(self, name, side, live=True):
        v = Path(name + ".mp4")
        return Recorded(Path(name + ".rep"), v, v.with_suffix(".json") if live else None, side)

    def test_replay_id_depends_only_on_contents(self):
        with tempfile.TemporaryDirectory() as d:
            files = [Path(d, n) for n in ("a.rep", "b.rep", "c.rep")]
            for f, data in zip(files, (b"x", b"x", b"y")):
                f.write_bytes(data)
            a, b, c = map(replay_id, files)
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_detect_side(self):
        name = "C:/x/2157_Ａbc(iku) vs あいて(yuyuko).rep"
        self.assertEqual(detect_side(name, "aBC "), 1)
        self.assertEqual(detect_side(name, "あいて"), 2)
        for me in ("", "b", "P1"):
            self.assertIsNone(detect_side(name, me))
        self.assertIsNone(detect_side("2157_a(iku) vs a(yuyuko).rep", "a"))

    def test_one_report_per_match_by_default(self):
        jobs, skipped = plan_reports([self.rec("a", 1), self.rec("b", 2, live=False)], False)
        self.assertEqual([(j.out.name, j.side) for j in jobs], [("a.html", 1), ("b.html", 2)])
        self.assertEqual(skipped, [])

    def test_combine_splits_by_side_and_opponent(self):
        x, y = "1200_a(iku) vs x(aya)", "1210_a(iku) vs y(aya)"
        items = [self.rec(x, 1), self.rec("1205_a(aya) vs x(iku)", 1), self.rec(y, 1),
                 self.rec("1220_x(aya) vs a(iku)", 2), self.rec("1230_a(iku) vs x(aya)", 1, live=False)]
        jobs, skipped = plan_reports(items, True)
        self.assertEqual([len(j.items) for j in jobs], [2, 1, 1])
        self.assertEqual(jobs[0].out.name, x + "_まとめ2試合.html")
        self.assertEqual([i.video.stem for i in skipped], ["1230_a(iku) vs x(aya)"])

    def test_names_are_hidden_with_date_in_file_name(self):
        self.assertEqual(analyzer.hide_opponent("20261226_2157_a(iku) vs b(aya)", 1),
                         ("a", "相手", "20261226_2157_a(iku) vs 相手(aya)"))


if __name__ == "__main__":
    unittest.main()
