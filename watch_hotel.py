import os
import re
from datetime import date, timedelta
import requests
from playwright.sync_api import sync_playwright

PLAN_URL = (
    "https://go-jrhotel-m.reservation.jp/ja/hotels/metro-ikebukuro/plans/10209311"
)
NTFY_TOPIC = os.getenv("NTFY_TOPIC", "your-secret-topic-name")
NTFY_SERVER = os.getenv("NTFY_SERVER", "https://ntfy.sh").rstrip("/")

DAYS_TO_CHECK = 43
ADULTS = 1  # 必要に応じて変更
NIGHTS = 1  # 必要に応じて変更


def send_ntfy(title: str, message: str, click_url: str = PLAN_URL) -> None:
    headers = {
        "Title": title.encode("utf-8"),
        "Priority": "high",
        "Tags": "bed,hotel",
        "Click": click_url,
    }
    # ntfyはASCIIヘッダ推奨のためTitleはRFC2047または英語/ローマ字にするか、本文に日本語を入れるのが安全
    resp = requests.post(
        f"{NTFY_SERVER}/{NTFY_TOPIC}",
        data=message.encode("utf-8"),
        headers={
            "Priority": "high",
            "Tags": "bed,hotel",
            "Click": click_url,
        },
        timeout=15,
    )
    resp.raise_for_status()


def check_availability() -> list[str]:
    available_dates: list[str] = []
    start_date = date.today() + timedelta(days=1)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="ja-JP")
        page = context.new_page()

        for offset in range(DAYS_TO_CHECK):
            checkin = start_date + timedelta(days=offset)
            checkout = checkin + timedelta(days=NIGHTS)
            checkin_str = checkin.isoformat()

            # サイト側のクエリ仕様に合わせて必要なら調整してください
            url = (
                f"{PLAN_URL}"
                f"?checkin={checkin_str}&checkout={checkout.isoformat()}&adults={ADULTS}"
            )
            page.goto(url, wait_until="networkidle", timeout=30000)
            page.wait_for_timeout(1500)

            body_text = page.inner_text("body")

            # 「満室」「空室なし」「予約不可」等の文言が含まれず、料金表示があるかを簡易判定
            no_room_patterns = [
                r"満室",
                r"空室なし",
                r"予約不可",
                r"販売終了",
                r"No rooms",
                r"Sold out",
            ]
            is_sold_out = any(re.search(pat, body_text, re.I) for pat in no_room_patterns)
            has_price = bool(re.search(r"[¥￥]\s*[0-9,]+", body_text))

            if has_price and not is_sold_out:
                available_dates.append(checkin_str)

        browser.close()

    return available_dates


def main() -> None:
    found = check_availability()
    if found:
        preview = ", ".join(found[:10])
        more = f" (+{len(found) - 10}日)" if len(found) > 10 else ""
        msg = (
            f"ホテルメトロポリタン池袋 (plan 10209311) に空室検知 ({len(found)}日分)\n"
            f"対象日: {preview}{more}\n"
            f"{PLAN_URL}"
        )
        send_ntfy("Hotel Vacancy Alert", msg)
                open("vacancy_found.flag", "w", encoding="utf-8").write("1")

        print("NOTIFIED:", found)
    else:
        print("No availability in next 43 days.")


if __name__ == "__main__":
    main()
