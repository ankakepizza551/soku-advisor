"""複数の動画ファイルを1本に結合するウィンドウ。"""

import os
import re
import subprocess
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from theme import BG, listbox_style

from .recorder import encoder_args, find_ffmpeg, get_best_encoder

_CREATE_NO_WINDOW = 0x08000000


def probe(ffmpeg: str, path: str) -> dict | None:
    """動画の形式 (コーデック・解像度・フレームレート・音声) を調べる。読めなければ None。"""
    try:
        err = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=_CREATE_NO_WINDOW, timeout=60,
        ).stderr
    except Exception:
        return None
    v = re.search(r"Stream #\d+:\d+.*?: Video: (\w+).*?, (\d+)x(\d+).*?, ([\d.]+) fps, ([\d.]+) tbr", err)
    if not v:
        return None
    a = re.search(r"Stream #\d+:\d+.*?: Audio: (\w+).*?, (\d+) Hz, (\w+)", err)
    d = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
    return {
        "vcodec": v[1], "width": int(v[2]), "height": int(v[3]),
        # 平均と基準のフレームレートが違う = コマ落ちした可変フレームレートの動画
        "fps": float(v[4]), "tbr": float(v[5]),
        "audio": (a[1], int(a[2]), a[3]) if a else None,
        "duration": (int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3])) if d else 0.0,
    }


def can_stream_copy(infos: list[dict]) -> bool:
    """再エンコードなしで結合できるか (全ファイルの形式が揃っているか)。"""
    def key(i: dict):
        return (i["vcodec"], i["width"], i["height"], i["tbr"], i["audio"])
    return (
        all(key(i) == key(infos[0]) for i in infos)
        and all(abs(i["fps"] - i["tbr"]) < 0.5 for i in infos)
    )


def reencode_cmd(ffmpeg: str, files: list[str], infos: list[dict], out: str) -> list[str]:
    """
    形式の違う動画を、1 本目の解像度・60fps・48kHz ステレオに揃えて結合するコマンドを作る。
    音声の無い動画には同じ長さの無音を足す (全部に音声が無ければ映像だけで結合する)。
    """
    w, h = infos[0]["width"], infos[0]["height"]
    fps = round(infos[0]["tbr"]) or 60
    with_audio = any(i["audio"] for i in infos)

    cmd = [ffmpeg, "-y"]
    for path in files:
        cmd += ["-i", path]
    silent_input: dict[int, int] = {}
    for n, info in enumerate(infos):
        if with_audio and not info["audio"]:
            silent_input[n] = len(files) + len(silent_input)
            cmd += ["-f", "lavfi", "-t", f"{info['duration']:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]

    parts, labels = [], ""
    for n in range(len(files)):
        parts.append(
            f"[{n}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p[v{n}]"
        )
        labels += f"[v{n}]"
        if with_audio:
            src = f"{silent_input[n]}:a" if n in silent_input else f"{n}:a"
            parts.append(f"[{src}]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a{n}]")
            labels += f"[a{n}]"
    parts.append(f"{labels}concat=n={len(files)}:v=1:a={1 if with_audio else 0}[v]" + ("[a]" if with_audio else ""))

    cmd += ["-filter_complex", ";".join(parts), "-map", "[v]"]
    if with_audio:
        cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"]
    cmd += [*encoder_args(get_best_encoder(ffmpeg), 18, "veryfast"), "-pix_fmt", "yuv420p", out]
    return cmd


class ConcatWindow(tk.Toplevel):
    """app は SokuAdvisorApp（カードの部品と、別スレッドから画面を更新する口を借りる）"""

    def __init__(self, app):
        super().__init__(app, bg=BG)
        self._app = app
        self.title("動画を結合")
        self.resizable(False, False)
        self._files: list[str] = []
        self._build_ui()
        self.lift()
        self.focus_force()

    def _build_ui(self) -> None:
        body = ttk.Frame(self, style="App.TFrame", padding=(0, 16, 0, 6))
        body.pack(fill="both", expand=True)

        frame = self._app._card(body, "結合する動画")
        ttk.Label(frame, text="上から順につなぎます", style="Dim.TLabel").pack(anchor="w", pady=(0, 4))
        wrap = ttk.Frame(frame, style="Card.TFrame")
        wrap.pack(fill="x")
        self._listbox = tk.Listbox(wrap, width=64, height=8, selectmode="extended", activestyle="none",
                                   exportselection=False, **listbox_style(self))
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self._listbox.yview)
        self._listbox.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._listbox.pack(side="left", fill="x", expand=True)

        btns = ttk.Frame(frame, style="Card.TFrame")
        btns.pack(fill="x", pady=(6, 0))
        for text, command in [("追加...", self._add), ("↑", lambda: self._move(-1)),
                              ("↓", lambda: self._move(1)), ("外す", self._remove)]:
            ttk.Button(btns, text=text, style="Ghost.TButton", command=command,
                       width=3 if len(text) == 1 else 0).pack(side="left", padx=(0, 4))

        out = self._app._card(body, "保存")
        self._out_var = tk.StringVar()
        self._app._file_row(out, "保存先", self._out_var, self._browse_out)
        self._btn = ttk.Button(out, text="結合する", style="Accent.TButton", command=self._run_concat)
        self._btn.pack(fill="x", pady=(4, 0))
        self._status_var = tk.StringVar(value="形式が揃っていればすぐ終わります。違う時は変換しながらつなぎます。")
        ttk.Label(out, textvariable=self._status_var, style="Dim.TLabel",
                  wraplength=460, justify="left").pack(anchor="w", pady=(10, 0))

    # ── リスト操作 ──────────────────────────
    def _refresh(self, select=()) -> None:
        self._listbox.delete(0, "end")
        for p in self._files:
            self._listbox.insert("end", f" {Path(p).name}")
        for i in select:
            self._listbox.selection_set(i)

    def _add(self) -> None:
        self._add_files(filedialog.askopenfilenames(
            parent=self, title="結合する動画を選択（複数選べます）",
            filetypes=[("動画", "*.mp4 *.mkv *.avi"), ("すべて", "*.*")]))

    def _add_files(self, paths) -> None:
        self._files += [p for p in paths if p not in self._files]
        self._refresh()
        if self._files and not self._out_var.get():
            self._out_var.set(str(Path(self._files[0]).parent / "combined.mp4"))

    def _remove(self) -> None:
        for i in reversed(self._listbox.curselection()):
            del self._files[i]
        self._refresh()

    def _move(self, step: int) -> None:
        sel = list(self._listbox.curselection())
        f = self._files
        if not sel or not (0 <= sel[0] + step and sel[-1] + step < len(f)):
            return
        for i in (sel if step < 0 else reversed(sel)):
            f[i], f[i + step] = f[i + step], f[i]
        self._refresh([i + step for i in sel])

    def _browse_out(self) -> None:
        init_dir = str(Path(self._files[0]).parent) if self._files else ""
        p = filedialog.asksaveasfilename(
            parent=self, title="結合した動画の保存先",
            defaultextension=".mp4",
            filetypes=[("MP4", "*.mp4"), ("すべて", "*.*")],
            initialdir=init_dir, initialfile="combined.mp4",
            confirmoverwrite=False,     # 結合する時にまとめて確かめる
        )
        if p:
            self._out_var.set(p)

    # ── 結合実行 ─────────────────────────────
    def _run_concat(self) -> None:
        if len(self._files) < 2:
            self._status_var.set("動画を 2 本以上入れてください")
            return
        out = self._out_var.get().strip()
        if not out:
            self._status_var.set("保存先を指定してください")
            return
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self._status_var.set("ffmpeg が見つかりません")
            return

        # ffmpeg は出力先を先に空にするので、元の動画と同じだと元が消える
        if Path(out).resolve() in {Path(p).resolve() for p in self._files}:
            self._status_var.set("保存先が元の動画と同じです。別の名前にしてください")
            return
        if Path(out).exists() and not messagebox.askyesno(
                "上書きの確認", f"{Path(out).name} はすでにあります。上書きしますか？", parent=self):
            return

        self._btn.configure(state="disabled")
        self._status_var.set("結合しています...")
        files = list(self._files)

        def _status(text: str) -> None:
            self._app._post(self._set_status, text)

        def _worker():
            list_path = None
            done = ""
            try:
                infos = [probe(ffmpeg, p) for p in files]
                if all(infos) and not can_stream_copy(infos):
                    # 形式が揃っていないものを無変換でつなぐと、途中から映像や音が壊れる
                    _status("形式の違う動画があるので、変換しながら結合しています...（時間がかかります）")
                    cmd = reencode_cmd(ffmpeg, files, infos, out)
                else:
                    fd, list_path = tempfile.mkstemp(suffix=".txt")
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        for p in files:
                            escaped = p.replace("'", "'\\''")
                            f.write(f"file '{escaped}'\n")
                    cmd = [ffmpeg, "-y", "-f", "concat", "-safe", "0",
                           "-i", list_path, "-c", "copy", out]
                result = subprocess.run(
                    cmd,
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    creationflags=_CREATE_NO_WINDOW,
                    timeout=3600,
                )
                if result.returncode == 0:
                    done = f"保存しました: {Path(out).name}"
                else:
                    lines = result.stderr.splitlines()
                    msg = next((l.strip() for l in reversed(lines) if l.strip()), "不明なエラー")
                    done = f"結合できませんでした: {msg}"
            except Exception as e:
                done = f"結合できませんでした: {e}"
            finally:
                if list_path:
                    try:
                        os.unlink(list_path)
                    except OSError:
                        pass
                self._app._post(self._on_done, done)

        threading.Thread(target=_worker, daemon=True).start()

    def _set_status(self, text: str) -> None:
        if self.winfo_exists():     # 処理中に閉じられていることがある
            self._status_var.set(text)

    def _on_done(self, text: str) -> None:
        self._app._log_msg(text)
        if self.winfo_exists():
            self._status_var.set(text)
            self._btn.configure(state="normal")
