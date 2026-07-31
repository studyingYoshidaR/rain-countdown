"""通知済み状態などをJSONファイルへ永続化する汎用ストア。

ドメイン固有の状態(カウントダウンの通知段階、雷注意報の発表状況等)の
定義は各モジュール側の責務とし、本モジュールは
「キーに対する値の読み書きと永続化」のみを担う。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any


class StateStore:
    """JSONファイルをバックエンドとするキーバリューストア。"""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()
        self._data: dict[str, Any] = self._read()

    def _read(self) -> dict[str, Any]:
        if not self._path.exists():
            return {}
        text = self._path.read_text(encoding="utf-8")
        if not text.strip():
            return {}
        return json.loads(text)

    def get(self, key: str, default: Any = None) -> Any:
        """key に対応する値を返す。存在しなければ default を返す。"""
        with self._lock:
            return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        """key に value を設定し、直ちにファイルへ永続化する。"""
        with self._lock:
            self._data[key] = value
            self._write()

    def delete(self, key: str) -> None:
        """key を削除する。存在しない場合は何もしない。"""
        with self._lock:
            self._data.pop(key, None)
            self._write()

    def _write(self) -> None:
        # Write via a temp file and atomic replace so a crash mid-write cannot
        # leave a corrupted state file behind.
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp_path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, self._path)
