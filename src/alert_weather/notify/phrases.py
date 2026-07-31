"""テキストマスタ(voice_master.yaml)に基づく通知文言の解決・音声キャッシュ管理。

音声生成方式は「都度合成+永続キャッシュ+プリウォーム」。
voice_master.yaml が全通知文言の唯一の情報源であり(FR-3.6)、
本モジュール経由でのみ Announcement を組み立てる。
"""

from __future__ import annotations

import hashlib
import itertools
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Protocol

import yaml

from alert_weather.notify.base import Announcement, Priority

logger = logging.getLogger(__name__)


class PhraseResolutionError(Exception):
    """音声合成・キャッシュのいずれからも音声を用意できなかったことを表す。"""


class AudioGeneratorModule(Protocol):
    """util_audio_generator が満たすべきインターフェース(型検査用)。"""

    def generate_speech(self, text: str, speaker: int, output_dir: str, filename: str) -> Optional[str]: ...


class _NullAudioGenerator:
    """util_audio_generator が利用できない環境向けの合成無効化スタブ。"""

    def generate_speech(self, text: str, speaker: int, output_dir: str, filename: str) -> Optional[str]:
        return None


def load_audio_generator_module(module_dir: Path) -> AudioGeneratorModule:
    """util_audio_generator を動的にimportする。失敗時は合成無効のスタブへフォールバックする。

    ImportError に加えて OSError も捕捉する(依存モジュールがネイティブ
    ライブラリの解決に失敗した場合は OSError になるため)。
    """
    module_dir_str = str(module_dir.resolve())
    if module_dir_str not in sys.path:
        sys.path.insert(0, module_dir_str)
    try:
        import util_audio_generator  # type: ignore

        return util_audio_generator
    except (ImportError, OSError) as error:
        logger.warning("util_audio_generator を読み込めません(%s)。動的な音声合成は無効化されます。", error)
        return _NullAudioGenerator()


@dataclass(frozen=True)
class PhraseDefinition:
    """voice_master.yaml の1エントリ。"""

    text_template: str
    chime: str
    prewarm: bool
    slot_values: Dict[str, List[Any]]


def _load_phrase_definitions(master_path: Path) -> Dict[str, PhraseDefinition]:
    raw = yaml.safe_load(master_path.read_text(encoding="utf-8"))
    return {
        phrase_id: PhraseDefinition(
            text_template=entry["text"],
            chime=entry.get("chime", "none"),
            prewarm=bool(entry.get("prewarm", False)),
            slot_values=entry.get("slots", {}),
        )
        for phrase_id, entry in raw["phrases"].items()
    }


def _enumerate_slot_combinations(slot_values: Dict[str, List[Any]]) -> Iterator[Dict[str, Any]]:
    if not slot_values:
        yield {}
        return
    keys = list(slot_values.keys())
    for combination in itertools.product(*(slot_values[key] for key in keys)):
        yield dict(zip(keys, combination))


class PhraseBook:
    """テキストマスタを参照して通知文言をAnnouncementへ解決するクラス。"""

    def __init__(
        self,
        *,
        master_path: Path,
        cache_dir: Path,
        chime_paths: Dict[str, Path],
        audio_generator: AudioGeneratorModule,
        speaker: int,
    ):
        self._phrases = _load_phrase_definitions(master_path)
        self._cache_dir = cache_dir
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._chime_paths = chime_paths
        self._audio_generator = audio_generator
        self._speaker = speaker

    def has_phrase(self, phrase_id: str) -> bool:
        """phrase_id がテキストマスタに定義されているかを返す(起動時の整合検証用)。"""
        return phrase_id in self._phrases

    def set_chime_path(self, chime: str, path: Optional[Path]) -> None:
        """チャイム識別子(info/urgent 等)に対応するWAVパスを実行中に差し替える。

        設定変更(GUI設定タブ/IPC set_config)を再起動なしで反映するために使う。
        path が None の場合はそのチャイムを未設定(前置なし)にする。
        """
        if path is None:
            self._chime_paths.pop(chime, None)
        else:
            self._chime_paths[chime] = path

    def resolve(self, phrase_id: str, *, priority: Priority, **slot_values: Any) -> Announcement:
        """phrase_id と可変部の値から Announcement を組み立てる。"""
        definition = self._phrases[phrase_id]
        text = definition.text_template.format(**slot_values)
        return self.resolve_freeform(text, chime=definition.chime, priority=priority)

    def resolve_freeform(self, text: str, *, chime: str, priority: Priority) -> Announcement:
        """マスタを経由しない動的テキスト(G2の理由文等)を Announcement へ解決する。"""
        wav_path = self._get_or_synthesize(text)
        wav_parts = []
        chime_path = self._chime_paths.get(chime)
        if chime_path is not None:
            wav_parts.append(str(chime_path))
        wav_parts.append(str(wav_path))
        return Announcement(text=text, wav_parts=wav_parts, priority=priority)

    def with_repeat(self, announcement: Announcement, repeat_notice: Announcement) -> Announcement:
        """本文を2度読む通知を組み立てる。

        構造は `[元のwav_parts] + [repeat_notice] + [本文の音声部分のみ]`。
        2回目にチャイムを鳴らさないため、元の wav_parts からチャイム(=登録済み
        chime_paths のいずれか)を除いた音声部分だけを繰り返す。text 末尾には
        repeat_notice のテキストを付す(本文全体は二重化しない)。
        """
        chime_values = {str(path) for path in self._chime_paths.values()}
        speech_parts = [part for part in announcement.wav_parts if part not in chime_values]
        wav_parts = [*announcement.wav_parts, *repeat_notice.wav_parts, *speech_parts]
        text = f"{announcement.text}{repeat_notice.text}"
        return Announcement(text=text, wav_parts=wav_parts, priority=announcement.priority)

    def combine(self, *announcements: Announcement, priority: Priority) -> Announcement:
        """複数の Announcement を1つに連結する(例: カウントダウン文+雷注意報付加句)。"""
        wav_parts: List[str] = []
        for announcement in announcements:
            wav_parts.extend(announcement.wav_parts)
        text = "".join(announcement.text for announcement in announcements)
        return Announcement(text=text, wav_parts=wav_parts, priority=priority)

    def prewarm(self) -> List[str]:
        """prewarm対象の全文言のキャッシュを事前生成し、合成できなかった文言IDを返す。

        戻り値は重複なし(スロットを持つ文言は組合せごとに失敗し得るため)。
        """
        failed_phrase_ids: List[str] = []
        for phrase_id, definition in self._phrases.items():
            if not definition.prewarm:
                continue
            for slot_values in _enumerate_slot_combinations(definition.slot_values):
                text = definition.text_template.format(**slot_values)
                try:
                    self._get_or_synthesize(text)
                except PhraseResolutionError:
                    if phrase_id not in failed_phrase_ids:
                        failed_phrase_ids.append(phrase_id)
        return failed_phrase_ids

    def _get_or_synthesize(self, text: str) -> Path:
        cache_key = hashlib.sha1(f"{self._speaker}:{text}".encode("utf-8")).hexdigest()
        cached_path = self._cache_dir / f"{cache_key}.wav"
        if cached_path.exists():
            return cached_path

        generated_path = self._audio_generator.generate_speech(
            text, speaker=self._speaker, output_dir=str(self._cache_dir), filename=f"{cache_key}.wav"
        )
        if generated_path:
            return Path(generated_path)

        raise PhraseResolutionError(f"could not synthesize or find cached audio for: {text!r}")
