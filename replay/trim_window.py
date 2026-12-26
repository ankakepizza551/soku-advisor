"""動画プレビュー付き切り抜きウィンドウ。"""

import subprocess
import threading
import time
from pathlib import Path

import tkinter as tk
from tkinter import ttk

from theme import BG, GREEN, INPUT_BG, RED, _font

from .recorder import find_ffmpeg

_PLAY, _STOP = "▶ 開始から終了まで再生", "■ 再生を止める"


class TrimWindow(tk.Toplevel):
    """app は SokuAdvisorApp（カードの部品と、別スレッドから画面を更新する口を借りる）"""

    _PREVIEW_W = 480
    _PREVIEW_H = 360

    def __init__(self, app, video_path: str):
        super().__init__(app, bg=BG)
        self._app = app
        self.title(f"切り抜き — {Path(video_path).name}")
        self.resizable(False, False)

        self._video_path = video_path
        self._cap = None
        self._total_frames = 1
        self._fps = 60.0
        self._start_frame = 0
        self._end_frame = 0
        self._playing = False
        self._play_start_time: float = 0.0
        self._play_range = (0, 0)
        self._photo = None

        body = ttk.Frame(self, style="App.TFrame", padding=(0, 16, 0, 6))
        body.pack(fill="both", expand=True)
        try:
            self._load_video()
        except Exception as e:
            card = app._card(body, "動画を開けませんでした")
            ttk.Label(card, text=f"{Path(video_path).name}\n{e}", style="Body.TLabel",
                      wraplength=440, justify="left").pack(anchor="w")
        else:
            self._end_frame = self._total_frames - 1
            self._build_ui(body)
            self._show_frame(0)
        self.lift()
        self.focus_force()

    # ── 動画読み込み ─────────────────────────
    def _load_video(self) -> None:
        import cv2
        self._cv2 = cv2
        self._cap = cv2.VideoCapture(self._video_path)
        if not self._cap.isOpened():
            raise RuntimeError("VideoCapture.open() 失敗")
        self._total_frames = max(1, int(self._cap.get(cv2.CAP_PROP_FRAME_COUNT)))
        self._fps = self._cap.get(cv2.CAP_PROP_FPS) or 60.0

    # ── UI 構築 ──────────────────────────────
    def _build_ui(self, body) -> None:
        view = self._app._card(body, "プレビュー")
        self._canvas = tk.Canvas(view, width=self._PREVIEW_W, height=self._PREVIEW_H,
                                 bg="black", highlightthickness=0)
        self._canvas.pack()
        row = ttk.Frame(view, style="Card.TFrame")
        row.pack(fill="x", pady=(10, 0))
        self._play_btn = ttk.Button(row, text=_PLAY, style="Secondary.TButton", command=self._toggle_play)
        self._play_btn.pack(side="left")
        self._time_var = tk.StringVar(value=self._fmt(0))
        ttk.Label(row, textvariable=self._time_var, style="Body.TLabel").pack(side="right")

        cut = self._app._card(body, "切り抜く範囲")
        self._start_var, self._start_lbl = self._seek_row(
            cut, "開始", GREEN, 0, self._on_start_drag, self._step_start)
        self._end_var, self._end_lbl = self._seek_row(
            cut, "終了", RED, self._end_frame, self._on_end_drag, self._step_end)

        self._precise_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(cut, text="指定した位置ちょうどで切る（変換するので時間がかかります）",
                        variable=self._precise_var).pack(anchor="w", pady=(4, 0))
        ttk.Label(cut, text="オフの時はすぐ終わりますが、切れ目が少しずれることがあります。",
                  style="Caption.TLabel").pack(anchor="w")

        self._trim_btn = ttk.Button(cut, text="切り抜く", style="Accent.TButton", command=self._run_trim)
        self._trim_btn.pack(fill="x", pady=(12, 0))
        self._status_var = tk.StringVar(value="元の動画と同じフォルダに「_clip」を付けて保存します。元の動画は変わりません。")
        ttk.Label(cut, textvariable=self._status_var, style="Dim.TLabel",
                  wraplength=self._PREVIEW_W, justify="left").pack(anchor="w", pady=(10, 0))

    def _seek_row(self, parent, label: str, color: str, frame: int, on_drag, on_step):
        head = ttk.Frame(parent, style="Card.TFrame")
        head.pack(fill="x")
        ttk.Label(head, text=label, style="Body.TLabel", foreground=color,
                  font=_font(self, "status")).pack(side="left")
        time_lbl = ttk.Label(head, text=self._fmt(frame / self._fps), style="Body.TLabel", foreground=color)
        time_lbl.pack(side="left", padx=(10, 0))
        for text, secs in reversed([("-5秒", -5), ("-1秒", -1), ("+1秒", 1), ("+5秒", 5)]):
            ttk.Button(head, text=text, style="Ghost.TButton", width=5,
                       command=lambda s=secs: on_step(s)).pack(side="right", padx=(4, 0))
        var = tk.DoubleVar(value=frame)
        tk.Scale(parent, variable=var, from_=0, to=self._total_frames - 1, orient="horizontal",
                 showvalue=False, bg=color, activebackground=color, troughcolor=INPUT_BG,
                 highlightthickness=0, bd=0, sliderrelief="flat", sliderlength=14, width=14,
                 command=on_drag).pack(fill="x", pady=(4, 12))
        return var, time_lbl

    # ── フレーム描画 ─────────────────────────
    def _show_frame(self, frame_num: int) -> None:
        from PIL import Image, ImageTk

        frame_num = max(0, min(frame_num, self._total_frames - 1))

        self._cap.set(self._cv2.CAP_PROP_POS_FRAMES, frame_num)
        ret, frame = self._cap.read()
        if ret:
            frame = self._cv2.cvtColor(frame, self._cv2.COLOR_BGR2RGB)
            h, w = frame.shape[:2]
            scale = min(self._PREVIEW_W / w, self._PREVIEW_H / h)
            nw, nh = int(w * scale), int(h * scale)
            frame = self._cv2.resize(frame, (nw, nh), interpolation=self._cv2.INTER_AREA)
            img = Image.fromarray(frame)
            self._photo = ImageTk.PhotoImage(img)
            self._canvas.delete("all")
            self._canvas.create_image(
                self._PREVIEW_W // 2, self._PREVIEW_H // 2,
                image=self._photo, anchor="center",
            )

        self._time_var.set(self._fmt(frame_num / self._fps))

    @staticmethod
    def _fmt(sec: float) -> str:
        m = int(sec) // 60
        s = sec % 60
        return f"{m}:{s:05.2f}"

    # ── シーク ───────────────────────────────
    def _stop_play(self) -> None:
        self._playing = False
        self._play_btn.configure(text=_PLAY)

    def _set_start(self, frame: int) -> None:
        self._stop_play()
        self._start_frame = frame
        self._start_lbl.configure(text=self._fmt(frame / self._fps))
        self._show_frame(frame)

    def _set_end(self, frame: int) -> None:
        self._stop_play()
        self._end_frame = frame
        self._end_lbl.configure(text=self._fmt(frame / self._fps))
        self._show_frame(frame)

    def _on_start_drag(self, val) -> None:
        self._set_start(int(float(val)))

    def _on_end_drag(self, val) -> None:
        self._set_end(int(float(val)))

    def _step(self, frame: int, seconds: float) -> int:
        return max(0, min(frame + int(seconds * self._fps), self._total_frames - 1))

    def _step_start(self, seconds: float) -> None:
        new = self._step(self._start_frame, seconds)
        self._start_var.set(new)
        self._set_start(new)

    def _step_end(self, seconds: float) -> None:
        new = self._step(self._end_frame, seconds)
        self._end_var.set(new)
        self._set_end(new)

    def _range(self) -> tuple[int, int]:
        """切り抜く範囲。開始と終了が逆でも、早い方を開始とみなす"""
        return min(self._start_frame, self._end_frame), max(self._start_frame, self._end_frame)

    # ── 再生 ─────────────────────────────────
    def _toggle_play(self) -> None:
        if self._playing:
            self._stop_play()
            return
        self._playing = True
        self._play_btn.configure(text=_STOP)
        self._play_range = self._range()
        self._play_start_time = time.time()
        self._tick_play()

    def _tick_play(self) -> None:
        if not self._playing:
            return
        start, end = self._play_range
        frame = start + int((time.time() - self._play_start_time) * self._fps)
        if frame > end:
            self._stop_play()
            return
        self._show_frame(frame)
        self.after(max(1, int(1000 / self._fps)), self._tick_play)

    # ── 切り抜き実行 ─────────────────────────
    def _run_trim(self) -> None:
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self._status_var.set("ffmpeg が見つかりません")
            return

        start_f, end_f = self._range()
        if start_f == end_f:
            self._status_var.set("開始と終了が同じ位置です。範囲を決めてください")
            return
        start_sec = f"{start_f / self._fps:.3f}"
        duration  = f"{(end_f - start_f) / self._fps:.3f}"
        end_sec   = f"{end_f / self._fps:.3f}"

        src = Path(self._video_path)
        # 既存の切り抜きを上書きしないよう、空いている名前を探す (_clip, _clip2, ...)
        out = src.parent / f"{src.stem}_clip{src.suffix}"
        n = 2
        while out.exists():
            out = src.parent / f"{src.stem}_clip{n}{src.suffix}"
            n += 1

        if self._precise_var.get():
            # 再エンコード: -ss を -i の前に置いてフレーム精度で切り出す
            cmd = [
                ffmpeg, "-y",
                "-ss", start_sec,
                "-i", str(src),
                "-t", duration,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                "-c:a", "aac", "-b:a", "192k",
                str(out),
            ]
        else:
            # ストリームコピー: 高速だがキーフレーム境界に丸まる
            cmd = [
                ffmpeg, "-y",
                "-i", str(src),
                "-ss", start_sec,
                "-to", end_sec,
                "-c", "copy",
                str(out),
            ]

        self._trim_btn.configure(state="disabled")
        self._status_var.set("切り抜いています...")

        def _worker():
            try:
                result = subprocess.run(
                    cmd, capture_output=True, timeout=1800,
                    creationflags=0x08000000,   # CREATE_NO_WINDOW
                )
                if result.returncode == 0:
                    text = f"保存しました: {out.name}"
                else:
                    lines = result.stderr.decode("utf-8", errors="replace").splitlines()
                    text = "切り抜けませんでした: " + next(
                        (l.strip() for l in reversed(lines) if l.strip()), "不明なエラー")
            except Exception as e:
                text = f"切り抜けませんでした: {e}"
            self._app._post(self._on_done, text)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_done(self, text: str) -> None:
        self._app._log_msg(text)
        if self.winfo_exists():     # 処理中に閉じられていることがある
            self._status_var.set(text)
            self._trim_btn.configure(state="normal")

    # ── クリーンアップ ───────────────────────
    def destroy(self) -> None:
        self._playing = False
        if self._cap:
            self._cap.release()
            self._cap = None
        super().destroy()
