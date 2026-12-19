import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import manage_series_watch as msw
import numbered_series_watch_report as nswr
import series_watch as sw

KST = ZoneInfo("Asia/Seoul")


SAMPLE_SEARCH_HTML = """
<ul class="lst_list">
  <li>
    <a href="/comic/detail.series?productNo=2434128" class="pic">
      <img alt="베르세르크 [단행본]">
    </a>
    <div class="cont">
      <h3><em class="ico n19">19금</em>
        <a href="/comic/detail.series?productNo=2434128">베르세르크 [단행본]
        (총 43권/미완결)</a>
      </h3>
      <p class="info">
        <span class="author">KENTAROU MIURA</span>
        <em class="bar">|</em> 2026.12.04.
        <em class="bar">|</em> <span class="ellipsis">총43권/미완결</span>
      </p>
    </div>
  </li>
  <li>
    <a href="/comic/detail.series?productNo=15081895" class="pic">
      <img alt="베르세르크 [43권 세트]">
    </a>
    <div class="cont">
      <h3><em class="ico n19">19금</em>
        <a href="/comic/detail.series?productNo=15081895">베르세르크 [43권 세트] (총 43권/미완결)</a>
      </h3>
      <p class="info">
        <span class="author">KENTAROU MIURA</span>
        <em class="bar">|</em> 2026.12.04.
        <em class="bar">|</em> <span class="ellipsis">총43권/미완결</span>
      </p>
    </div>
  </li>
  <li>
    <a href="/comic/detail.series?productNo=9042627" class="pic">
      <img alt="고양이와 할아버지 [컬러판][단행본]">
    </a>
    <div class="cont">
      <h3>
        <a href="/comic/detail.series?productNo=9042627">고양이와 할아버지 [컬러판][단행본] (총 12권/미완결)</a>
      </h3>
      <p class="info">
        <span class="author">Nekomaki</span>
        <em class="bar">|</em> 2026.12.18.
        <em class="bar">|</em> <span class="ellipsis">총12권/미완결</span>
      </p>
    </div>
  </li>
</ul>
"""


class SeriesWatchParsingTests(unittest.TestCase):
    def test_title_matching_ignores_spaces_and_punctuation(self):
        self.assertTrue(sw.title_matches("마법사의 신부", "마법사의신부 [단행본]"))
        self.assertTrue(sw.title_matches("Re:제로", "re 제로 [코믹스] (총 5권/미완결)"))
        self.assertFalse(sw.title_matches("마법사의 신부", "마법사의 제자"))

    def test_parse_watch_line_variants(self):
        e1 = sw.parse_watch_line("리디 선독점 신작")
        self.assertEqual(e1["mode"], "release")
        self.assertEqual(e1["query"], "리디 선독점 신작")

        e2 = sw.parse_watch_line(
            "https://m.series.naver.com/comic/detail.series?productNo=9042627&foo=bar"
        )
        self.assertEqual(e2["mode"], "next")
        self.assertEqual(e2["product_no"], "9042627")
        self.assertEqual(
            e2["raw"], "https://series.naver.com/comic/detail.series?productNo=9042627"
        )

        e3 = sw.parse_watch_line(
            "베르세르크 [단행본] | https://series.naver.com/comic/detail.series?productNo=2434128"
        )
        self.assertEqual(e3["mode"], "next")
        self.assertEqual(e3["product_no"], "2434128")
        self.assertEqual(e3["query"], "베르세르크 [단행본]")

        e4 = sw.parse_watch_line("다음권: 베르세르크 [단행본]")
        self.assertEqual(e4["mode"], "next")
        self.assertEqual(e4["query"], "베르세르크 [단행본]")
        self.assertEqual(e4["product_no"], "")

        with self.assertRaises(ValueError):
            sw.parse_watch_line("https://series.naver.com/novel/detail.series?productNo=12345")

    def test_parse_search_results_extracts_adult_and_volume_count(self):
        items = sw.parse_search_results(SAMPLE_SEARCH_HTML)
        self.assertEqual(len(items), 3)

        berserk = items[0]
        self.assertEqual(berserk["id"], "2434128")
        self.assertEqual(berserk["title"], "베르세르크 [단행본]")
        self.assertTrue(berserk["adult"])
        self.assertEqual(berserk["volume_count"], 43)
        self.assertEqual(berserk["unit"], "권")
        self.assertFalse(berserk["completed"])
        self.assertEqual(berserk["date"], "2026.12.04.")

        cat = items[2]
        self.assertEqual(cat["id"], "9042627")
        self.assertFalse(cat["adult"])
        self.assertEqual(cat["volume_count"], 12)

    def test_select_best_next_match_prefers_non_set_volume(self):
        items = sw.parse_search_results(SAMPLE_SEARCH_HTML)
        best = sw.select_best_next_match("베르세르크", items)
        self.assertIsNotNone(best)
        self.assertEqual(best["id"], "2434128")


class SeriesWatchFlowTests(unittest.TestCase):
    def test_release_wait_alerts_three_days_then_auto_removes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            watch_file = Path(tmpdir) / "series_watch.txt"
            state_file = Path(tmpdir) / "series_watch_state.json"
            watch_file.write_text("# header\n\n리디 신작 만화\n", encoding="utf-8")

            posted: list[list[str]] = []

            # Day 0: not yet released -> baseline 0, no alert
            res0 = sw.run_watch(
                watch_file=watch_file,
                state_file=state_file,
                now_kst=datetime(2027, 1, 10, 6, 10, tzinfo=KST),
                search_fn=lambda q: [],
                post_fn=lambda msgs: posted.append(msgs),
            )
            self.assertEqual(len(res0["release_alerts"]), 0)
            self.assertEqual(len(posted), 0)

            released_item = [
                {
                    "id": "16000001",
                    "title": "리디 신작 만화 [단행본]",
                    "url": "https://series.naver.com/comic/detail.series?productNo=16000001",
                    "adult": False,
                    "volume_count": 1,
                    "unit": "권",
                    "completed": False,
                    "date": "2027.02.01.",
                    "author": "작가",
                }
            ]

            # Day 1 morning: detected -> alert 1/3
            res1 = sw.run_watch(
                watch_file=watch_file,
                state_file=state_file,
                now_kst=datetime(2027, 2, 1, 6, 10, tzinfo=KST),
                search_fn=lambda q: released_item,
                post_fn=lambda msgs: posted.append(msgs),
            )
            self.assertEqual(len(res1["release_alerts"]), 1)
            self.assertEqual(res1["release_alerts"][0]["alert_num"], 1)
            self.assertEqual(res1["removed_keys"], [])
            self.assertIn("알림 1/3", posted[-1][0])

            # Day 1 afternoon manual check: same KST day -> must NOT alert again
            res1_dup = sw.run_watch(
                watch_file=watch_file,
                state_file=state_file,
                now_kst=datetime(2027, 2, 1, 15, 0, tzinfo=KST),
                search_fn=lambda q: released_item,
                post_fn=lambda msgs: posted.append(msgs),
            )
            self.assertEqual(len(res1_dup["release_alerts"]), 0)
            self.assertEqual(len(posted), 1)

            # Day 2 morning: alert 2/3
            res2 = sw.run_watch(
                watch_file=watch_file,
                state_file=state_file,
                now_kst=datetime(2027, 2, 2, 6, 10, tzinfo=KST),
                search_fn=lambda q: released_item,
                post_fn=lambda msgs: posted.append(msgs),
            )
            self.assertEqual(res2["release_alerts"][0]["alert_num"], 2)
            self.assertEqual(res2["removed_keys"], [])
            self.assertIn("알림 2/3", posted[-1][0])

            # Day 3 morning: alert 3/3 -> auto-remove from watch_file and state_file
            res3 = sw.run_watch(
                watch_file=watch_file,
                state_file=state_file,
                now_kst=datetime(2027, 2, 3, 6, 10, tzinfo=KST),
                search_fn=lambda q: released_item,
                post_fn=lambda msgs: posted.append(msgs),
            )
            self.assertEqual(res3["release_alerts"][0]["alert_num"], 3)
            self.assertTrue(res3["release_alerts"][0]["is_final"])
            self.assertEqual(len(res3["removed_keys"]), 1)
            self.assertIn("자동 삭제", posted[-1][0])

            comments, entries = sw.read_watch_file(watch_file)
            self.assertEqual(comments, ["# header"])
            self.assertEqual(entries, [])
            self.assertEqual(sw.load_state(state_file)["entries"], {})

    def test_next_volume_detection_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            watch_file = Path(tmpdir) / "series_watch.txt"
            state_file = Path(tmpdir) / "series_watch_state.json"
            watch_file.write_text(
                "베르세르크 [단행본] | https://series.naver.com/comic/detail.series?productNo=2434128\n",
                encoding="utf-8",
            )

            posted: list[list[str]] = []
            vol43 = {
                "id": "2434128",
                "title": "베르세르크 [단행본]",
                "url": "https://series.naver.com/comic/detail.series?productNo=2434128",
                "volume_count": 43,
                "latest_volume_no": 43,
                "unit": "권",
                "latest_volume": "43권",
                "latest_date": "2026.12.04.",
                "completed": False,
                "adult": True,
                "source": "search_fallback",
            }
            vol44 = dict(vol43, volume_count=44, latest_volume_no=44, latest_volume="44권", latest_date="2027.03.01.")

            # Initial baseline -> no alert
            sw.run_watch(
                watch_file=watch_file,
                state_file=state_file,
                next_fetch_fn=lambda e, p: vol43,
                post_fn=lambda msgs: posted.append(msgs),
            )
            self.assertEqual(len(posted), 0)

            # Volume 44 released -> alert & entry remains in watch_file
            res = sw.run_watch(
                watch_file=watch_file,
                state_file=state_file,
                next_fetch_fn=lambda e, p: vol44,
                post_fn=lambda msgs: posted.append(msgs),
            )
            self.assertEqual(len(res["next_alerts"]), 1)
            self.assertIn("43권 → **44권**", posted[-1][0])
            self.assertIn("🔞", posted[-1][0])

            _, entries = sw.read_watch_file(watch_file)
            self.assertEqual(len(entries), 1)

    def test_adult_url_without_title_returns_helpful_error(self):
        entry = sw.parse_watch_line(
            "https://series.naver.com/comic/detail.series?productNo=2434128"
        )
        with patch.object(sw, "fetch_volume_list_info", return_value=(None, "adult_or_blocked")):
            info = sw.fetch_next_volume_info(entry, {})
        self.assertEqual(info["error"], "adult_requires_title")

    def test_adult_url_with_title_uses_search_fallback(self):
        entry = sw.parse_watch_line(
            "베르세르크 [단행본] | https://series.naver.com/comic/detail.series?productNo=2434128"
        )
        parsed_results = sw.parse_search_results(SAMPLE_SEARCH_HTML)
        with patch.object(sw, "fetch_volume_list_info", return_value=(None, "adult_or_blocked")), \
             patch.object(sw, "search_comics", return_value=parsed_results):
            info = sw.fetch_next_volume_info(entry, {})
        self.assertEqual(info["id"], "2434128")
        self.assertEqual(info["volume_count"], 43)
        self.assertTrue(info["adult"])
        self.assertEqual(info["source"], "search_fallback")

    def test_manage_add_upgrade_remove_and_report(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            watch_file = Path(tmpdir) / "series_watch.txt"
            state_file = Path(tmpdir) / "series_watch_state.json"

            msw.apply_changes(
                add_items="신작 A",
                add_mode="release",
                watch_file=watch_file,
                state_file=state_file,
            )
            msw.apply_changes(
                add_items="https://series.naver.com/comic/detail.series?productNo=2434128",
                add_mode="next",
                watch_file=watch_file,
                state_file=state_file,
            )
            # Upgrade URL-only entry to "제목 | URL"
            res_upgrade = msw.apply_changes(
                add_items="베르세르크 [단행본]",
                add_mode="next",
                add_url="https://series.naver.com/comic/detail.series?productNo=2434128",
                watch_file=watch_file,
                state_file=state_file,
            )
            self.assertEqual(len(res_upgrade["updated"]), 1)
            _, entries = sw.read_watch_file(watch_file)
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[1]["query"], "베르세르크 [단행본]")

            chunks = nswr.build_report_chunks(watch_file=watch_file, state_file=state_file)
            report_text = "\n".join(chunks)
            self.assertIn("#1 · [입점 대기] 신작 A", report_text)
            self.assertIn("#2 · [다음권]", report_text)

            # Remove #1
            msw.apply_changes(
                remove_numbers="1",
                watch_file=watch_file,
                state_file=state_file,
            )
            _, remaining = sw.read_watch_file(watch_file)
            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0]["product_no"], "2434128")

    def test_sectioned_watch_file_roundtrip_and_manual_next_title(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            watch_file = Path(tmpdir) / "series_watch.txt"
            state_file = Path(tmpdir) / "series_watch_state.json"

            # Add next-volume first, then release-wait -> file must group release first, then next
            msw.apply_changes(
                add_items="베르세르크 [단행본]",
                add_mode="next",
                watch_file=watch_file,
                state_file=state_file,
            )
            msw.apply_changes(
                add_items="리디 신작",
                add_mode="release",
                watch_file=watch_file,
                state_file=state_file,
            )

            text = watch_file.read_text(encoding="utf-8")
            self.assertIn(sw.RELEASE_SECTION_HEADER, text)
            self.assertIn(sw.NEXT_SECTION_HEADER, text)
            self.assertLess(text.index("리디 신작"), text.index(sw.NEXT_SECTION_HEADER))
            self.assertLess(text.index(sw.NEXT_SECTION_HEADER), text.index("베르세르크 [단행본]"))

            # Round-trip read must preserve plain title under 다음권 추적 as mode="next"
            _, entries = sw.read_watch_file(watch_file)
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[0]["mode"], "release")
            self.assertEqual(entries[0]["query"], "리디 신작")
            self.assertEqual(entries[1]["mode"], "next")
            self.assertEqual(entries[1]["query"], "베르세르크 [단행본]")


if __name__ == "__main__":
    unittest.main()
