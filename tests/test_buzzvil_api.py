import os
import unittest
from unittest.mock import patch

from crawlers import buzzvil, buzzvil_api

REPORT = {
    "adgroup": {"id": 62008},
    "reports": [
        {"date": "2026-11-14", "impression": 139647, "click": 93375, "cost": 600483},
        {"date": "2026-11-15", "impression": 139649, "click": 95485, "cost": 600491.4},
    ],
}


class GetApiKeyTests(unittest.TestCase):
    def test_strips_bom_and_whitespace(self):
        with patch.dict(os.environ, {"BUZZVIL_API_KEY": "\ufeffabc123\r\n"}):
            self.assertEqual(buzzvil_api.get_api_key(), "abc123")

    def test_none_when_missing_or_blank(self):
        with patch.dict(os.environ, {"BUZZVIL_API_KEY": " \ufeff \n"}):
            self.assertIsNone(buzzvil_api.get_api_key())
        env = {k: v for k, v in os.environ.items() if k != "BUZZVIL_API_KEY"}
        with patch.dict(os.environ, env, clear=True):
            self.assertIsNone(buzzvil_api.get_api_key())

    def test_header_is_latin1_safe_after_cleanup(self):
        with patch.dict(os.environ, {"BUZZVIL_API_KEY": "\ufeffabc123"}):
            ("Token " + buzzvil_api.get_api_key()).encode("latin-1")  # 예외가 나면 실패


class ParseDailyTests(unittest.TestCase):
    def test_picks_target_date_row(self):
        self.assertEqual(
            buzzvil_api.parse_daily(REPORT, "2026-11-15"),
            {"imps": 139649, "clicks": 95485, "cost": 600491},
        )

    def test_none_when_date_missing_or_empty(self):
        self.assertIsNone(buzzvil_api.parse_daily(REPORT, "2026-11-30"))
        self.assertIsNone(buzzvil_api.parse_daily({"reports": []}, "2026-11-15"))
        self.assertIsNone(buzzvil_api.parse_daily({}, "2026-11-15"))

    def test_null_metrics_become_zero(self):
        payload = {"reports": [{"date": "2026-11-15", "impression": None, "click": None, "cost": None}]}
        self.assertEqual(buzzvil_api.parse_daily(payload, "2026-11-15"), {"imps": 0, "clicks": 0, "cost": 0})


class FindAdgroupTests(unittest.TestCase):
    def test_picks_highest_id_for_month(self):
        page1 = {
            "next": "https://ad.buzzvil.com/api/public/adgroups?page=2",
            "results": [
                {"id": 63327, "name": "롯데온_RCPM_ALL_2612"},
                {"id": 62008, "name": "롯데온_RCPM_ALL_2611"},
            ],
        }
        page2 = {"next": None, "results": [{"id": 63400, "name": "롯데온_RCPM_ALL_2612_추가"}]}
        with patch.object(buzzvil_api, "_get", side_effect=[page1, page2]):
            self.assertEqual(buzzvil_api.find_adgroup_id("롯데온_RCPM_ALL_", "2026-12-01", "k"), "63400")

    def test_none_when_no_adgroup_for_month(self):
        with patch.object(buzzvil_api, "_get", return_value={"next": None, "results": [{"id": 1, "name": "x"}]}):
            self.assertIsNone(buzzvil_api.find_adgroup_id("롯데온_RCPM_ALL_", "2026-12-01", "k"))


class ScrapeCampaignsApiTests(unittest.TestCase):
    CAMPAIGNS = [{"adgroup_id": "62008", "campaign_label": "버즈빌", "material": "없음"}]

    def test_uses_api_without_browser_when_key_set(self):
        with patch.dict(os.environ, {"BUZZVIL_API_KEY": "k"}), \
             patch.object(buzzvil_api, "fetch_day", return_value={"imps": 1, "clicks": 2, "cost": 3}), \
             patch.object(buzzvil_api, "find_adgroup_id", return_value=None), \
             patch.object(buzzvil, "build_driver", side_effect=AssertionError("browser must not start")):
            result = buzzvil.scrape_campaigns(self.CAMPAIGNS, target_date="2026-11-15")

        self.assertEqual(result, [{"campaign_label": "버즈빌", "material": "없음", "imps": 1, "clicks": 2, "cost": 3}])

    def test_prefers_month_adgroup_over_stale_configured_one(self):
        # 설정의 옛 광고그룹(62008)에 잔여 집행분(극소량)이 남아 있어도 해당 월 광고그룹(63327)을 우선 사용
        calls = []

        def fake_fetch(adgroup_id, date, key):
            calls.append(adgroup_id)
            return {"imps": 2, "clicks": 3, "cost": 9} if adgroup_id == "62008" else {"imps": 92544, "clicks": 61412, "cost": 397940}

        with patch.dict(os.environ, {"BUZZVIL_API_KEY": "k"}), \
             patch.object(buzzvil_api, "fetch_day", side_effect=fake_fetch), \
             patch.object(buzzvil_api, "find_adgroup_id", return_value="63327"):
            result = buzzvil.scrape_campaigns(self.CAMPAIGNS, target_date="2026-12-01")

        self.assertEqual(calls, ["63327"])
        self.assertEqual(result[0]["imps"], 92544)

    def test_uses_configured_adgroup_when_month_adgroup_has_no_data(self):
        def fake_fetch(adgroup_id, date, key):
            return None if adgroup_id == "63327" else {"imps": 9, "clicks": 8, "cost": 7}

        with patch.dict(os.environ, {"BUZZVIL_API_KEY": "k"}), \
             patch.object(buzzvil_api, "fetch_day", side_effect=fake_fetch), \
             patch.object(buzzvil_api, "find_adgroup_id", return_value="63327"):
            result = buzzvil.scrape_campaigns(self.CAMPAIGNS, target_date="2026-12-01")

        self.assertEqual(result[0]["imps"], 9)

    def test_uses_configured_adgroup_when_no_month_adgroup_found(self):
        with patch.dict(os.environ, {"BUZZVIL_API_KEY": "k"}), \
             patch.object(buzzvil_api, "fetch_day", return_value={"imps": 4, "clicks": 3, "cost": 2}), \
             patch.object(buzzvil_api, "find_adgroup_id", return_value=None):
            result = buzzvil.scrape_campaigns(self.CAMPAIGNS, target_date="2026-12-01")

        self.assertEqual(result[0]["imps"], 4)

    def test_api_error_falls_back_to_browser(self):
        class FakeDriver:
            quit_called = False

            def quit(self):
                self.quit_called = True

        driver = FakeDriver()
        with patch.dict(os.environ, {"BUZZVIL_API_KEY": "k"}), \
             patch.object(buzzvil_api, "find_adgroup_id", return_value=None), \
             patch.object(buzzvil_api, "fetch_day", side_effect=RuntimeError("Buzzvil API 오류: HTTP 500")), \
             patch.object(buzzvil, "build_driver", return_value=driver), \
             patch.object(buzzvil, "login"), \
             patch.object(buzzvil, "get_yesterday_data", return_value={"imps": 5, "clicks": 4, "cost": 3}):
            result = buzzvil.scrape_campaigns(self.CAMPAIGNS, target_date="2026-11-15")

        self.assertEqual(result[0]["imps"], 5)
        self.assertTrue(driver.quit_called)

    def test_no_key_uses_browser(self):
        class FakeDriver:
            def quit(self):
                pass

        env = {k: v for k, v in os.environ.items() if k != "BUZZVIL_API_KEY"}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(buzzvil, "build_driver", return_value=FakeDriver()), \
             patch.object(buzzvil, "login"), \
             patch.object(buzzvil, "get_yesterday_data", return_value={"imps": 1, "clicks": 1, "cost": 1}):
            result = buzzvil.scrape_campaigns(self.CAMPAIGNS, target_date="2026-11-15")

        self.assertEqual(result[0]["cost"], 1)

    def test_error_message_never_contains_key(self):
        import urllib.error

        err = urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None)
        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(RuntimeError) as ctx:
                buzzvil_api._get("https://ad.buzzvil.com/api/public/adgroups", "SECRETKEY123")
        self.assertNotIn("SECRETKEY123", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
