import os
import re
from pathlib import Path

import series_watch as sw

ADD_ITEMS = os.environ.get("ADD_ITEMS", "").strip()
ADD_MODE = os.environ.get("ADD_MODE", "").strip().lower()
ADD_URL = os.environ.get("ADD_URL", "").strip()
REMOVE_NUMBERS = os.environ.get("REMOVE_NUMBERS", "").strip()


def parse_add_entries(
    add_items: str,
    add_mode: str = "",
    add_url: str = "",
) -> list[dict]:
    add_items = (add_items or "").strip()
    add_mode = (add_mode or "").strip().lower()
    add_url = (add_url or "").strip()

    if add_mode and add_mode not in {"release", "next", "auto"}:
        raise ValueError(f"ADD_MODE는 release, next, auto 중 하나여야 합니다: {add_mode}")

    # Combined single entry: title + optional URL (e.g. from Discord /시리즈추가)
    if add_url:
        product_no = sw.extract_comic_product_no(add_url)
        if not product_no:
            raise ValueError(f"올바른 네이버 시리즈 만화 URL이 아닙니다: {add_url}")
        if add_mode == "release":
            raise ValueError("URL은 입점 대기 모드가 아니라 다음권 모드에서 사용하세요.")
        title = sw.clean_text(add_items)
        if title.startswith(("http://", "https://")):
            title = ""
        return [sw.make_entry("next", query=title, product_no=product_no)]

    if not add_items:
        return []

    out: list[dict] = []
    seen_keys: set[str] = set()

    for raw_line in add_items.splitlines():
        line = sw.clean_text(raw_line)
        if not line or line.startswith("#"):
            continue

        if add_mode == "release":
            if line.startswith(("http://", "https://")) or "|" in line:
                raise ValueError(
                    f"입점 대기 모드에는 URL 대신 작품 제목을 입력하세요: {line}"
                )
            entry = sw.make_entry("release", query=line)
        elif add_mode == "next":
            if "|" in line:
                entry = sw.parse_watch_line(line)
            elif line.startswith(("http://", "https://")):
                product_no = sw.extract_comic_product_no(line)
                entry = sw.make_entry("next", product_no=product_no or "")
            else:
                # Strip optional "다음권:" / "next:" prefix if user typed it anyway
                m = sw.NEXT_PREFIX_RE.match(line)
                title = m.group(1) if m else line
                entry = sw.make_entry("next", query=title)
        else:
            entry = sw.parse_watch_line(line)

        if entry and entry["key"] not in seen_keys:
            seen_keys.add(entry["key"])
            out.append(entry)

    return out


def parse_remove_numbers(text: str, count: int) -> list[int]:
    if not text:
        return []
    numbers: list[int] = []
    for token in re.split(r"[\s,]+", text.strip()):
        if not token:
            continue
        if not token.isdigit():
            raise ValueError(f"삭제 번호는 숫자만 입력하세요: {token}")
        number = int(token)
        if number < 1 or number > count:
            raise ValueError(
                f"삭제 번호가 범위를 벗어났습니다: {number} (현재 1~{count})"
            )
        if number not in numbers:
            numbers.append(number)
    return numbers


def apply_changes(
    add_items: str = "",
    add_mode: str = "",
    add_url: str = "",
    remove_numbers: str = "",
    watch_file: Path | None = None,
    state_file: Path | None = None,
) -> dict:
    comments, entries = sw.read_watch_file(watch_file)
    original_raw = [e["raw"] for e in entries]
    removed_keys: list[str] = []
    added_entries: list[dict] = []
    updated_entries: list[dict] = []

    remove_nums = parse_remove_numbers(remove_numbers, len(entries))
    if remove_nums:
        remove_set = set(remove_nums)
        remaining = []
        for idx, entry in enumerate(entries, 1):
            if idx in remove_set:
                removed_keys.append(entry["key"])
                print(f"삭제: #{idx} {entry['raw']}")
            else:
                remaining.append(entry)
        entries = remaining

    additions = parse_add_entries(add_items, add_mode=add_mode, add_url=add_url)
    by_key = {e["key"]: i for i, e in enumerate(entries)}

    for entry in additions:
        key = entry["key"]
        if key in by_key:
            existing_idx = by_key[key]
            existing = entries[existing_idx]
            # Upgrade URL-only next-volume entry to "제목 | URL" if title is now supplied
            if (
                entry["mode"] == "next"
                and entry.get("query")
                and not existing.get("query")
            ):
                entries[existing_idx] = entry
                updated_entries.append(entry)
                print(f"업데이트(제목 추가): {entry['raw']}")
            else:
                print(f"중복이라 건너뜀: {entry['raw']}")
            continue

        by_key[key] = len(entries)
        entries.append(entry)
        added_entries.append(entry)
        print(f"추가: {entry['raw']}")

    entries = sw.order_entries_by_section(entries)
    new_raw = [e["raw"] for e in entries]
    changed = new_raw != original_raw
    if changed:
        sw.write_watch_file(comments, entries, watch_file)
    else:
        print("series_watch.txt 변경 없음")

    # Prune state for removed entries (or clear error state for upgraded entries)
    if removed_keys or updated_entries:
        state = sw.load_state(state_file)
        state_entries = state.get("entries", {})
        state_changed = False
        for key in removed_keys:
            if key in state_entries:
                del state_entries[key]
                state_changed = True
        for entry in updated_entries:
            prev = state_entries.get(entry["key"])
            if prev and prev.get("error"):
                del state_entries[entry["key"]]
                state_changed = True
        if state_changed:
            sw.save_state({"entries": state_entries}, state_file)

    print("\n현재 네이버 시리즈 추적 목록:")
    if not entries:
        print("(비어 있음)")
    else:
        for i, entry in enumerate(entries, 1):
            label = "입점 대기" if entry["mode"] == "release" else "다음권"
            print(f"{i}. [{label}] {entry['raw']}")

    return {
        "changed": changed,
        "added": added_entries,
        "updated": updated_entries,
        "removed_keys": removed_keys,
        "entries": entries,
    }


def main():
    apply_changes(
        add_items=ADD_ITEMS,
        add_mode=ADD_MODE,
        add_url=ADD_URL,
        remove_numbers=REMOVE_NUMBERS,
    )


if __name__ == "__main__":
    main()
