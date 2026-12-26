"""リプレイ1本の録画（ゲームの起動・再生・録画・ライブ記録・後始末）。

別スレッドで RecordSession.run() を動かす。画面とのやりとりは log_q だけで行い、
普通の文字列はログ、"__" で始まるものは合図（__DONE__ / __RECORDED__:パス / __GAME_RECT__:左:上:右:下）。
"""

import queue
import threading
import time
from pathlib import Path

import soku_live_reader

from . import game, process_audio, rep_parser
from . import recorder as rec_mod


class GameContext:
    """
    バッチ録画の間、起動したままのゲームを次のリプレイへ引き継ぐための入れ物。
    リプレイが終わるとゲームはリプレイ一覧に戻るので、一時ファイルを差し替えて
    決定キーを押すだけで次を再生できる。毎回ゲームを起動し直す必要がない。
    """

    def __init__(self):
        self.proc = None                  # 起動中のゲーム (無ければ None)
        self.hwnd: int | None = None
        self.vb_name: str | None = None   # ゲーム音のみモードで音を流している VB-Cable の再生デバイス名


class RecordSession:
    def __init__(
        self,
        cfg: dict,
        rep_path: str,
        output_path: str,
        log_q: queue.Queue,
        game_ctx: GameContext | None = None,
        keep_game: bool = False,
    ):
        self.cfg = cfg
        self.rep_path = rep_path
        self.output_path = output_path
        self.log_q = log_q
        self._ctx = game_ctx or GameContext()
        self._keep_game = keep_game       # 録画後もゲームを閉じずに次のリプレイへ引き継ぐか
        self._replay_finished = False     # リプレイが最後まで再生されて一覧に戻ったか
        self._battle_time: float | None = None   # 対戦画面に切り替わった時刻 (冒頭カット用)
        self._load_time: float | None = None     # リプレイのロードが始まった時刻
        self._recording_started = False
        self._early_record = False               # メニュー操作の前から録画を始めたか
        self._watch_done = threading.Event()     # 画面の見張りスレッドを止める合図
        self._stop_event = threading.Event()
        self._recorder = rec_mod.Recorder(log=self._log)
        self._game_proc = None
        self._prev_default_device: str | None = None   # ゲーム音のみモードで退避した既定デバイス
        self._live = None                              # Soku Advisor 用のライブ記録 (取らない時は None)
        self._live_thread: threading.Thread | None = None
        self._live_done = threading.Event()

    def _log(self, msg: str) -> None:
        self.log_q.put(msg)

    def request_stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        try:
            self._run_inner()
        except Exception as e:
            self._log(f"[エラー] {e}")
        finally:
            self._cleanup()
            self.log_q.put("__DONE__")

    def _run_inner(self) -> None:
        cfg = self.cfg
        ctx = self._ctx

        reuse = ctx.proc is not None and game.is_running(ctx.proc)
        if not reuse and game.is_already_running(cfg["th123_path"]):
            raise RuntimeError(
                "th123.EXE がすでに起動中です。\n"
                "先にゲームを閉じてから録画開始してください。"
            )

        self._log("リプレイファイルをゲームフォルダにコピー中...")
        dest = game.copy_rep_to_game(self.rep_path, cfg["th123_path"])
        self._rep_dest = dest

        auto_dur = rep_parser.auto_stop_duration(self.rep_path) if cfg.get("auto_stop", True) else None
        est = rep_parser.estimate_duration(self.rep_path)
        if est is not None:
            m, s = divmod(int(est), 60)
            self._log(f"推定リプレイ時間: {m}分{s:02d}秒")
        else:
            self._log("リプレイ時間を推定できませんでした (手動停止してください)")

        hwnd = None
        if reuse:
            self._game_proc = ctx.proc
            if self._play_in_running_game(ctx.hwnd):
                hwnd = ctx.hwnd
            elif self._stop_event.is_set():
                return
            else:
                self._log("起動中のゲームで次のリプレイを始められなかったため、ゲームを起動し直します")
                self._recorder.stop(discard=True)
                self._recorder = rec_mod.Recorder(log=self._log)
                self._recording_started = self._early_record = False
                self._stop_live_record(save=False)
                try:
                    self._game_proc.terminate()
                except Exception:
                    pass
                ctx.proc = ctx.hwnd = None
                time.sleep(1.5)   # プロセスが終了しきるのを待つ
        if hwnd is None:
            hwnd = self._launch_and_play()
            if hwnd is None:
                return   # 停止された
        pid = self._game_proc.pid

        self._start_recording(hwnd)   # まだ始めていなければここで開始

        self._log("リプレイ再生中...")
        deadline = (time.time() + auto_dur) if auto_dur is not None else None
        _next_notice = time.time() + 60.0

        # 画面静止によるリプレイ終了検出
        # 試合間の暗転 (通常10-15秒) で誤発火しないよう、検出秒数を長めに取る。
        _STATIC_SECS = 25   # この秒数以上画面が静止したらリプレイ終了と判定
        _GRACE_SECS  = 30   # 録画開始後この秒数経つまでは静止検出しない
        _record_start = time.time()
        _last_pixels: list | None = None
        _static_since: float | None = None
        _next_sample = 0.0
        _seen_battle = False    # 対戦画面に入ったのを確認済みか (シーン遷移による終了検出用)

        while True:
            if self._stop_event.is_set():
                self._log("停止を受け付けました")
                break
            if not game.is_running(self._game_proc):
                self._log("ゲームが終了しました")
                break
            now = time.time()
            if deadline is not None and now >= deadline:
                self._log("自動停止: 推定再生時間を超えました")
                break

            # 対戦画面を抜けた (リプレイメニューに戻った) らリプレイ終了。
            # 画面静止検出より正確で、終了後のメニュー画面が動画に残らない。
            scene = game.read_scene(pid)
            if scene is not None:
                # 片方だけ変わった時点はまだ暗転中。両方変わるまで待って暗転も録る
                if game.SCENE_BATTLE in scene:
                    if scene[0] == scene[1]:
                        _seen_battle = True
                elif _seen_battle and cfg.get("auto_stop", True):
                    self._log("リプレイ終了を検出しました")
                    self._replay_finished = True
                    break

            elapsed = now - _record_start
            if elapsed >= _GRACE_SECS and cfg.get("auto_stop", True) and now >= _next_sample:
                _next_sample = now + 0.5
                pixels = game.sample_window_pixels(self._hwnd)
                if pixels is not None:
                    if _last_pixels is not None:
                        changed = sum(p != q for p, q in zip(pixels, _last_pixels))
                        if changed <= 2:                # ほぼ変化なし = 静止
                            if _static_since is None:
                                _static_since = now
                            elif now - _static_since >= _STATIC_SECS:
                                self._log("リプレイ終了を検出しました (画面静止)")
                                break
                        else:
                            _static_since = None        # 動いていたのでリセット
                    _last_pixels = pixels

            if deadline is not None and now >= _next_notice:
                remaining = int(deadline - now)
                rm, rs = divmod(remaining, 60)
                self._log(f"[自動停止まで残り {rm}分{rs:02d}秒]")
                _next_notice = now + 60.0
            time.sleep(0.1)

    def _start_recording(self, hwnd: int, early: bool = False) -> None:
        """
        録画を開始する (開始済みなら何もしない)。
        early=True はリプレイを再生する操作の前に呼ぶ場合。録画の立ち上がりには 1 秒近く
        かかるので、再生が始まってから録画を始めると試合の頭が欠けることがある。
        先に録り始めておき、余分な部分 (メニューやロード画面) は仕上げでカットする。
        """
        if self._recording_started:
            return
        cfg = self.cfg
        audio_dev = cfg.get("audio_device", "なし(無音)")
        # ゲーム音のみモード: ルーティング成功時のみ VB-Cable ループバックを自動選択
        if cfg.get("game_audio_only", False) and self._ctx.vb_name:
            try:
                from . import audio_routing
                vb_lb = audio_routing.find_vbcable_loopback_name(self._ctx.vb_name)
                if vb_lb:
                    audio_dev = vb_lb
                    self._log(f"[ゲーム音のみ] 音声キャプチャ: {vb_lb}")
            except Exception:
                pass
        audio_dev_arg = None if audio_dev == "なし(無音)" else audio_dev
        audio_pid = None
        if cfg.get("game_audio_only", False) and process_audio.is_supported():
            audio_pid = self._game_proc.pid

        self._hwnd = hwnd
        self._recording_started = True
        self._early_record = early
        self._recorder.start(
            hwnd=hwnd,
            output_path=self.output_path,
            framerate=cfg["framerate"],
            crf=cfg["crf"],
            preset=cfg["preset"],
            audio_device=audio_dev_arg,
            audio_pid=audio_pid,
        )
        self._log("録画中 (ウィンドウ単位でキャプチャしています。最小化しなければ他の作業をしても問題ありません)")
        threading.Thread(target=self._watch_scene_times, daemon=True).start()
        self._start_live_record()

    def _start_live_record(self) -> None:
        """
        Soku Advisor 用のライブ記録を取り始める (設定が ON の時だけ)。
        動画と同じ名前の .json に保存するので、Soku Advisor が動画と組にして読める。
        記録は対戦画面の間だけ進むので、リプレイを再生する前から始めておいてよい。
        """
        if not self.cfg.get("save_live_json", True) or self._live_thread is not None:
            return
        live = soku_live_reader.LiveRecorder(Path(self.output_path).with_suffix(".json"))
        live.extra_meta["replay_id"] = rep_parser.replay_id(self.rep_path)
        if not live.connect():
            self._log("[ライブ記録] ゲームのメモリを読めなかったため、ライブ記録は保存しません")
            return
        self._live = live
        self._live_done.clear()

        def _loop() -> None:
            interval = 1.0 / 60.0
            while not self._live_done.is_set():
                t0 = time.perf_counter()
                if not live.record_frame():
                    break       # ゲームが終了した
                rest = interval - (time.perf_counter() - t0)
                if rest > 0:
                    time.sleep(rest)

        self._live_thread = threading.Thread(target=_loop, daemon=True)
        self._live_thread.start()

    def _stop_live_record(self, save: bool) -> None:
        """ライブ記録を止める。save=True で、記録があれば動画と同じ名前の .json に保存する。"""
        live, thread = self._live, self._live_thread
        self._live = self._live_thread = None
        if live is None:
            return
        self._live_done.set()
        if thread is not None:
            thread.join(timeout=2.0)
        try:
            if save and live.frames:
                live.save()
                self._log(f"ライブ記録を保存: {live.output_path.name}  ({live.frame_count} フレーム)")
            elif save:
                self._log("[ライブ記録] 対戦画面を記録できなかったため、保存しませんでした")
        except Exception as e:
            self._log(f"[ライブ記録] 保存に失敗しました: {e}")
        finally:
                soku_live_reader.close_process_handle(live.proc)

    def _watch_scene_times(self) -> None:
        """
        ロード画面・対戦画面に切り替わった時刻を記録する (冒頭カットの位置になる)。
        キー操作の最中に切り替わることがあるので、操作とは別のスレッドで見張る。
        操作が終わってから調べ始めると検出が遅れ、試合の頭までカットしてしまう。
        """
        pid = self._game_proc.pid
        while self._battle_time is None and not self._watch_done.is_set():
            scene = game.read_scene(pid)
            if scene is None:
                return
            now = time.time()
            if scene == (game.SCENE_LOADING, game.SCENE_LOADING) and self._load_time is None:
                self._load_time = now
            elif scene == (game.SCENE_BATTLE, game.SCENE_BATTLE):
                if self._load_time is None:
                    self._load_time = now
                self._battle_time = now
            time.sleep(0.03)

    def _play_in_running_game(self, hwnd: int) -> bool:
        """
        起動したままのゲームで次のリプレイを再生する。
        前のリプレイが終わってリプレイ一覧に戻っており、カーソルは一時ファイルに
        合ったままなので、(差し替え済みのファイルに対して) 決定キーを押すだけでよい。
        """
        pid = self._game_proc.pid
        if game.wait_for_scene(pid, (game.SCENE_TITLE,), timeout=10.0,
                               should_stop=self._stop_event.is_set) is not True:
            return False
        time.sleep(1.0)   # 一覧に戻った直後は入力を受け付けないため少し待つ
        self._log("ゲームを起動したまま次のリプレイを再生します")
        self._start_recording(hwnd, early=True)
        for _ in range(3):
            if self._stop_event.is_set():
                return False
            game.send_confirm(hwnd)
            if game.wait_for_scene(pid, (game.SCENE_LOADING, game.SCENE_BATTLE), timeout=3.0,
                                   should_stop=self._stop_event.is_set) is True:
                return True
        return False

    def _launch_and_play(self) -> int | None:
        """ゲームを起動し、メニューを操作してリプレイを再生する。停止されたら None。"""
        cfg = self.cfg
        ctx = self._ctx

        # ── ゲーム音のみモード ──
        # Windows 10 (2004) 以降はゲームのプロセスの音だけを直接録れるので何もしなくてよい。
        # それより古い Windows では、起動前に VB-Cable を既定デバイスに一時変更して音を分ける。
        ctx.vb_name = None
        if cfg.get("game_audio_only", False) and not process_audio.is_supported():
            try:
                from . import audio_routing
                vb = audio_routing.find_vbcable()
                if vb:
                    self._prev_default_device = audio_routing.get_default_playback_device_id()
                    if audio_routing.set_default_playback_device(vb[1]):
                        ctx.vb_name = vb[0]
                        self._log(f"[ゲーム音のみ] 既定デバイスを「{vb[0]}」に変更しました")
                    else:
                        self._log("[警告] 既定デバイスの変更に失敗しました (通常ルーティングで続行)")
                        self._prev_default_device = None
                else:
                    self._log("[警告] VB-Cable が見つかりません (通常ルーティングで続行)")
                    self._log("  → https://vb-audio.com/Cable/ からインストールしてください")
            except Exception as e:
                self._log(f"[警告] ゲーム音ルーティング失敗: {e}")

        self._log("th123.EXE を起動しています...")
        try:
            self._game_proc = game.launch_game(cfg["th123_path"])
            hwnd = game.wait_for_window(self._game_proc.pid, timeout=30, log=self._log)
        finally:
            # 起動後すぐに既定デバイスを元に戻す（th123 はすでに VB-Cable を掴んでいる）。
            # 起動に失敗した場合も必ず戻す。
            self._restore_default_device()

        game.disable_rounded_corners(hwnd)

        # ゲームウィンドウの位置をメインスレッドに通知 → ツールウィンドウを隣に移動
        import win32gui as _wg
        r = _wg.GetWindowRect(hwnd)
        self.log_q.put(f"__GAME_RECT__:{r[0]}:{r[1]}:{r[2]}:{r[3]}")

        # タイトル画面に着くまで待つ。ロゴ表示中に Z を送るとロゴスキップに消費されて
        # 以降のキーが 1 つずつずれ、リプレイではなく別のメニューに入ってしまう。
        pid = self._game_proc.pid
        wait = cfg["wait_after_launch"]
        self._log("タイトル画面を待っています...")
        reached = game.wait_for_scene(
            pid, (game.SCENE_TITLE,), timeout=max(wait, 60.0),
            should_stop=self._stop_event.is_set,
        )
        if self._stop_event.is_set():
            return None
        if reached:
            time.sleep(1.0)   # タイトル表示直後は入力を受け付けないため少し待つ
        else:
            # シーンが読めない (非対応バージョン等) 場合は従来通り固定秒数で待つ
            if reached is None:
                self._log(f"画面状態を取得できないため固定で待ちます ({wait:.0f}秒)...")
            else:
                self._log("[警告] タイトル画面への到達を確認できませんでした (そのまま続行)")
            for _ in range(int(wait * 2)):
                if self._stop_event.is_set():
                    return None
                time.sleep(0.5)

        if self._stop_event.is_set():
            return None

        # 画面状態が読める場合だけ先に録画を始める (読めないと余分な部分をカットできない)
        if reached:
            self._start_recording(hwnd, early=True)

        game.send_key_sequence(
            hwnd,
            down_count=cfg["down_count"],
            z_after_select=cfg["z_after_select"],
            key_delay=cfg["key_delay"],
            log=self._log,
        )

        # リプレイ再生 (ロード → 対戦画面) に入れたか確認。入れていなければ録画しない
        if reached:
            playing = game.wait_for_scene(
                pid, (game.SCENE_LOADING, game.SCENE_BATTLE), timeout=10.0,
                should_stop=self._stop_event.is_set,
            )
            if self._stop_event.is_set():
                return None
            if playing is False:
                raise RuntimeError(
                    "リプレイ再生を開始できませんでした。\n"
                    "「メニュー↓回数」「選択後Z回数」を確認してください。"
                )
        return hwnd

    def _restore_default_device(self) -> None:
        prev, self._prev_default_device = self._prev_default_device, None
        if not prev:
            return
        try:
            from . import audio_routing
            if audio_routing.set_default_playback_device(prev):
                self._log("[ゲーム音のみ] 既定デバイスを元に戻しました")
            else:
                self._log("[警告] 既定デバイスの復元に失敗しました")
        except Exception as e:
            self._log(f"[警告] デバイス復元エラー: {e}")

    def _cleanup(self) -> None:
        self._restore_default_device()

        self._watch_done.set()

        # 動画の冒頭から余分な部分を落とす。
        #   ロード画面カット ON : 対戦画面に切り替わったところから
        #   OFF               : ロード画面が出たところから (先に録り始めたメニュー操作だけ落とす)
        # 頭が欠けないよう、検出した時刻の少し手前で切る。
        start = self._recorder.video_start_time
        trim_start = 0.0
        if self.cfg.get("trim_loading", True) and self._battle_time:
            trim_start = self._battle_time - start - 0.2
        elif self._early_record and self._load_time:
            trim_start = self._load_time - start - 0.2
        # 先に録り始めたのにリプレイを再生できなかった場合、映っているのはメニューだけなので捨てる
        discard = self._early_record and self._load_time is None
        if self._load_time and self._battle_time:
            self._log(f"[診断] 録画開始から ロード開始 {self._load_time - start:.1f}秒 / "
                      f"対戦開始 {self._battle_time - start:.1f}秒")
        self._recorder.stop(trim_start=max(0.0, trim_start), discard=discard)
        # ゲームを閉じる前に止める。動画を捨てた時はライブ記録も残さない
        self._stop_live_record(save=not discard)

        # 次のリプレイが控えていて、今のリプレイが最後まで再生されて一覧に戻っているなら、
        # ゲームは閉じずに引き継ぐ (一時ファイルも次の差し替えまで残す)。
        # 途中で止めた・エラーになった場合は画面の状態が分からないので閉じる。
        ctx = self._ctx
        running = self._game_proc is not None and game.is_running(self._game_proc)
        if (self._keep_game and self._replay_finished and running
                and not self._stop_event.is_set()):
            ctx.proc, ctx.hwnd = self._game_proc, self._hwnd
        else:
            if running:
                try:
                    self._game_proc.terminate()
                except Exception:
                    pass
            ctx.proc = ctx.hwnd = None
            if hasattr(self, "_rep_dest"):
                game.remove_rep_from_game(self._rep_dest)
        if Path(self.output_path).exists():
            size_mb = Path(self.output_path).stat().st_size / 1024 / 1024
            self._log(f"保存完了: {Path(self.output_path).name}  ({size_mb:.1f} MB)")
            self.log_q.put(f"__RECORDED__:{self.output_path}")
        else:
            self._log("[録画失敗] 出力ファイルが作成されませんでした")
