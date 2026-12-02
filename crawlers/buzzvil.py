"""
Buzzvil 대시보드 크롤러
- 전일자 Impressions / Clicks / Spent Budget 수집
- adgroup_id는 Google Sheets '설정' 탭 또는 config.json에서 읽음
"""

import re
import time
import logging
from datetime import datetime

from crawlers import buzzvil_api
from crawlers.auth import assert_logged_in, require_env
from utils.dates import get_target_date

logger = logging.getLogger(__name__)

LOGIN_URL = "https://dashboard-next.buzzvil.com/login"
REPORT_URL_TEMPLATE = "https://dashboard-next.buzzvil.com/campaign/direct-sales/adgroups/{adgroup_id}/report"


def build_driver():
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options

    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1920,1080")
    options.set_capability("goog:loggingPrefs", {"performance": "ALL", "browser": "ALL"})
    return webdriver.Chrome(options=options)


def login(driver):
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.common.exceptions import TimeoutException

    logger.info("Buzzvil 로그인 시작")
    driver.get(LOGIN_URL)
    wait = WebDriverWait(driver, 20)

    email_input = wait.until(
        EC.presence_of_element_located(
            (By.CSS_SELECTOR, 'input[type="email"], input[name="email"], input[name="username"]')
        )
    )
    email_input.clear()
    email_input.send_keys(require_env("BUZZVIL_EMAIL"))

    password_input = driver.find_element(By.CSS_SELECTOR, 'input[type="password"]')
    password_input.clear()
    password_input.send_keys(require_env("BUZZVIL_PASSWORD"))

    submit_btn = driver.find_element(By.CSS_SELECTOR, 'button[type="submit"]')
    submit_btn.click()

    # 로그인 후 대시보드 이동 대기
    try:
        wait.until(EC.url_changes(LOGIN_URL))
    except TimeoutException:
        pass

    # [진단] 로그인 요청의 네트워크 결과/콘솔 오류 (주소·상태코드만, 본문/헤더 제외)
    try:
        time.sleep(3)
        import json as _json
        from urllib.parse import urlsplit as _urlsplit

        for entry in driver.get_log("performance"):
            msg = _json.loads(entry["message"])["message"]
            method = msg.get("method", "")
            params = msg.get("params", {})
            if method == "Network.responseReceived":
                resp = params.get("response", {})
                u = _urlsplit(resp.get("url", ""))
                if params.get("type") in ("XHR", "Fetch", "Document"):
                    logger.info(f"[Buzzvil][진단] 응답 {resp.get('status')} {u.scheme}://{u.netloc}{u.path}")
            elif method == "Network.loadingFailed":
                logger.info(
                    f"[Buzzvil][진단] 요청 실패 type={params.get('type')} "
                    f"error={params.get('errorText')} blocked={params.get('blockedReason')} "
                    f"cors={params.get('corsErrorStatus')}"
                )
        for entry in driver.get_log("browser"):
            logger.info(f"[Buzzvil][진단] 콘솔 {entry.get('level')}: {str(entry.get('message'))[:300]}")
    except Exception as e:
        logger.warning(f"[Buzzvil][진단] 네트워크 진단 실패: {e}")

    try:
        driver.save_screenshot("/tmp/buzzvil_after_submit.png")
    except Exception:
        pass
    assert_logged_in(driver, "Buzzvil")
    logger.info("Buzzvil 로그인 성공")
    time.sleep(2)


def _clean_number(text: str) -> int:
    """'81,444' → 81444, '₩350,210' → 350210"""
    cleaned = re.sub(r"[^\d]", "", text.strip())
    return int(cleaned) if cleaned else 0


def _get_header_indices(header_cells: list) -> dict:
    """
    헤더 행에서 Date / Impressions / Clicks / Spent Budget 컬럼 인덱스 탐지.
    """
    mapping = {}
    for i, cell in enumerate(header_cells):
        text = cell.text.strip().lower()
        if "date" in text:
            mapping["date"] = i
        elif "impression" in text:
            mapping["imps"] = i
        elif "click" in text:
            mapping["clicks"] = i
        elif "spent" in text or "budget" in text or "spend" in text:
            mapping["cost"] = i
    return mapping


def _parse_date(text: str) -> str:
    """
    다양한 날짜 포맷을 YYYY-MM-DD로 정규화.
    지원: YYYY-MM-DD, MM/DD/YYYY, YYYY.MM.DD
    """
    text = text.strip()
    # YYYY-MM-DD 이미 표준 형식
    if re.match(r"\d{4}-\d{2}-\d{2}", text):
        return text[:10]
    # MM/DD/YYYY
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if m:
        return f"{m.group(3)}-{m.group(1).zfill(2)}-{m.group(2).zfill(2)}"
    # YYYY.MM.DD
    m = re.match(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", text)
    if m:
        return f"{m.group(1)}-{m.group(2).zfill(2)}-{m.group(3).zfill(2)}"
    # 2026년 5월 4일
    m = re.match(r"(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일", text)
    if m:
        return f"{m.group(1)}-{m.group(2).zfill(2)}-{m.group(3).zfill(2)}"
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return text


def get_yesterday_data(driver, adgroup_id: str, target_date: str | None = None) -> dict | None:
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.common.exceptions import TimeoutException

    target_date = target_date or get_target_date()
    report_url = REPORT_URL_TEMPLATE.format(adgroup_id=adgroup_id)
    logger.info(f"[Buzzvil] {target_date} 데이터 수집 시작: {report_url}")

    driver.get(report_url)
    wait = WebDriverWait(driver, 40)

    # 테이블 로드 대기
    try:
        wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "table")))
    except TimeoutException:
        logger.warning("[Buzzvil] 테이블 로드 타임아웃. 계속 진행.")
    time.sleep(4)

    # [진단] 표 구조 확인용 로그 (동작에는 영향 없음)
    try:
        logger.info(f"[Buzzvil][진단] url={driver.current_url} | title={driver.title}")
        logger.info(
            "[Buzzvil][진단] table=%d, role=table/grid=%d, role=row=%d, iframe=%d, tr=%d, th=%d"
            % (
                len(driver.find_elements(By.CSS_SELECTOR, "table")),
                len(driver.find_elements(By.CSS_SELECTOR, '[role="table"], [role="grid"]')),
                len(driver.find_elements(By.CSS_SELECTOR, '[role="row"]')),
                len(driver.find_elements(By.CSS_SELECTOR, "iframe")),
                len(driver.find_elements(By.CSS_SELECTOR, "tr")),
                len(driver.find_elements(By.CSS_SELECTOR, "th")),
            )
        )
        src = driver.page_source
        idx = src.find("Spent Budget")
        logger.info(f"[Buzzvil][진단] page_source 길이={len(src)}, 'Spent Budget' 위치={idx}")
        if idx >= 0:
            snippet = " ".join(src[max(0, idx - 600): idx + 300].split())
            logger.info("[Buzzvil][진단] 헤더 주변 HTML: " + snippet)
        else:
            body = driver.find_element(By.TAG_NAME, "body").text
            logger.info("[Buzzvil][진단] body 텍스트 앞 600자: " + " | ".join(body[:600].split()))
        driver.save_screenshot("/tmp/buzzvil_debug.png")
    except Exception as e:
        logger.warning(f"[Buzzvil][진단] 실패: {e}")

    # 헤더 인덱스 파악
    try:
        header_cells = driver.find_elements(By.CSS_SELECTOR, "table thead th, table thead td")
        col = _get_header_indices(header_cells)
        logger.info(f"[Buzzvil] 컬럼 인덱스: {col}")
    except Exception as e:
        logger.error(f"[Buzzvil] 헤더 파싱 실패: {e}")
        col = {"date": 0, "imps": 1, "clicks": 2, "cost": 3}

    # 데이터 행 탐색
    rows = driver.find_elements(By.CSS_SELECTOR, "table tbody tr")
    logger.info(f"[Buzzvil] 테이블 행 수: {len(rows)}")

    # 처음 5행의 날짜 값을 로그로 출력 (날짜 포맷 확인용)
    date_idx = col.get("date", 0)
    for i, row in enumerate(rows[:5]):
        cells = row.find_elements(By.CSS_SELECTOR, "td")
        if cells and date_idx < len(cells):
            raw = cells[date_idx].text.strip()
            logger.info(f"[Buzzvil] 날짜 샘플[{i}]: '{raw}' → '{_parse_date(raw)}'")

    for row in rows:
        cells = row.find_elements(By.CSS_SELECTOR, "td")
        if not cells:
            continue

        if date_idx >= len(cells):
            continue

        raw_date = cells[date_idx].text.strip()
        normalized = _parse_date(raw_date)
        if target_date not in normalized:
            continue

        try:
            imps   = _clean_number(cells[col.get("imps",   1)].text)
            clicks = _clean_number(cells[col.get("clicks", 2)].text)
            cost   = _clean_number(cells[col.get("cost",   3)].text)

            logger.info(f"[Buzzvil] 수집 완료 → imps={imps}, clicks={clicks}, cost={cost}")
            return {"imps": imps, "clicks": clicks, "cost": cost}
        except (IndexError, ValueError) as e:
            logger.error(f"[Buzzvil] 셀 파싱 오류: {e}")
            return None

    logger.warning(f"[Buzzvil] 날짜 {target_date}에 해당하는 행 없음")
    return None


def scrape(adgroup_id: str, target_date: str | None = None) -> dict | None:
    """
    Buzzvil 대시보드에서 전일자 데이터를 수집.
    Returns: data dict or None
    """
    driver = build_driver()
    try:
        login(driver)
        return get_yesterday_data(driver, adgroup_id, target_date=target_date)
    finally:
        driver.quit()


# 메인(RCPM) 광고그룹은 매월 새로 만들어진다(예: 롯데온_RCPM_ALL_2612). 설정의 광고그룹에서
# 해당 날짜 데이터가 비어 있으면 이 이름 규칙으로 그 달 광고그룹을 찾아 다시 조회한다.
MAIN_CAMPAIGN_LABEL = "버즈빌"
MAIN_ADGROUP_NAME_PREFIX = "롯데온_RCPM_ALL_"


def _scrape_campaigns_api(campaigns: list[dict], target_date: str, key: str) -> list[dict]:
    """API 키로 수집(로그인/2차 인증 불필요). API 오류는 예외로 올려 호출 측이 폴백하게 한다."""
    results = []
    for c in campaigns:
        adgroup_id = str(c.get("adgroup_id", "") or "").strip()
        if not adgroup_id:
            logger.info(f"[Buzzvil/API] '{c.get('campaign_label')}' adgroup_id 없음 → 건너뜀")
            continue

        data = None
        if c.get("campaign_label") == MAIN_CAMPAIGN_LABEL:
            # 월이 바뀌면 설정의 옛 광고그룹에 잔여 집행분(극소량)이 남아 "데이터 없음"으로 보이지 않을 수 있어,
            # 해당 월 이름의 광고그룹을 먼저 조회한다.
            month_id = buzzvil_api.find_adgroup_id(MAIN_ADGROUP_NAME_PREFIX, target_date, key)
            if month_id and month_id != adgroup_id:
                data = buzzvil_api.fetch_day(month_id, target_date, key)
                if data is not None:
                    logger.warning(
                        f"[Buzzvil/API] 설정의 광고그룹 {adgroup_id} 대신 해당 월 광고그룹 {month_id} 사용 "
                        f"(설정 시트의 buzzvil_adgroup_id 갱신 권장)"
                    )
        if data is None:
            data = buzzvil_api.fetch_day(adgroup_id, target_date, key)

        if data is None:
            logger.warning(f"[Buzzvil/API] '{c.get('campaign_label')}'(adgroup {adgroup_id}) 데이터 없음")
            continue
        logger.info(f"[Buzzvil/API] {c.get('campaign_label')} 수집 완료 → {data}")
        results.append({"campaign_label": c["campaign_label"], "material": c["material"], **data})
    return results


def scrape_campaigns(campaigns: list[dict], target_date: str | None = None) -> list[dict]:
    """
    여러 adgroup(캠페인)을 하나의 로그인 세션으로 순회 조회.
    campaigns: [{"adgroup_id": str, "campaign_label": str, "material": str}, ...]
              adgroup_id가 빈 문자열이면 건너뜀(해당 월에 캠페인이 없는 경우).
    반환값: [{"campaign_label", "material", "imps", "clicks", "cost"}, ...] (조회 실패/데이터 없는 캠페인은 제외)
    """
    target_date = target_date or get_target_date()

    # API 키가 있으면 API 우선(대시보드 로그인의 2차 인증을 거치지 않음). 키가 없거나 API 오류면 브라우저로 폴백.
    api_key = buzzvil_api.get_api_key()
    if api_key:
        try:
            return _scrape_campaigns_api(campaigns, target_date, api_key)
        except Exception as e:
            logger.warning(f"[Buzzvil] API 수집 실패({e}) → 브라우저 로그인 방식으로 폴백")

    driver = build_driver()
    results = []
    try:
        login(driver)
        for c in campaigns:
            adgroup_id = str(c.get("adgroup_id", "") or "").strip()
            if not adgroup_id:
                logger.info(f"[Buzzvil] '{c.get('campaign_label')}' adgroup_id 없음 → 건너뜀")
                continue
            data = get_yesterday_data(driver, adgroup_id, target_date=target_date)
            if data is None:
                logger.warning(f"[Buzzvil] '{c.get('campaign_label')}'(adgroup {adgroup_id}) 데이터 없음")
                continue
            results.append({
                "campaign_label": c["campaign_label"],
                "material":       c["material"],
                **data,
            })
    finally:
        driver.quit()
    return results
