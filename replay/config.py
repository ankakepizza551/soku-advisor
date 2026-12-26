"""リプレイ録画の設定の読み書き。"""

import json
import os
from datetime import datetime
from pathlib import Path

_APPDATA = Path(os.environ.get("APPDATA") or Path.home())
CONFIG_FILE = _APPDATA / "SokuAdvisor" / "replay.json"
# 旧「非想天則 リプレイ録画ツール」の設定。こちらの設定がまだ無い時だけ引き継ぐ
LEGACY_FILE = _APPDATA / "SokuReplayRecorder" / "config.json"

NO_AUDIO = "なし(無音)"
_INVALID_NAME_CHARS = '\\/:*?"<>|'

DEFAULT_CONFIG = {
    "th123_path": "",
    "output_dir": str(Path.home() / "Videos"),
    "framerate": 60,
    "wait_after_launch": 5.0,   # 画面の状態を読めない時に、起動後キーを送るまで待つ秒数
    "key_delay": 0.3,           # キー操作間の待機秒数
    "down_count": 6,            # タイトルからリプレイメニューへの↓回数
    "z_after_select": 4,        # リスト入場+フォルダ入場+ファイル選択+再生
    "crf": 20,                  # 録画品質（低いほど高品質）
    "preset": "veryfast",
    "auto_stop": True,
    "game_audio_only": False,
    "trim_loading": True,       # 動画の冒頭のロード画面をカットする
    "save_live_json": True,     # 解析用のライブ記録（.json）を動画と一緒に保存する
    "filename_template": "{stem}",
    "player_name": "",          # 自分の名前（ファイル名から自分の側を見分ける。解析タブと共通）
    "combine_reports": False,   # 録画した試合を1つのレポートにまとめる
}


def _read(path: Path) -> dict | None:
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return cfg if isinstance(cfg, dict) else None


def load() -> dict:
    cfg = _read(CONFIG_FILE)
    if cfg is None:
        cfg = _read(LEGACY_FILE) or {}
        # 旧ツールでは既定で OFF だった。ここでは解析に使うので、引き継がず ON から始める
        cfg.pop("save_live_json", None)
    return {**DEFAULT_CONFIG, **cfg}


def save(cfg: dict) -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def output_path(cfg: dict, rep_path: str) -> str:
    """.rep に対応する動画の保存先。書式が正しくなければ ValueError。"""
    stem = Path(rep_path).stem
    try:
        name = cfg["filename_template"].format(stem=stem, date=datetime.now().strftime("%Y%m%d"))
    except (KeyError, IndexError, ValueError, AttributeError) as e:
        raise ValueError("ファイル名の書式が正しくありません。使えるのは {stem} と {date} だけです") from e
    name = "".join("_" if c in _INVALID_NAME_CHARS else c for c in name).strip() or stem
    return str(Path(cfg["output_dir"]) / (name + ".mp4"))


def plan_outputs(cfg: dict, rep_files: list[str], with_report: bool = False) -> tuple[list[tuple[str, str]], list[str]]:
    """録画の一覧 [(.rep, 動画)] と、上書きになる既存ファイルの名前。始められない時は ValueError。"""
    if not rep_files:
        raise ValueError(".rep ファイルを追加してください")
    if not Path(cfg["th123_path"]).is_file():
        raise ValueError("th123.exe の場所を指定してください")
    if not cfg["output_dir"] or not Path(cfg["output_dir"]).is_dir():
        raise ValueError("保存先のフォルダが見つかりません")
    missing = [Path(p).name for p in rep_files if not Path(p).is_file()]
    if missing:
        raise ValueError(".rep ファイルが見つかりません: " + "、".join(missing))
    jobs = [(p, output_path(cfg, p)) for p in rep_files]
    if len({out.lower() for _, out in jobs}) < len(jobs):
        raise ValueError("動画のファイル名が重なります。ファイル名に {stem} を入れるか、同じ名前の .rep を外してください")
    existing = []
    for _, out in jobs:
        targets = [Path(out)]
        if cfg.get("save_live_json", True):
            targets.append(Path(out).with_suffix(".json"))
        if with_report and not cfg.get("combine_reports"):
            targets.append(Path(out).with_suffix(".html"))
        existing += [t.name for t in targets if t.exists()]
    return jobs, existing
