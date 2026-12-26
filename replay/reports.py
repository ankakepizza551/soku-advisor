"""録画したリプレイを、どのレポートにまとめるかを決める。"""

import unicodedata
from dataclasses import dataclass
from pathlib import Path

from analyzer import parse_matchup


def _key(name: str) -> str:
    # 全角・半角と大文字・小文字の違いは同じ名前とみなす
    return unicodedata.normalize("NFKC", name).strip().casefold()


def detect_side(rep_path: str, player_name: str) -> int | None:
    """ファイル名の「名前(キャラ) vs 名前(キャラ)」から自分の側（1 か 2）を返す。分からなければ None。"""
    me = _key(player_name)
    p1, p2, _, _ = parse_matchup(Path(rep_path).stem)
    hits = [side for side, name in ((1, p1), (2, p2)) if _key(name) == me]
    return hits[0] if me and len(hits) == 1 else None


@dataclass
class Recorded:
    """録画できたリプレイ1本"""
    rep: Path
    video: Path
    live: Path | None       # ライブ記録（取れなかった時は None）
    side: int


@dataclass
class ReportJob:
    """レポート1つ分"""
    items: list[Recorded]
    out: Path

    @property
    def side(self) -> int:
        return self.items[0].side


def plan_reports(items: list[Recorded], combine: bool) -> tuple[list[ReportJob], list[Recorded]]:
    """作るレポートの一覧と、まとめに入れられなかったもの（ライブ記録が無い）を返す。

    combine の時も、自分の側か対戦相手が違う試合は別のレポートにする。
    1つのレポートは視点と相手の名前を1つしか持てず、混ぜると自分と相手が入れ替わってしまうため。
    """
    if not combine or len(items) < 2:
        return [ReportJob([i], i.video.with_suffix(".html")) for i in items], []
    groups: dict[tuple, list[Recorded]] = {}
    for i in items:
        if i.live is not None:
            p1, p2, _, _ = parse_matchup(i.rep.stem)
            groups.setdefault((i.side, _key(p1), _key(p2)), []).append(i)
    jobs = [
        ReportJob(g, g[0].video.with_name(f"{g[0].video.stem}_まとめ{len(g)}試合.html")
                  if len(g) > 1 else g[0].video.with_suffix(".html"))
        for g in groups.values()
    ]
    return jobs, [i for i in items if i.live is None]
