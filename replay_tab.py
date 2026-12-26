"""「リプレイから作る」タブ。.rep をまとめて自動再生し、動画・ライブ記録・レポートにする。"""

import queue
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from replay import config as cfg_mod
from replay import game, process_audio
from replay import recorder as rec_mod
from replay.reports import Recorded, detect_side, plan_reports
from replay.session import GameContext, RecordSession
from theme import listbox_style

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
except ImportError:
    TkinterDnD = None

_PRESETS = ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"]

# (表示名, 設定名, 型, 最小, 最大)
_NUMBERS = [
    ("起動待ち（秒）", "wait_after_launch", float, 0, 120),
    ("キー間隔（秒）", "key_delay", float, 0.05, 5),
    ("メニュー↓回数", "down_count", int, 0, 20),
    ("選択後Z回数", "z_after_select", int, 0, 20),
    ("録画品質（CRF）", "crf", int, 0, 51),
    ("フレームレート", "framerate", int, 1, 60),
]


class ReplayTab:
    """app は SokuAdvisorApp。カードなどの部品とログを借りる。"""

    def __init__(self, app, parent, can_start: Callable[[], str | None]):
        self.app = app
        self._can_start = can_start      # 録画を始められない理由（始めてよければ None）
        self._cfg = cfg_mod.load()
        self._rep_files: list[str] = []
        self._jobs: list[tuple[str, str]] = []
        self._index = 0
        self._recorded: list[Recorded] = []
        self._sides: dict[str, int] = {}         # 手で切り替えた自分の側（.rep → 1 か 2）
        self._with_report = False
        self._started_at = 0.0
        self._reports: list[tuple] = []          # できたレポート（共有用データ, 場所）
        self._stopped = False
        self._session: RecordSession | None = None
        self._game_ctx = GameContext()
        self._queue: queue.Queue = queue.Queue()
        self._on_idle: Callable[[], None] | None = None
        self._last_output: str | None = None
        self._trim_win = None
        self._concat_win = None

        if not app._player_name_var.get():
            app._player_name_var.set(self._cfg["player_name"])
        self._build(parent)
        app._player_name_var.trace_add("write", lambda *_: self._refresh_list(self._listbox.curselection()))
        self._poll()
        # 音声デバイスの列挙は時間がかかるので、画面を出してから別スレッドで調べる
        threading.Thread(target=self._load_devices, daemon=True).start()

    @property
    def busy(self) -> bool:
        """録画中か（この後のレポート作成は含まない）"""
        return self._session is not None

    # ── 画面 ─────────────────────────────────

    def _build(self, parent) -> None:
        app = self.app
        frame = app._card(parent, "リプレイを動画・レポートにする")

        self._th123_var = tk.StringVar(value=self._cfg["th123_path"])
        self._out_var = tk.StringVar(value=self._cfg["output_dir"])
        app._file_row(frame, "th123.exe", self._th123_var, self._browse_th123)
        app._file_row(frame, "保存先", self._out_var, self._browse_out)

        name_row = ttk.Frame(frame, style="Card.TFrame")
        name_row.pack(fill="x", pady=(0, 4))
        ttk.Label(name_row, text="自分の名前", style="Field.TLabel").pack(side="left")
        ttk.Entry(name_row, textvariable=app._player_name_var).pack(
            side="left", fill="x", expand=True, padx=(8, 0))

        self._list_label = ttk.Label(frame, text="", style="Dim.TLabel")
        self._list_label.pack(anchor="w", pady=(4, 4))
        wrap = ttk.Frame(frame, style="Card.TFrame")
        wrap.pack(fill="x")
        self._listbox = tk.Listbox(
            wrap, height=6, selectmode="extended", activestyle="none", exportselection=False,
            **listbox_style(app))
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self._listbox.yview)
        self._listbox.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._listbox.pack(side="left", fill="x", expand=True)
        # 一覧の上のホイールは一覧だけを動かす（画面全体は動かさない）
        self._listbox.bind("<MouseWheel>", self._on_list_wheel)
        self._dnd = self._enable_drop()

        btns = ttk.Frame(frame, style="Card.TFrame")
        btns.pack(fill="x", pady=(6, 0))
        self._list_btns = []
        for text, command in [
            ("追加...", self._add), ("フォルダから...", self._scan), ("↑", lambda: self._move(-1)),
            ("↓", lambda: self._move(1)), ("P1/P2切替", self._toggle_side), ("外す", self._remove), ("全部外す", self._clear),
        ]:
            b = ttk.Button(btns, text=text, style="Ghost.TButton", command=command,
                           width=3 if len(text) == 1 else 0)
            b.pack(side="left", padx=(0, 4))
            self._list_btns.append(b)

        ttk.Label(frame, text="左の P1 / P2 が自分の側です。ファイル名に自分の名前があれば自動で決まり、"
                              "「?」は分からなかったものです。",
                  style="Caption.TLabel", wraplength=540, justify="left").pack(anchor="w", pady=(4, 0))

        self._combine_var = tk.BooleanVar(value=self._cfg["combine_reports"])
        unit = ttk.Frame(frame, style="Card.TFrame")
        unit.pack(fill="x", pady=(8, 0))
        ttk.Label(unit, text="レポート", style="Field.TLabel").pack(side="left")
        for text, value in [("1試合ずつ", False), ("まとめて1つ", True)]:
            ttk.Radiobutton(unit, text=text, variable=self._combine_var, value=value).pack(
                side="left", padx=(8, 8))

        self._live_var = tk.BooleanVar(value=self._cfg["save_live_json"])
        ttk.Checkbutton(frame, text="録画だけの時も、解析用のライブ記録を保存する",
                        variable=self._live_var).pack(anchor="w", pady=(4, 0))

        # ── 詳細設定（ふだんは閉じておく）
        self._detail_btn = ttk.Button(frame, text="▶ 詳細設定", style="Ghost.TButton",
                                      command=self._toggle_detail)
        self._detail_btn.pack(anchor="w", pady=(4, 0))
        self._detail = ttk.Frame(frame, style="Card.TFrame")
        self._build_detail(self._detail)

        self._run_row = ttk.Frame(frame, style="Card.TFrame")
        self._run_row.pack(fill="x", pady=(12, 0))
        self._report_btn = ttk.Button(self._run_row, text="録画してレポート作成", style="Accent.TButton",
                                      command=lambda: self.start(with_report=True))
        self._report_btn.pack(side="left", fill="x", expand=True)
        self._start_btn = ttk.Button(self._run_row, text="録画だけ", style="Secondary.TButton", command=self.start)
        self._start_btn.pack(side="left", fill="y", padx=6)
        self._stop_btn = ttk.Button(self._run_row, text="停止", style="Danger.TButton",
                                    command=self.stop, state="disabled")
        self._stop_btn.pack(side="left")

        self._status = ttk.Label(
            frame, style="Dim.TLabel", wraplength=540, justify="left",
            text="録画中は天則のウィンドウを最小化しないでください。"
                 "再生が始まるまでの数秒は、キー操作を控えてください。")
        self._status.pack(anchor="w", pady=(10, 0))

        done = app._card(parent, "できたレポート")
        self._report_list = tk.Listbox(done, height=3, activestyle="none", exportselection=False,
                                       **listbox_style(app))
        self._report_list.pack(fill="x")
        self._report_list.bind("<MouseWheel>", lambda e: self._on_list_wheel(e, self._report_list))
        self._report_list.bind("<Double-Button-1>", lambda e: self._open_report())
        row = ttk.Frame(done, style="Card.TFrame")
        row.pack(fill="x", pady=(8, 0))
        self._open_btn = ttk.Button(row, text="開く", style="Secondary.TButton",
                                    command=self._open_report, state="disabled")
        self._open_btn.pack(side="left", padx=(0, 8))
        self._share_btn = ttk.Button(row, text="Discordに共有", style="Secondary.TButton",
                                     command=self._share_report, state="disabled")
        self._share_btn.pack(side="left")
        ttk.Label(done, text="相手の名前を伏せる・履歴・共有の動画などは「ファイルを解析」タブの設定を使います。",
                  style="Caption.TLabel", wraplength=540, justify="left").pack(anchor="w", pady=(8, 0))

        tools = app._card(parent, "動画の編集")
        for text, command in [("切り抜き...", self._open_trim), ("結合...", self._open_concat)]:
            ttk.Button(tools, text=text, style="Secondary.TButton", command=command).pack(
                side="left", padx=(0, 8))
        self._refresh_list()

    def _build_detail(self, f) -> None:
        f.columnconfigure(1, weight=1)
        f.columnconfigure(3, weight=1)
        self._num_vars: dict[str, tk.StringVar] = {}
        for i, (label, key, *_rest) in enumerate(_NUMBERS):
            var = tk.StringVar(value=str(self._cfg[key]))
            self._num_vars[key] = var
            col = (i % 2) * 2
            ttk.Label(f, text=label, style="Dim.TLabel").grid(row=i // 2, column=col, sticky="w", pady=3)
            ttk.Entry(f, textvariable=var, width=8).grid(row=i // 2, column=col + 1, sticky="w", padx=8, pady=3)

        self._preset_var = tk.StringVar(value=self._cfg["preset"])
        self._audio_var = tk.StringVar(value=self._cfg.get("audio_device", "（調べています...）"))
        self._name_var = tk.StringVar(value=self._cfg["filename_template"])
        for row, (label, var, values) in enumerate([
            ("プリセット", self._preset_var, _PRESETS), ("録音する音", self._audio_var, []),
        ], start=3):
            ttk.Label(f, text=label, style="Dim.TLabel").grid(row=row, column=0, sticky="w", pady=3)
            box = ttk.Combobox(f, textvariable=var, values=values, state="readonly")
            box.grid(row=row, column=1, columnspan=3, sticky="ew", padx=8, pady=3)
            box.bind("<MouseWheel>", lambda e: "break")
        self._audio_box = box
        ttk.Label(f, text="ファイル名", style="Dim.TLabel").grid(row=5, column=0, sticky="w", pady=3)
        ttk.Entry(f, textvariable=self._name_var).grid(row=5, column=1, columnspan=3, sticky="ew", padx=8, pady=3)
        ttk.Label(f, text="{stem} = .rep の名前、{date} = 今日の日付", style="Caption.TLabel").grid(
            row=6, column=1, columnspan=3, sticky="w", padx=8)

        self._auto_stop_var = tk.BooleanVar(value=self._cfg["auto_stop"])
        self._trim_var = tk.BooleanVar(value=self._cfg["trim_loading"])
        self._game_audio_var = tk.BooleanVar(value=self._cfg["game_audio_only"])
        game_audio = "ゲームの音だけを録音する"
        if not process_audio.is_supported():
            game_audio += "（この Windows では VB-Cable が必要）"
        for row, (text, var) in enumerate([
            ("リプレイが終わったら自動で止める", self._auto_stop_var),
            ("冒頭のロード画面をカットする", self._trim_var),
            (game_audio, self._game_audio_var),
        ], start=7):
            ttk.Checkbutton(f, text=text, variable=var).grid(row=row, column=0, columnspan=4, sticky="w")

    def _toggle_detail(self) -> None:
        if self._detail.winfo_manager():
            self._detail.pack_forget()
            self._detail_btn.config(text="▶ 詳細設定")
        else:
            self._detail.pack(fill="x", pady=(4, 0), before=self._run_row)
            self._detail_btn.config(text="▼ 詳細設定")

    def _load_devices(self) -> None:
        try:
            devices = rec_mod.get_audio_devices()
            default = rec_mod.get_default_loopback_device()
        except Exception:
            devices, default = [], None
        self.app._post(self._set_devices, devices, default)

    def _set_devices(self, devices: list[str], default: str | None) -> None:
        self._audio_box.config(values=[cfg_mod.NO_AUDIO, *devices])
        saved = self._cfg.get("audio_device")
        if saved == cfg_mod.NO_AUDIO or saved in devices:
            self._audio_var.set(saved)
            return
        # 未設定か、前に選んだデバイスが今は無い。ゲーム音は既定の再生デバイスから出る
        self._audio_var.set(default if default in devices else cfg_mod.NO_AUDIO)
        if saved:
            self.app._log_msg(f"前に選んだ音声デバイスが見つかりません: {saved} → {self._audio_var.get()}")

    # ── .rep の一覧 ───────────────────────────

    def _enable_drop(self) -> bool:
        if TkinterDnD is None:
            return False
        try:
            TkinterDnD._require(self.app)
            self._listbox.drop_target_register(DND_FILES)
            self._listbox.dnd_bind("<<Drop>>", self._on_drop)
            return True
        except (tk.TclError, RuntimeError, AttributeError):
            return False

    def _on_drop(self, event) -> None:
        self._add_files(self.app.tk.splitlist(event.data))

    def _on_list_wheel(self, event, box=None) -> str:
        (box or self._listbox).yview_scroll(int(-event.delta / 120), "units")
        return "break"

    def _side(self, rep: str) -> int | None:
        return self._sides.get(rep) or detect_side(rep, self.app._player_name_var.get())

    def _toggle_side(self) -> None:
        sel = self._listbox.curselection()
        for i in sel:
            rep = self._rep_files[i]
            self._sides[rep] = 2 if self._side(rep) == 1 else 1
        self._refresh_list(sel)

    def _refresh_list(self, select=()) -> None:
        self._listbox.delete(0, "end")
        for p in self._rep_files:
            side = self._side(p)
            self._listbox.insert("end", f" {f'P{side}' if side else ' ? '}   {Path(p).name}")
        for i in select:
            self._listbox.selection_set(i)
        hint = "（ここにドラッグ&ドロップもできます）" if self._dnd else ""
        self._list_label.config(text=f".rep ファイル  {len(self._rep_files)} 件{hint}")

    def _add_files(self, paths) -> None:
        if self.busy:
            return
        for p in paths:
            p = str(Path(p))
            if p.lower().endswith(".rep") and p not in self._rep_files:
                self._rep_files.append(p)
        self._refresh_list()

    def _replay_dir(self) -> str | None:
        d = Path(self._th123_var.get().strip()).parent / "replay"
        return str(d) if self._th123_var.get().strip() and d.is_dir() else None

    def _add(self) -> None:
        self._add_files(filedialog.askopenfilenames(
            title=".rep ファイルを選択（複数選べます）", initialdir=self._replay_dir(),
            filetypes=[("リプレイ", "*.rep"), ("すべて", "*.*")]))

    def _scan(self) -> None:
        d = filedialog.askdirectory(title=".rep を探すフォルダを選択（中のフォルダも探します）",
                                    initialdir=self._replay_dir())
        if not d:
            return
        # 「!」は録画用の一時ファイルを置くフォルダ
        found = sorted(p for p in Path(d).rglob("*.rep")
                       if game.TEMP_FOLDER_NAME not in p.relative_to(d).parts)
        if not found:
            messagebox.showinfo("見つかりません", "このフォルダに .rep ファイルはありませんでした。")
        elif messagebox.askyesno("追加の確認", f"{len(found)} 件見つかりました。すべて一覧に追加しますか？"):
            self._add_files(found)

    def _remove(self) -> None:
        for i in reversed(self._listbox.curselection()):
            del self._rep_files[i]
        self._refresh_list()

    def _clear(self) -> None:
        self._rep_files.clear()
        self._refresh_list()

    def _move(self, step: int) -> None:
        sel = list(self._listbox.curselection())
        if not sel or not (0 <= sel[0] + step and sel[-1] + step < len(self._rep_files)):
            return
        for i in (sel if step < 0 else reversed(sel)):
            f = self._rep_files
            f[i], f[i + step] = f[i + step], f[i]
        self._refresh_list([i + step for i in sel])

    def _browse_th123(self) -> None:
        p = filedialog.askopenfilename(title="th123.exe を選択",
                                       filetypes=[("実行ファイル", "*.exe"), ("すべて", "*.*")])
        if p:
            self._th123_var.set(p)

    def _browse_out(self) -> None:
        p = filedialog.askdirectory(title="動画の保存先を選択")
        if p:
            self._out_var.set(p)

    # ── 録画 ─────────────────────────────────

    def _collect_cfg(self) -> dict:
        cfg = dict(self._cfg)
        cfg.update(
            th123_path=self._th123_var.get().strip(), output_dir=self._out_var.get().strip(),
            preset=self._preset_var.get(), auto_stop=self._auto_stop_var.get(),
            game_audio_only=self._game_audio_var.get(), trim_loading=self._trim_var.get(),
            save_live_json=self._live_var.get(), combine_reports=self._combine_var.get(),
            player_name=self.app._player_name_var.get().strip(),
            filename_template=self._name_var.get().strip() or "{stem}",
        )
        if self._audio_box.cget("values"):     # まだ調べている間は前の設定のまま
            cfg["audio_device"] = self._audio_var.get()
        for label, key, typ, lo, hi in _NUMBERS:
            try:
                value = typ(self._num_vars[key].get().strip())
            except ValueError:
                raise ValueError(f"詳細設定の「{label}」は数字で入れてください") from None
            if not lo <= value <= hi:
                raise ValueError(f"詳細設定の「{label}」は {lo}〜{hi} の範囲で入れてください")
            cfg[key] = value
        return cfg

    def start(self, with_report: bool = False) -> None:
        if self.busy:
            return
        reason = self._can_start()
        if reason:
            messagebox.showwarning("録画を始められません", reason)
            return
        if not self._audio_box.cget("values"):
            messagebox.showinfo("準備中", "音声デバイスを調べています。数秒待ってからもう一度押してください。")
            return
        try:
            cfg = self._collect_cfg()
            run_cfg = {**cfg, "save_live_json": True} if with_report else cfg
            jobs, existing = cfg_mod.plan_outputs(run_cfg, self._rep_files, with_report)
        except ValueError as e:
            messagebox.showwarning("録画を始められません", str(e))
            return
        unknown = [Path(p).name for p in self._rep_files if self._side(p) is None] if with_report else []
        if unknown and not messagebox.askyesno(
                "自分の側が分かりません", f"次の {len(unknown)} 件は、自分が P1 か P2 か分かりません。\n"
                "P1（左）としてレポートを作りますか？\n"
                "「いいえ」で戻ると、自分の名前を入れるか「P1/P2切替」で決められます。\n\n"
                + "\n".join(unknown[:15]) + ("\n…" if len(unknown) > 15 else "")):
            return
        if not rec_mod.find_ffmpeg():
            messagebox.showerror("ffmpeg がありません",
                                 "録画には ffmpeg が必要です。配布 zip の ffmpeg フォルダを SokuAdvisor.exe と同じ場所に置いてください。")
            return
        if game.is_already_running(cfg["th123_path"]):
            messagebox.showwarning("天則が起動中です", "録画では天則を自動で起動します。先に天則を閉じてください。")
            return
        if existing and not messagebox.askyesno(
                "上書きの確認", "次のファイルはすでにあります。上書きしますか？\n\n"
                + "\n".join(existing[:15]) + ("\n…" if len(existing) > 15 else "")):
            return
        try:
            cfg_mod.save(cfg)
        except OSError as e:
            self.app._log_msg(f"録画の設定を保存できませんでした: {e}")
        self._cfg = cfg
        self._run_cfg, self._with_report = run_cfg, with_report
        self._run_sides = {p: self._side(p) or 1 for p in self._rep_files}
        self._started_at = time.time()
        self._jobs, self._index, self._recorded, self._stopped = jobs, 0, [], False
        self._game_ctx = GameContext()
        self._set_running(True)
        self._record_next()

    def _set_running(self, running: bool) -> None:
        for b in (self._start_btn, self._report_btn):
            b.config(state="disabled" if running else "normal")
        self._stop_btn.config(state="normal" if running else "disabled")
        for b in self._list_btns:
            b.config(state="disabled" if running else "normal")

    def _record_next(self) -> None:
        if self._stopped or self._index >= len(self._jobs):
            self._finish()
            return
        rep, out = self._jobs[self._index]
        self._listbox.selection_clear(0, "end")
        self._listbox.selection_set(self._index)
        self._listbox.see(self._index)
        text = f"[{self._index + 1}/{len(self._jobs)}] {Path(rep).name}"
        self._status.config(text=f"録画中  {text}")
        self.app._log_msg(text)
        self._session = RecordSession(self._run_cfg, rep, out, self._queue, game_ctx=self._game_ctx,
                                      keep_game=self._index < len(self._jobs) - 1)
        threading.Thread(target=self._session.run, daemon=True).start()

    def _finish(self) -> None:
        self._session = None
        self._set_running(False)
        text = f"{len(self._jobs)} 件中 {len(self._recorded)} 件を録画しました" + ("（途中で停止）" if self._stopped else "")
        self._status.config(text=text)
        self.app._log_msg(text)
        if self._on_idle:
            self._on_idle()
        elif self._with_report and self._recorded:
            if self._stopped:
                self.app._log_msg("途中で止めたので、レポートは作っていません。"
                                  "録画できた分は「ファイルを解析」タブから作れます")
            else:
                self._make_reports()

    # ── レポート ──────────────────────────────

    def _make_reports(self) -> None:
        jobs, skipped = plan_reports(self._recorded, self._run_cfg["combine_reports"])
        for i in skipped:
            self.app._log_msg(f"ライブ記録が無いため、まとめに入れていません: {i.video.name}")
        if self._run_cfg["combine_reports"] and len(jobs) > 1:
            self.app._log_msg(f"自分の側か対戦相手が違う試合があるので、{len(jobs)} つのレポートに分けます")
        if not jobs:
            self._status.config(text="レポートを作れる試合がありませんでした")
            return
        self._set_running(True)
        self._stop_btn.config(state="disabled")
        self._status.config(text=f"レポートを作っています...（{len(jobs)} 件）")
        self.app.run_report_jobs(jobs, self._on_report, self._on_reports_done)

    def _on_report(self, out: Path, share_data) -> None:
        self._reports.append((share_data, out))
        self._report_list.insert("end", f" {out.stem}")
        self._report_list.selection_clear(0, "end")
        self._report_list.selection_set("end")
        self._report_list.see("end")
        self._open_btn.config(state="normal")
        self._share_btn.config(state="normal")

    def _on_reports_done(self, ok: int, failed: int) -> None:
        self._set_running(False)
        text = f"レポートが {ok} 件できました。下の「できたレポート」から開けます"
        if failed:
            text += f"（{failed} 件は失敗。ログを見てください）"
        self._status.config(text=text)
        self.app._log_msg(text)

    def _selected_report(self) -> tuple | None:
        sel = self._report_list.curselection()
        return self._reports[sel[0]] if sel else None

    def _open_report(self) -> None:
        picked = self._selected_report()
        if picked:
            webbrowser.open(picked[1].as_uri())

    def _share_report(self) -> None:
        picked = self._selected_report()
        if picked and picked[0] is not None:
            self.app.share_report(*picked)

    def stop(self) -> None:
        self._stopped = True
        self._stop_btn.config(state="disabled")
        if self._session:
            self._status.config(text="停止しています...")
            self._session.request_stop()

    def stop_then(self, callback: Callable[[], None]) -> None:
        """録画を止め、後始末（ffmpeg・ゲーム・一時ファイル）が済んだら callback を呼ぶ"""
        self._on_idle = callback
        self.stop()

    def _poll(self) -> None:
        try:
            while True:
                self._handle(self._queue.get_nowait())
        except queue.Empty:
            pass
        self.app.after(200, self._poll)

    def _handle(self, msg: str) -> None:
        if msg == "__DONE__":
            self._index += 1
            self._record_next()
        elif msg.startswith("__RECORDED__:"):
            self._last_output = msg.split(":", 1)[1]
            rep, video = self._jobs[self._index][0], Path(self._last_output)
            live = video.with_suffix(".json")
            # 前からある同名の記録を、今回のものと取り違えない
            fresh = live.exists() and live.stat().st_mtime >= self._started_at - 1
            self._recorded.append(Recorded(Path(rep), video, live if fresh else None, self._run_sides[rep]))
        elif msg.startswith("__GAME_RECT__:"):
            self._move_beside_game(*(int(v) for v in msg.split(":")[1:]))
        else:
            self.app._log_msg(msg)

    def _move_beside_game(self, left: int, top: int, right: int, bottom: int) -> None:
        """天則のウィンドウの左右どちらかに空きがあれば、そこへ動かす"""
        app = self.app
        app.update_idletasks()
        w, h = app.winfo_width(), app.winfo_height()
        y = max(0, min(top, app.winfo_screenheight() - h))
        if right + 8 + w <= app.winfo_screenwidth():
            app.geometry(f"+{right + 8}+{y}")
        elif left - 8 - w >= 0:
            app.geometry(f"+{left - 8 - w}+{y}")

    # ── 動画の編集 ────────────────────────────

    def _open_trim(self) -> None:
        last = Path(self._last_output) if self._last_output else None
        p = filedialog.askopenfilename(
            title="切り抜く動画を選択", initialdir=str(last.parent) if last else self._out_var.get(),
            initialfile=last.name if last else "",
            filetypes=[("動画", "*.mp4 *.mkv *.avi"), ("すべて", "*.*")])
        if not p:
            return
        from replay.trim_window import TrimWindow
        if self._trim_win is not None and self._trim_win.winfo_exists():
            self._trim_win.destroy()
        self._trim_win = TrimWindow(self.app, p)

    def _open_concat(self) -> None:
        from replay.concat_window import ConcatWindow
        if self._concat_win is not None and self._concat_win.winfo_exists():
            self._concat_win.lift()
            return
        self._concat_win = ConcatWindow(self.app)
