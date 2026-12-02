"""
메인 실행 스크립트
GitHub Actions 또는 Streamlit '지금 실행' 버튼에서 호출됨.

실행 흐름:
1. config.json + Google Sheets '설정' 탭에서 설정값 로드
2. RTB House APP / WEB 크롤링
3. Buzzvil 크롤링
4. Google Sheets '수기매체업로드' 시트에 5개 행 추가
"""

import json
import logging
import os
import sys
from datetime import date, timedelta
from pathlib import Path

from crawlers import rtbhouse, buzzvil
from sheets import uploader
from utils.dates import get_target_date
from utils.upload_policy import already_uploaded, is_auto_run, should_upload

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)


def load_static_config() -> dict:
    config_path = Path(__file__).parent / "config.json"
    with open(config_path, encoding="utf-8") as f:
        return json.load(f)


def run(target_date: str | None = None) -> dict:
    """
    전체 크롤링 및 업로드 실행.
    반환값: 각 매체별 결과 요약 dict
    """
    target_date = target_date or get_target_date()
    logger.info(f"=== 자동화 시작 | 대상 날짜: {target_date} ===")

    static_cfg = load_static_config()
    spreadsheet_id   = static_cfg["spreadsheet_id"]
    data_sheet_name  = static_cfg["data_sheet_name"]
    config_sheet_name = static_cfg["config_sheet_name"]

    # Google Sheets '설정' 탭에서 adgroup_id 로드
    client = uploader.get_client()
    spreadsheet = uploader.get_spreadsheet(client, spreadsheet_id)
    dynamic_cfg = uploader.load_dynamic_config(spreadsheet, config_sheet_name)
    buzzvil_adgroup_id = dynamic_cfg.get("buzzvil_adgroup_id", "55015")
    buzzvil_cpm_adgroup_id = dynamic_cfg.get("buzzvil_cpm_adgroup_id", "")
    buzzvil_cpm_material = dynamic_cfg.get("buzzvil_cpm_material", "")

    # 자동 실행(스케줄/Apps Script 정시 호출)인데 수기로 이미 업로드된 날짜면 수집/업로드를 건너뛴다.
    # (수동 실행은 항상 진행하며 기존 행을 덮어씀)
    auto_run = is_auto_run(
        os.environ.get("GITHUB_EVENT_NAME", ""),
        os.environ.get("TARGET_DATE", ""),
        os.environ.get("DATE_FROM", ""),
        os.environ.get("DATE_TO", ""),
    )
    if auto_run:
        existing = spreadsheet.worksheet(data_sheet_name).get_all_values()
        if already_uploaded(existing, target_date):
            logger.info(f"{target_date} 데이터가 이미 업로드되어 있어 자동 실행을 건너뜁니다.")
            output_path = os.environ.get("GITHUB_OUTPUT")
            if output_path:
                with open(output_path, "a", encoding="utf-8") as f:
                    f.write(f"already_uploaded=true\ntarget_date={target_date}\n")
            return {"date": target_date, "skipped": True, "errors": []}

    results = {
        "date": target_date,
        "rtb_app": None,
        "rtb_web": None,
        "buzzvil": None,
        "errors": [],
    }

    # ── RTB House 크롤링 ────────────────────────────────────
    logger.info("--- RTB House 크롤링 시작 ---")
    try:
        app_data, web_data = rtbhouse.scrape(
            app_url=static_cfg["rtbhouse"]["app_dashboard_url"],
            web_url=static_cfg["rtbhouse"]["web_dashboard_url"],
            target_date=target_date,
            app_campaign_map=static_cfg["rtbhouse"].get("app_campaign_map"),
        )
        results["rtb_app"] = app_data
        results["rtb_web"] = web_data
        # None = 조회 실패(오류). 빈 목록/0 값은 "데이터 없음(운영 안 함)"이라 오류로 보지 않음.
        if app_data is None:
            results["errors"].append("RTB_APP 데이터 없음")
        if web_data is None:
            results["errors"].append("RTB_WEB 데이터 없음")
    except Exception as e:
        logger.error(f"RTB House 크롤링 실패: {e}")
        results["errors"].append(f"RTB House 오류: {e}")

    # ── Buzzvil 크롤링 ──────────────────────────────────────
    logger.info("--- Buzzvil 크롤링 시작 ---")
    try:
        bv_campaigns = [
            {"adgroup_id": buzzvil_adgroup_id, "campaign_label": "버즈빌", "material": "없음"},
            {"adgroup_id": buzzvil_cpm_adgroup_id, "campaign_label": "버즈빌_CPM", "material": buzzvil_cpm_material or "없음"},
        ]
        bv_data = buzzvil.scrape_campaigns(bv_campaigns, target_date=target_date)
        results["buzzvil"] = bv_data
        if not bv_data:
            results["errors"].append("Buzzvil 데이터 없음")
    except Exception as e:
        logger.error(f"Buzzvil 크롤링 실패: {e}")
        results["errors"].append(f"Buzzvil 오류: {e}")

    # ── Google Sheets 업로드 ────────────────────────────────
    logger.info("--- Google Sheets 업로드 시작 ---")
    allow_partial_upload = os.environ.get("ALLOW_PARTIAL_UPLOAD") == "1"
    if not should_upload(results["errors"], allow_partial=allow_partial_upload):
        results["uploaded_rows"] = []
        logger.warning("크롤링 오류가 있어 Google Sheets 업로드를 건너뜁니다.")
    else:
        try:
            uploaded_rows = uploader.append_daily_rows(
                spreadsheet_id=spreadsheet_id,
                data_sheet_name=data_sheet_name,
                config_sheet_name=config_sheet_name,
                rtb_app=results["rtb_app"],
                rtb_web=results["rtb_web"],
                buzzvil=results["buzzvil"],
                target_date=target_date,
            )
            results["uploaded_rows"] = uploaded_rows
            logger.info(f"업로드 완료: {len(uploaded_rows)}개 행")
        except Exception as e:
            logger.error(f"Google Sheets 업로드 실패: {e}")
            results["errors"].append(f"Sheets 업로드 오류: {e}")

    # ── 토스 디스플레이 광고 큐 등록 ──────────────────────────
    # 토스는 2FA 때문에 이 저장소(GitHub Actions)에서 직접 못 돌리고,
    # 로컬 PC 스케줄러가 이 큐를 폴링해서 대신 처리한다.
    try:
        uploader.enqueue_toss_display_ads(spreadsheet_id, target_date)
    except Exception as e:
        logger.warning(f"토스DA큐 등록 실패(무시하고 계속): {e}")

    # ── 결과 요약 ────────────────────────────────────────────
    logger.info("=== 실행 완료 ===")
    if results["errors"]:
        logger.warning(f"경고/오류 항목: {results['errors']}")
    else:
        logger.info("모든 매체 정상 처리 완료")

    return results


def get_dates_to_process() -> list[str]:
    """DATE_FROM/DATE_TO가 있으면 범위, 아니면 TARGET_DATE(단일) 반환."""
    date_from = os.environ.get("DATE_FROM", "").strip()
    date_to   = os.environ.get("DATE_TO",   "").strip()
    if date_from and date_to:
        from_d, to_d = date.fromisoformat(date_from), date.fromisoformat(date_to)
        dates, cur = [], from_d
        while cur <= to_d:
            dates.append(str(cur))
            cur += timedelta(days=1)
        return dates
    return [get_target_date()]


if __name__ == "__main__":
    dates = get_dates_to_process()
    all_errors: list[str] = []
    for d in dates:
        result = run(target_date=d)
        all_errors.extend(result.get("errors", []))
    sys.exit(1 if all_errors else 0)
