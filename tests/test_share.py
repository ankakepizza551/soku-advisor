"""
share.py（Discord などに貼る共有用ファイル）の確認用テスト。

実行:
    python -m unittest discover -s tests -v

クリップの切り出しは ffmpeg と実際の動画が要るので、ここでは選び方と、動画が無い時の扱いだけを見る。
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import share as sh


def data(**kw):
    base = dict(
        self_name="自分", opp_name="相手", self_char="射命丸文", opp_char="八雲紫", viewpoint=1,
        result="ラウンド 1勝2敗", overview=["一番ダメージを取られたのは相手の JA 始動です"],
        issues=[SimpleNamespace(title="飛翔中に食らう", suggestion="飛翔のタイミングを変える")],
        goals=["飛翔を始めるタイミングを変えてみる"],
        # 1ラウンド目で自分が倒れ、2ラウンド目の頭で HP が戻る
        hp=[(0.0, 1.0, 1.0), (10.0, 0.4, 0.9), (20.0, 0.0, 0.9), (21.0, 1.0, 1.0), (40.0, 0.5, 0.2)],
    )
    base.update(kw)
    return sh.ShareData(**base)


def clip(video_sec, damage, video_index=0, move=""):
    return sh.ClipEvent(time_sec=video_sec, video_sec=video_sec, video_index=video_index, damage=damage, move=move)


class PostTextTests(unittest.TestCase):
    def test_has_matchup_sections_and_clip_numbers(self):
        text = sh.post_text(data(), [clip(10, 0.32, move="JA"), clip(30, 0.2)])
        self.assertTrue(text.startswith("**射命丸文 vs 八雲紫**"))
        for part in ("**総評**", "**改善課題**", "→ 飛翔のタイミングを変える", "被弾1（32%・相手のJA）", "被弾2（20%）"):
            self.assertIn(part, text)
        self.assertNotIn("相手の名前", text)

    def test_long_text_fits_discord_limit_and_keeps_header(self):
        long_lines = [f"総評の行 {i} " + "あ" * 80 for i in range(40)]
        text = sh.post_text(data(overview=long_lines), [clip(10, 0.3)])
        self.assertLessEqual(len(text), sh.POST_LIMIT)
        self.assertIn("**射命丸文 vs 八雲紫**", text)
        self.assertIn("**クリップ**", text)      # 短い欄は残る

    def test_no_clips_section_without_clips(self):
        self.assertNotIn("クリップ", sh.post_text(data(), []))


class PickClipsTests(unittest.TestCase):
    def test_biggest_first_and_overlapping_scenes_merged(self):
        events = [clip(10, 0.1), clip(12, 0.3), clip(50, 0.25), clip(51, 0.05, video_index=1), clip(90, 0.2)]
        picked = sh.pick_clips(events, 3)
        # 12秒（30%）と同じ場面の10秒は除き、別の動画の51秒は別の場面として数える
        self.assertEqual([(c.video_sec, c.video_index) for c in picked], [(12, 0), (50, 0), (90, 0)])


class MakeShareTests(unittest.TestCase):
    def test_without_video_makes_text_and_graph_and_copies_rep(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            rep = d / "0123_a(aya) vs b(yukari).rep"
            rep.write_bytes(b"rep")
            res = sh.make_share(data(rep_path=rep), d / "report.html", log=lambda m: None)
            self.assertEqual(res.folder, d / ("report" + sh.SHARE_SUFFIX))
            self.assertEqual((res.folder / "投稿文.txt").read_text(encoding="utf-8"), res.text)
            names = [f.name for f in res.files]
            self.assertIn("HPグラフ.png", names)
            self.assertIn(rep.name, names)
            self.assertTrue(any("動画が無い" in n for n in res.notes))

    def test_graph_is_a_png(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "g.png"
            self.assertTrue(sh.draw_hp_graph(data(viewpoint=2), [clip(10, 0.3)], out))
            self.assertEqual(out.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

    def test_too_little_hp_makes_no_graph(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(sh.draw_hp_graph(data(hp=[(0.0, 1.0, 1.0)]), [], Path(d) / "g.png"))


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg が無い")
class ClipTests(unittest.TestCase):
    def test_clip_is_h264_and_under_limit(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "src.mp4", Path(d) / "out.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x480:rate=60",
                            "-t", "15", "-pix_fmt", "yuv420p", str(src)], check=True)
            self.assertIsNone(sh.make_clip(shutil.which("ffmpeg"), src, 10.0, out))
            probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=codec_name:format=duration", "-of", "csv=p=0", str(out)],
                                   capture_output=True, text=True).stdout
            self.assertIn("h264", probe)
            self.assertLessEqual(out.stat().st_size, sh.CLIP_MAX_BYTES)

    def test_full_video_is_30fps_and_under_limit(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "src.mp4", Path(d) / "full.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x480:rate=60",
                            "-t", "20", "-pix_fmt", "yuv420p", str(src)], check=True)
            self.assertIsNone(sh.make_full_video(shutil.which("ffmpeg"), src, sh.MatchRange(0, 5.0, 15.0), out))
            probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=r_frame_rate:format=duration", "-of", "csv=p=0", str(out)],
                                   capture_output=True, text=True).stdout
            self.assertIn("30/1", probe)
            self.assertLessEqual(out.stat().st_size, sh.CLIP_MAX_BYTES)
            # 2 パスの記録ファイルは残さない
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["full.mp4", "src.mp4"])


class FullVideoTests(unittest.TestCase):
    def test_bitrate_fits_target(self):
        kbps = sh.full_video_kbps(120.0)
        self.assertLessEqual((kbps + sh.FULL_AUDIO_KBPS) * 1000 * 120 / 8, sh.FULL_TARGET_BYTES)

    def test_too_long_match_is_not_made(self):
        # ffmpeg を呼ぶ前に断る
        err = sh.make_full_video("ffmpeg-not-called", Path("v.mp4"), sh.MatchRange(0, 0.0, 600.0), Path("o.mp4"))
        self.assertIn("長い", err)

    def test_match_ranges(self):
        import analyzer as an
        rounds = [an.RoundData(1, 10.0, 50.0), an.RoundData(2, 55.0, 90.0)]
        # 1試合・動画だけ: ラウンドの範囲
        self.assertEqual(an._match_ranges([], rounds, [Path("v.mp4")], lambda s: s),
                         [sh.MatchRange(0, 10.0, 90.0)])
        # 連戦: 試合ごとに割り当てた動画と、1本の動画に全部映っている時
        m1 = SimpleNamespace(start_sec=0.0, end_sec=100.0, match_num=1, video_index=0, to_video=lambda s: s + 5)
        m2 = SimpleNamespace(start_sec=100.0, end_sec=200.0, match_num=2, video_index=1, to_video=lambda s: s - 95)
        self.assertEqual(an._match_ranges([m1, m2], rounds, [Path("a"), Path("b")], None),
                         [sh.MatchRange(0, 5.0, 105.0, 1), sh.MatchRange(1, 5.0, 105.0, 2)])
        m1.video_index = m2.video_index = m1.to_video = m2.to_video = None
        self.assertEqual(an._match_ranges([m1, m2], rounds, [Path("a")], lambda s: s + 1),
                         [sh.MatchRange(0, 1.0, 101.0, 1), sh.MatchRange(0, 101.0, 201.0, 2)])
        # 動画が無い・位置が分からない試合は入れない
        self.assertEqual(an._match_ranges([m1, m2], rounds, [Path("a"), Path("b")], None), [])
        self.assertEqual(an._match_ranges([], rounds, [], None), [])

    def test_share_without_ranges_notes_why(self):
        with tempfile.TemporaryDirectory() as d:
            report = Path(d) / "r.html"
            r = sh.make_share(data(videos=[Path(d) / "v.mp4"]), report, log=lambda m: None, full_video=True)
            self.assertTrue(any("試合全体" in n for n in r.notes))


class TestShareDataFromAnalyzer(unittest.TestCase):
    """analyzer._share_data が、どの解析の仕方でもクリップにできる被弾を拾うか"""

    def share_data(self, events, to_video):
        import analyzer as an
        rounds = [an.RoundData(1, 0.0, 50.0, p1_won=False)]
        return an._share_data(
            1, "自分", "相手", "aya", "yukari", [], rounds, events, [], [], None,
            [Path("v.mp4")], None, to_video,
        )

    def event(self, t, target="p1", video_sec=None):
        import analyzer as an
        return an.DamageEvent(time_sec=t, hp_before=1.0, hp_after=0.8, damage_pct=0.2,
                              prev_inputs=[], target=target, video_sec=video_sec)

    def test_video_only_uses_record_time_as_video_time(self):
        # 動画だけの解析では被弾に video_sec が入らず、記録の時刻がそのまま再生位置
        d = self.share_data([self.event(12.0), self.event(30.0, target="p2")], lambda s: s)
        self.assertEqual([(c.video_sec, c.video_index) for c in d.clips], [(12.0, 0)])

    def test_synced_live_record_keeps_its_video_sec(self):
        d = self.share_data([self.event(12.0, video_sec=20.5)], lambda s: s + 100)
        self.assertEqual([c.video_sec for c in d.clips], [20.5])

    def test_no_clips_without_a_video_position(self):
        # ライブ記録だけ（動画に合わせられない）の時は作らない
        d = self.share_data([self.event(12.0)], None)
        self.assertEqual(d.clips, [])


if __name__ == "__main__":
    unittest.main()
