#!/usr/bin/env python3
"""
🔌 GPV VOE Вінниця - Telegram Web Parser
Парсить графіки ТІЛЬКИ для АТ «Вінницяобленерго»
→ data/Vinnytsiaoblenerho.json
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timezone, timedelta
from bs4 import BeautifulSoup
import requests


def log(msg):
    print(msg)
    sys.stdout.flush()


TG_URL = os.environ.get("SOURCE_TG_URL", "").strip()

QUEUE_KEYS = [
    "1.1", "1.2", "2.1", "2.2", "3.1", "3.2",
    "4.1", "4.2", "5.1", "5.2", "6.1", "6.2"
]
QUEUE_TO_GPV = {k: f"GPV{k}" for k in QUEUE_KEYS}
KYIV_TZ = timezone(timedelta(hours=2))
OUTPUT_FILE = "data/Vinnytsiaoblenerho.json"

UA_MONTHS = {
    "січня": 1, "лютого": 2, "березня": 3, "квітня": 4,
    "травня": 5, "червня": 6, "липня": 7, "серпня": 8,
    "вересня": 9, "жовтня": 10, "листопада": 11, "грудня": 12,
}

PRESET_TIME_ZONE = {
    str(i): [f"{i-1:02d}-{i:02d}", f"{i-1:02d}:00", f"{i:02d}:00"]
    for i in range(1, 25)
}
PRESET_TIME_TYPE = {
    "yes": "Світло є",
    "maybe": "Можливе відключення",
    "no": "Світла немає",
    "first": "Світла не буде перші 30 хв.",
    "second": "Світла не буде другі 30 хв"
}


def empty_day():
    return {str(i): "yes" for i in range(1, 25)}


def has_outages(slots):
    return bool(slots) and any(v != "yes" for v in slots.values())


def parse_time_range(text):
    m = re.search(r'(\d{1,2}):(\d{2})\s*[––\-–]\s*(\d{1,2}):(\d{2})', text)
    if not m:
        return None
    return tuple(map(int, m.groups()))


def parse_single_time(text):
    m = re.search(r'(\d{1,2}):(\d{2})', text)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def to_minutes(h, m):
    return h * 60 + m


def extract_date_str(text, today_dt):
    # 1. Формат ДД.ММ.РРРР (22.12.2026)
    m = re.search(r'(\d{2}\.\d{2}\.\d{4})', text)
    if m:
        return m.group(1)

    text_low = text.lower()

    # 2. Формат словами ("22 грудня")
    m_ua = re.search(
        r'\b(\d{1,2})\s+(' + '|'.join(UA_MONTHS.keys()) + r')\b',
        text_low
    )
    if m_ua:
        day = int(m_ua.group(1))
        month = UA_MONTHS[m_ua.group(2)]
        year = today_dt.year
        # Перехід року (наприклад, 31 грудня пост на 1 січня)
        if month == 1 and today_dt.month == 12:
            year += 1
        elif month == 12 and today_dt.month == 1:
            year -= 1
        return f"{day:02d}.{month:02d}.{year}"

    # 3. Запасний варіант: "на сьогодні" / "на завтра"
    if "на завтра" in text_low:
        return (today_dt + timedelta(days=1)).strftime("%d.%m.%Y")
    if "на сьогодні" in text_low:
        return today_dt.strftime("%d.%m.%Y")

    return None


def apply_interval(slots, time_range, value="no"):
    """Накладає інтервал (sh, sm, eh, em) зі значенням 'no' або 'yes' на словник слотів 1..24."""
    sh, sm, eh, em = time_range
    start_slot = 1 if sh == 0 else sh + 1
    end_h = eh + 1 if em >= 30 else eh
    end_slot = 1 if end_h == 0 else end_h + 1

    for slot in range(start_slot, end_slot):
        if 1 <= slot <= 24:
            slots[str(slot)] = value

    if value != "yes":
        if sm != 0 and 1 <= start_slot <= 24:
            slots[str(start_slot)] = "second" if sm >= 30 else "first"
        if em != 0:
            last_slot = 1 if (end_h - 1) == 0 else end_h
            if 1 <= last_slot <= 24 and not (eh == 23 and em == 59):
                slots[str(last_slot)] = "first" if em <= 30 else "second"


def extract_queues(line):
    """Витягує список черг із початку рядка: 'Черги 1.1, 1.2, 2.1 · ...'"""
    head = line.split("·")[0]
    return [q for q in re.findall(r'\b([1-6]\.[12])\b', head) if q in QUEUE_KEYS]


def parse_post_text(text, today_dt):
    """
    Повертає (date_str, list_of_actions) або (None, []) якщо пост не для Вінницяобленерго.
    action: (queues, clear_ranges_list, new_range, value)
    """
    text = text.replace("\xa0", " ").replace("\u200b", "")
    text_low = text.lower()

    if "вінницька область" not in text_low:
        return None, []
    if "укрзалізниця" in text_low:
        return None, []
    if "вінницяобленерго" not in text_low:
        return None, []

    date_str = extract_date_str(text, today_dt)
    if not date_str:
        return None, []

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    actions = []
    for ln in lines:
        if not ln.lower().startswith(("черга", "черги")):
            continue
        queues = extract_queues(ln)
        if not queues:
            continue

        body = ln.split("·", 1)[1].strip() if "·" in ln else ln
        body_low = body.lower()

        main_part = body_low.split("(")[0]
        new_range = parse_time_range(main_part)
        if not new_range:
            continue

        clear_ranges = []

        # 1. "(раніше HH:MM-HH:MM)" — повний старий інтервал (при переносі)
        m_old_full = re.search(r'раніше\s+(\d{1,2}:\d{2}\s*[––\-–]\s*\d{1,2}:\d{2})', body_low)
        if m_old_full:
            r_old = parse_time_range(m_old_full.group(1))
            if r_old:
                clear_ranges.append(r_old)
        else:
            # 2. "(раніше з HH:MM)" або "(раніше до HH:MM)" — при скороченні/продовженні
            m_old_from = re.search(r'раніше\s+з\s+(\d{1,2}:\d{2})', body_low)
            m_old_to = re.search(r'раніше\s+до\s+(\d{1,2}:\d{2})', body_low)
            nsh, nsm, neh, nem = new_range

            if m_old_from and "скоротил" in body_low:
                osh, osm = parse_single_time(m_old_from.group(1))
                if to_minutes(osh, osm) < to_minutes(nsh, nsm):
                    clear_ranges.append((osh, osm, nsh, nsm))
            elif m_old_to and "скоротил" in body_low:
                oeh, oem = parse_single_time(m_old_to.group(1))
                if to_minutes(neh, nem) < to_minutes(oeh, oem):
                    clear_ranges.append((neh, nem, oeh, oem))

        # Усі можливі відключення фіксуються як підтверджені ("no")
        if "скасувал" in body_low:
            actions.append((queues, clear_ranges, new_range, "yes"))
        else:
            actions.append((queues, clear_ranges, new_range, "no"))

    return date_str, actions


def fetch_tg_posts(url):
    sep = "&" if "?" in url else "?"
    bust_url = f"{url}{sep}_t={int(time.time())}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    r = requests.get(bust_url, headers=headers, timeout=20)
    r.raise_for_status()

    soup = BeautifulSoup(r.text, "html.parser")
    posts = []
    for idx, wrap in enumerate(soup.select(".tgme_widget_message_wrap"), start=1):
        text_el = wrap.select_one(".tgme_widget_message_text")
        if not text_el:
            continue

        # Зберігаємо ТІЛЬКИ справжні переноси <br>, а не розриваємо <mark>/<b>/<span>
        for br in text_el.find_all("br"):
            br.replace_with("\n")

        raw = text_el.get_text(" ")
        lines = [re.sub(r'[ \t]+', ' ', ln).strip() for ln in raw.splitlines()]
        text = "\n".join(ln for ln in lines if ln)
        posts.append((f"#{idx}", text))

    return posts


def load_previous_data():
    if not os.path.exists(OUTPUT_FILE):
        return {}
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            return json.load(f).get("fact", {}).get("data", {})
    except Exception:
        return {}


def main():
    if not TG_URL:
        log("❌ SOURCE_TG_URL не задано у змінних оточення (GitHub Secrets)")
        sys.exit(1)

    log("🔌 GPV ВОЕ ВІННИЦЯ - Parser (source hidden)")
    now = datetime.now(KYIV_TZ)
    today_dt = now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=KYIV_TZ)
    tomorrow_dt = today_dt + timedelta(days=1)

    today_str = today_dt.strftime("%d.%m.%Y")
    tomorrow_str = tomorrow_dt.strftime("%d.%m.%Y")
    today_ts = str(int(today_dt.timestamp()))
    tomorrow_ts = str(int(tomorrow_dt.timestamp()))

    posts = fetch_tg_posts(TG_URL)
    log(f"📥 Отримано записів: {len(posts)}")

    by_date = {
        today_str: {QUEUE_TO_GPV[q]: empty_day() for q in QUEUE_KEYS},
        tomorrow_str: {QUEUE_TO_GPV[q]: empty_day() for q in QUEUE_KEYS},
    }

    applied_count = 0
    for tag, text in posts:
        clean_text = text.replace("\xa0", " ").replace("\u200b", "")
        preview = " | ".join(clean_text.splitlines()[:2])[:80]
        date_str, actions = parse_post_text(clean_text, today_dt)

        if not date_str:
            continue
        if not actions:
            log(f"  [skip-no-actions] {tag} → {date_str} | {preview}")
            continue
        if date_str not in by_date:
            continue

        for queues, clear_ranges, new_range, val in actions:
            for q in queues:
                gpv_key = QUEUE_TO_GPV[q]
                for cr in clear_ranges:
                    apply_interval(by_date[date_str][gpv_key], cr, "yes")
                apply_interval(by_date[date_str][gpv_key], new_range, val)
        applied_count += 1
        log(f"  [OK] {tag} → {date_str} ({len(actions)} змін) | {preview}")

    log(f"📊 Застосовано релевантних записів: {applied_count}")

    if applied_count == 0 and posts:
        log("🔍 Приклади отриманих записів (останні 3):")
        for tag, text in posts[-3:]:
            clean_preview = text.replace("\n", " | ").replace("\xa0", " ")[:120]
            log(f"  {tag}: {clean_preview}")

    prev = load_previous_data()
    data = {}
    if applied_count == 0 and today_ts in prev:
        log("⚠️ Нових записів не знайдено, залишаємо попередні дані")
        data[today_ts] = prev[today_ts]
    else:
        data[today_ts] = by_date[today_str]

    if any(has_outages(slots) for slots in by_date[tomorrow_str].values()):
        data[tomorrow_ts] = by_date[tomorrow_str]

    last_updated_iso = now.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    result = {
        "regionId": "vinnytsia",
        "lastUpdated": last_updated_iso,
        "fact": {
            "data": data,
            "update": now.strftime("%d.%m.%Y %H:%M"),
            "today": int(today_ts),
        },
        "preset": {
            "time_zone": PRESET_TIME_ZONE,
            "time_type": PRESET_TIME_TYPE,
        },
    }

    os.makedirs("data", exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    for q in QUEUE_KEYS:
        gpv_key = QUEUE_TO_GPV[q]
        st = "є відкл." if has_outages(data[today_ts][gpv_key]) else "світло"
        log(f"  Черга {q:3s}: {st}")

    log(f"✅ SAVED: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
