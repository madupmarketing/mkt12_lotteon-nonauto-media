"""
Buzzvil 공개 API(https://ad.buzzvil.com/api/public/) 수집 모듈.

대시보드 로그인(2차 인증 필요) 없이 API 키(Authorization: Token <키>)로 광고그룹 일별 성과를 조회한다.
키는 환경변수 BUZZVIL_API_KEY 에서만 읽고, 로그/오류 메시지에는 절대 포함하지 않는다.
"""

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)

BASE_URL = "https://ad.buzzvil.com/api/public/"
TIMEOUT_SEC = 30


def get_api_key() -> str | None:
    # 시크릿 등록 방식에 따라 앞쪽에 BOM(\ufeff)이나 개행이 붙을 수 있어 함께 제거한다.
    key = os.environ.get("BUZZVIL_API_KEY", "").strip("\ufeff \t\r\n")
    return key or None


def _get(url: str, key: str) -> dict:
    req = urllib.request.Request(
        url, headers={"Authorization": "Token " + key, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Buzzvil API 오류: HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"Buzzvil API 연결 오류: {e.reason}") from None


def parse_daily(payload: dict, target_date: str) -> dict | None:
    """report 응답에서 target_date 행을 찾아 {"imps","clicks","cost"}로 변환. 없으면 None."""
    for row in payload.get("reports") or []:
        if row.get("date") == target_date:
            return {
                "imps": int(row.get("impression") or 0),
                "clicks": int(row.get("click") or 0),
                "cost": int(round(float(row.get("cost") or 0))),
            }
    return None


def fetch_day(adgroup_id: str, target_date: str, key: str) -> dict | None:
    query = urllib.parse.urlencode({"start_date": target_date, "end_date": target_date})
    payload = _get(f"{BASE_URL}adgroups/{adgroup_id}/report?{query}", key)
    return parse_daily(payload, target_date)


def find_adgroup_id(name_prefix: str, target_date: str, key: str) -> str | None:
    """이름이 '<name_prefix><YYMM>'으로 시작하는 광고그룹 중 id가 가장 큰 것(해당 월 광고그룹)을 반환."""
    yymm = target_date[2:4] + target_date[5:7]
    wanted = f"{name_prefix}{yymm}"
    url = f"{BASE_URL}adgroups"
    best = None
    while url:
        payload = _get(url, key)
        for item in payload.get("results") or []:
            if str(item.get("name", "")).startswith(wanted):
                best = max(best or 0, int(item["id"]))
        url = payload.get("next")
    return str(best) if best else None
