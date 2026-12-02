import unittest
from unittest.mock import patch

from crawlers import rtbhouse

CAMPAIGN_MAP = {"Android": {"label": "RTB_APP", "material": "m", "media_type": "RT"}}


class RtbNoDataTests(unittest.TestCase):
    def _scrape(self, call_api):
        with patch.object(rtbhouse, "_call_api", side_effect=call_api), \
             patch.object(rtbhouse, "_get_credentials", return_value=("u@x.com", "pw")):
            return rtbhouse.scrape(
                "https://panel.rtbhouse.com/dashboard/appHash?x=1",
                "https://panel.rtbhouse.com/dashboard/webHash?x=1",
                target_date="2026-12-01",
                app_campaign_map=CAMPAIGN_MAP,
            )

    def test_empty_api_response_is_no_data_not_error(self):
        app_data, web_data = self._scrape(lambda **k: [])

        self.assertEqual(app_data, [])  # None(오류)이 아니라 빈 목록
        self.assertEqual(web_data, {"imps": 0, "clicks": 0, "cost": 0})

    def test_api_error_still_returns_none(self):
        def boom(**k):
            raise RuntimeError("api error")

        app_data, web_data = self._scrape(boom)

        self.assertIsNone(app_data)
        self.assertIsNone(web_data)


if __name__ == "__main__":
    unittest.main()
