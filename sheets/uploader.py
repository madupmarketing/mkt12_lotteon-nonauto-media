"""
Google Sheets 연동 모듈
- 서비스 계정 인증
- '수기매체업로드' 시트에 행 추가
- '설정' 시트에서 동적 설정값(BSA 비용, Buzzvil adgroup_id) 읽기/쓰기
"""

import json
import logging
import os
from datetime import datetime

import gspread
from google.oauth2.service_account import Credentials

from utils.dates import get_target_date
from utils.upload_policy import has_cost

logger = logging.getLogger(__name__)

# RTB House는 광고비가 이 금액 미만이면 시트에 행을 만들지 않는다(운영 안 함/잔여 집행분 제외).
RTB_MIN_COST = 1000

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

# '설정' 시트 초기값 (처음 시트 생성 시 사용)
DEFAULT_CONFIG = {
    "buzzvil_adgroup_id": "55015",
    "buzzvil_cpm_adgroup_id": "",
    "buzzvil_cpm_material": "",
    "bsa_mobile_cost": "920000",
    "bsa_pc_cost": "460000",
}


def _get_credentials() -> Credentials:
    """환경변수 GOOGLE_SERVICE_ACCOUNT (JSON 문자열)에서 인증 정보 로드."""
    sa_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT", "")
    if not sa_json:
        raise ValueError("환경변수 GOOGLE_SERVICE_ACCOUNT가 설정되지 않았습니다.")
    sa_info = json.loads(sa_json)
    return Credentials.from_service_account_info(sa_info, scopes=SCOPES)


def get_client() -> gspread.Client:
    creds = _get_credentials()
    return gspread.authorize(creds)


def get_spreadsheet(client: gspread.Client, spreadsheet_id: str) -> gspread.Spreadsheet:
    return client.open_by_key(spreadsheet_id)


# ─── 설정 시트 ─────────────────────────────────────────────────────────────────

def _ensure_config_sheet(spreadsheet: gspread.Spreadsheet, sheet_name: str):
    """'설정' 시트가 없으면 생성하고 기본값을 채운다."""
    try:
        return spreadsheet.worksheet(sheet_name)
    except gspread.WorksheetNotFound:
        logger.info(f"'{sheet_name}' 시트 없음 → 새로 생성")
        ws = spreadsheet.add_worksheet(title=sheet_name, rows=20, cols=2)
        ws.update("A1:B1", [["key", "value"]])
        rows = [[k, v] for k, v in DEFAULT_CONFIG.items()]
        ws.append_rows(rows)
        return ws


def load_dynamic_config(spreadsheet: gspread.Spreadsheet, sheet_name: str) -> dict:
    """
    '설정' 시트에서 key-value 쌍을 읽어 dict로 반환.
    예: {"buzzvil_adgroup_id": "55015", "bsa_mobile_cost": "920000", ...}
    """
    ws = _ensure_config_sheet(spreadsheet, sheet_name)
    records = ws.get_all_records()
    config = {row["key"]: row["value"] for row in records if row.get("key")}
    # 누락된 키는 기본값으로 채움
    for k, v in DEFAULT_CONFIG.items():
        config.setdefault(k, v)
    logger.info(f"동적 설정 로드: {config}")
    return config


def save_dynamic_config(spreadsheet: gspread.Spreadsheet, sheet_name: str, updates: dict):
    """
    '설정' 시트의 특정 key 값을 업데이트.
    updates: {"buzzvil_adgroup_id": "55016", ...}
    """
    ws = _ensure_config_sheet(spreadsheet, sheet_name)
    records = ws.get_all_records()
    key_to_row = {row["key"]: idx + 2 for idx, row in enumerate(records)}  # 1-indexed, +1 for header

    for key, value in updates.items():
        if key in key_to_row:
            ws.update_cell(key_to_row[key], 2, str(value))
            logger.info(f"설정 업데이트: {key} = {value}")
        else:
            ws.append_row([key, str(value)])
            logger.info(f"설정 추가: {key} = {value}")


# ─── 데이터 업로드 ─────────────────────────────────────────────────────────────

def _build_rows(yesterday: str, dynamic_config: dict,
                rtb_app: list[dict] | None, rtb_web: dict | None,
                buzzvil: list[dict] | None) -> list[list]:
    """
    행을 구성. RTB_APP/버즈빌은 캠페인 수만큼 행이 생김.
    RTB_APP/RTB_WEB은 광고비가 RTB_MIN_COST(1,000원) 미만이면 행을 만들지 않음(운영 안 함/데이터 없음/조회 실패 포함).
    버즈빌은 조회 실패/데이터 없음 시 1행으로 폴백.
    컬럼 순서: 날짜 | 매체구분 | 미디어 | 디바이스 | 소재명 | 노출 | 클릭 | 비용
    """
    mobile_cost = round(float(dynamic_config.get("bsa_mobile_cost", 920000)), 2)
    pc_cost     = round(float(dynamic_config.get("bsa_pc_cost",     460000)), 2)

    def safe(data: dict | None, key: str, fallback=0):
        return data[key] if data else fallback

    rtb_app_rows = [
        [yesterday, item["campaign_label"], item.get("media_type", "RT"), "없음", item["material"],
         item.get("imps", 0), item.get("clicks", 0), item.get("cost", 0)]
        for item in (rtb_app or [])
        if has_cost(item, RTB_MIN_COST)
    ]

    rtb_web_rows = []
    if has_cost(rtb_web, RTB_MIN_COST):
        rtb_web_rows = [[yesterday, "RTB_WEB", "RT", "없음", "없음",
                         safe(rtb_web, "imps"), safe(rtb_web, "clicks"), safe(rtb_web, "cost")]]

    buzzvil_rows = [
        [yesterday, item["campaign_label"], "RT", "없음", item["material"],
         item.get("imps", 0), item.get("clicks", 0), item.get("cost", 0)]
        for item in (buzzvil or [])
    ]
    if not buzzvil_rows:
        buzzvil_rows = [[yesterday, "버즈빌", "RT", "없음", "없음", 0, 0, 0]]

    rows = [
        # BSA Mobile
        [yesterday, "BSA", "BSA", "Mobile", "홈링크.링크", 0, 0, mobile_cost],
        # BSA PC
        [yesterday, "BSA", "BSA", "PC",     "홈링크.링크", 0, 0, pc_cost],
        # RTB APP (캠페인별, 광고비 있는 것만)
        *rtb_app_rows,
        # RTB WEB (광고비 있을 때만)
        *rtb_web_rows,
        # 버즈빌 (캠페인별 1개 이상)
        *buzzvil_rows,
        # 에피어 (고정값 — 노출/클릭/비용은 공란)
        [yesterday, "에피어", "RT", "없음", "[애피어] APP 리타게팅_롯데ON", "", "", ""],
    ]
    return rows


def _delete_rows_for_date(ws: gspread.Worksheet, target_date: str):
    """
    시트에서 날짜(첫 번째 열)가 target_date인 행을 모두 삭제.
    인덱스 밀림 방지를 위해 아래에서 위 순서로 삭제.
    """
    all_values = ws.get_all_values()
    rows_to_delete = [
        idx + 1  # 1-indexed (헤더 포함)
        for idx, row in enumerate(all_values)
        if row and str(row[0]).strip() == target_date
    ]
    if not rows_to_delete:
        logger.info(f"삭제 대상 없음: {target_date} 날짜 행이 존재하지 않음")
        return
    logger.info(f"중복 행 {len(rows_to_delete)}개 삭제 (날짜: {target_date}, 행 번호: {rows_to_delete})")
    for row_idx in reversed(rows_to_delete):
        ws.delete_rows(row_idx)


# 비용(H열)은 소수점 둘째 자리까지 표시한다(예: 863,333.33 / 300,214.00).
COST_COLUMN_RANGE = "H2:H"
COST_NUMBER_FORMAT = {"type": "NUMBER", "pattern": "#,##0.00"}


def _apply_cost_format(ws: gspread.Worksheet):
    """업로드 후 비용 열에 소수점 2자리 서식을 적용. 서식 실패가 업로드를 막지 않도록 경고만 남긴다."""
    try:
        ws.format(COST_COLUMN_RANGE, {"numberFormat": COST_NUMBER_FORMAT})
    except Exception as e:  # noqa: BLE001
        logger.warning(f"비용 열 서식 적용 실패(무시하고 계속): {e}")


def append_daily_rows(spreadsheet_id: str, data_sheet_name: str, config_sheet_name: str,
                      rtb_app: list[dict] | None, rtb_web: dict | None, buzzvil: list[dict] | None,
                      target_date: str | None = None):
    """
    수기매체업로드 시트에 전일자 행을 추가(BSA 2 + RTB_APP 캠페인 수 + RTB_WEB 1 + 버즈빌 캠페인 수).
    동일 날짜 데이터가 이미 존재하면 해당 행 전체를 삭제 후 재업로드.
    """
    target_date = target_date or get_target_date()
    logger.info(f"Google Sheets 업로드 시작 (날짜: {target_date})")

    client = get_client()
    spreadsheet = get_spreadsheet(client, spreadsheet_id)
    dynamic_config = load_dynamic_config(spreadsheet, config_sheet_name)

    rows = _build_rows(target_date, dynamic_config, rtb_app, rtb_web, buzzvil)

    data_ws = spreadsheet.worksheet(data_sheet_name)
    _delete_rows_for_date(data_ws, target_date)
    data_ws.append_rows(rows, value_input_option="USER_ENTERED")
    _apply_cost_format(data_ws)

    logger.info(f"업로드 완료: {len(rows)}개 행 추가 (날짜: {target_date})")
    return rows


TOSS_DA_QUEUE_SHEET = "토스DA큐"


def enqueue_toss_display_ads(spreadsheet_id: str, target_date: str):
    """
    토스 디스플레이 광고는 이 저장소(GitHub Actions)가 아니라 로컬 PC의
    별도 스케줄러(lotteon-toss 프로젝트)가 처리한다(2FA 때문에 클라우드 로그인 불가).
    이 함수는 그 로컬 스케줄러가 폴링하는 큐 시트에 "이 날짜도 갱신해줘" 요청만 남긴다.
    로컬 PC가 꺼져 있으면 다음에 켜졌을 때 처리된다.
    """
    client = get_client()
    spreadsheet = get_spreadsheet(client, spreadsheet_id)
    try:
        ws = spreadsheet.worksheet(TOSS_DA_QUEUE_SHEET)
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=TOSS_DA_QUEUE_SHEET, rows=200, cols=3)
        ws.update("A1:C1", [["date", "status", "requested_at"]])

    ws.append_row(
        [target_date, "pending", datetime.utcnow().isoformat()],
        value_input_option="USER_ENTERED",
    )
    logger.info(f"토스DA큐에 등록: {target_date}")
