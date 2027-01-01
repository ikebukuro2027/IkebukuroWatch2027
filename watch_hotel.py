import datetime
import os
import re
from playwright.sync_api import sync_playwright
import requests

NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "ikebukuro-penguinwatch2027")
PLAN_URL = os.environ.get(
    "PLAN_URL",
    "https://example.com/plan",  # 実際の予約ページURLに合わせて変更してください
)
ADULTS = int(os.environ.get("ADULTS", "1"))
NIGHTS = int(os.environ.get("NIGHTS", "1"))

TARGET_PLAN_KEYWORD = "Suicaペンギン"
OTHER_PLAN_HINTS = (
    "スタンダード",
    "セミダブル",
    "ツイン",
    "デラックス",
    "禁煙プラン",
    "喫煙プラン",
    "素泊まり",
    "朝食付",
)


def get_target_dates() -> list[datetime.date]:
    """2/1〜3/15の43日間を返す（直近の該当期間を自動選択）。"""
    today = datetime.date.today()
    year = today.year
    start = datetime.date(year, 2, 1)
    end = datetime.date(year, 3, 15)

    if today > end:
        year += 1
        start = datetime.date(year, 2, 1)
        end = datetime.date(year, 3, 15)

    days = (end - start).days + 1  # 43日間
    return [start + datetime.timedelta(days=i) for i in range(days)]


def send_ntfy(title: str, message: str, click_url: str = PLAN_URL) -> None:
    if not NTFY_TOPIC:
        return
    headers = {
        "Title": title.encode("utf-8"),
        "Priority": "high",
        "Tags": "bed,hotel",
        "Click": click_url,
    }
    resp = requests.post(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=message.encode("utf-8"),
        headers=headers,
        timeout=15,
    )
    resp.raise_for_status()


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def contains_other_plan_noise(text: str) -> bool:
    """ブロック内に別プラン名が混ざっているかを判定する。"""
    return any(hint in text for hint in OTHER_PLAN_HINTS)


def is_single_room_available_in_block(block_text: str) -> bool:
    """
    Suicaペンギン単体ブロック内の空き判定:
    - TARGET_PLAN_KEYWORD を含むこと
    - ブロック内に × / ✕ / ❌ がないこと
    - 残り数が 1 であること（0, 2以上, 10以上は除外）
    """
    text = normalize_text(block_text)
    if TARGET_PLAN_KEYWORD not in text:
        return False

    if re.search(r"[×✕❌]", text):
        return False

    has_one = bool(
        re.search(
            r"(?:残り|残|あと)\s*[1１]\s*(?:室|部屋|泊|枠)?(?![0-9０-９])"
            r"|(?<![0-9０-９])[1１]\s*(?:室|部屋)\s*(?:空き|残)",
            text,
        )
    )
    if not has_one:
        return False

    # 同一ブロック内に 0室 / 2室以上 / 10室以上 の表記が混在する場合は除外
    if re.search(r"(?:残り|残|あと)\s*(?:0|０|[2-9２-９][0-9０-９]*|1[0-9１-９０-９]+)", text):
        return False

    return True


def extract_candidate_blocks(page) -> list[str]:
    """
    4. ブロック分割の修正:
    - 最小一致要素（子要素にSuicaペンギンがある親要素は除外）を優先収集
    - 重複テキストを除去
    - DOMで取れない場合のみ、プラン見出し単位で独立ウィンドウを作成
    """
    raw_items: list[str] = []

    selectors = [
        "tr",
        "li",
        "article",
        "[data-testid*='plan']",
        "[class*='plan-item']",
        "[class*='plan_row']",
        "[class*='room-item']",
        "[class*='card']",
        "section",
    ]
    for sel in selectors:
        try:
            loc = page.locator(sel)
            count = min(loc.count(), 300)
            for idx in range(count):
                txt = normalize_text(loc.nth(idx).inner_text(timeout=1200))
                if TARGET_PLAN_KEYWORD in txt and len(txt) <= 1200:
                    raw_items.append(txt)
        except Exception:
            continue

    # 短い（＝より子要素に近い）ブロックから順に並べ、他要素を丸ごと包含する親を除外
    deduped: list[str] = []
    seen = set()
    for item in sorted(set(raw_items), key=len):
        if item in seen:
            continue
        # すでに採用済みの「より狭いSuicaペンギンブロック」を丸ごと含む巨大ブロックは除外
        if any(existing in item and existing != item for existing in deduped):
            continue
        # 別プランの表記が大量に混ざるブロックは除外
        if contains_other_plan_noise(item) and len(item) > 350:
            continue
        seen.add(item)
        deduped.append(item)

    if deduped:
        return deduped

    # フォールバック：行単位で「次のプラン見出しの手前」までを1ブロックにする
    body_text = page.inner_text("body")
    lines = [normalize_text(line) for line in body_text.splitlines() if normalize_text(line)]
    blocks: list[str] = []
    for i, line in enumerate(lines):
        if TARGET_PLAN_KEYWORD in line:
            chunk = [line]
            for j in range(i + 1, min(len(lines), i + 6)):
                nxt = lines[j]
                if any(h in nxt for h in OTHER_PLAN_HINTS) and TARGET_PLAN_KEYWORD not in nxt:
                    break
                chunk.append(nxt)
            blocks.append(" ".join(chunk))
    return blocks


def check_availability() -> list[str]:
    available_dates: list[str] = []
    target_dates = get_target_dates()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="ja-JP")
        page = context.new_page()

        for checkin in target_dates:
            checkout = checkin + datetime.timedelta(days=NIGHTS)
            checkin_str = checkin.isoformat()
            checkout_str = checkout.isoformat()

            url = (
                f"{PLAN_URL}"
                f"?checkin={checkin_str}&checkout={checkout_str}&adults={ADULTS}"
            )

            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(1500)
                blocks = extract_candidate_blocks(page)
            except Exception as e:
                print(f"[WARN] Load error on {checkin_str}: {e}")
                continue

            if any(is_single_room_available_in_block(b) for b in blocks):
                available_dates.append(checkin_str)

        browser.close()

    return available_dates


def main() -> None:
    found = check_availability()
    if found:
        preview = ", ".join(found[:15])
        more = f" (+{len(found) - 15}件)" if len(found) > 15 else ""
        msg = (
            f"Suicaペンギンプラン（残り1）に空き ({len(found)}日分)\n"
            f"対象日: {preview}{more}\n"
            f"{PLAN_URL}"
        )
        send_ntfy("Hotel Vacancy Alert", msg)
        open("vacancy_found.flag", "w", encoding="utf-8").write("1")
        print("NOTIFIED:", found)
    else:
        print("No 1-room Suica Penguin vacancy in 2/1-3/15.")


if __name__ == "__main__":
    main()
