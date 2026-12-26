"""解析結果を Discord などに貼るためのファイルを作る。

作るもの（レポートと同じ場所の「<レポート名>_共有」フォルダ）:
  投稿文.txt       … Discord の 1 メッセージ（2000 文字）に収まる要約。アプリはクリップボードにも入れる
  HPグラフ.png     … 自分と相手の HP の推移。クリップにした被弾の位置に番号
  被弾N_….mp4     … 自分が受けた大きなダメージの場面（動画がある時、ffmpeg がある時だけ）
  試合全体.mp4     … 試合をまるごと（選んだ時だけ。連戦なら 試合N_全体.mp4 を試合ごとに）。
                     30fps に落とし、10MB に収まるよう 2 パスで圧縮する
  .rep            … 解析に使ったリプレイ（指定していれば）。リプレイ保管 Bot にそのまま貼れる

ネットワークには何も送らない。貼るかどうかは本人が決める。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

SHARE_SUFFIX = "_共有"
POST_LIMIT = 2000           # Discord の 1 メッセージの上限（文字）
CLIP_COUNT = 3              # クリップにする被弾の数
CLIP_BEFORE = 3.0           # 被弾の何秒前から切るか
CLIP_LENGTH = 8.0           # クリップの長さ（秒）。始動の前からコンボの終わりまで入るくらい
CLIP_MAX_BYTES = 9_500_000  # Discord の無料の上限 10MB に余裕を持たせる
FULL_FPS = 30               # 試合全体の動画のフレームレート。60fps より 1 コマあたりの画質に余裕がある
FULL_PAD = 2.0              # 試合の前後に足す秒数
FULL_AUDIO_KBPS = 64
FULL_TARGET_BYTES = 9_300_000   # 2 パスの狙い。少し超えることがあるので CLIP_MAX_BYTES より下に置く
FULL_MIN_VIDEO_KBPS = 200   # これを下回るほど長い時は、見られる画質にならないので作らない（約5分）
RESET_JUMP = 0.3            # HP がこれ以上一気に増えたらラウンドの切り替わりとみなす（グラフの線を切る）


@dataclass
class ClipEvent:
    """クリップにする候補の被弾"""
    time_sec: float             # 記録（またはHP）の時刻。グラフの位置に使う
    video_sec: float            # 動画の再生位置
    video_index: int            # 何本目の動画か
    damage: float               # 0〜1
    move: str = ""              # 相手の始動技（分かった時だけ）
    match: Optional[int] = None


@dataclass
class MatchRange:
    """試合全体の動画にする範囲（動画の再生位置）"""
    video_index: int
    start: float
    end: float
    match: Optional[int] = None     # 連戦の何試合目か。1試合だけの時は None


@dataclass
class ShareData:
    self_name: str
    opp_name: str
    self_char: str              # 表示名
    opp_char: str
    viewpoint: int              # 1 = P1（左）視点
    result: str                 # 「3試合 2勝1敗」「ラウンド 2勝1敗」など
    overview: list[str]
    issues: list                # coaching.Issue
    goals: list[str]
    hp: list[tuple[float, float, float]]          # (時刻, P1のHP, P2のHP)。HP は 0〜1
    match_starts: list[float] = field(default_factory=list)  # 2試合目以降の開始時刻（グラフの区切り）
    clips: list[ClipEvent] = field(default_factory=list)
    videos: list[Path] = field(default_factory=list)
    rep_path: Optional[Path] = None
    match_ranges: list[MatchRange] = field(default_factory=list)


@dataclass
class ShareResult:
    folder: Path
    text: str
    files: list[Path]
    notes: list[str]            # クリップを作れなかった理由など


# ────────────────────────────────────────────
# 投稿文
# ────────────────────────────────────────────

def _clock(sec: float) -> str:
    sec = max(0, int(sec))
    return f"{sec // 60}:{sec % 60:02d}"


def _clip_label(i: int, c: ClipEvent) -> str:
    parts = [f"{c.damage * 100:.0f}%"]
    if c.move:
        parts.append(f"相手の{c.move}")
    if c.match is not None:
        parts.append(f"試合{c.match}")
    return f"被弾{i}（{'・'.join(parts)}）"


def post_text(d: ShareData, clips: list[ClipEvent]) -> str:
    """Discord に貼る文。長すぎる時は、後ろの欄から削って POST_LIMIT に収める"""
    head = f"**{d.self_char} vs {d.opp_char}**　{d.result}（{d.self_name}視点）"
    sections: list[list[str]] = []
    if d.overview:
        sections.append(["**総評**"] + [f"- {line}" for line in d.overview])
    if d.issues:
        lines = ["**改善課題**"]
        for n, issue in enumerate(d.issues, 1):
            lines.append(f"{n}. {issue.title}")
            if issue.suggestion:
                lines.append(f"　→ {issue.suggestion}")
        sections.append(lines)
    if d.goals:
        sections.append(["**次の対戦で意識すること**"] + [f"- {g}" for g in d.goals])
    if clips:
        sections.append(["**クリップ**（ダメージの大きい順）"] + [_clip_label(i, c) for i, c in enumerate(clips, 1)])
    sections.append(["-# Soku Advisor で解析"])

    while True:
        text = "\n\n".join([head] + ["\n".join(s) for s in sections])
        if len(text) <= POST_LIMIT or len(sections) <= 1:
            break
        # 一番長い欄の最後の行から削る（見出しは残す）
        longest = max(sections[:-1], key=len, default=None)
        if not longest or len(longest) <= 2:
            sections.pop(-2)
        else:
            longest.pop()
    return text[:POST_LIMIT]


# ────────────────────────────────────────────
# HP グラフ
# ────────────────────────────────────────────

_FONT_CANDIDATES = [
    "C:/Windows/Fonts/meiryo.ttc", "C:/Windows/Fonts/YuGothM.ttc", "C:/Windows/Fonts/msgothic.ttc",
]


def _font(size: int):
    from PIL import ImageFont
    for path in _FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def draw_hp_graph(d: ShareData, clips: list[ClipEvent], out: Path) -> bool:
    """HP の推移を PNG にする。Pillow が無い時や HP が無い時は False"""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return False
    if len(d.hp) < 2:
        return False

    W, H = 1200, 420
    left, right, top, bottom = 70, 24, 56, 48
    pw, ph = W - left - right, H - top - bottom
    bg, grid, ink, quiet = (30, 31, 34), (64, 66, 72), (230, 230, 230), (160, 162, 168)
    self_col, opp_col, mark = (88, 160, 255), (255, 120, 110), (255, 210, 80)

    img = Image.new("RGB", (W, H), bg)
    g = ImageDraw.Draw(img)
    f_title, f_small = _font(20), _font(14)

    t0, t1 = d.hp[0][0], d.hp[-1][0]
    span = max(t1 - t0, 1e-6)
    X = lambda t: left + (t - t0) / span * pw
    Y = lambda v: top + (1 - max(0.0, min(1.0, v))) * ph

    # 目盛り（HP 0/50/100%、時間は 30 秒ごとか 60 秒ごと）
    for v in (0.0, 0.5, 1.0):
        g.line([(left, Y(v)), (left + pw, Y(v))], fill=grid, width=1)
        g.text((left - 10, Y(v)), f"{v * 100:.0f}%", fill=quiet, font=f_small, anchor="rm")
    step = 30 if span <= 300 else 60 if span <= 900 else 120
    t = 0.0
    while t <= span:
        g.line([(X(t0 + t), top + ph), (X(t0 + t), top + ph + 5)], fill=quiet, width=1)
        g.text((X(t0 + t), top + ph + 8), _clock(t), fill=quiet, font=f_small, anchor="mt")
        t += step
    for s in d.match_starts:
        g.line([(X(s), top), (X(s), top + ph)], fill=quiet, width=1)

    # ラウンドが変わって HP が戻るところで線を切る（縦につなぐと被弾に見えるため）
    segments: list[list[tuple]] = [[d.hp[0]]]
    for prev, cur in zip(d.hp, d.hp[1:]):
        if cur[1] - prev[1] > RESET_JUMP or cur[2] - prev[2] > RESET_JUMP:
            g.line([(X(cur[0]), top), (X(cur[0]), top + ph)], fill=grid, width=1)
            segments.append([])
        segments[-1].append(cur)

    # 線。自分を手前に描く
    self_i, opp_i = (1, 2) if d.viewpoint == 1 else (2, 1)
    for idx, col in ((opp_i, opp_col), (self_i, self_col)):
        for seg in segments:
            if len(seg) >= 2:
                g.line([(X(s[0]), Y(s[idx])) for s in seg], fill=col, width=2)

    # クリップにした被弾
    for n, c in enumerate(clips, 1):
        x = X(c.time_sec)
        g.line([(x, top), (x, top + ph)], fill=mark, width=1)
        g.ellipse([x - 11, top - 24, x + 11, top - 2], fill=mark)
        g.text((x, top - 13), str(n), fill=bg, font=f_small, anchor="mm")

    # 見出しと凡例
    g.text((left, 16), f"HPの推移　{d.self_char} vs {d.opp_char}", fill=ink, font=f_title, anchor="lt")
    lx = W - right
    for label, col in ((f"相手（{d.opp_char}）", opp_col), (f"自分（{d.self_char}）", self_col)):
        w = g.textlength(label, font=f_small)
        g.text((lx, 22), label, fill=ink, font=f_small, anchor="rm")
        g.line([(lx - w - 34, 22), (lx - w - 10, 22)], fill=col, width=3)
        lx -= w + 50
    img.save(out)
    return True


# ────────────────────────────────────────────
# クリップ
# ────────────────────────────────────────────

def find_ffmpeg() -> Optional[str]:
    """アプリと同じフォルダ、その中の ffmpeg フォルダ（開発時は ffmpeg_bundle も）、PATH の順に探す"""
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
    for p in (base / "ffmpeg.exe", base / "ffmpeg" / "ffmpeg.exe", base / "ffmpeg_bundle" / "ffmpeg.exe"):
        if p.exists():
            return str(p)
    return shutil.which("ffmpeg")


def pick_clips(events: list[ClipEvent], n: int = CLIP_COUNT) -> list[ClipEvent]:
    """ダメージの大きい順に n 件。場面が重なるもの（同じ動画で CLIP_LENGTH 以内）は1つにまとめる"""
    chosen: list[ClipEvent] = []
    for e in sorted(events, key=lambda e: -e.damage):
        if any(c.video_index == e.video_index and abs(c.video_sec - e.video_sec) < CLIP_LENGTH for c in chosen):
            continue
        chosen.append(e)
        if len(chosen) >= n:
            break
    return chosen


def _run_ffmpeg(ffmpeg: str, video: Path, start: float, out: Path, crf: int) -> bool:
    cmd = [
        ffmpeg, "-y", "-loglevel", "error",
        "-ss", f"{start:.2f}", "-i", str(video), "-t", f"{CLIP_LENGTH:.2f}",
        "-vf", "scale='min(1280,iw)':-2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(out),
    ]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    r = subprocess.run(cmd, capture_output=True, creationflags=flags)
    return r.returncode == 0 and out.exists() and out.stat().st_size > 0


def make_clip(ffmpeg: str, video: Path, video_sec: float, out: Path) -> Optional[str]:
    """クリップを作る。できなければ理由を返す"""
    start = max(0.0, video_sec - CLIP_BEFORE)
    for crf in (24, 30, 36):
        if not _run_ffmpeg(ffmpeg, video, start, out, crf):
            return "ffmpeg で切り出せませんでした"
        if out.stat().st_size <= CLIP_MAX_BYTES:
            return None
    out.unlink(missing_ok=True)
    return "10MB に収まりませんでした"


def full_video_kbps(duration: float) -> int:
    """FULL_TARGET_BYTES に収まる映像のビットレート（kbps）"""
    return int(FULL_TARGET_BYTES * 8 / max(duration, 1.0) / 1000) - FULL_AUDIO_KBPS


def _run_full(ffmpeg: str, video: Path, start: float, duration: float, out: Path, kbps: int) -> bool:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    log = out.with_name(out.stem + "_pass")
    common = [
        "-ss", f"{start:.2f}", "-i", str(video), "-t", f"{duration:.2f}",
        "-vf", "scale='min(1280,iw)':-2", "-r", str(FULL_FPS),
        "-c:v", "libx264", "-preset", "medium", "-b:v", f"{kbps}k", "-pix_fmt", "yuv420p",
        "-passlogfile", str(log),
    ]
    try:
        r1 = subprocess.run([ffmpeg, "-y", "-loglevel", "error", *common, "-pass", "1", "-an", "-f", "null", "-"],
                            capture_output=True, creationflags=flags)
        if r1.returncode != 0:
            return False
        r2 = subprocess.run([ffmpeg, "-y", "-loglevel", "error", *common, "-pass", "2",
                             "-c:a", "aac", "-b:a", f"{FULL_AUDIO_KBPS}k", "-movflags", "+faststart", str(out)],
                            capture_output=True, creationflags=flags)
        return r2.returncode == 0 and out.exists() and out.stat().st_size > 0
    finally:
        for f in out.parent.glob(log.name + "*"):
            f.unlink(missing_ok=True)


def make_full_video(ffmpeg: str, video: Path, r: MatchRange, out: Path) -> Optional[str]:
    """試合全体の動画を作る。できなければ理由を返す"""
    start = max(0.0, r.start - FULL_PAD)
    duration = r.end + FULL_PAD - start
    kbps = full_video_kbps(duration)
    if kbps < FULL_MIN_VIDEO_KBPS:
        return f"試合が長いため（{_clock(duration)}）、10MB に収まる画質では見られないので作っていません"
    for _ in range(2):
        if not _run_full(ffmpeg, video, start, duration, out, kbps):
            return "ffmpeg で作れませんでした"
        if out.stat().st_size <= CLIP_MAX_BYTES:
            return None
        kbps = int(kbps * 0.9)
    out.unlink(missing_ok=True)
    return "10MB に収まりませんでした"


# ────────────────────────────────────────────
# まとめて作る
# ────────────────────────────────────────────

def make_share(d: ShareData, report_path: Path, log: Callable[[str], None] = print,
               full_video: bool = False) -> ShareResult:
    """full_video なら試合全体の動画も作る（1試合 10〜20 秒ほど）"""
    folder = report_path.parent / (report_path.stem + SHARE_SUFFIX)
    folder.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []
    notes: list[str] = []

    clips = pick_clips([c for c in d.clips if c.video_index < len(d.videos)])
    if not d.videos:
        notes.append("動画が無いため、クリップは作っていません")
    elif not d.clips:
        notes.append("動画の再生位置が分かる被弾が無いため、クリップは作っていません")
    made: list[ClipEvent] = []
    if clips:
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            notes.append("ffmpeg が見つからないため、クリップは作っていません"
                         "（ffmpeg.exe を Soku Advisor と同じフォルダに置くと作れます）")
        else:
            for old in folder.glob("被弾*.mp4"):     # 前に作った分は消して作り直す
                old.unlink(missing_ok=True)
            tmp = folder / "_作成中.mp4"
            for n, c in enumerate(clips, 1):
                log(f"  [共有] クリップ {n}/{len(clips)} を作成中…")
                err = make_clip(ffmpeg, d.videos[c.video_index], c.video_sec, tmp)
                if err:
                    notes.append(f"{_clock(c.video_sec)} の被弾: {err}")
                    continue
                # 投稿文の「被弾N」と番号をそろえるため、できたものだけ順に番号を付ける
                out = folder / f"被弾{len(made) + 1}_{_clock(c.video_sec).replace(':', 'm')}s.mp4"
                tmp.replace(out)
                files.append(out)
                made.append(c)
            tmp.unlink(missing_ok=True)

    if full_video:
        files += _make_full_videos(d, folder, log, notes)

    graph = folder / "HPグラフ.png"
    if draw_hp_graph(d, made, graph):
        files.insert(0, graph)
    else:
        notes.append("HPグラフは作れませんでした")

    if d.rep_path and d.rep_path.exists():
        dest = folder / d.rep_path.name
        if dest.resolve() != d.rep_path.resolve():
            shutil.copy2(d.rep_path, dest)
        files.append(dest)

    text = post_text(d, made)
    (folder / "投稿文.txt").write_text(text, encoding="utf-8")
    return ShareResult(folder, text, files, notes)


def _make_full_videos(d: ShareData, folder: Path, log: Callable[[str], None], notes: list[str]) -> list[Path]:
    ranges = [r for r in d.match_ranges if r.video_index < len(d.videos)]
    if not ranges:
        if d.videos:
            notes.append("試合の範囲が動画のどこか分からないため、試合全体の動画は作っていません")
        return []
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        notes.append("ffmpeg が見つからないため、試合全体の動画は作っていません")
        return []
    for old in folder.glob("試合*.mp4"):
        old.unlink(missing_ok=True)
    made: list[Path] = []
    tmp = folder / "_作成中_試合.mp4"
    for n, r in enumerate(ranges, 1):
        log(f"  [共有] 試合全体の動画 {n}/{len(ranges)} を作成中…（少し時間がかかります）")
        name = "試合全体.mp4" if r.match is None else f"試合{r.match}_全体.mp4"
        err = make_full_video(ffmpeg, d.videos[r.video_index], r, tmp)
        if err:
            notes.append(f"{name}: {err}")
            continue
        out = folder / name
        tmp.replace(out)
        made.append(out)
    tmp.unlink(missing_ok=True)
    return made
