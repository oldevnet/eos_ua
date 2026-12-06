#!/usr/bin/env python3
"""
Парсер графіків погодинних відключень (ГПВ) для Кіровоградської області
із публічного Telegram-каналу https://t.me/s/SvitloKropyvnytskyiMisto.
Формат вихідного JSON повністю уніфікований зі структурою Vinnytsiaoblenerho.json.
"""

import json
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

CHANNEL_URL = "https://t.me/s/SvitloKropyvnytskyiMisto"
OUT_FILE = "data/Kirovohradoblenerho.json"
CACHE_FILE = "data/sources_cache_kirovohrad.json"
TZ = ZoneInfo("Europe/Kyiv")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8",
}

ALL_QUEUES = [
    "1.1", "1.2",
    "2.1", "2.2",
    "3.1", "3.2",
    "4.1", "4.2",
    "5.1", "5.2",
    "6.1", "6.2",
]

PRESET_BLOCK = {
    "time_zone": {
        str(i + 1): [f"{i:02d}-{i+1:02d}", f"{i:02d}:00", f"{i+1:02d}:00"]
        for i in range(24)
    },
    "time_type": {
        "yes": "Світло є",
        "maybe": "Можливе відключення",
        "no": "Світла немає",
        "first": "Світла не буде перші 30 хв.",
        "second": "Світла не буде другі 30 хв",
    },
}


def make_empty_day() -> dict:
    return {
        f"GPV{q}": {str(h): "yes" for h in range(1, 25)}
        for q in ALL_QUEUES
    }


def has_outages(day_data: dict) -> bool:
    return any(
        state in ("no", "first", "second")
        for q_slots in day_data.values()
        if isinstance(q_slots, dict)
        for state in q_slots.values()
    )


def load_json(path: str) -> dict:
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"[WARN] Не вдалося прочитати {path}: {e}")
    return {}


def save_json(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def fetch_channel_posts(max_pages: int = 2) -> list[dict]:
    """Завантажує пости з публічного веб-прев'ю Telegram у хронологічному порядку (від старіших до новіших)."""
    posts = []
    seen_ids = set()
    url = CHANNEL_URL

    for _ in range(max_pages):
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        page_posts = []
        min_post_num = None

        for wrap in soup.select(".tgme_widget_message_wrap"):
            msg_div = wrap.select_one(".tgme_widget_message")
            text_div = wrap.select_one(".tgme_widget_message_text")
            if not msg_div or not text_div:
                continue

            post_id = msg_div.get("data-post", "")
            if not post_id or post_id in seen_ids:
                continue
            seen_ids.add(post_id)

            try:
                num = int(post_id.split("/")[-1])
                if min_post_num is None or num < min_post_num:
                    min_post_num = num
            except ValueError:
                pass

            text = text_div.get_text("\n", strip=True)
            time_el = wrap.select_one("time.time")
            published_at = time_el.get("datetime", "") if time_el else ""

            page_posts.append({
                "post_id": post_id,
                "published_at": published_at,
                "text": text,
            })

        posts = page_posts + posts
        if not min_post_num or min_post_num <= 1:
            break
        url = f"{CHANNEL_URL}?before={min_post_num}"

    return posts


def parse_time_to_half_hour_index(time_str: str) -> int:
    """
    Перетворює '06' -> 12, '05:30' -> 11, '24' / '24:00' -> 48.
    Кожен крок = 30 хвилин (від 0 до 48).
    """
    time_str = time_str.strip()
    if ":" in time_str:
        h_str, m_str = time_str.split(":", 1)
        hours = int(h_str)
        minutes = int(m_str)
    else:
        hours = int(time_str)
        minutes = 0

    return hours * 2 + (1 if minutes >= 30 else 0)


def intervals_to_24_slots(intervals_str: str) -> tuple[dict, list[str]]:
    """
    Конвертує рядок виду '05:30-06, 08:30-10, 12-14' у:
      1) словник 24 годин ('1'..'24' -> 'yes' | 'no' | 'first' | 'second')
      2) нормалізований список інтервалів ['05:30-06:00', '08:30-10:00', '12:00-14:00']
    """
    half_hours = [False] * 48
    normalized_intervals = []

    for start_raw, end_raw in re.findall(r"(\d{1,2}(?::\d{2})?)\s*[-–—]\s*(\d{1,2}(?::\d{2})?)", intervals_str):
        start_idx = max(0, min(48, parse_time_to_half_hour_index(start_raw)))
        end_idx = max(0, min(48, parse_time_to_half_hour_index(end_raw)))

        if end_idx <= start_idx:
            continue

        for idx in range(start_idx, end_idx):
            half_hours[idx] = True

        sh, sm = divmod(start_idx * 30, 60)
        eh, em = divmod(end_idx * 30, 60)
        normalized_intervals.append(f"{sh:02d}:{sm:02d}-{eh:02d}:{em:02d}")

    hourly = {}
    for hour in range(24):
        off1 = half_hours[hour * 2]      # HH:00 - HH:30
        off2 = half_hours[hour * 2 + 1]  # HH:30 - HH+1:00

        if off1 and off2:
            state = "no"
        elif off1 and not off2:
            state = "first"
        elif not off1 and off2:
            state = "second"
        else:
            state = "yes"

        hourly[str(hour + 1)] = state

    return hourly, normalized_intervals


def parse_gpv_post(text: str) -> dict | None:
    """
    Розбирає текст повідомлення з графіком ГПВ.
    Повертає словник з датою (DD.MM.YYYY), статусом оновлення та даними по 12 чергах,
    або None, якщо пост не є графіком ГПВ.
    """
    if "графік погодинних відключень" not in text.lower() and "гпв" not in text.lower():
        return None

    lines = text.splitlines()
    if not lines:
        return None

    # Шукаємо цільову дату графіка у перших двох рядках
    header_text = " ".join(lines[:2])
    date_match = re.search(r"(\d{2}\.\d{2}\.\d{4})", header_text)
    if not date_match:
        return None
    target_date_str = date_match.group(1)

    as_of_match = re.search(r"станом\s+на\s+(\d{1,2}:\d{2})", header_text, re.IGNORECASE)
    as_of = as_of_match.group(1) if as_of_match else None

    queues_24 = {}
    queues_intervals = {}

    for line in lines:
        q_match = re.match(r"^\s*Черга\s+(\d\.\d)\s*:\s*(.+)$", line, re.IGNORECASE)
        if not q_match:
            continue
        q_num = q_match.group(1)
        raw_intervals = q_match.group(2).strip()
        hourly, norm_intervals = intervals_to_24_slots(raw_intervals)
        queues_24[f"GPV{q_num}"] = hourly
        queues_intervals[f"GPV{q_num}"] = norm_intervals

    if len(queues_24) < 6:
        return None

    for q_num in ALL_QUEUES:
        key = f"GPV{q_num}"
        if key not in queues_24:
            queues_24[key] = {str(h): "yes" for h in range(1, 25)}
            queues_intervals[key] = []

    return {
        "date_str": target_date_str,
        "as_of": as_of,
        "hourly": dict(sorted(queues_24.items())),
        "intervals": dict(sorted(queues_intervals.items())),
    }


def main():
    now_utc = datetime.now(timezone.utc)
    now_kyiv = now_utc.astimezone(TZ)

    today_dt = now_kyiv.replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow_dt = today_dt + timedelta(days=1)

    today_ts = int(today_dt.timestamp())
    tomorrow_ts = int(tomorrow_dt.timestamp())
    valid_ts = {str(today_ts), str(tomorrow_ts)}

    existing_json = load_json(OUT_FILE)
    existing_fact_data = existing_json.get("fact", {}).get("data", {})

    posts = fetch_channel_posts(max_pages=2)

    schedules_by_ts = {}
    meta_by_ts = {}

    for post in posts:
        parsed = parse_gpv_post(post["text"])
        if not parsed:
            continue

        dt = datetime.strptime(parsed["date_str"], "%d.%m.%Y").replace(tzinfo=TZ)
        ts_key = str(int(dt.timestamp()))

        if ts_key not in valid_ts:
            continue

        schedules_by_ts[ts_key] = parsed["hourly"]
        meta_by_ts[ts_key] = {
            "date": parsed["date_str"],
            "asOf": parsed["as_of"],
            "postId": post["post_id"],
            "publishedAt": post["published_at"],
            "intervals": parsed["intervals"],
        }

    # Зберігаємо актуальні дані на сьогодні (або беремо з попереднього JSON, якщо в каналі пост зник/не спарсився)
    today_key = str(today_ts)
    if today_key not in schedules_by_ts:
        prev_today = existing_fact_data.get(today_key)
        if isinstance(prev_today, dict) and has_outages(prev_today):
            schedules_by_ts[today_key] = prev_today
        else:
            schedules_by_ts[today_key] = make_empty_day()

    # Якщо на завтра вже були реальні відключення в попередньому JSON, а нових постів немає — не затираємо
    tomorrow_key = str(tomorrow_ts)
    if tomorrow_key not in schedules_by_ts:
        prev_tomorrow = existing_fact_data.get(tomorrow_key)
        if isinstance(prev_tomorrow, dict) and has_outages(prev_tomorrow):
            schedules_by_ts[tomorrow_key] = prev_tomorrow

    # Оновлюємо timestamp only коли фактично змінилися дані графіка
    data_changed = (schedules_by_ts != existing_fact_data) or (existing_json.get("fact", {}).get("today") != today_ts)

    if data_changed or not existing_json:
        last_updated_iso = now_utc.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        update_kyiv_str = now_kyiv.strftime("%d.%m.%Y %H:%M")
    else:
        last_updated_iso = existing_json.get("lastUpdated", now_utc.isoformat(timespec="milliseconds").replace("+00:00", "Z"))
        update_kyiv_str = existing_json.get("fact", {}).get("update", now_kyiv.strftime("%d.%m.%Y %H:%M"))

    output_data = {
        "regionId": "kirovohrad",
        "lastUpdated": last_updated_iso,
        "fact": {
            "data": dict(sorted(schedules_by_ts.items())),
            "update": update_kyiv_str,
            "today": today_ts,
        },
        "preset": PRESET_BLOCK,
    }

    save_json(OUT_FILE, output_data)
    save_json(CACHE_FILE, {
        "source": CHANNEL_URL,
        "checkedAt": now_utc.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "posts": meta_by_ts,
    })

    days_loaded = [meta_by_ts[k]["date"] for k in sorted(meta_by_ts.keys())]
    status_tag = "UPDATED" if data_changed else "NO_CHANGES"
    print(f"[OK] [{status_tag}] {OUT_FILE}. Дати з каналу: {days_loaded or ['використано кеш/каркас']}")


if __name__ == "__main__":
    main()
