"""
Theo dõi 2handland.com: báo Telegram khi có SẢN PHẨM MỚI hoặc GIÁ GIẢM.
Bản chạy trên GitHub Actions: mỗi lần chạy kiểm tra 1 lần rồi thoát.
Token và chat ID lấy từ GitHub Secrets (không ghi trong file này).
"""

import html
import json
import os
import re
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# ======================= CẤU HÌNH (không chứa token) =======================

# Trang cần theo dõi. Muốn chỉ theo dõi hàng ĐANG KHUYẾN MÃI, thử đổi discount=0 thành discount=1
URL = "https://2handland.com/muon-mua?category=&retailerId=&sort=newest&discount=0"

MAX_PRICE = None   # chỉ báo hàng có giá <= số này, vd 5_000_000. None = không giới hạn
KEYWORDS = []      # chỉ báo hàng có chứa từ khóa, vd ["iphone 13", "airpods"]. [] = báo tất cả

# ===========================================================================

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

STATE_FILE = Path(__file__).with_name("da_thay.json")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "vi-VN,vi;q=0.9",
}


def parse_price(text):
    digits = re.sub(r"[^\d]", "", text)
    return int(digits) if digits else None


def fetch_products():
    resp = requests.get(URL, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    products = {}
    for h3 in soup.find_all("h3"):
        a = h3.find("a", href=True)
        if not a or "/san-pham/" not in a["href"]:
            continue
        link = requests.compat.urljoin(URL, a["href"])
        title = a.get_text(" ", strip=True)
        price_node = h3.find_next(string=re.compile("₫"))
        price = parse_price(price_node) if price_node else None
        if price:
            products[link] = {"title": title, "price": price}
    return products


def fmt(price):
    return f"{price:,}".replace(",", ".") + "₫"


def match_filters(item):
    if MAX_PRICE is not None and item["price"] > MAX_PRICE:
        return False
    if KEYWORDS and not any(k.lower() in item["title"].lower() for k in KEYWORDS):
        return False
    return True


def send_telegram(text):
    api = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    r = requests.post(
        api,
        data={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"},
        timeout=30,
    )
    if not r.ok:
        print("Lỗi gửi Telegram:", r.text)


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return None


def save_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    current = fetch_products()
    if not current:
        raise SystemExit("Không đọc được sản phẩm nào (trang đổi cấu trúc hoặc bị chặn?)")

    old = load_state()

    # Lần chạy đầu: chỉ ghi nhớ, không báo để tránh spam
    if old is None:
        save_state(current)
        msg = f"✅ Bắt đầu theo dõi 2handland ({len(current)} sản phẩm hiện có)."
        print(msg)
        send_telegram(msg)
        return

    for link, item in current.items():
        title = html.escape(item["title"])
        prev = old.get(link)

        if prev is None and match_filters(item):
            send_telegram(
                f"🆕 <b>Hàng mới</b>\n{title}\n💰 {fmt(item['price'])}\n👉 {link}"
            )
        elif prev is not None and item["price"] < prev["price"] and match_filters(item):
            giam = prev["price"] - item["price"]
            send_telegram(
                f"🔻 <b>Giảm giá</b>\n{title}\n"
                f"💰 {fmt(prev['price'])} → <b>{fmt(item['price'])}</b> (-{fmt(giam)})\n👉 {link}"
            )

    old.update(current)
    save_state(old)
    print(f"Đã kiểm tra {len(current)} sản phẩm.")


if __name__ == "__main__":
    main()
