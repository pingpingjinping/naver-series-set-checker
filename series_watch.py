import json
import os
import re
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BASE = "https://series.naver.com"
SEARCH_URL = "https://series.naver.com/search/search.series"
VOLUME_LIST_URL = "https://series.naver.com/comic/volumeList.series"
COMIC_DETAIL_URL = "https://series.naver.com/comic/detail.series?productNo={product_no}"

WATCH_FILE = Path(os.environ.get("SERIES_WATCH_FILE", "series_watch.txt"))
STATE_FILE = Path(os.environ.get("SERIES_WATCH_STATE_FILE", "series_watch_state.json"))
DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK", "").strip()
KST = ZoneInfo("Asia/Seoul")

MAX_RELEASE_ALERTS = 3
SEARCH_PAGES = 2
FALLBACK_SEARCH_PAGES = 3

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/150.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
}

TRAILING_META_RE = re.compile(
    r"\s*\(\s*총\s*\d+\s*[권화]\s*/\s*(?:완결|미완결)\s*\)\s*$"
)
COUNT_STATUS_RE = re.compile(r"총\s*(\d+)\s*(권|화)\s*/\s*(완결|미완결)")
DATE_RE = re.compile(r"\b(20\d{2}\.\d{2}\.\d{2}\.)")
ISO_DATE_RE = re.compile(r"\b(20\d{2})[-./](\d{1,2})[-./](\d{1,2})\b")
PUNCT_AND_SPACE_RE = re.compile(r"[\s:;!?~·•\-_,.`'\"“”‘’()\[\]<>{}/&+\\|]+")
BRACKET_TAG_RE = re.compile(r"\[[^\]]*\]")

NEXT_PREFIX_RE = re.compile(r"^(?:next|다음권)\s*:\s*(.+)$", re.IGNORECASE)
RELEASE_PREFIX_RE = re.compile(r"^(?:release|입점|입점대기)\s*:\s*(.+)$", re.IGNORECASE)

WATCH_FILE_HEADER = "# 네이버 시리즈 만화 추적 목록 (한 줄에 하나씩 입력)"
RELEASE_SECTION_HEADER = (
    "# === 입점 대기 (제목 입력 → 시리즈에 올라오면 3일간 3회 알림 후 자동 삭제) ==="
)
NEXT_SECTION_HEADER = (
    "# === 다음권 추적 (URL / '제목 | URL' / 제목 입력 → 후속권 출시 시 알림) ==="
)
RELEASE_SECTION_RE = re.compile(r"^#\s*={2,}\s*입점\s*대기")
NEXT_SECTION_RE = re.compile(r"^#\s*={2,}\s*다음권")


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def normalize_match_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text or "").lower()
    return PUNCT_AND_SPACE_RE.sub("", normalized)


def strip_trailing_meta(title: str) -> str:
    return TRAILING_META_RE.sub("", clean_text(title)).strip()


def normalize_date_str(text: str) -> str:
    text = clean_text(text)
    if not text:
        return ""
    m = ISO_DATE_RE.search(text)
    if m:
        year, month, day = map(int, m.groups())
        return f"{year:04d}.{month:02d}.{day:02d}."
    return text


def title_matches(query: str, candidate_title: str) -> bool:
    norm_q = normalize_match_text(query)
    norm_c = normalize_match_text(strip_trailing_meta(candidate_title))
    if not norm_q or not norm_c:
        return False
    return norm_q in norm_c


def extract_comic_product_no(value: str) -> str | None:
    text = (value or "").strip()
    if not text.startswith(("http://", "https://")):
        return None
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    if host not in {"series.naver.com", "m.series.naver.com"}:
        raise ValueError(f"네이버 시리즈 URL이 아닙니다: {text}")
    if "/comic/detail.series" not in parsed.path:
        raise ValueError(
            f"네이버 시리즈 만화 URL(/comic/detail.series?productNo=...)만 지원합니다: {text}"
        )
    qs = parse_qs(parsed.query)
    product_no = (qs.get("productNo") or [""])[0].strip()
    if not product_no.isdigit():
        raise ValueError(f"productNo를 찾을 수 없는 URL입니다: {text}")
    return product_no


def canonical_comic_url(product_no: str) -> str:
    return COMIC_DETAIL_URL.format(product_no=product_no)


def make_entry(mode: str, query: str = "", product_no: str = "") -> dict:
    mode = mode.strip().lower()
    query = clean_text(query)
    product_no = (product_no or "").strip()

    if mode not in {"release", "next"}:
        raise ValueError(f"지원하지 않는 모드입니다: {mode}")

    if mode == "release":
        if not query:
            raise ValueError("입점 대기 모드에는 작품 제목이 필요합니다.")
        key = f"release:{normalize_match_text(query)}"
        raw = query
        return {
            "mode": "release",
            "query": query,
            "product_no": "",
            "url": "",
            "key": key,
            "raw": raw,
        }

    # mode == "next"
    if not product_no and not query:
        raise ValueError("다음권 추적에는 작품 URL 또는 제목이 필요합니다.")

    url = canonical_comic_url(product_no) if product_no else ""
    if product_no and query:
        key = f"next:pno:{product_no}"
        raw = f"{query} | {url}"
    elif product_no:
        key = f"next:pno:{product_no}"
        raw = url
    else:
        key = f"next:title:{normalize_match_text(query)}"
        raw = query

    return {
        "mode": "next",
        "query": query,
        "product_no": product_no,
        "url": url,
        "key": key,
        "raw": raw,
    }


def parse_watch_line(raw_line: str, default_mode: str = "release") -> dict | None:
    line = clean_text(raw_line)
    if not line or line.startswith("#"):
        return None

    # Explicit "제목 | URL" or "URL | 제목" for next-volume tracking (also supports 19+ fallback)
    if "|" in line:
        left, right = [clean_text(part) for part in line.split("|", 1)]
        if left.startswith(("http://", "https://")) and not right.startswith(("http://", "https://")):
            product_no = extract_comic_product_no(left)
            return make_entry("next", query=right, product_no=product_no or "")
        if right.startswith(("http://", "https://")):
            # Strip optional "다음권:" prefix on the left title
            m_next = NEXT_PREFIX_RE.match(left)
            title = m_next.group(1) if m_next else left
            product_no = extract_comic_product_no(right)
            return make_entry("next", query=title, product_no=product_no or "")

    # Explicit next-volume prefix
    m_next = NEXT_PREFIX_RE.match(line)
    if m_next:
        rest = clean_text(m_next.group(1))
        if rest.startswith(("http://", "https://")):
            product_no = extract_comic_product_no(rest)
            return make_entry("next", product_no=product_no or "")
        return make_entry("next", query=rest)

    # Explicit release-wait prefix
    m_rel = RELEASE_PREFIX_RE.match(line)
    if m_rel:
        return make_entry("release", query=m_rel.group(1))

    # Plain URL -> next-volume tracking
    if line.startswith(("http://", "https://")):
        product_no = extract_comic_product_no(line)
        return make_entry("next", product_no=product_no or "")

    # Plain text -> follow active section header ("next" under 다음권 section, else "release")
    if default_mode == "next":
        return make_entry("next", query=line)
    return make_entry("release", query=line)


def is_managed_section_comment(line: str) -> bool:
    stripped = line.strip()
    return (
        stripped == WATCH_FILE_HEADER
        or bool(RELEASE_SECTION_RE.match(stripped))
        or bool(NEXT_SECTION_RE.match(stripped))
    )


def order_entries_by_section(entries: list[dict]) -> list[dict]:
    release_entries = [e for e in entries if e["mode"] == "release"]
    next_entries = [e for e in entries if e["mode"] == "next"]
    return release_entries + next_entries


def read_watch_file(path: Path | None = None) -> tuple[list[str], list[dict]]:
    target = path or WATCH_FILE
    if not target.exists():
        return [], []

    comments: list[str] = []
    entries: list[dict] = []
    seen_keys: set[str] = set()
    current_section = "release"

    for raw in target.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            if RELEASE_SECTION_RE.match(stripped):
                current_section = "release"
            elif NEXT_SECTION_RE.match(stripped):
                current_section = "next"
            elif not is_managed_section_comment(stripped):
                comments.append(stripped)
            continue
        entry = parse_watch_line(stripped, default_mode=current_section)
        if not entry or entry["key"] in seen_keys:
            continue
        seen_keys.add(entry["key"])
        entries.append(entry)

    return comments, entries


def write_watch_file(
    comments: list[str],
    entries: list[dict],
    path: Path | None = None,
) -> None:
    target = path or WATCH_FILE
    custom_comments = [c for c in comments if not is_managed_section_comment(c)]
    release_entries = [e for e in entries if e["mode"] == "release"]
    next_entries = [e for e in entries if e["mode"] == "next"]

    lines: list[str] = [WATCH_FILE_HEADER]
    if custom_comments:
        lines.extend(custom_comments)

    lines.append("")
    lines.append(RELEASE_SECTION_HEADER)
    lines.extend(entry["raw"] for entry in release_entries)

    lines.append("")
    lines.append(NEXT_SECTION_HEADER)
    lines.extend(entry["raw"] for entry in next_entries)

    content = "\n".join(lines).rstrip() + "\n"
    target.write_text(content, encoding="utf-8")


def load_state(path: Path | None = None) -> dict:
    target = path or STATE_FILE
    if not target.exists():
        return {"entries": {}}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("entries"), dict):
            return data
    except Exception:
        pass
    return {"entries": {}}


def save_state(state: dict, path: Path | None = None) -> None:
    target = path or STATE_FILE
    payload = {"entries": state.get("entries", {})}
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def parse_search_results(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    ul = soup.select_one("ul.lst_list")
    if not ul:
        return []

    results: list[dict] = []
    seen: set[str] = set()

    for li in ul.find_all("li", recursive=False):
        title_link = None
        for a in li.select("h3 a[href], a[href]"):
            href = a.get("href", "")
            if "/comic/detail.series" in href and "productNo=" in href:
                title_link = a
                if a.find_parent("h3"):
                    break

        if not title_link:
            continue

        full_url = urljoin(BASE, title_link["href"])
        qs = parse_qs(urlparse(full_url).query)
        product_no = (qs.get("productNo") or [""])[0].strip()
        if not product_no or not product_no.isdigit() or product_no in seen:
            continue
        seen.add(product_no)

        raw_title = clean_text(title_link.get_text(" ", strip=True))
        if not raw_title:
            img = li.select_one("img[alt]")
            raw_title = clean_text(img.get("alt", "")) if img else ""
        title = strip_trailing_meta(raw_title)
        if not title:
            continue

        adult = bool(li.select_one("em.ico.n19"))
        if not adult:
            h3 = li.select_one("h3")
            if h3 and "19금" in clean_text(h3.get_text(" ", strip=True)):
                adult = True

        info_node = li.select_one("p.info")
        info_text = clean_text(info_node.get_text(" ", strip=True)) if info_node else clean_text(li.get_text(" ", strip=True))
        full_li_text = clean_text(li.get_text(" ", strip=True))

        volume_count = None
        unit = ""
        completed = None
        m_cnt = COUNT_STATUS_RE.search(info_text) or COUNT_STATUS_RE.search(full_li_text)
        if m_cnt:
            volume_count = int(m_cnt.group(1))
            unit = m_cnt.group(2)
            completed = m_cnt.group(3) == "완결"

        m_date = DATE_RE.search(info_text) or DATE_RE.search(full_li_text)
        date_str = m_date.group(1) if m_date else ""

        authors = []
        for author_node in li.select("span.author"):
            name = clean_text(author_node.get_text(" ", strip=True))
            if name and name not in authors:
                authors.append(name)

        results.append(
            {
                "id": product_no,
                "title": title,
                "url": canonical_comic_url(product_no),
                "adult": adult,
                "volume_count": volume_count,
                "unit": unit,
                "completed": completed,
                "date": date_str,
                "author": ", ".join(authors),
            }
        )

    return results


def search_comics(query: str, max_pages: int = SEARCH_PAGES) -> list[dict]:
    collected: dict[str, dict] = {}
    for page in range(1, max_pages + 1):
        params = {
            "t": "comic",
            "q": query,
            "so": "date.dsc",
            "page": page,
        }
        r = requests.get(SEARCH_URL, params=params, headers=HEADERS, timeout=30)
        r.raise_for_status()
        parsed = parse_search_results(r.text)
        for item in parsed:
            collected.setdefault(item["id"], item)
        if len(parsed) < 20:
            break
        if page < max_pages:
            time.sleep(0.3)
    return list(collected.values())


def parse_volume_list_payload(product_no: str, payload: dict) -> dict | None:
    result_data = payload.get("resultData")
    if not isinstance(result_data, list) or not result_data:
        return None

    first = result_data[0]
    if not isinstance(first, dict):
        return None

    title = clean_text(
        first.get("productName")
        or first.get("expansionProductName")
        or first.get("socialPluginTitle")
        or ""
    )
    total_count = first.get("totalVolumeCount")
    volume_no = first.get("volumeNo")
    if volume_no is None:
        volume_no = first.get("seriesNo")
    unit = clean_text(first.get("volumeType") or "")
    latest_volume = clean_text(first.get("volumnNameText") or "")
    if not latest_volume and volume_no is not None:
        latest_volume = f"{volume_no}{unit}"

    latest_date = normalize_date_str(first.get("lastVolumeUpdateDate") or "")
    grade_code = str(first.get("seeingGradeTypeCode") or "").upper()
    adult = grade_code in {"G19", "19", "ADULT"}

    return {
        "id": product_no,
        "title": title,
        "url": canonical_comic_url(product_no),
        "volume_count": int(total_count) if isinstance(total_count, int) else None,
        "latest_volume_no": int(volume_no) if isinstance(volume_no, int) else None,
        "unit": unit,
        "latest_volume": latest_volume,
        "latest_date": latest_date,
        "completed": None,
        "adult": adult,
        "source": "volume_list",
    }


def fetch_volume_list_info(product_no: str) -> tuple[dict | None, str]:
    """Fetch volume info via volumeList JSON API.

    Returns (info_dict, status) where status is one of:
    - "ok"
    - "adult_or_blocked" (HTTP 500 or nidlogin redirect)
    - "empty"
    """
    params = {
        "productNo": product_no,
        "sortOrder": "DESC",
        "page": 1,
    }
    r = requests.get(VOLUME_LIST_URL, params=params, headers=HEADERS, timeout=30)
    if r.status_code == 500 or "nidlogin" in (r.url or ""):
        return None, "adult_or_blocked"
    r.raise_for_status()
    try:
        data = r.json()
    except ValueError:
        if "nidlogin" in r.text[:2000]:
            return None, "adult_or_blocked"
        return None, "empty"

    parsed = parse_volume_list_payload(product_no, data)
    if not parsed:
        return None, "empty"
    return parsed, "ok"


def search_fallback_by_product_no(search_title: str, product_no: str) -> dict | None:
    queries = [clean_text(search_title)]
    stripped = clean_text(BRACKET_TAG_RE.sub(" ", search_title))
    if stripped and stripped not in queries:
        queries.append(stripped)

    for q in queries:
        if not q:
            continue
        results = search_comics(q, max_pages=FALLBACK_SEARCH_PAGES)
        for item in results:
            if item["id"] == product_no:
                count = item.get("volume_count")
                unit = item.get("unit") or ""
                return {
                    "id": product_no,
                    "title": item["title"],
                    "url": item["url"],
                    "volume_count": count,
                    "latest_volume_no": count,
                    "unit": unit,
                    "latest_volume": f"{count}{unit}" if count is not None else "",
                    "latest_date": item.get("date") or "",
                    "completed": item.get("completed"),
                    "adult": bool(item.get("adult")),
                    "source": "search_fallback",
                }
        time.sleep(0.2)
    return None


def select_best_next_match(query: str, results: list[dict]) -> dict | None:
    matches = [item for item in results if title_matches(query, item.get("title", ""))]
    if not matches:
        return None

    norm_q = normalize_match_text(query)
    query_wants_set = "세트" in query
    query_wants_episode = "연재" in query or "화" in query

    def score(item: dict):
        title = item.get("title", "")
        norm_t = normalize_match_text(title)
        is_exact = norm_t == norm_q
        is_set = "세트" in title
        is_volume = item.get("unit") == "권" or "단행본" in title
        return (
            0 if is_exact else 1,
            0 if (query_wants_set == is_set) else 1,
            0 if (not query_wants_episode and is_volume) else 1,
            len(norm_t),
        )

    matches.sort(key=score)
    return matches[0]


def fetch_next_volume_info(entry: dict, prev_state: dict | None = None) -> dict:
    prev_state = prev_state or {}
    product_no = entry.get("product_no") or prev_state.get("product_no") or ""
    search_title = entry.get("query") or prev_state.get("title") or ""

    if product_no:
        info, status = fetch_volume_list_info(product_no)
        if status == "ok" and info:
            # Enrich completion status from search if title is known and not yet set
            if not info["title"] and search_title:
                info["title"] = search_title
            return info

        if status == "adult_or_blocked":
            if search_title:
                fallback = search_fallback_by_product_no(search_title, product_no)
                if fallback:
                    return fallback
                return {
                    "error": "search_fallback_not_found",
                    "message": (
                        f"19금 작품({product_no}) 상세 페이지가 차단되어 '{search_title}'로 "
                        "검색 우회를 시도했지만 목록에서 찾지 못했습니다."
                    ),
                }
            return {
                "error": "adult_requires_title",
                "message": (
                    "19금(청불) 작품은 로그인 없이 URL 단독 조회가 불가합니다. "
                    "'작품 제목 | URL' 형식으로 제목을 함께 등록해주세요."
                ),
            }

        return {
            "error": "empty_volume_list",
            "message": f"작품({product_no})의 권/회차 정보를 불러오지 못했습니다.",
        }

    # No product_no yet: title-only next-volume tracking
    results = search_comics(search_title, max_pages=SEARCH_PAGES)
    best = select_best_next_match(search_title, results)
    if not best:
        return {
            "error": "not_found",
            "message": f"네이버 시리즈 만화 검색에서 '{search_title}' 작품을 찾지 못했습니다.",
        }

    if not best.get("adult"):
        info, status = fetch_volume_list_info(best["id"])
        if status == "ok" and info:
            if info.get("completed") is None:
                info["completed"] = best.get("completed")
            return info

    count = best.get("volume_count")
    unit = best.get("unit") or ""
    return {
        "id": best["id"],
        "title": best["title"],
        "url": best["url"],
        "volume_count": count,
        "latest_volume_no": count,
        "unit": unit,
        "latest_volume": f"{count}{unit}" if count is not None else "",
        "latest_date": best.get("date") or "",
        "completed": best.get("completed"),
        "adult": bool(best.get("adult")),
        "source": "search",
    }


def detect_next_volume_update(old: dict | None, new: dict) -> bool:
    if not old or old.get("error"):
        return False

    old_count = old.get("volume_count")
    new_count = new.get("volume_count")
    if isinstance(old_count, int) and isinstance(new_count, int) and old_count > 0:
        if new_count > old_count:
            return True

    old_no = old.get("latest_volume_no")
    new_no = new.get("latest_volume_no")
    if isinstance(old_no, int) and isinstance(new_no, int) and old_no > 0:
        if new_no > old_no:
            return True

    return False


def format_count_label(item: dict) -> str:
    latest = clean_text(item.get("latest_volume") or "")
    count = item.get("volume_count")
    unit = item.get("unit") or ""
    if latest:
        return latest
    if isinstance(count, int):
        return f"{count}{unit}" if unit else str(count)
    return "알 수 없음"


def format_release_item_meta(item: dict) -> str:
    parts = []
    if item.get("adult"):
        parts.append("19금")
    count = item.get("volume_count")
    unit = item.get("unit") or ""
    completed = item.get("completed")
    if isinstance(count, int):
        status = ""
        if completed is True:
            status = "/완결"
        elif completed is False:
            status = "/미완결"
        parts.append(f"총 {count}{unit}{status}")
    if item.get("date"):
        parts.append(item["date"])
    return " · ".join(parts)


def build_discord_chunks(release_alerts: list[dict], next_alerts: list[dict]) -> list[str]:
    messages: list[str] = []

    if release_alerts:
        header = "🎉 **네이버 시리즈 만화 입점 감지!**\n"
        current = header
        for alert in release_alerts:
            num = alert["alert_num"]
            suffix = (
                f"알림 {num}/{MAX_RELEASE_ALERTS} · 목록에서 자동 삭제"
                if alert["is_final"]
                else f"알림 {num}/{MAX_RELEASE_ALERTS}"
            )
            block = f"\n**{alert['query']}** `({suffix})`\n"
            for item in alert["items"]:
                meta = format_release_item_meta(item)
                meta_text = f" ({meta})" if meta else ""
                block += f"• **[{item['title']}]({item['url']})**{meta_text}\n"

            if len(current) + len(block) > 1900 and current != header:
                messages.append(current.rstrip())
                current = "🎉 **네이버 시리즈 만화 입점 감지! (계속)**\n" + block
            else:
                current += block

        if current.strip():
            messages.append(current.rstrip())

    if next_alerts:
        header = "📚 **네이버 시리즈 다음권 출시!**\n"
        current = header
        for alert in next_alerts:
            adult_tag = "🔞 " if alert.get("adult") else ""
            date_text = f" ({alert['latest_date']})" if alert.get("latest_date") else ""
            block = (
                f"\n{adult_tag}**[{alert['title']}]({alert['url']})**\n"
                f"• {alert['old_label']} → **{alert['new_label']}**{date_text}\n"
            )
            if len(current) + len(block) > 1900 and current != header:
                messages.append(current.rstrip())
                current = "📚 **네이버 시리즈 다음권 출시! (계속)**\n" + block
            else:
                current += block

        if current.strip():
            messages.append(current.rstrip())

    return messages


def post_discord_messages(messages: list[str], webhook: str | None = None) -> None:
    target_webhook = (webhook if webhook is not None else DISCORD_WEBHOOK).strip()
    if not target_webhook:
        raise RuntimeError("DISCORD_WEBHOOK secret이 설정되어 있지 않습니다.")

    for content in messages:
        r = requests.post(
            target_webhook,
            json={"content": content, "flags": 4},
            timeout=30,
        )
        r.raise_for_status()
        time.sleep(0.4)


def run_watch(
    watch_file: Path | None = None,
    state_file: Path | None = None,
    now_kst: datetime | None = None,
    init_only: bool = False,
    send_empty_notice: bool = False,
    webhook: str | None = None,
    search_fn=None,
    next_fetch_fn=None,
    post_fn=None,
) -> dict:
    now = now_kst or datetime.now(KST)
    today_kst = now.strftime("%Y-%m-%d")
    now_iso = now.isoformat()

    comments, entries = read_watch_file(watch_file)
    state = load_state(state_file)
    old_entries = state.get("entries", {})
    new_entries: dict[str, dict] = {}

    do_search = search_fn or search_comics
    do_next_fetch = next_fetch_fn or fetch_next_volume_info
    do_post = post_fn or (lambda msgs: post_discord_messages(msgs, webhook=webhook))

    if not entries:
        print("등록된 네이버 시리즈 작품이 없습니다.")
        if old_entries:
            save_state({"entries": {}}, state_file)
        if send_empty_notice:
            do_post(["ℹ️ 등록된 네이버 시리즈 추적 작품이 없습니다."])
        return {"release_alerts": [], "next_alerts": [], "removed_keys": []}

    release_alerts: list[dict] = []
    next_alerts: list[dict] = []
    pending_release_updates: list[tuple[str, int, bool]] = []

    for entry in entries:
        key = entry["key"]
        prev = old_entries.get(key)

        if init_only and prev is not None and not prev.get("error"):
            new_entries[key] = prev
            continue

        if entry["mode"] == "release":
            query = entry["query"]
            try:
                results = do_search(query)
            except Exception as exc:
                print(f"입점 대기 검색 실패: {query} ({exc})")
                if prev is not None:
                    updated_prev = dict(prev)
                    updated_prev["last_error"] = str(exc)
                    updated_prev["last_checked"] = now_iso
                    new_entries[key] = updated_prev
                continue

            matches = [item for item in results if title_matches(query, item.get("title", ""))]

            if prev is None:
                baseline_ids = [item["id"] for item in matches]
                new_entries[key] = {
                    "mode": "release",
                    "query": query,
                    "baseline_ids": baseline_ids,
                    "baseline_count": len(baseline_ids),
                    "baseline_titles": [item["title"] for item in matches[:3]],
                    "detected_items": {},
                    "alert_count": 0,
                    "last_alert_date": "",
                    "last_checked": now_iso,
                }
                if baseline_ids:
                    print(f"[기준점] 입점 대기 '{query}': 기존 검색결과 {len(baseline_ids)}건 기록")
                else:
                    print(f"[기준점] 입점 대기 '{query}': 미입점 대기 시작")
            else:
                baseline_ids = set(prev.get("baseline_ids") or [])
                detected_items = dict(prev.get("detected_items") or {})
                alert_count = int(prev.get("alert_count") or 0)
                last_alert_date = str(prev.get("last_alert_date") or "")

                for item in matches:
                    pid = item["id"]
                    if pid in baseline_ids:
                        continue
                    existing = detected_items.get(pid)
                    detected_items[pid] = {
                        **item,
                        "first_detected_date": (
                            existing.get("first_detected_date") if existing else today_kst
                        ),
                    }

                entry_state = {
                    "mode": "release",
                    "query": query,
                    "baseline_ids": sorted(baseline_ids),
                    "baseline_count": len(baseline_ids),
                    "baseline_titles": prev.get("baseline_titles") or [],
                    "detected_items": detected_items,
                    "alert_count": alert_count,
                    "last_alert_date": last_alert_date,
                    "last_checked": now_iso,
                }
                new_entries[key] = entry_state

                if (
                    not init_only
                    and detected_items
                    and alert_count < MAX_RELEASE_ALERTS
                    and last_alert_date != today_kst
                ):
                    next_num = alert_count + 1
                    is_final = next_num >= MAX_RELEASE_ALERTS
                    release_alerts.append(
                        {
                            "key": key,
                            "query": query,
                            "alert_num": next_num,
                            "is_final": is_final,
                            "items": list(detected_items.values()),
                        }
                    )
                    pending_release_updates.append((key, next_num, is_final))
                    print(
                        f"[입점 감지] '{query}': {len(detected_items)}건 (알림 {next_num}/{MAX_RELEASE_ALERTS})"
                    )
                elif detected_items and last_alert_date == today_kst:
                    print(
                        f"[입점 대기] '{query}': 오늘({today_kst}) 이미 {alert_count}/{MAX_RELEASE_ALERTS}회 알림 완료"
                    )
                else:
                    print(f"[입점 대기] '{query}': 신규 입점 없음")

        else:
            # mode == "next"
            try:
                info = do_next_fetch(entry, prev)
            except Exception as exc:
                print(f"다음권 확인 실패: {entry['raw']} ({exc})")
                if prev is not None:
                    updated_prev = dict(prev)
                    updated_prev["last_error"] = str(exc)
                    updated_prev["last_checked"] = now_iso
                    new_entries[key] = updated_prev
                continue

            if info.get("error"):
                print(f"[다음권 오류] {entry['raw']}: {info.get('message')}")
                if prev is not None and not prev.get("error"):
                    updated_prev = dict(prev)
                    updated_prev["last_error"] = info.get("message", "")
                    updated_prev["last_checked"] = now_iso
                    new_entries[key] = updated_prev
                else:
                    new_entries[key] = {
                        "mode": "next",
                        "query": entry.get("query", ""),
                        "product_no": entry.get("product_no", ""),
                        "url": entry.get("url", ""),
                        "error": info["error"],
                        "error_message": info.get("message", ""),
                        "last_checked": now_iso,
                    }
                continue

            entry_state = {
                "mode": "next",
                "query": entry.get("query", ""),
                "product_no": info["id"],
                "url": info["url"],
                "title": info.get("title") or entry.get("query") or f"작품 {info['id']}",
                "volume_count": info.get("volume_count"),
                "latest_volume_no": info.get("latest_volume_no"),
                "unit": info.get("unit") or "",
                "latest_volume": info.get("latest_volume") or "",
                "latest_date": info.get("latest_date") or "",
                "completed": info.get("completed"),
                "adult": bool(info.get("adult")),
                "source": info.get("source") or "",
                "last_checked": now_iso,
            }

            if prev is None or prev.get("error"):
                print(
                    f"[기준점] 다음권 '{entry_state['title']}': 현재 {format_count_label(entry_state)}"
                )
            elif not init_only and detect_next_volume_update(prev, entry_state):
                old_label = format_count_label(prev)
                new_label = format_count_label(entry_state)
                next_alerts.append(
                    {
                        "key": key,
                        "title": entry_state["title"],
                        "url": entry_state["url"],
                        "old_label": old_label,
                        "new_label": new_label,
                        "latest_date": entry_state.get("latest_date") or "",
                        "adult": entry_state.get("adult", False),
                    }
                )
                print(f"[다음권 출시] '{entry_state['title']}': {old_label} -> {new_label}")
            else:
                print(
                    f"[다음권 유지] '{entry_state['title']}': 현재 {format_count_label(entry_state)}"
                )

            new_entries[key] = entry_state

        time.sleep(0.25)

    messages = build_discord_chunks(release_alerts, next_alerts)
    if messages:
        do_post(messages)
        print(
            f"Discord 알림 전송 완료: 입점 {len(release_alerts)}건 / 다음권 {len(next_alerts)}건"
        )
    elif send_empty_notice and not init_only:
        do_post(["✅ **네이버 시리즈 추적 확인 완료**\n새로 입점되거나 다음권이 출시된 작품이 없습니다."])
        print("신규 알림 없음 안내를 Discord로 전송했습니다.")

    # Only advance release alert counts and auto-remove AFTER Discord post succeeds
    removed_keys: set[str] = set()
    for key, next_num, is_final in pending_release_updates:
        if key not in new_entries:
            continue
        new_entries[key]["alert_count"] = next_num
        new_entries[key]["last_alert_date"] = today_kst
        if is_final:
            removed_keys.add(key)

    if removed_keys:
        remaining_entries = [e for e in entries if e["key"] not in removed_keys]
        for key in removed_keys:
            removed_title = new_entries.get(key, {}).get("query", key)
            new_entries.pop(key, None)
            print(f"[자동 삭제] 3회 알림 완료로 목록에서 제거: {removed_title}")
        write_watch_file(comments, remaining_entries, watch_file)

    save_state({"entries": new_entries}, state_file)
    return {
        "release_alerts": release_alerts,
        "next_alerts": next_alerts,
        "removed_keys": sorted(removed_keys),
    }


def main():
    init_only = os.environ.get("INIT_ONLY", "0").strip() == "1"
    send_empty_notice = os.environ.get("SEND_EMPTY_NOTICE", "0").strip() == "1"
    run_watch(init_only=init_only, send_empty_notice=send_empty_notice)


if __name__ == "__main__":
    main()
