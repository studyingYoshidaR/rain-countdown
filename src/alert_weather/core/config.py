"""設定ファイル(config.yaml)の読込・検証・永続化を行うモジュール。

読み込んだ設定は不変(frozen dataclass)のスナップショットとして公開する。
`ConfigStore.set_location` 等の更新操作は、スナップショット全体を
新しいインスタンスに差し替えることで、部分更新による不整合を避ける。
"""

from __future__ import annotations

import logging
import shutil
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.scalarstring import DoubleQuotedScalarString


logger = logging.getLogger(__name__)


class ConfigError(Exception):
    """設定ファイルの読込・検証エラー。"""


def ensure_config_exists(config_path: Path) -> None:
    """config.yaml が無ければ同ディレクトリの config.example.yaml から生成する。

    config.yaml は端末固有設定を保持するため git 追跡対象外(.gitignore)。初回起動や
    新規クローン時にテンプレートから自動生成することで、手動コピー無しで起動できる。
    テンプレートも無い場合は何もしない(呼び出し側の ConfigStore が明示的なエラーを出す)。
    """
    if config_path.exists():
        return
    template_path = config_path.parent / "config.example.yaml"
    if not template_path.exists():
        return
    shutil.copyfile(template_path, config_path)
    logger.info("config.yaml が無いため config.example.yaml から生成しました: %s", config_path)


@dataclass(frozen=True)
class LocationConfig:
    lat: float
    lon: float
    jma_forecast_area: str
    jma_forecast_subarea: str
    jma_city_code: str


@dataclass(frozen=True)
class CountdownConfig:
    rain_threshold_mmh: float
    stages_min: tuple[int, ...]
    pixel_window: int
    notify_cancel: bool


@dataclass(frozen=True)
class QuietSuppressionConfig:
    """抑止時間帯中に抑止する通知種別ごとのフラグ(True = 抑止する)。"""

    countdown_stage: bool
    rain_started: bool
    onset_cancelled: bool
    thunder_started: bool
    thunder_cleared: bool
    halfday: bool
    system: bool


@dataclass(frozen=True)
class QuietHoursConfig:
    """夜間などの通知抑止時間帯の設定(FR-1.6)。"""

    enabled: bool
    window_jst: tuple[str, str]
    suppress: QuietSuppressionConfig
    strong_rain_override_enabled: bool
    strong_rain_override_mmh: float


@dataclass(frozen=True)
class ThunderConfig:
    enabled: bool
    poll_minutes: int
    notify_clear: bool


@dataclass(frozen=True)
class HalfdayForecastConfig:
    run_times_jst: tuple[str, ...]
    run_window_hours: int
    catchup_minutes: int
    high_total_mm: float
    high_pop_percent: float
    cond_total_mm: float
    cond_pop_percent: float


@dataclass(frozen=True)
class AudioConfig:
    volume: int
    speaker: int
    assets_dir: str
    module_dir: str
    device_name: Optional[str]
    # Chime WAV overrides. None/empty means "use the bundled default"
    # (assets/voice/chime_info.wav / chime_urgent.wav). Resolved in wx_app.
    chime_info_path: Optional[str]
    chime_urgent_path: Optional[str]


@dataclass(frozen=True)
class IpcConfig:
    port: int


@dataclass(frozen=True)
class GuiConfig:
    show_on_start: bool
    update_interval_ms: int


@dataclass(frozen=True)
class HttpConfig:
    user_agent: str
    timeout_sec: int
    retries: int


@dataclass(frozen=True)
class SimulationConfig:
    """実データ取得を経由せず通知経路を疑似発火する機能の設定。"""

    enabled: bool


@dataclass(frozen=True)
class AppConfig:
    location: LocationConfig
    countdown: CountdownConfig
    quiet_hours: QuietHoursConfig
    thunder: ThunderConfig
    halfday_forecast: HalfdayForecastConfig
    audio: AudioConfig
    ipc: IpcConfig
    gui: GuiConfig
    http: HttpConfig
    simulation: SimulationConfig


def _resolve_platform_audio(raw_audio: dict[str, Any]) -> AudioConfig:
    platform_key = "win32" if sys.platform.startswith("win") else "linux"
    platform_block = raw_audio.get(platform_key, {})
    return AudioConfig(
        volume=raw_audio["volume"],
        speaker=int(raw_audio["speaker"]),
        assets_dir=raw_audio["assets_dir"],
        module_dir=platform_block["module_dir"],
        device_name=platform_block.get("device_name"),
        chime_info_path=raw_audio.get("chime_info_path") or None,
        chime_urgent_path=raw_audio.get("chime_urgent_path") or None,
    )


def _parse_quiet_hours(raw_quiet: dict[str, Any]) -> QuietHoursConfig:
    suppress_raw = raw_quiet["suppress"]
    return QuietHoursConfig(
        enabled=bool(raw_quiet["enabled"]),
        window_jst=tuple(raw_quiet["window_jst"]),
        suppress=QuietSuppressionConfig(
            countdown_stage=bool(suppress_raw["countdown_stage"]),
            rain_started=bool(suppress_raw["rain_started"]),
            onset_cancelled=bool(suppress_raw["onset_cancelled"]),
            thunder_started=bool(suppress_raw["thunder_started"]),
            thunder_cleared=bool(suppress_raw["thunder_cleared"]),
            halfday=bool(suppress_raw["halfday"]),
            system=bool(suppress_raw["system"]),
        ),
        strong_rain_override_enabled=bool(raw_quiet["strong_rain_override_enabled"]),
        strong_rain_override_mmh=float(raw_quiet["strong_rain_override_mmh"]),
    )


def _parse(raw: dict[str, Any]) -> AppConfig:
    location_raw = raw["location"]
    countdown_raw = raw["countdown"]
    thunder_raw = raw["thunder"]
    halfday_raw = raw["halfday_forecast"]

    return AppConfig(
        location=LocationConfig(
            lat=float(location_raw["lat"]),
            lon=float(location_raw["lon"]),
            jma_forecast_area=str(location_raw["jma_forecast_area"]),
            jma_forecast_subarea=str(location_raw["jma_forecast_subarea"]),
            jma_city_code=str(location_raw["jma_city_code"]),
        ),
        countdown=CountdownConfig(
            rain_threshold_mmh=float(countdown_raw["rain_threshold_mmh"]),
            stages_min=tuple(countdown_raw["stages_min"]),
            pixel_window=int(countdown_raw["pixel_window"]),
            notify_cancel=bool(countdown_raw["notify_cancel"]),
        ),
        quiet_hours=_parse_quiet_hours(raw["quiet_hours"]),
        thunder=ThunderConfig(
            enabled=bool(thunder_raw["enabled"]),
            poll_minutes=int(thunder_raw["poll_minutes"]),
            notify_clear=bool(thunder_raw["notify_clear"]),
        ),
        halfday_forecast=HalfdayForecastConfig(
            run_times_jst=tuple(halfday_raw["run_times_jst"]),
            run_window_hours=int(halfday_raw["run_window_hours"]),
            catchup_minutes=int(halfday_raw["catchup_minutes"]),
            high_total_mm=float(halfday_raw["high_total_mm"]),
            high_pop_percent=float(halfday_raw["high_pop_percent"]),
            cond_total_mm=float(halfday_raw["cond_total_mm"]),
            cond_pop_percent=float(halfday_raw["cond_pop_percent"]),
        ),
        audio=_resolve_platform_audio(raw["audio"]),
        ipc=IpcConfig(port=int(raw["ipc"]["port"])),
        gui=GuiConfig(
            show_on_start=bool(raw["gui"]["show_on_start"]),
            update_interval_ms=int(raw["gui"]["update_interval_ms"]),
        ),
        http=HttpConfig(
            user_agent=str(raw["http"]["user_agent"]),
            timeout_sec=int(raw["http"]["timeout_sec"]),
            retries=int(raw["http"]["retries"]),
        ),
        simulation=SimulationConfig(enabled=bool(raw["simulation"]["enabled"])),
    )


def validate_location(lat: float, lon: float) -> None:
    """緯度経度が有効範囲内かを検証する。範囲外なら ConfigError を送出する。"""
    if not (-90.0 <= lat <= 90.0):
        raise ConfigError(f"lat must be within [-90, 90]: {lat}")
    if not (-180.0 <= lon <= 180.0):
        raise ConfigError(f"lon must be within [-180, 180]: {lon}")


class ConfigStore:
    """設定ファイルを読み込み、実行中の変更・永続化・再読込を管理するクラス。"""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()
        self._raw: dict[str, Any] = {}
        self._current: AppConfig
        self._mtime: float = -1.0
        self._load_from_disk()

    @property
    def current(self) -> AppConfig:
        """現在有効な設定のスナップショットを返す。"""
        with self._lock:
            return self._current

    def _load_from_disk(self) -> None:
        text = self._path.read_text(encoding="utf-8")
        raw = yaml.safe_load(text)
        if not isinstance(raw, dict):
            raise ConfigError(f"invalid config file (not a mapping): {self._path}")
        self._raw = raw
        self._current = _parse(raw)
        self._mtime = self._path.stat().st_mtime

    def reload_if_changed(self) -> bool:
        """ファイルの更新時刻が変わっていれば再読込する。再読込したら True を返す。"""
        with self._lock:
            current_mtime = self._path.stat().st_mtime
            if current_mtime == self._mtime:
                return False
            self._load_from_disk()
            return True

    def set_location(self, lat: float, lon: float) -> AppConfig:
        """対象地点を変更し、ファイルへ永続化した上で新しい設定を返す。"""
        validate_location(lat, lon)
        return self.set_config({"location.lat": lat, "location.lon": lon})

    def set_config(self, updates: dict[str, Any]) -> AppConfig:
        """設定項目をドット区切りパスで指定して更新し、ファイルへ永続化した上で新しい設定を返す。

        コメント・キー順を保持するため、ファイル全体の書き換えには ruamel.yaml の
        round-trip ロード/ダンプを使う(通常の yaml.safe_load はコメントを破棄するため)。
        更新後は `_parse` を通して型・範囲を検証し、不正値ならファイルへ書き戻す前に
        ConfigError を送出する。
        """
        with self._lock:
            ruamel = YAML()
            ruamel.preserve_quotes = True
            document = ruamel.load(self._path.read_text(encoding="utf-8"))

            for dotted_key, value in updates.items():
                _set_nested(document, dotted_key.split("."), value)

            candidate_raw = _to_plain_dict(document)
            try:
                candidate_config = _parse(candidate_raw)
            except (KeyError, TypeError, ValueError) as error:
                raise ConfigError(f"invalid config value: {error}") from error

            with self._path.open("w", encoding="utf-8") as f:
                ruamel.dump(document, f)

            self._raw = candidate_raw
            self._current = candidate_config
            self._mtime = self._path.stat().st_mtime
            return self._current


def _set_nested(document: Any, key_path: list[str], value: Any) -> None:
    """key_path(例: ["quiet_hours", "suppress", "halfday"])を辿って末端の値を差し替える。"""
    node = document
    for key in key_path[:-1]:
        if key not in node:
            raise ConfigError(f"config key not found: {'.'.join(key_path)}")
        node = node[key]
    last_key = key_path[-1]
    if last_key not in node:
        raise ConfigError(f"config key not found: {'.'.join(key_path)}")

    existing = node[last_key]
    if isinstance(value, list) and isinstance(existing, list):
        _replace_sequence_contents(existing, [_quote_strings(item) for item in value])
        return

    node[last_key] = _quote_strings(value)


def _replace_sequence_contents(existing: Any, new_items: list) -> None:
    """CommentedSeq の中身だけを差し替え、末尾要素に付随するコメントを保持する。

    ruamel.yaml は「シーケンス直後に続く次キーのコメント」を、シーケンス自身の
    `ca.items[末尾要素のインデックス]` に記録している。単純に新しい list へ
    差し替えるとこのメタデータごと失われ、コメントが黙って消える
    (例: quiet_hours.window_jst の直後の suppress: 前コメント)。
    そのため、更新前の末尾コメントを退避し、クリア後に新しい末尾インデックスへ
    付け替える。
    """
    old_last_index = len(existing) - 1
    saved_comment_tokens = getattr(existing, "ca", None).items.get(old_last_index) if hasattr(existing, "ca") else None

    existing.clear()
    existing.extend(new_items)

    if saved_comment_tokens is not None and hasattr(existing, "ca") and existing:
        new_last_index = len(existing) - 1
        existing.ca.items[new_last_index] = saved_comment_tokens


def _quote_strings(value: Any) -> Any:
    """文字列値をダブルクォート付きで出力させる(例: "06:00" が60進数と誤解釈されるのを防ぐ)。"""
    if isinstance(value, str):
        return DoubleQuotedScalarString(value)
    if isinstance(value, list):
        return [_quote_strings(item) for item in value]
    return value


def _to_plain_dict(node: Any) -> Any:
    """ruamel.yamlのCommentedMap/CommentedSeqを通常のdict/listへ変換する(_parseへ渡すため)。"""
    if isinstance(node, dict):
        return {key: _to_plain_dict(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_to_plain_dict(item) for item in node]
    return node
