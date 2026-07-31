from pathlib import Path

import pytest

from alert_weather.notify.base import Priority
from alert_weather.notify.phrases import PhraseBook, PhraseResolutionError

MASTER_YAML = """
phrases:
  greeting:
    text: "こんにちは"
    chime: info
    prewarm: true
  countdown:
    text: "あと{minutes}分です"
    slots:
      minutes: [10, 5]
    chime: urgent
    prewarm: true
  dynamic_only:
    text: "動的な文言です"
    chime: none
    prewarm: false
"""


class FakeAudioGenerator:
    def __init__(self, *, should_succeed=True):
        self.should_succeed = should_succeed
        self.calls = []

    def generate_speech(self, text, speaker, output_dir, filename):
        self.calls.append(text)
        if not self.should_succeed:
            return None
        path = Path(output_dir) / filename
        path.write_bytes(b"fake-wav-bytes")
        return str(path)


@pytest.fixture
def phrase_book(tmp_path):
    master_path = tmp_path / "voice_master.yaml"
    master_path.write_text(MASTER_YAML, encoding="utf-8")
    cache_dir = tmp_path / "cache"
    chime_paths = {"info": tmp_path / "info.wav", "urgent": tmp_path / "urgent.wav"}
    generator = FakeAudioGenerator()
    book = PhraseBook(
        master_path=master_path,
        cache_dir=cache_dir,
        chime_paths=chime_paths,
        audio_generator=generator,
        speaker=1,
    )
    return book, generator, cache_dir


def test_resolve_static_phrase_includes_chime_and_wav(phrase_book):
    book, generator, _ = phrase_book
    announcement = book.resolve("greeting", priority=Priority.HALFDAY)
    assert announcement.text == "こんにちは"
    assert len(announcement.wav_parts) == 2
    assert "info.wav" in announcement.wav_parts[0]
    assert generator.calls == ["こんにちは"]


def test_resolve_uses_cache_on_second_call(phrase_book):
    book, generator, _ = phrase_book
    book.resolve("greeting", priority=Priority.HALFDAY)
    book.resolve("greeting", priority=Priority.HALFDAY)
    assert generator.calls == ["こんにちは"]  # second call hits the cache, no synthesis


def test_resolve_with_slots_renders_template(phrase_book):
    book, _, _ = phrase_book
    announcement = book.resolve("countdown", priority=Priority.COUNTDOWN, minutes=10)
    assert announcement.text == "あと10分です"


def test_resolve_freeform_without_chime_mapping_skips_chime(phrase_book):
    book, _, _ = phrase_book
    announcement = book.resolve_freeform("任意の文章です", chime="unknown_chime_key", priority=Priority.HALFDAY)
    assert len(announcement.wav_parts) == 1


def test_set_chime_path_overrides_wav(phrase_book):
    book, _, _ = phrase_book
    book.set_chime_path("info", Path("/custom/my_info.wav"))
    announcement = book.resolve("greeting", priority=Priority.HALFDAY)
    assert len(announcement.wav_parts) == 2
    assert "my_info.wav" in announcement.wav_parts[0]


def test_set_chime_path_none_removes_chime(phrase_book):
    book, _, _ = phrase_book
    book.set_chime_path("info", None)
    announcement = book.resolve("greeting", priority=Priority.HALFDAY)
    # With no chime mapped, only the synthesized speech WAV remains.
    assert len(announcement.wav_parts) == 1


def test_with_repeat_replays_body_without_repeating_chime(phrase_book):
    book, _, _ = phrase_book
    body = book.resolve("greeting", priority=Priority.HALFDAY)  # [info chime, speech]
    notice = book.resolve_freeform("繰り返します。", chime="none", priority=Priority.HALFDAY)
    chime, speech = body.wav_parts
    notice_wav = notice.wav_parts[0]

    repeated = book.with_repeat(body, notice)

    assert repeated.text == "こんにちは繰り返します。"
    # chime once at the front; the spoken body (not the chime) is replayed at the end.
    assert list(repeated.wav_parts) == [chime, speech, notice_wav, speech]
    assert list(repeated.wav_parts).count(chime) == 1
    assert repeated.priority == body.priority


def test_combine_merges_wav_parts_and_text(phrase_book):
    book, _, _ = phrase_book
    a = book.resolve("greeting", priority=Priority.HALFDAY)
    b = book.resolve_freeform("追加の文章", chime="none", priority=Priority.HALFDAY)
    combined = book.combine(a, b, priority=Priority.RAIN_NOW)
    assert combined.text == "こんにちは追加の文章"
    assert combined.wav_parts == list(a.wav_parts) + list(b.wav_parts)
    assert combined.priority == Priority.RAIN_NOW


def test_prewarm_generates_all_combinations(phrase_book):
    book, generator, _ = phrase_book
    failed = book.prewarm()
    assert failed == []
    assert "こんにちは" in generator.calls
    assert "あと10分です" in generator.calls
    assert "あと5分です" in generator.calls
    assert "動的な文言です" not in generator.calls  # prewarm=false entries are excluded


def test_prewarm_reports_failed_phrase_ids_when_synthesis_fails(tmp_path):
    master_path = tmp_path / "voice_master.yaml"
    master_path.write_text(MASTER_YAML, encoding="utf-8")
    generator = FakeAudioGenerator(should_succeed=False)
    book = PhraseBook(
        master_path=master_path,
        cache_dir=tmp_path / "cache",
        chime_paths={},
        audio_generator=generator,
        speaker=1,
    )
    failed = book.prewarm()
    assert "greeting" in failed
    assert "countdown" in failed


def test_resolve_raises_when_no_cache_and_synthesis_fails(tmp_path):
    master_path = tmp_path / "voice_master.yaml"
    master_path.write_text(MASTER_YAML, encoding="utf-8")
    generator = FakeAudioGenerator(should_succeed=False)
    book = PhraseBook(
        master_path=master_path,
        cache_dir=tmp_path / "cache",
        chime_paths={},
        audio_generator=generator,
        speaker=1,
    )
    with pytest.raises(PhraseResolutionError):
        book.resolve("greeting", priority=Priority.HALFDAY)
