"""気象庁 警報・注意報JSON(r8)から雷注意報の発表状況を取得する(DS6)。

2026-07-24 エンドポイント移行対応:
- 旧パス `/bosai/warning/data/warning/{office}.json` はJSON構造が
  `{"areaTypes": [...]}` の単一オブジェクトだったが、2026-05-28を最後に更新停止した
  (Last-Modified が凍結)。気象庁は `/bosai/warning/data/r8/{office}.json` へ移行済み。
- 新(r8)フォーマットの実データ確認済み(東京都 130000.json):
  - トップレベルは**バルティンの配列**。各要素は `reportDatetime`・`dataTypeCode`・
    `warning` を持つ。同一府県予報区でも警報種別ごとに別バルティン(別 `dataTypeCode`)
    に分かれて配信される。
  - 市町村単位の発表状況は `warning.class20Items[]` にあり、市町村コードは `areaCode`
    (千代田区 "1310100" 等)。各 `kinds[]` が `code`(種別)・`status`(発表/継続/解除/
    「発表警報・注意報はなし」)を持つ。
  - 雷注意報の種別コードは "14"(発表中実データで確認済み)。**雷はメインの気象警報・
    注意報バルティンではなく、雷・突風等をまとめた別バルティンに入るため、配列全体を
    走査する必要がある**(先頭要素だけでは取りこぼす)。

2026-07-24 鮮度チェック追加の経緯:
  上記エンドポイント移行は、旧エンドポイントが2026-05-28を最後に約2ヶ月間
  静かに更新停止していたにもかかわらず、HTTP 200 + 旧スキーマ通りのJSONを返し
  続けていたため、ユーザ報告(実際は雷注意報発表中なのに「なし」と表示)で発覚した。
  警報バルティンは変更があった時のみ再発表され、平常時は市町村・種別ごとに
  数週間 reportDatetime が動かないことがある(実データで最大約3週間の間隔を確認)。
  そのため「対象市町村の再発表間隔」ではなく「ドキュメント全体(全バルティン)中の
  最新 reportDatetime」を鮮度指標とし、それが _MAX_REPORT_AGE を超えて古い場合のみ
  異常とみなす(= 東京都全域でどの警報種別も長期間再発表されていない状態)。
  30日という値は、今回の実際の障害(約57日間凍結)より十分早く検知できる一方、
  実データで確認した平常時の最大再発表間隔(約3週間)より長く取ることで誤検知を
  避ける狙いの初期値であり、実運用での観測に基づく調整を要する(未検証の推定値)。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional

import requests

from alert_weather.core.timeutil import is_stale, utc_now
from alert_weather.datasources.base import SourceUnavailableError

_BASE_URL = "https://www.jma.go.jp/bosai/warning/data/r8"
_THUNDER_WARNING_CODE = "14"
# 有効(発表中)とみなす status。これ以外(「解除」「発表警報・注意報はなし」)は無効。
_ACTIVE_STATUSES = frozenset({"発表", "継続"})
# ドキュメント全体(全バルティン)中の最新 reportDatetime がこれより古ければ
# エンドポイント/配信の静かな更新停止とみなす(未検証の推定値。上記docstring参照)。
_MAX_REPORT_AGE = timedelta(days=30)


class ThunderWarningSource:
    """気象庁 警報・注意報JSON(r8)から対象市町村の雷注意報発表状況を取得する。"""

    def __init__(self, *, user_agent: str, timeout_sec: float = 10.0, session: Optional[requests.Session] = None):
        self._timeout_sec = timeout_sec
        self._session = session or requests.Session()
        self._session.headers["User-Agent"] = user_agent

    def fetch_is_active(self, office_code: str, city_code: str) -> bool:
        """対象市町村で雷注意報が現在発表中かを返す。

        Args:
            office_code: 府県予報区(気象台)コード。r8のファイル名に用いる(例: 東京都 "130000")。
            city_code: 市町村コード。`class20Items[].areaCode` と照合する(例: 千代田区 "1310100")。

        Returns:
            雷注意報が発表中(status が発表/継続)なら True。

        Raises:
            SourceUnavailableError: 取得失敗、対象市町村がドキュメントに存在しない場合、
                またはドキュメント全体が長期間更新されていない(鮮度異常)場合。
        """
        try:
            document = self._get_json(f"{_BASE_URL}/{office_code}.json")
        except requests.RequestException as error:
            raise SourceUnavailableError(f"warning fetch failed: {error}") from error

        bulletins = _as_bulletins(document)
        _check_freshness(bulletins)

        city_found = False
        latest_report: Optional[datetime] = None
        latest_active = False

        for bulletin in bulletins:
            report_time = _parse_report_time(bulletin.get("reportDatetime"))
            for area in _class20_items(bulletin):
                if area.get("areaCode") != city_code:
                    continue
                city_found = True
                for kind in area.get("kinds", []):
                    if kind.get("code") != _THUNDER_WARNING_CODE:
                        continue
                    # 同一コードが複数バルティンに現れうるため、最新の報告を採用する
                    # (古いバルティンの「継続」より新しいバルティンの「解除」を優先)。
                    if latest_report is None or (report_time is not None and report_time >= latest_report):
                        latest_report = report_time
                        latest_active = kind.get("status") in _ACTIVE_STATUSES

        if not city_found:
            raise SourceUnavailableError(f"city code not found in warning document: {city_code}")

        return latest_active

    def _get_json(self, url: str) -> Any:
        response = self._session.get(url, timeout=self._timeout_sec)
        response.raise_for_status()
        return response.json()


def _as_bulletins(document: Any) -> list[dict[str, Any]]:
    """r8ドキュメント(バルティン配列)を辞書のリストとして返す。"""
    if not isinstance(document, list):
        raise SourceUnavailableError("unexpected warning document: expected a list of bulletins")
    return [item for item in document if isinstance(item, dict)]


def _class20_items(bulletin: dict[str, Any]) -> list[dict[str, Any]]:
    warning = bulletin.get("warning")
    if not isinstance(warning, dict):
        return []
    items = warning.get("class20Items")
    return items if isinstance(items, list) else []


def _parse_report_time(value: Any) -> Optional[datetime]:
    """ISO8601の reportDatetime を datetime に変換する。解釈不能なら None。"""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _check_freshness(bulletins: list[dict[str, Any]]) -> None:
    """ドキュメント全体(全バルティン)中の最新 reportDatetime が古すぎないか確認する。

    対象市町村単位ではなく文書全体で判定する。個別の警報種別は変更がなければ
    数週間 reportDatetime が動かないことがあるため、市町村単位で見ると誤検知しうる。
    """
    report_times = [t for t in (_parse_report_time(b.get("reportDatetime")) for b in bulletins) if t is not None]
    if not report_times:
        raise SourceUnavailableError("warning document has no parseable reportDatetime")

    newest = max(report_times)
    if is_stale(newest, max_age=_MAX_REPORT_AGE, reference=utc_now()):
        raise SourceUnavailableError(f"warning document is stale: newest reportDatetime={newest.isoformat()}")
