"""雨雲マップタブ: 背景地図に気象庁降水ナウキャストのオーバーレイを重ねて表示する。

tkintermapview は背景地図(OpenStreetMap)の表示と、単一の overlay_tile_server による
オーバーレイ合成をサポートするが、オーバーレイURLテンプレートは `{z}/{x}/{y}` のみで、
気象庁タイルに必要な basetime/validtime を動的に差し込めない。そこで validtime を
変えるたびにテンプレート文字列全体を組み立て直して set_overlay_tile_server() で再設定する。

このとき tkintermapview の内部タイルキャッシュ(tile_image_cache)は座標のみをキーに
するため、validtime を変えても古い画像を返し続ける。これを避けるため、フレーム切替時に
キャッシュを明示的にクリアして再描画する(内部属性依存のためライブラリ更新時は要確認)。

さらに、気象庁ナウキャストのオーバーレイタイルは降水域が無い座標/ズームでは 404 を返す
(実測: zoom9/12 は対象地点周辺で全 404、zoom10/11 は一部 404)。tkintermapview 標準の
request_image はオーバーレイ取得が 404(UnidentifiedImageError)になると背景タイルごと
空タイル(灰色)にしてしまうため、縮尺変更で 404 タイルが視野に入ると地図全体が読み込まれ
なくなる。これを避けるため request_image を「オーバーレイが取得できない座標では背景のみ
描画する」版に差し替える(_install_overlay_tolerant_request_image)。ライブラリ本体は編集
できない外部依存のため、クラスメソッドへのモンキーパッチとして注入する(内部実装依存の
ためライブラリ更新時は要確認)。

加えて、tkintermapview はマップウィジェット1つにつき25個のワーカースレッドを常時起動し、
各タイルに背景+オーバーレイの2リクエストを送る。初期表示だけで最大50並列のHTTPリクエストが
同一タイルホストへ飛ぶため、リクエスト単体の応答が劣化し、初期表示の完了に10秒以上かかる。
この間はキャッシュミスしたタイルが `not_loaded_tile_image`(白紙)のまま表示されるため、
ズーム変更のたびに一時的に雨雲が消えて見える。同時実行数を絞りすぎると逆にこの白紙期間が
延びるため(実測: 42タイル×2リクエストで並列数4は17.7秒、16/25はいずれも約12.5秒で頭打ち、
2026-07-13)、セマフォ(_TILE_FETCH_CONCURRENCY)は標準の25並列に近い値に設定している。
"""

from __future__ import annotations

import threading
import tkinter as tk
from typing import TYPE_CHECKING, Optional

import customtkinter as ctk
import PIL
import requests
import tkintermapview
from PIL import Image, ImageTk

from alert_weather.core.timeutil import parse_jma_timestamp, to_jst
from alert_weather.datasources.base import SourceUnavailableError
from alert_weather.datasources.jma_nowcast import NowcastFrames, build_overlay_tile_url_template
from alert_weather.datasources.tile import max_intensity_mmh_in_rgba_pixels

if TYPE_CHECKING:
    from alert_weather.apps.wx_app import WeatherAlertApp

_DEFAULT_ZOOM = 10
_MINUTES_PER_FRAME = 5
_LOADING_POLL_INTERVAL_MS = 200
# tkintermapview fixes its tile-fetch User-Agent to this string; JMA serves tiles for it.
_TILE_USER_AGENT = {"User-Agent": "TkinterMapView"}
# All tile requests (background + overlay) share this timeout so a slow/unresponsive
# tile host cannot hang a worker thread indefinitely.
_TILE_FETCH_TIMEOUT_SEC = 5.0
# Guard so the class-level monkey patch is applied at most once per process.
_overlay_tolerant_patch_installed = False
# tkintermapview always starts 25 worker threads per map widget; each tile needs 2
# requests (background + overlay), so an initial view can fire 50+ concurrent HTTP
# requests at the same tile host. Measured: unthrottled, per-request latency degrades
# from ~0.7s to 3-4s under 25-way concurrency against OSM/JMA tile servers, so a full
# view can take 15-20s to finish loading — and any zoom/frame change during that time
# clears the cache and restarts the flood, making the map appear to never render.
# A semaphore caps how many tiles are fetched at once. A first attempt capped this
# at 4, but measurement showed raising concurrency barely helps beyond a point (the
# tile hosts' own latency dominates): 42 tiles x 2 requests measured at concurrency
# 4/8/16/25 took 17.7s/14.6s/12.5s/12.5s respectively (2026-07-13). Concurrency=4 was
# actually making the "map looks blank while loading" problem worse (not_loaded_tile_image
# is shown until a tile's request_image call completes), so this is raised to 16 —
# close to the unthrottled 25-worker default, since throttling harder doesn't buy
# meaningful speed and only prolongs the blank period on zoom changes.
_TILE_FETCH_CONCURRENCY = 16
_tile_fetch_semaphore = threading.Semaphore(_TILE_FETCH_CONCURRENCY)


def _install_overlay_tolerant_request_image() -> None:
    """tkintermapview の request_image を「オーバーレイ 404 でも背景を残す」版へ差し替える。

    標準実装はオーバーレイ取得が失敗(404 → UnidentifiedImageError)すると背景タイルごと
    空タイル化するため、降水域外の座標が視野に入ると地図全体が灰色になる。ここではオーバー
    レイが取得できない座標では背景タイルのみを合成対象とし、地図が消えないようにする。
    プロセス内で1度だけ適用する(冪等)。
    """
    global _overlay_tolerant_patch_installed
    if _overlay_tolerant_patch_installed:
        return

    def request_image(self, zoom, x, y, db_cursor=None):
        # Snapshot the overlay generation (the URL template in effect when this
        # request started) so a stale in-flight request cannot overwrite a newer
        # frame's tile after the fact; see _generation_still_current for why this
        # is necessary (pre_cache thread race, gui/README.md).
        requested_generation = self.overlay_tile_server
        # Cap concurrent tile fetches; see _TILE_FETCH_CONCURRENCY for why this is
        # needed (tkintermapview's 25 worker threads otherwise flood the tile host).
        with _tile_fetch_semaphore:
            try:
                url = (
                    self.tile_server.replace("{x}", str(x)).replace("{y}", str(y)).replace("{z}", str(zoom))
                )
                image = Image.open(
                    requests.get(
                        url, stream=True, headers=_TILE_USER_AGENT, timeout=_TILE_FETCH_TIMEOUT_SEC
                    ).raw
                )

                if requested_generation is not None:
                    try:
                        # JMA hrpns is reliable only at zoom 10.
                        # For zoom > 10, over-zoom (fetch 10, crop & scale up).
                        # For 8 <= zoom < 10, under-zoom (fetch multiple 10s, stitch & scale down).
                        image_overlay = None
                        response_status = None

                        if zoom > 10:
                            dz = zoom - 10
                            overlay_zoom = 10
                            overlay_x = x >> dz
                            overlay_y = y >> dz
                            overlay_url = (
                                requested_generation.replace("{x}", str(overlay_x))
                                .replace("{y}", str(overlay_y))
                                .replace("{z}", str(overlay_zoom))
                            )
                            response = requests.get(
                                overlay_url,
                                stream=True,
                                headers=_TILE_USER_AGENT,
                                timeout=_TILE_FETCH_TIMEOUT_SEC,
                            )
                            response_status = response.status_code
                            if response_status == 200:
                                image_overlay = Image.open(response.raw).convert("RGBA")
                                ow, oh = image_overlay.size
                                crop_w = max(1, ow >> dz)
                                crop_h = max(1, oh >> dz)
                                sub_x = x - (overlay_x << dz)
                                sub_y = y - (overlay_y << dz)
                                left = sub_x * crop_w
                                top = sub_y * crop_h
                                image_overlay = image_overlay.crop((left, top, left + crop_w, top + crop_h))

                        elif 8 <= zoom < 10:
                            dz = 10 - zoom
                            side = 1 << dz
                            stitched = Image.new("RGBA", (256 * side, 256 * side), (0, 0, 0, 0))
                            has_any = False
                            for dy in range(side):
                                for dx in range(side):
                                    child_x = (x << dz) + dx
                                    child_y = (y << dz) + dy
                                    child_url = (
                                        requested_generation.replace("{x}", str(child_x))
                                        .replace("{y}", str(child_y))
                                        .replace("{z}", "10")
                                    )
                                    try:
                                        cr = requests.get(
                                            child_url,
                                            stream=True,
                                            headers=_TILE_USER_AGENT,
                                            timeout=_TILE_FETCH_TIMEOUT_SEC,
                                        )
                                        if cr.status_code == 200:
                                            c_img = Image.open(cr.raw).convert("RGBA")
                                            stitched.paste(c_img, (dx * 256, dy * 256))
                                            has_any = True
                                    except requests.exceptions.RequestException:
                                        pass
                            if has_any:
                                image_overlay = stitched
                                response_status = 200
                            else:
                                response_status = 404

                        else:
                            # zoom == 10 or zoom < 8 (too far to stitch, fallback to native)
                            overlay_url = (
                                requested_generation.replace("{x}", str(x))
                                .replace("{y}", str(y))
                                .replace("{z}", str(zoom))
                            )
                            response = requests.get(
                                overlay_url,
                                stream=True,
                                headers=_TILE_USER_AGENT,
                                timeout=_TILE_FETCH_TIMEOUT_SEC,
                            )
                            response_status = response.status_code
                            if response_status == 200:
                                image_overlay = Image.open(response.raw).convert("RGBA")

                        if response_status == 200 and image_overlay is not None:
                            if _generation_still_current(self, requested_generation):
                                _record_tile_max_intensity(self, requested_generation, x, y, image_overlay)
                            image = image.convert("RGBA")
                            if image_overlay.size != (self.tile_size, self.tile_size):
                                image_overlay = image_overlay.resize(
                                    (self.tile_size, self.tile_size), Image.LANCZOS
                                )
                            # Make rain clouds partially transparent (65% opacity) so the map underneath is visible
                            alpha = image_overlay.split()[3]
                            alpha = alpha.point(lambda p: int(p * 0.65))
                            image_overlay.putalpha(alpha)
                            
                            image.paste(image_overlay, (0, 0), image_overlay)
                        elif response_status == 404:
                            if _generation_still_current(self, requested_generation):
                                _record_tile_max_intensity(self, requested_generation, x, y, None)
                        else:
                            pass
                    except (PIL.UnidentifiedImageError, requests.exceptions.RequestException):
                        pass

                if self.running:
                    image_tk = ImageTk.PhotoImage(image)
                else:
                    return self.empty_tile_image

                if not _generation_still_current(self, requested_generation):
                    # The frame (validtime) or overlay changed while this request was
                    # in flight (e.g. slow tile host + a zoom/frame change in between).
                    # Do not let a stale composited tile overwrite the current one.
                    return image_tk

                self.tile_image_cache[f"{zoom}{x}{y}"] = image_tk
                return image_tk

            except PIL.UnidentifiedImageError:  # background tile itself does not exist
                if _generation_still_current(self, requested_generation):
                    self.tile_image_cache[f"{zoom}{x}{y}"] = self.empty_tile_image
                return self.empty_tile_image
            except requests.exceptions.ConnectionError:
                return self.empty_tile_image
            except Exception:
                return self.empty_tile_image
            finally:
                _decrement_pending_tiles(self)

    tkintermapview.TkinterMapView.request_image = request_image
    _overlay_tolerant_patch_installed = True


def _generation_still_current(map_widget, requested_generation) -> bool:
    """タイル取得開始時点のオーバーレイ世代(URLテンプレート文字列)が、まだ現在の
    世代と一致するかを返す。

    tkintermapview の pre_cache スレッド(周辺タイルの継続的な先読み)は取得中の
    ズームを都度 `round(self.zoom)` で参照するため、フレーム切替(validtime変更)で
    `tile_image_cache.clear()` した直後でも、clear() 前に開始された古い世代の
    request_image 呼び出しが後から完了してキャッシュ/最大降水強度トラッカーへ
    書き戻ることがある(実測で確認: フレーム切替3秒後に前フレームのタイルが2件
    キャッシュに復活)。取得完了時に世代を再確認し、不一致なら書き込みを破棄する
    ことでこの競合を防ぐ。
    """
    return map_widget.overlay_tile_server == requested_generation


def reset_max_intensity_tracker(map_widget) -> None:
    """最大降水強度トラッカーを現在の世代用にリセットする。

    フレーム切替・オーバーレイ再設定のたびに呼び、前の世代(古いvalidtime)の
    記録が新しい世代の集計に混入しないようにする(`_apply_frame` 等から呼ぶ)。
    """
    map_widget._am_tile_max_intensity = {}
    map_widget._am_tile_max_intensity_generation = map_widget.overlay_tile_server


def _record_tile_max_intensity(map_widget, requested_generation, x: int, y: int, overlay_image) -> None:
    """タイル(x,y)のオーバーレイ画像から降水強度の最大値を求め、ウィジェット単位の
    最大降水強度追跡辞書(_am_tile_max_intensity)を更新する(表示中の最大降水量表示用)。

    overlay_image が None(オーバーレイ404/取得失敗)ならそのタイルの寄与を 0.0 として扱う。
    ネットワーク通信は発生させない(取得済み画像の再利用のみ)。呼び出し側
    (request_image)が既に _generation_still_current で世代を確認済みであることを
    前提とするが、念のためここでも再確認する(defense in depth)。
    """
    if getattr(map_widget, "_am_tile_max_intensity_generation", None) != requested_generation:
        return
    tracker = map_widget._am_tile_max_intensity
    if overlay_image is None:
        tracker[(x, y)] = 0.0
        return
    # get_flattened_data() is the non-deprecated replacement for getdata() (Pillow 11+);
    # fall back for older Pillow versions that don't have it yet.
    pixels = (
        overlay_image.get_flattened_data()
        if hasattr(overlay_image, "get_flattened_data")
        else list(overlay_image.getdata())
    )
    tracker[(x, y)] = max_intensity_mmh_in_rgba_pixels(pixels)


def get_max_intensity_mmh_in_view(map_widget) -> float:
    """現在表示中の全タイルにおける最大降水強度[mm/h]を返す(データが無ければ0.0)。"""
    tracker = getattr(map_widget, "_am_tile_max_intensity", None)
    if not tracker:
        return 0.0
    visible_coords = _visible_tile_coords(map_widget)
    if not visible_coords:
        return max(tracker.values(), default=0.0)
    return max((tracker.get(coord, 0.0) for coord in visible_coords), default=0.0)


def get_tile_coverage_in_view(map_widget) -> tuple:
    """可視タイルのうち、取得(成功/404いずれか)を試行できた件数の割合を返す。

    (取得できた件数, 可視タイル総数) のタプル。「最大降水: なし」が実際に降水が
    無いのか、接続エラー等でタイル自体が取得できなかったのかを区別するために使う
    (request_image は接続エラー時に _record_tile_max_intensity を呼ばないため、
    トラッカーに記録が無い可視タイルは取得失敗とみなせる)。可視タイルが無ければ
    (0, 0) を返す。
    """
    tracker = getattr(map_widget, "_am_tile_max_intensity", None) or {}
    visible_coords = _visible_tile_coords(map_widget)
    if not visible_coords:
        return (0, 0)
    covered = sum(1 for coord in visible_coords if coord in tracker)
    return (covered, len(visible_coords))


def _visible_tile_coords(map_widget) -> set:
    canvas_tile_array = getattr(map_widget, "canvas_tile_array", None)
    if not canvas_tile_array:
        return set()
    return {
        canvas_tile.tile_name_position for column in canvas_tile_array for canvas_tile in column
    }


def _decrement_pending_tiles(map_widget) -> None:
    """読込中インジケータ用の残タスク数カウンタを1減らす(0未満にはしない)。"""
    pending = getattr(map_widget, "_am_tiles_pending", 0)
    map_widget._am_tiles_pending = max(0, pending - 1)


def _requeue_visible_tiles(map_widget) -> bool:
    """現在表示中の全タイルをローダキューへ積み直し、オーバーレイを再取得・再描画させる。

    tkintermapview は、キャッシュミス時のタイル再取得タスクを積むのを draw_zoom()
    (ズーム変更時)と行/列挿入時にしか行わない。set_overlay_tile_server() で validtime を
    変えて tile_image_cache.clear() しても、キャンバス上の各 CanvasTile は既に画像を保持
    しているため、draw_move() だけでは再取得が起きず、同一ズームでのフレーム切替や初期表示
    でオーバーレイが更新されない(降水があっても雨雲が出ない)。そこで可視タイルの座標を
    現在ズームで image_load_queue_tasks に直接積み、バックグラウンドローダに再取得させる。
    tkintermapview 内部の周期 update_canvas_tile_images() ループが再描画を行う。
    内部実装依存のためライブラリ更新時は要確認。

    canvas_tile_array が未構築(初期描画前)なら False を返す(タイルを積めなかった)。
    1枚以上積めたら True を返す。
    """
    canvas_tile_array = getattr(map_widget, "canvas_tile_array", None)
    if not canvas_tile_array:
        return False
    zoom = round(map_widget.zoom)
    requeued = False
    tile_count = 0
    for column in canvas_tile_array:
        for canvas_tile in column:
            x, y = canvas_tile.tile_name_position
            map_widget.image_load_queue_tasks.append(((zoom, x, y), canvas_tile))
            requeued = True
            tile_count += 1
    if requeued:
        # Track how many tiles are in flight so the GUI can show a loading indicator
        # (see _decrement_pending_tiles, called from the patched request_image).
        map_widget._am_tiles_pending = tile_count
        map_widget._am_tiles_total = tile_count
    return requeued


class MapTab:
    """気象庁降水ナウキャストの雨雲マップを表示するタブ。"""

    def __init__(self, parent: ctk.CTkFrame, app: "WeatherAlertApp"):
        self._app = app
        self._parent = parent
        self._frames: Optional[NowcastFrames] = None
        self._loading = False
        self._tile_loading_poll_active = False
        # Make tile compositing tolerant of missing (404) JMA overlay tiles so that
        # changing the zoom level does not blank out the whole map.
        _install_overlay_tolerant_request_image()
        self._build_widgets(parent)

    def _build_widgets(self, parent: ctk.CTkFrame) -> None:
        parent.grid_rowconfigure(1, weight=1)
        parent.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(parent, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        ctk.CTkLabel(header, text="雨雲マップ(気象庁ナウキャスト)", font=ctk.CTkFont(weight="bold")).pack(
            side="left"
        )
        self._reload_button = ctk.CTkButton(header, text="更新", width=80, command=self._on_reload_clicked)
        self._reload_button.pack(side="right")
        self._status_label = ctk.CTkLabel(header, text="", text_color="gray")
        self._status_label.pack(side="right", padx=8)
        self._max_intensity_label = ctk.CTkLabel(header, text="", text_color="gray")
        self._max_intensity_label.pack(side="right", padx=8)

        map_container = ctk.CTkFrame(parent, fg_color="transparent")
        map_container.grid(row=1, column=0, sticky="nsew", padx=8, pady=4)
        map_container.grid_rowconfigure(0, weight=1)
        map_container.grid_columnconfigure(0, weight=1)

        config = self._app.config_store.current
        self._map_widget = tkintermapview.TkinterMapView(map_container, corner_radius=0)
        self._map_widget.grid(row=0, column=0, sticky="nsew")
        self._map_widget.set_position(config.location.lat, config.location.lon)
        self._map_widget.set_zoom(_DEFAULT_ZOOM)
        self._location_marker = self._map_widget.set_marker(
            config.location.lat, config.location.lon, text="対象地点"
        )
        # Wrap set_zoom (covers mouse-wheel/+-button zoom, not just _apply_frame) so
        # the loading indicator also appears while zoom-triggered tile fetches are in
        # flight; otherwise the map shows blank not_loaded_tile_image placeholders
        # with no indication that anything is happening (looked like a bug: "縮尺を
        # 変えると雨雲が消える").
        self._wrap_map_widget_set_zoom()

        # Loading indicator: a thin progress bar overlaid on the map's bottom edge
        # (via place(), not grid(), so it floats above the map instead of competing
        # for the same cell) so it never covers the map's center. Hidden while idle.
        # determinate mode + a percentage label (per user request) so the user can
        # see actual progress rather than an indefinite animation.
        self._loading_bar = ctk.CTkProgressBar(map_container, height=16, mode="determinate")
        self._loading_bar.set(0.0)
        self._loading_percent_label = ctk.CTkLabel(
            map_container, text="", font=ctk.CTkFont(size=10), text_color="white"
        )

        controls = ctk.CTkFrame(parent, fg_color="transparent")
        controls.grid(row=2, column=0, sticky="ew", padx=8, pady=(4, 8))
        controls.grid_columnconfigure(1, weight=1)

        # Two-line label: "+N分" on top, "(HH:MM)" (JST) on the bottom row.
        self._time_label = ctk.CTkLabel(controls, text="+0分\n(--:--)", width=70, justify="center")
        self._time_label.grid(row=0, column=0, padx=(0, 8))
        self._time_slider = ctk.CTkSlider(
            controls, from_=0, to=11, number_of_steps=11, command=self._on_slider_moved
        )
        self._time_slider.set(0)
        self._time_slider.grid(row=0, column=1, sticky="ew")
        self._time_slider.configure(state="disabled")

    def on_shown(self) -> None:
        """タブが表示された時に MainWindow から呼ばれる。初回のみフレームを取得する。"""
        if self._frames is None and not self._loading:
            self._load_frames_async()

    def step_frame(self, delta: int) -> None:
        if self._frames is None:
            return
        current = int(round(self._time_slider.get()))
        new_index = max(0, min(len(self._frames.validtimes) - 1, current + delta))
        if new_index == current:
            return
        self._time_slider.set(new_index)
        self._apply_frame(new_index)

    def zoom_in(self) -> None:
        self._map_widget.set_zoom(self._map_widget.zoom + 1)

    def zoom_out(self) -> None:
        self._map_widget.set_zoom(self._map_widget.zoom - 1)

    def _wrap_map_widget_set_zoom(self) -> None:
        original_set_zoom = self._map_widget.set_zoom

        def wrapped_set_zoom(*args, **kwargs):
            original_set_zoom(*args, **kwargs)
            self._on_zoom_changed()

        self._map_widget.set_zoom = wrapped_set_zoom

    def _on_zoom_changed(self) -> None:
        # draw_zoom() (called synchronously by set_zoom) enqueues every cache-missed
        # visible tile into image_load_queue_tasks; its length right after set_zoom
        # returns is exactly the number of tiles now in flight for this zoom level.
        pending = len(self._map_widget.image_load_queue_tasks)
        if pending == 0:
            return  # every visible tile was already cached; nothing to wait for
        self._map_widget._am_tiles_pending = pending
        self._map_widget._am_tiles_total = pending
        self._show_loading_bar()
        self._start_tile_loading_poll()

    def _on_reload_clicked(self) -> None:
        if not self._loading:
            self._load_frames_async()

    def _load_frames_async(self) -> None:
        self._loading = True
        self._status_label.configure(text="取得中...")

        def worker() -> None:
            try:
                frames = self._app.fetch_nowcast_frames()
                self._schedule_on_main_thread(lambda: self._on_frames_loaded(frames))
            except SourceUnavailableError as error:
                message = str(error)
                self._schedule_on_main_thread(lambda: self._on_frames_failed(message))

        threading.Thread(target=worker, daemon=True).start()

    def _schedule_on_main_thread(self, callback) -> None:
        """バックグラウンドスレッドからメインスレッドへコールバックを渡す。

        ウィンドウが既に破棄されている場合(タブを開いた直後に閉じた等)は
        tkinter が RuntimeError/TclError を送出するため握り潰す。
        """
        try:
            self._parent.after(0, callback)
        except (RuntimeError, tk.TclError):
            pass

    def _on_frames_loaded(self, frames: NowcastFrames) -> None:
        self._loading = False
        self._frames = frames
        basetime_jst = to_jst(parse_jma_timestamp(frames.basetime))
        self._status_label.configure(text=f"基準時刻 {basetime_jst.strftime('%H:%M')}")
        self._time_slider.configure(state="normal", to=len(frames.validtimes) - 1)
        self._time_slider.set(0)
        self._apply_frame(0)

    def _on_frames_failed(self, message: str) -> None:
        self._loading = False
        self._status_label.configure(text="取得失敗")

    def _on_slider_moved(self, value: float) -> None:
        if self._frames is None:
            return
        self._apply_frame(int(round(value)))

    def _apply_frame(self, frame_index: int) -> None:
        frames = self._frames
        if frames is None or not (0 <= frame_index < len(frames.validtimes)):
            return

        validtime = frames.validtimes[frame_index]
        validtime_jst = to_jst(parse_jma_timestamp(validtime))
        self._time_label.configure(
            text=f"+{frame_index * _MINUTES_PER_FRAME}分\n({validtime_jst.strftime('%H:%M')})"
        )

        template = build_overlay_tile_url_template(frames.basetime, validtime)

        # Clear the coordinate-keyed tile cache so the new validtime's overlay is
        # actually fetched instead of reusing the previous frame's cached image.
        self._map_widget.tile_image_cache.clear()
        self._map_widget.set_overlay_tile_server(template)
        # Reset the max-intensity tracker for the new generation so stale (previous
        # validtime) per-tile values cannot be mixed into the new frame's max.
        reset_max_intensity_tracker(self._map_widget)
        # If the map's tile array isn't built yet (first frame applied right after the
        # tab is shown), retry shortly so the overlay is not silently dropped.
        if not _requeue_visible_tiles(self._map_widget):
            try:
                self._parent.after(100, lambda: self._apply_frame(frame_index))
            except (RuntimeError, tk.TclError):
                pass
            return

        self._show_loading_bar()
        self._start_tile_loading_poll()

    def _show_loading_bar(self) -> None:
        # Pinned to the bottom edge of the map container, spanning its width, so it
        # never covers the map's center (per user request). The percentage label is
        # centered on top of the bar.
        self._loading_bar.set(0.0)
        self._loading_bar.place(relx=0.0, rely=1.0, relwidth=1.0, anchor="sw", y=-2)
        self._loading_percent_label.configure(text="0%")
        self._loading_percent_label.place(relx=0.5, rely=1.0, anchor="s", y=-2)
        # Distinguish "still loading" from "loaded, no rain in view" (per user
        # request: it was unclear whether an empty-looking map was a bug or just
        # an area/zoom with no precipitation).
        self._max_intensity_label.configure(text="最大降水: 取得中...")

    def _hide_loading_bar(self) -> None:
        self._loading_bar.place_forget()
        self._loading_percent_label.place_forget()

    def _start_tile_loading_poll(self) -> None:
        if self._tile_loading_poll_active:
            return
        self._tile_loading_poll_active = True
        self._poll_tile_loading()

    def _poll_tile_loading(self) -> None:
        pending = getattr(self._map_widget, "_am_tiles_pending", 0)
        total = getattr(self._map_widget, "_am_tiles_total", 0)
        if pending > 0:
            done = max(0, total - pending)
            percent = int(done / total * 100) if total > 0 else 0
            self._loading_bar.set(percent / 100)
            self._loading_percent_label.configure(text=f"{percent}%")
            try:
                self._parent.after(_LOADING_POLL_INTERVAL_MS, self._poll_tile_loading)
            except (RuntimeError, tk.TclError):
                self._tile_loading_poll_active = False
            return

        self._tile_loading_poll_active = False
        self._hide_loading_bar()
        self._refresh_max_intensity_label()

    def _refresh_max_intensity_label(self) -> None:
        covered, total = get_tile_coverage_in_view(self._map_widget)
        max_mmh = get_max_intensity_mmh_in_view(self._map_widget)
        if total > 0 and covered == 0:
            # No visible tile could be fetched at all (connection errors etc.) —
            # distinct from "fetched successfully, zero precipitation" so the user
            # doesn't mistake a network problem for an empty map.
            self._max_intensity_label.configure(text="最大降水: 取得失敗")
        elif max_mmh <= 0.0:
            self._max_intensity_label.configure(text="最大降水: なし")
        elif covered < total:
            self._max_intensity_label.configure(text=f"最大降水: {max_mmh:.1f} mm/h(一部未取得)")
        else:
            self._max_intensity_label.configure(text=f"最大降水: {max_mmh:.1f} mm/h")
