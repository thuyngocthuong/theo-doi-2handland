"""Theo dõi sản phẩm mới và giảm giá trên 2handland.com, gửi list qua Telegram."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import requests
from bs4 import BeautifulSoup, Tag

BASE_URL = "https://2handland.com"
NEWEST_URL = f"{BASE_URL}/muon-mua?sort=newest"
DISCOUNT_URL = f"{BASE_URL}/muon-mua?discount=1&sort=newest"
STATE_FILE = Path(os.getenv("STATE_FILE", "da_thay.json"))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": BASE_URL,
    "Connection": "close",
}

TELEGRAM_LIMIT = 3800
INIT_PREVIEW_COUNT = 10


@dataclass
class Product:
    url: str
    title: str
    price: int | None
    price_text: str
    old_price_text: str = ""
    discount: str = ""


def parse_price_int(text: str) -> int | None:
    """Chuyển chuỗi giá như '1.650.000₫' thành số nguyên 1650000."""
    digits = re.sub(r"[^\d]", "", text)
    return int(digits) if digits else None


def parse_product_box(box: Tag) -> Product | None:
    """Trích xuất thông tin sản phẩm từ một thẻ .product-box-2hand."""
    title_link = box.select_one("h3 a[href]")
    if not title_link:
        return None

    url = (title_link.get("href") or "").strip()
    if not url:
        return None
    if url.startswith("/"):
        url = f"{BASE_URL}{url}"

    title_span = title_link.select_one("span.animate-target")
    title = (title_span or title_link).get_text(" ", strip=True)
    if not title:
        return None

    price_box = box.select_one("div.h6")
    price_text = ""
    old_price_text = ""
    if price_box:
        del_tag = price_box.select_one("del")
        if del_tag:
            old_price_text = del_tag.get_text(" ", strip=True)
            del_tag.extract()
        price_text = re.sub(r"\s+", " ", price_box.get_text(" ", strip=True)).strip()

    badge = box.select_one("span.badge")
    discount = badge.get_text(" ", strip=True) if badge else ""

    return Product(
        url=url,
        title=title,
        price=parse_price_int(price_text),
        price_text=price_text or "Liên hệ",
        old_price_text=old_price_text,
        discount=discount,
    )


def fetch_products(session: requests.Session, url: str) -> list[Product]:
    """Tải trang danh sách sản phẩm và parse toàn bộ .product-box-2hand."""
    print(f"Đang tải: {url}")
    last_err: Exception | None = None
    resp: requests.Response | None = None
    for attempt in range(1, 4):
        try:
            resp = session.get(url, headers=HEADERS, timeout=25)
            resp.raise_for_status()
            break
        except requests.RequestException as exc:
            last_err = exc
            print(f"Thử lần {attempt}/3 thất bại ({url}): {exc}", file=sys.stderr)
            if attempt < 3:
                time.sleep(2 * attempt)
    if resp is None:
        assert last_err is not None
        raise last_err
    resp.encoding = resp.apparent_encoding or "utf-8"

    soup = BeautifulSoup(resp.text, "html.parser")
    boxes = soup.select("div.product-box-2hand")
    if not boxes:
        raise RuntimeError(
            f"Không tìm thấy thẻ '.product-box-2hand' tại {url}. "
            "Cấu trúc web có thể đã thay đổi hoặc bị chặn truy cập."
        )

    products: list[Product] = []
    seen_urls: set[str] = set()
    for box in boxes:
        product = parse_product_box(box)
        if product and product.url not in seen_urls:
            seen_urls.add(product.url)
            products.append(product)
    return products


def load_state(path: Path) -> tuple[dict[str, dict], dict[str, str], bool]:
    """Đọc da_thay.json, hỗ trợ cả định dạng list cũ lẫn dict mới."""
    if not path.exists():
        return {}, {}, True

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}, {}, True

    if isinstance(raw, list):
        products = {
            str(u): {"title": "", "price": None, "price_text": ""}
            for u in raw
            if isinstance(u, str)
        }
        return products, {}, len(products) == 0

    if isinstance(raw, dict):
        if "products" in raw and isinstance(raw["products"], dict):
            products = raw["products"]
            discounted = raw.get("discounted", {})
            if not isinstance(discounted, dict):
                discounted = {}
            return products, discounted, len(products) == 0
        # Trường hợp dict phẳng {url: ...} từ script cũ
        products = {
            k: (v if isinstance(v, dict) else {"title": "", "price": None, "price_text": str(v)})
            for k, v in raw.items()
        }
        return products, {}, len(products) == 0

    return {}, {}, True


def save_state(path: Path, products: dict[str, dict], discounted: dict[str, str]) -> None:
    """Lưu trạng thái đã thấy ra da_thay.json."""
    payload = {
        "products": products,
        "discounted": discounted,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def format_product_line(index: int, product: Product, prev_price_text: str = "") -> str:
    """Định dạng 1 dòng sản phẩm cho list Telegram (HTML)."""
    safe_url = html.escape(product.url, quote=True)
    safe_title = html.escape(product.title)
    safe_price = html.escape(product.price_text)

    parts = [f'{index}. <a href="{safe_url}">{safe_title}</a> — <b>{safe_price}</b>']
    strike_price = product.old_price_text or prev_price_text
    if strike_price and strike_price != product.price_text:
        parts.append(f"<s>{html.escape(strike_price)}</s>")
    if product.discount:
        parts.append(f"({html.escape(product.discount)})")
    return " ".join(parts)


def build_message_chunks(sections: list[tuple[str, list[str]]]) -> list[str]:
    """Gộp các mục thành ít tin nhắn nhất (mặc định 1 list), chỉ tách khi vượt giới hạn Telegram."""
    lines: list[str] = []
    for idx, (header, items) in enumerate(sections):
        if not items:
            continue
        if idx > 0 and lines:
            lines.append("")
        lines.append(header)
        lines.extend(items)

    if not lines:
        return []

    chunks: list[str] = []
    current = ""
    for line in lines:
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > TELEGRAM_LIMIT and current:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def send_telegram_messages(
    session: requests.Session,
    bot_token: str,
    chat_id: str,
    messages: list[str],
) -> None:
    """Gửi các tin nhắn HTML tới Telegram Bot API."""
    api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    for text in messages:
        resp = session.post(
            api_url,
            json={
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram API trả về lỗi: {data}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Theo dõi sản phẩm mới trên 2handland.com")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Chỉ cào và in ra console, không gửi Telegram và không ghi đè da_thay.json.",
    )
    args = parser.parse_args()

    bot_token = os.getenv("BOT_TOKEN", "").strip()
    chat_id = os.getenv("CHAT_ID", "").strip()
    if not args.dry_run and (not bot_token or not chat_id):
        print("Lỗi: Thiếu biến môi trường BOT_TOKEN hoặc CHAT_ID.", file=sys.stderr)
        return 1

    session = requests.Session()
    newest_items = fetch_products(session, NEWEST_URL)
    try:
        discount_items = fetch_products(session, DISCOUNT_URL)
    except requests.RequestException as exc:
        print(f"Cảnh báo: Không tải được trang giảm giá ({exc}), tiếp tục với danh sách mới nhất.", file=sys.stderr)
        discount_items = []

    products_state, discounted_state, is_first_run = load_state(STATE_FILE)

    sections: list[tuple[str, list[str]]] = []

    if is_first_run:
        preview = newest_items[:INIT_PREVIEW_COUNT]
        lines = [format_product_line(i, p) for i, p in enumerate(preview, 1)]
        sections.append((
            f"<b>✅ Khởi tạo theo dõi 2handland ({len(preview)} sản phẩm mới nhất):</b>",
            lines,
        ))
    else:
        new_products = [p for p in newest_items if p.url not in products_state]
        if new_products:
            new_lines = [format_product_line(i, p) for i, p in enumerate(new_products, 1)]
            sections.append((
                f"<b>🆕 2handland có {len(new_products)} sản phẩm mới:</b>",
                new_lines,
            ))

        # Theo dõi sản phẩm đã biết bị giảm giá hoặc mới vào mục giảm giá
        price_drops: list[tuple[Product, str]] = []
        seen_drop_urls: set[str] = set()
        for p in [*newest_items, *discount_items]:
            if p.url in seen_drop_urls:
                continue
            old_info = products_state.get(p.url)
            if not old_info:
                continue
            old_price = old_info.get("price")
            dropped = old_price is not None and p.price is not None and p.price < old_price
            newly_discounted = bool(p.discount) and p.url not in discounted_state
            if dropped or newly_discounted:
                seen_drop_urls.add(p.url)
                price_drops.append((p, old_info.get("price_text", "")))

        if price_drops:
            drop_lines = [
                format_product_line(i, p, prev_price_text=prev)
                for i, (p, prev) in enumerate(price_drops, 1)
            ]
            sections.append((
                f"<b>📉 Sản phẩm mới giảm giá ({len(price_drops)}):</b>",
                drop_lines,
            ))

    # Cập nhật state với toàn bộ sản phẩm hiện thấy
    for p in [*newest_items, *discount_items]:
        products_state[p.url] = {
            "title": p.title,
            "price": p.price,
            "price_text": p.price_text,
        }
        if p.discount:
            discounted_state[p.url] = p.discount
        elif p.url in discounted_state:
            discounted_state.pop(p.url, None)

    messages = build_message_chunks(sections)

    if args.dry_run:
        print(f"Đã parse: {len(newest_items)} SP mới nhất, {len(discount_items)} SP giảm giá.")
        if messages:
            for idx, msg in enumerate(messages, 1):
                print(f"\n--- Tin nhắn Telegram #{idx} ({len(msg)} ký tự) ---")
                print(msg)
        else:
            print("Không có sản phẩm mới hoặc giảm giá mới.")
        return 0

    if messages:
        send_telegram_messages(session, bot_token, chat_id, messages)
        print(f"Đã gửi {len(messages)} tin nhắn Telegram.")
    else:
        print("Không có sản phẩm mới hoặc giảm giá mới.")

    save_state(STATE_FILE, products_state, discounted_state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
