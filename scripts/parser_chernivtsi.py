import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

try:
    from curl_cffi import requests as cffi_requests
    HAS_CFFI = True
except ImportError:
    HAS_CFFI = False

import requests

BASE_URL = "https://oblenergo.cv.ua/shutdowns/"
OUTPUT_PATH = Path("data/Chernivtsioblenerho.json")
KYIV_TZ = ZoneInfo("Europe/Kyiv")

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept-Encoding": "gzip, deflate, br",
    "Referer": "https://oblenergo.cv.ua/",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": "?1",
    "Cache-Control": "max-age=0",
}

PRESET_BLOCK = {
    "time_zone": {
        str(h): [f"{h-1:02d}-{h:02d}", f"{h-1:02d}:00", f"{h:02d}:00"]
        for h in range(1, 25)
    },
    "time_type": {
        "yes": "Світло є",
        "maybe": "Можливе відключення",
        "no": "Світла немає",
        "first": "Світла не буде перші 30 хв.",
        "second": "Світла не буде другі 30 хв",
    },
}


def get_proxies() -> dict[str, str] | None:
    """Повертає словник проксі зі змінної середовища CHERNIVTSI_PROXY."""
    proxy_url = os.environ.get("CHERNIVTSI_PROXY", "").strip()
    if not proxy_url:
        return None
    return {
        "http": proxy_url,
        "https": proxy_url,
    }


def get_html(url: str) -> str:
    """Завантажує HTML із імітацією TLS-відбитка Chrome (curl_cffi) або стандартним requests через проксі."""
    proxies = get_proxies()

    if HAS_CFFI:
        with cffi_requests.Session(impersonate="chrome131", proxies=proxies) as session:
            session.headers.update(BROWSER_HEADERS)
            session.get("https://oblenergo.cv.ua/", timeout=20)
            resp = session.get(url, timeout=20)
            resp.raise_for_status()
            return resp.text

    with requests.Session() as session:
        if proxies:
            session.proxies.update(proxies)
        session.headers.update(BROWSER_HEADERS)
        session.get("https://oblenergo.cv.ua/", timeout=20)
        resp = session.get(url, timeout=20)
        resp.raise_for_status()
        return resp.text


def half_hours_to_hour_status(first_half: str, second_half: str) -> str:
    """Конвертує два 30-хв маркери ('з', 'в', 'мз') у годинний статус."""
    has_power_1 = first_half == "з"
    has_power_2 = second_half == "з"

    if has_power_1 and has_power_2:
        return "yes"
    if not has_power_1 and not has_power_2:
        return "no"
    if not has_power_1 and has_power_2:
        return "first"
    return "second"


def extract_date_and_timestamp(soup: BeautifulSoup) -> tuple[str | None, int | None]:
    """Витягує дату DD.MM.YYYY з блоку <ul><p>...</p><li id="grp1">...</li></ul>."""
    grp1 = soup.find("li", id="grp1")
    if grp1 and grp1.parent:
        for p_tag in grp1.parent.find_all("p"):
            text = p_tag.get_text(strip=True)
            match = re.search(r"\b(\d{2}\.\d{2}\.\d{4})\b", text)
            if match:
                date_str = match.group(1)
                dt = datetime.strptime(date_str, "%d.%m.%Y").replace(tzinfo=KYIV_TZ)
                return date_str, int(dt.timestamp())

    match = re.search(r"\b(\d{2}\.\d{2}\.\d{4})\b", soup.get_text(" ", strip=True))
    if match:
        date_str = match.group(1)
        dt = datetime.strptime(date_str, "%d.%m.%Y").replace(tzinfo=KYIV_TZ)
        return date_str, int(dt.timestamp())

    return None, None


def extract_groups_tokens(soup: BeautifulSoup) -> dict[str, dict[str, str]]:
    """Парсить 48 слотів для кожної з 12 груп та конвертує у 24 години."""
    valid_markers = {"з", "в", "мз"}
    raw_groups: dict[int, list[str]] = {}

    for idx in range(1, 13):
        li = soup.find("li", id=f"grp{idx}")
        if not li:
            continue

        container = li.parent.parent if li.parent else None
        if container:
            candidate_rows = []
            for block in container.find_all(["ul", "div", "tr"], recursive=True):
                tokens = [
                    t.strip().lower()
                    for t in block.stripped_strings
                    if t.strip().lower() in valid_markers
                ]
                if len(tokens) == 48:
                    candidate_rows.append(tokens)

            if len(candidate_rows) == 12:
                for g_idx, tokens in enumerate(candidate_rows, start=1):
                    raw_groups[g_idx] = tokens
                break

    if len(raw_groups) != 12:
        grp1 = soup.find("li", id="grp1")
        search_root = grp1.find_parent(["section", "div", "main"]) if grp1 else soup
        all_tokens = [
            t.strip().lower()
            for t in search_root.stripped_strings
            if t.strip().lower() in valid_markers
        ]
        if len(all_tokens) >= 579 and set(all_tokens[:3]) == valid_markers:
            all_tokens = all_tokens[3:]

        if len(all_tokens) >= 576:
            for g_idx in range(1, 13):
                start = (g_idx - 1) * 48
                raw_groups[g_idx] = all_tokens[start : start + 48]

    if len(raw_groups) != 12:
        raise ValueError(f"Очікувалось 12 груп по 48 слотів, отримано: {len(raw_groups)}")

    formatted_groups: dict[str, dict[str, str]] = {}
    for g_idx in range(1, 13):
        tokens = raw_groups[g_idx]
        hours_dict = {}
        for hour in range(1, 25):
            first_half = tokens[(hour - 1) * 2]
            second_half = tokens[(hour - 1) * 2 + 1]
            hours_dict[str(hour)] = half_hours_to_hour_status(first_half, second_half)
        formatted_groups[str(g_idx)] = hours_dict

    return formatted_groups


def fetch_page(url: str) -> tuple[str, int, dict[str, dict[str, str]]]:
    html = get_html(url)
    soup = BeautifulSoup(html, "html.parser")

    date_str, ts = extract_date_and_timestamp(soup)
    if not date_str or ts is None:
        raise ValueError(f"Не вдалося визначити дату на сторінці {url}")

    groups_data = extract_groups_tokens(soup)
    return date_str, ts, groups_data


def main() -> None:
    now_utc = datetime.now(timezone.utc)
    now_kyiv = datetime.now(KYIV_TZ)

    print(f"Proxy configured: {'yes' if get_proxies() else 'no'}")

    today_date, today_ts, today_groups = fetch_page(BASE_URL)
    fact_data: dict[str, dict] = {
        str(today_ts): today_groups
    }

    try:
        next_date, next_ts, next_groups = fetch_page(f"{BASE_URL}?next")
        if next_ts != today_ts and next_date != today_date:
            fact_data[str(next_ts)] = next_groups
            print(f"Додано графік на завтра: {next_date} ({next_ts})")
        else:
            print(f"Графік на завтра ще не опубліковано (?next повернув {next_date})")
    except Exception as exc:
        print(f"Помилка під час отримання ?next: {exc}")

    result = {
        "regionId": "chernivtsi",
        "lastUpdated": now_utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now_utc.microsecond // 1000:03d}Z",
        "fact": {
            "data": fact_data,
            "update": now_kyiv.strftime("%d.%m.%Y %H:%M"),
            "today": today_ts,
        },
        "preset": PRESET_BLOCK,
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT_PATH.open("w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"Збережено у {OUTPUT_PATH} (сьогодні: {today_date}, ts={today_ts})")


if __name__ == "__main__":
    main()
