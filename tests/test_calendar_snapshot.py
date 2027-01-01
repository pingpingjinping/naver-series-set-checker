import unittest

from calendar_snapshot import dedupe_items, normalize_title_key
from monthly_release_report import parse_ridi_html


def book(title, source="aladin", day=15, **extra):
    return {"title": title, "source": source, "day": day, "author": "", **extra}


class CalendarDedupeTests(unittest.TestCase):
    def test_range_variants(self):
        for title in ("작품 1~4", "작품 1~4권", "작품 1-4권(완)",
                      "작품 １～４권 (완결)", "작품 1권 ~ 4권"):
            self.assertEqual(normalize_title_key(title), "작품 1~4")

    def test_user_examples(self):
        for first, second in (
            ("다시 한번, 빛 속으로 1~8", "다시 한번, 빛 속으로 1~8권"),
            ("사랑을 두 스푼 1~4 (완)", "사랑을 두 스푼 1~4권(완)"),
            ("진심으로 해도 될까요? 1~2", "진심으로 해도 될까요? 1-2권"),
            ("텐마쿠 시네마 1~3 (완)", "텐마쿠 시네마 1~3권(완)"),
        ):
            with self.subTest(first=first):
                items = dedupe_items([book(first, author="작가 A"),
                                      book(second, "ridi", author="작가 B", exclusive=True)])
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["source"], "both")
                self.assertEqual(items[0]["sources"], ["aladin", "ridi"])
                self.assertFalse(items[0]["exclusive"])

    def test_bare_same_store_prefers_numbered(self):
        items = dedupe_items([book("난죠 양은 나한테 안기고 싶어해"),
                              book("난죠 양은 나한테 안기고 싶어해 1~6")])
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["title"].endswith("1~6"))

    def test_bare_other_store_and_ambiguous_bare_stay_separate(self):
        self.assertEqual(len(dedupe_items([book("작품"), book("작품 1권", "ridi")])), 2)
        self.assertEqual(len(dedupe_items([book("작품"), book("작품 1권"), book("작품 2권")])), 3)

    def test_distinct_editions_volumes_and_days(self):
        items = [book("작품 1~4"), book("작품 1~5"), book("작품 4권"),
                 book("작품 (개정판) 1~4"), book("작품 외전 1~4"),
                 book("작품 1~4", day=16)]
        self.assertEqual(len(dedupe_items(items)), len(items))

    def test_existing_snapshot_is_idempotent(self):
        items = [book("작품", "ridi"),
                 book("작품 1~2권", "both", sources=["aladin", "ridi"]),
                 book("다른 작품 3권", "ridi", exclusive=True)]
        once = dedupe_items(items)
        self.assertEqual(len(once), 2)
        self.assertEqual(dedupe_items(once), once)


class RidiBrowserCalendarTests(unittest.TestCase):
    def test_reads_rendered_date_groups_and_ignores_set_only_releases(self):
        html = """
        <title>2027년 1월 만화 캘린더 - 리디</title>
        <section><h3>12.31. (목)</h3><ul><li>
          <div><a>지난달 작품</a></div><div>작가</div><div></div>
        </li></ul></section>
        <section><h3>1.1. (금)</h3><ul>
          <li><div><a><span>테스트 작품 3권 1/1 세트 오픈</span></a></div>
              <div><div>테스트 작가</div></div>
              <div><img alt="RIDI ONLY"><img alt="후속권 업데이트"><img alt="세트전"></div></li>
          <li><div><a>세트 할인</a></div><div>다른 작가</div>
              <div><img alt="세트전"></div></li>
        </ul></section>
        """
        groups, url = parse_ridi_html(html, 2027, 1)
        self.assertEqual(list(groups), [1])
        self.assertEqual(groups[1]["items"], [{
            "title": "⭐ [RIDI ONLY] 🔄 [후속권] 테스트 작품 3권",
            "author": "테스트 작가",
        }])
        self.assertEqual(url, "https://ridibooks.com/event/11339")

    def test_rejects_wrong_month_and_unavailable_calendar(self):
        with self.assertRaisesRegex(ValueError, "연월이"):
            parse_ridi_html("<title>2026년 12월 만화 캘린더 - 리디</title>", 2027, 1)
        with self.assertRaisesRegex(ValueError, "연월을 찾지"):
            parse_ridi_html("<title>Access denied</title>", 2027, 1)


if __name__ == "__main__":
    unittest.main()
