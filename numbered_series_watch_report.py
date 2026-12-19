import os
from pathlib import Path

import series_watch as sw

DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK", "").strip()
ACTIONS_URL = "https://github.com/pingpingjinping/naver-series-set-checker/actions/workflows/series-watch-manage.yml"


def build_report_chunks(
    watch_file: Path | None = None,
    state_file: Path | None = None,
) -> list[str]:
    _, entries = sw.read_watch_file(watch_file)
    state = sw.load_state(state_file).get("entries", {})

    lines = ["📋 **네이버 시리즈 만화 추적 목록 (삭제 번호)**", ""]
    if not entries:
        lines.append("등록된 추적 작품이 없습니다.")
    else:
        for idx, entry in enumerate(entries, 1):
            key = entry["key"]
            item = state.get(key) or {}

            if entry["mode"] == "release":
                lines.append(f"**#{idx} · [입점 대기] {entry['query']}**")
                detected = item.get("detected_items") or {}
                if detected:
                    alert_count = int(item.get("alert_count") or 0)
                    lines.append(
                        f"상태: 🎉 입점 감지됨 (`알림 {alert_count}/{sw.MAX_RELEASE_ALERTS}`)"
                    )
                    for found in list(detected.values())[:3]:
                        meta = sw.format_release_item_meta(found)
                        meta_text = f" ({meta})" if meta else ""
                        lines.append(f"• [{found['title']}]({found['url']}){meta_text}")
                elif item:
                    baseline_count = int(item.get("baseline_count") or 0)
                    if baseline_count > 0:
                        lines.append(
                            f"상태: 기존 검색결과 `{baseline_count}건` 존재 (신규 등록 대기중)"
                        )
                    else:
                        lines.append("상태: `미입점 대기중`")
                else:
                    lines.append("상태: `초기 확인 전`")
            else:
                title = item.get("title") or entry.get("query") or f"작품 {entry.get('product_no', '')}"
                url = item.get("url") or entry.get("url") or ""
                adult_tag = "🔞 " if item.get("adult") else ""
                if url:
                    lines.append(f"**#{idx} · [다음권] {adult_tag}[{title}]({url})**")
                else:
                    lines.append(f"**#{idx} · [다음권] {adult_tag}{title}**")

                if item.get("error"):
                    lines.append(f"⚠️ {item.get('error_message') or item['error']}")
                elif item:
                    parts = [f"현재: `{sw.format_count_label(item)}`"]
                    if item.get("completed") is True:
                        parts.append("완결")
                    elif item.get("completed") is False:
                        parts.append("미완결")
                    if item.get("latest_date"):
                        parts.append(item["latest_date"])
                    lines.append(" · ".join(parts))
                    if item.get("last_error"):
                        lines.append(f"⚠️ 최근 조회 경고: {item['last_error']}")
                else:
                    lines.append("상태: `초기 확인 전`")

            lines.append("")

    lines.append(f"⚙️ **작품 추가/삭제:** <{ACTIONS_URL}>")

    chunks: list[str] = []
    current = ""
    for line in lines:
        candidate = current + line + "\n"
        if len(candidate) > 1900 and current:
            chunks.append(current.rstrip())
            current = line + "\n"
        else:
            current = candidate
    if current.strip():
        chunks.append(current.rstrip())

    return chunks


def main():
    chunks = build_report_chunks()
    sw.post_discord_messages(chunks, webhook=DISCORD_WEBHOOK)
    print("번호가 포함된 네이버 시리즈 추적 목록을 Discord로 전송했습니다.")


if __name__ == "__main__":
    main()
