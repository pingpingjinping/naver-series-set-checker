#!/usr/bin/env python3
import argparse
import json
import re
import sys
import unicodedata
from datetime import datetime
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

from monthly_release_report import parse_aladin, parse_ridi, parse_ridi_html

KST = ZoneInfo("Asia/Seoul")
STATE_DIR = Path.home() / ".local/state/naver-series-set-checker"
DEFAULT_OUTPUT = STATE_DIR / "release_calendar.json"


def title_is_exclusive(source: str, title: str) -> bool:
    if source == "ridi":
        return "[RIDI ONLY]" in title
    if source == "aladin":
        return "[알라딘 독점]" in title
    return False


def clean_calendar_title(source: str, title: str) -> str:
    for label in (
        "⭐ [RIDI ONLY]",
        "⭐ [알라딘 독점]",
        "🆕 [신작]",
        "🆕 [신간]",
        "🔄 [후속권]",
        "✨ [신규 연재]",
    ):
        title = title.replace(label, "")

    return " ".join(title.split()).strip()


def normalize_base_key(title: str) -> str:
    title = re.sub(r"[\s\-‐‑‒–—―_:：·・,，.。!！?？'\"“”‘’()\[\]{}（）【】「」『』〈〉《》]+", " ", title)
    return " ".join(title.split()).strip()


def title_parts(title: str) -> tuple:
    title = unicodedata.normalize("NFKC", title.lstrip("⭐🌟").strip()).casefold()
    complete = re.search(r"\s*[\(\[]\s*(?:완결|완)\s*[\)\]]\s*$", title)
    candidate = title[:complete.start()].rstrip() if complete else title
    patterns = (
        r"^(.+?)\s+(?:제\s*)?(\d+)\s*권?\s*[~\-‐‑‒–—―∼〜]\s*(?:제\s*)?(\d+)\s*권?$",
        r"^(.+?)\s*(?:제\s*)?(\d+)\s*권$",
        r"^(.+?)\s+vol(?:ume)?\.?\s*(\d+)$",
        r"^(.+?)\s*[\(\[]\s*(\d+)\s*[\)\]]$",
        r"^(.+?)\s+(\d+)$",
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, candidate)
        if match:
            base = normalize_base_key(match.group(1))
            if base:
                volumes = tuple(int(n) for n in match.groups()[1:])
                return base, volumes, bool(complete)
    return normalize_base_key(title), None, False


def normalize_title_key(title: str) -> str:
    base, volumes, _ = title_parts(title)
    return base if volumes is None else base + " " + "~".join(map(str, volumes))

def source_items(source: str, groups: dict) -> list[dict]:
    items = []
    for day in sorted(groups):
        group = groups[day]
        records = group.get("items")
        if not records:
            records = [{"title": title, "author": ""} for title in group.get("titles", [])]

        for record in records:
            raw_title = record.get("title", "")
            exclusive = title_is_exclusive(source, raw_title)
            title = clean_calendar_title(source, raw_title)
            if not title:
                continue
            items.append({
                "day": int(day),
                "source": source,
                "title": title,
                "author": " ".join(str(record.get("author", "")).split()).strip(),
                "exclusive": exclusive,
            })
    return items


def choose_author(current: str, incoming: str) -> str:
    current = " ".join((current or "").split()).strip()
    incoming = " ".join((incoming or "").split()).strip()
    if not current:
        return incoming
    if not incoming:
        return current
    if current.casefold() == incoming.casefold():
        return current

    current_vague = bool(re.search(r"외\s*\d+명", current))
    incoming_vague = bool(re.search(r"외\s*\d+명", incoming))
    if current_vague != incoming_vague:
        return incoming if current_vague else current

    # 양쪽 표기가 다르면 더 구체적인 쪽(보통 이름이 더 많이 적힌 쪽)을 사용.
    return incoming if len(incoming) > len(current) else current


def dedupe_items(items: list[dict]) -> list[dict]:
    # Index numbered entries per day, series and store. A bare title can only
    # be folded into a unique numbered entry from the same store.
    candidates = {}
    prepared = []
    for item in items:
        base, volumes, complete = title_parts(item["title"])
        sources = item.get("sources") or [item["source"]]
        day = int(item["day"])
        prepared.append((item, day, base, volumes, complete, sources))
        if volumes is not None:
            for source in sources:
                candidates.setdefault((day, base, source), set()).add(volumes)

    merged = {}
    for item, day, base, volumes, complete, sources in prepared:
        explicit = volumes is not None
        if not explicit:
            # Do not guess if multiple editions/volumes are possible, or if
            # a previously merged bare entry lacks a match at either store.
            matches = [candidates.get((day, base, source), set()) for source in sources]
            if matches and all(len(m) == 1 for m in matches):
                union = set().union(*matches)
                if len(union) == 1:
                    volumes = next(iter(union))

        key = (day, base, volumes)
        entry = merged.get(key)
        # Prefer explicit volume information, then a completion annotation.
        rank = (explicit, complete)
        if entry is None:
            merged[key] = {
                "day": day,
                "source": sources[0],
                "title": item["title"],
                "author": item.get("author", ""),
                "exclusive": bool(item.get("exclusive")),
                "sources": list(dict.fromkeys(sources)),
                "_rank": rank,
            }
            continue

        if rank > entry["_rank"]:
            entry["title"] = item["title"]
            entry["_rank"] = rank

        for source in sources:
            if source not in entry["sources"]:
                entry["sources"].append(source)

        entry["author"] = choose_author(entry.get("author", ""), item.get("author", ""))
        entry["exclusive"] = entry["exclusive"] or bool(item.get("exclusive"))

    result = list(merged.values())
    for item in result:
        item.pop("_rank")
        item["sources"].sort()
        if len(item["sources"]) > 1:
            item["source"] = "both"
            item["exclusive"] = False
    result.sort(key=lambda item: (item["day"], item["title"].casefold()))
    return result

def build_snapshot(year: int, month: int, *, ridi_html: str | None = None) -> dict:
    result = {
        "year": year,
        "month": month,
        "generatedAt": datetime.now(KST).isoformat(),
        "items": [],
        "sources": {},
    }

    for source, label, parser in (
        ("ridi", "리디", partial(parse_ridi_html, ridi_html) if ridi_html is not None else parse_ridi),
        ("aladin", "알라딘", parse_aladin),
    ):
        try:
            groups, url = parser(year, month)
            items = source_items(source, groups)
            result["items"].extend(items)
            result["sources"][source] = {
                "label": label,
                "ok": True,
                "url": url,
                "count": len(items),
                "error": None,
            }
            print(f"{label}: {len(items)}개")
        except Exception as exc:
            result["sources"][source] = {
                "label": label,
                "ok": False,
                "url": None,
                "count": 0,
                "error": f"{type(exc).__name__}: {exc}",
            }
            print(f"{label}: 실패 - {type(exc).__name__}: {exc}")

    result["items"] = dedupe_items(result["items"])
    result["total"] = len(result["items"])
    return result


def write_snapshot(path: Path, snapshot: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def monthly_output_path(year: int, month: int) -> Path:
    return STATE_DIR / f"release_calendar_{year:04d}-{month:02d}.json"


def main() -> int:
    now = datetime.now(KST)
    parser = argparse.ArgumentParser(description="리디/알라딘 월간 출시 일정을 대시보드용 JSON으로 저장")
    parser.add_argument("--year", type=int, default=now.year)
    parser.add_argument("--month", type=int, default=now.month)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    source_options = parser.add_mutually_exclusive_group()
    source_options.add_argument("--rededupe", action="store_true",
                                help="기존 월별 JSON만 다시 중복 정리 (웹 조회 없음)")
    source_options.add_argument("--ridi-html", help="Chromium에서 저장한 리디 HTML 파일 또는 - (표준 입력)")
    args = parser.parse_args()

    if not 1 <= args.month <= 12:
        parser.error("--month는 1~12여야 합니다.")

    archive_path = monthly_output_path(args.year, args.month)
    if args.rededupe:
        snapshot = json.loads(archive_path.read_text(encoding="utf-8"))
        if (snapshot.get("year"), snapshot.get("month")) != (args.year, args.month):
            parser.error("저장된 JSON의 연월이 일치하지 않습니다.")
        snapshot["items"] = dedupe_items(snapshot["items"])
        snapshot["total"] = len(snapshot["items"])
    else:
        ridi_html = None
        if args.ridi_html == "-":
            ridi_html = sys.stdin.read()
        elif args.ridi_html:
            ridi_html = Path(args.ridi_html).read_text(encoding="utf-8")
        snapshot = build_snapshot(args.year, args.month, ridi_html=ridi_html)
        if ridi_html is not None and not all(
            source["ok"] and source["count"] > 0 for source in snapshot["sources"].values()
        ):
            print("리디와 알라딘 일정을 모두 확인한 뒤 월별 파일을 저장합니다.")
            return 1

    write_snapshot(archive_path, snapshot)
    print(f"월별 저장: {archive_path}")

    # 기본 release_calendar.json은 현재 달을 가리키는 최신 별칭으로 유지한다.
    if args.year == now.year and args.month == now.month:
        write_snapshot(args.output, snapshot)
        print(f"현재 달 저장: {args.output}")

    print(f"총 {snapshot['total']}개")
    return 0 if any(v.get("ok") for v in snapshot["sources"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
