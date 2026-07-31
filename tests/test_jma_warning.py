"""ThunderWarningSource(DS6, r8フォーマット)のパース・判定ロジックの単体テスト。

ネットワークI/Oはフェイクセッションで置き換え、r8実データの構造を模した
最小フィクスチャで検証する。実データ確認日: 2026-07-24(東京都 130000.json)。
"""

from datetime import datetime, timedelta, timezone

import pytest
import requests

from alert_weather.datasources.base import SourceUnavailableError
from alert_weather.datasources.jma_warning import ThunderWarningSource

CITY = "1310100"  # 千代田区


def _now():
    return datetime.now(timezone.utc)


def _iso(moment):
    return moment.isoformat()


def _kind(code, status):
    return {"code": code, "status": status}


def _bulletin(report_datetime, data_type_code, class20_items):
    """report_datetime は datetime(tz-aware) または ISO8601文字列を受け付ける。

    鮮度チェック(30日)の時限爆弾を避けるため、テストは実行時刻基準の相対値
    (例: _now() - timedelta(hours=1))で report_datetime を渡すこと。
    """
    if isinstance(report_datetime, datetime):
        report_datetime = _iso(report_datetime)
    return {
        "reportDatetime": report_datetime,
        "dataTypeCode": data_type_code,
        "warning": {"class10Items": [], "class20Items": class20_items},
    }


def _area(area_code, kinds):
    return {"areaCode": area_code, "kinds": kinds}


class _FakeResponse:
    def __init__(self, payload, exc=None):
        self._payload = payload
        self._exc = exc

    def raise_for_status(self):
        if self._exc is not None:
            raise self._exc

    def json(self):
        return self._payload


class _FakeSession:
    """requests.Session の get だけを模し、URLと返却ペイロードを記録/固定する。"""

    def __init__(self, payload=None, exc=None, raise_status=None):
        self.headers = {}
        self._payload = payload
        self._exc = exc  # requests.get 自体が送出する例外
        self._raise_status = raise_status  # raise_for_status が送出する例外
        self.requested_url = None

    def get(self, url, timeout=None):
        self.requested_url = url
        if self._exc is not None:
            raise self._exc
        return _FakeResponse(self._payload, exc=self._raise_status)


def _make_source(payload=None, exc=None, raise_status=None):
    session = _FakeSession(payload=payload, exc=exc, raise_status=raise_status)
    source = ThunderWarningSource(user_agent="test", session=session)
    return source, session


def test_uses_r8_endpoint_with_office_code():
    """URLは移行後のr8パス + 府県予報区コードで構成される。"""
    payload = [_bulletin(_now(), "VPWW55", [_area(CITY, [])])]
    source, session = _make_source(payload=payload)
    source.fetch_is_active("130000", CITY)
    assert session.requested_url == "https://www.jma.go.jp/bosai/warning/data/r8/130000.json"


def test_active_when_thunder_kind_present_in_non_first_bulletin():
    """雷(14)がメイン以外のバルティンに継続で入っていても検知する。"""
    payload = [
        _bulletin(_now(), "VPWW55", [_area(CITY, [_kind("03", "継続")])]),
        _bulletin(_now() - timedelta(minutes=45), "VPWW61", [_area(CITY, [_kind("14", "継続"), _kind("20", "発表")])]),
    ]
    source, _ = _make_source(payload=payload)
    assert source.fetch_is_active("130000", CITY) is True


def test_active_when_status_is_happyou():
    """status「発表」も発表中として扱う。"""
    payload = [_bulletin(_now(), "VPWW61", [_area(CITY, [_kind("14", "発表")])])]
    source, _ = _make_source(payload=payload)
    assert source.fetch_is_active("130000", CITY) is True


def test_latest_report_wins_cleared_overrides_older_continued():
    """同一コードが複数バルティンに現れる場合、reportDatetimeが新しい方を採用する。

    古いバルティンの「継続」より新しいバルティンの「解除」が優先され、非発表となる。
    """
    payload = [
        _bulletin(_now() - timedelta(hours=1), "VPWW61", [_area(CITY, [_kind("14", "継続")])]),
        _bulletin(_now(), "VPWW61", [_area(CITY, [_kind("14", "解除")])]),
    ]
    source, _ = _make_source(payload=payload)
    assert source.fetch_is_active("130000", CITY) is False


def test_older_cleared_does_not_override_newer_continued():
    """新しい「継続」は古い「解除」に優先される(順序に依存しない)。"""
    payload = [
        _bulletin(_now(), "VPWW61", [_area(CITY, [_kind("14", "継続")])]),
        _bulletin(_now() - timedelta(hours=1), "VPWW61", [_area(CITY, [_kind("14", "解除")])]),
    ]
    source, _ = _make_source(payload=payload)
    assert source.fetch_is_active("130000", CITY) is True


def test_inactive_when_no_thunder_kind():
    """雷(14)がどのバルティンにもなければ非発表。"""
    payload = [_bulletin(_now(), "VPWW55", [_area(CITY, [_kind("03", "継続")])])]
    source, _ = _make_source(payload=payload)
    assert source.fetch_is_active("130000", CITY) is False


def test_inactive_when_only_none_kind_placeholder():
    """「発表警報・注意報はなし」プレースホルダ(code=None)のみなら非発表。"""
    payload = [_bulletin(_now(), "VPWW56", [_area(CITY, [_kind(None, "発表警報・注意報はなし")])])]
    source, _ = _make_source(payload=payload)
    assert source.fetch_is_active("130000", CITY) is False


def test_raises_when_city_not_found():
    """対象市町村がどのバルティンにも存在しなければ SourceUnavailableError。"""
    payload = [_bulletin(_now(), "VPWW55", [_area("1210000", [_kind("14", "継続")])])]
    source, _ = _make_source(payload=payload)
    with pytest.raises(SourceUnavailableError):
        source.fetch_is_active("130000", CITY)


def test_raises_on_network_error():
    """requests例外は SourceUnavailableError へ正規化される。"""
    source, _ = _make_source(exc=requests.ConnectionError("boom"))
    with pytest.raises(SourceUnavailableError):
        source.fetch_is_active("130000", CITY)


def test_raises_on_http_error_status():
    """HTTPエラー(raise_for_status)も SourceUnavailableError へ正規化される。"""
    source, _ = _make_source(payload=None, raise_status=requests.HTTPError("404"))
    with pytest.raises(SourceUnavailableError):
        source.fetch_is_active("130000", CITY)


def test_raises_when_document_is_not_a_list():
    """旧フォーマット(単一オブジェクト)等、配列でない応答は取得失敗として扱う。"""
    payload = {"areaTypes": []}  # 旧フォーマット
    source, _ = _make_source(payload=payload)
    with pytest.raises(SourceUnavailableError):
        source.fetch_is_active("130000", CITY)


def test_raises_when_all_bulletins_are_older_than_max_report_age():
    """全バルティンの reportDatetime が30日超なら、エンドポイントの静かな更新停止とみなす。

    2026-05-28に旧エンドポイントが更新停止した実際の障害を模したケース。
    """
    stale = _now() - timedelta(days=31)
    payload = [
        _bulletin(stale, "VPWW55", [_area(CITY, [_kind("03", "継続")])]),
        _bulletin(stale, "VPWW61", [_area(CITY, [_kind("14", "継続")])]),
    ]
    source, _ = _make_source(payload=payload)
    with pytest.raises(SourceUnavailableError):
        source.fetch_is_active("130000", CITY)


def test_does_not_raise_when_at_least_one_bulletin_is_within_max_report_age():
    """一部の警報種別が長期間再発表されていなくても、他のバルティンが新しければ鮮度異常としない。

    (実データ確認: 種別ごとの再発表間隔は最大でも約3週間と別々でありうる)
    """
    stale = _now() - timedelta(days=60)
    fresh = _now() - timedelta(minutes=30)
    payload = [
        _bulletin(stale, "VPWW58", [_area(CITY, [])]),  # 長期未更新の種別
        _bulletin(fresh, "VPWW61", [_area(CITY, [_kind("14", "継続")])]),  # 直近に再発表された種別
    ]
    source, _ = _make_source(payload=payload)
    assert source.fetch_is_active("130000", CITY) is True


def test_raises_when_no_bulletin_has_parseable_report_datetime():
    """reportDatetime が全バルティンで解釈不能なら鮮度判定できず取得失敗として扱う。"""
    payload = [_bulletin("not-a-datetime", "VPWW55", [_area(CITY, [_kind("14", "継続")])])]
    source, _ = _make_source(payload=payload)
    with pytest.raises(SourceUnavailableError):
        source.fetch_is_active("130000", CITY)
