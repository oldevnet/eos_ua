#!/usr/bin/env python3
"""
🔌 GPV VOE Вінниця - Single-Source Parser (Playwright DOM + SOCKS5 Proxy)
Парсить графіки відключень із SOURCE_ALERTS_URL (GitHub Secret) → data/Vinnytsiaoblenerho.json
"""
import json
import os
import sys
import re
from urllib.parse import urlparse
from datetime import datetime, timezone, timedelta
from bs4 import BeautifulSoup

try:
    from playwright.sync_api import sync_playwright
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False


def log(msg):
    print(msg)
    sys.stdout.flush()


# Базовий URL джерела виключно зі змінної оточення (GitHub Secrets / .env)
_raw_url = os.environ.get("SOURCE_ALERTS_URL", "").strip()
BASE_URL = (_raw_url.rstrip("/") + "/") if _raw_url else ""

QUEUE_MAPPING = {
    "1.1": "1.1", "1.2": "1.2",
    "2.1": "2.1", "2.2": "2.2",
    "3.1": "3.1", "3.2": "3.2",
    "4.1": "4.1", "4.2": "4.2",
    "5.1": "5.1", "5.2": "5.2",
    "6.1": "6.1", "6.2": "6.2"
}

QUEUE_TO_GPV = {k: f"GPV{k}" for k in QUEUE_MAPPING}
ALL_QUEUE_KEYS = list(QUEUE_MAPPING)
KYIV_TZ = timezone(timedelta(hours=2))
OUTPUT_FILE = "data/Vinnytsiaoblenerho.json"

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


# --- Проксі ---

def get_playwright_proxy():
    raw = os.environ.get("CHERNIVTSI_PROXY", "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = f"socks5://{raw}"
    u = urlparse(raw)
    if not u.hostname or not u.port:
        return None
    proxy = {"server": f"{u.scheme}://{u.hostname}:{u.port}"}
    if u.username:
        proxy["username"] = u.username
    if u.password:
        proxy["password"] = u.password
    return proxy


# --- Допоміжні функції перетворення часу у слоти ---

def parse_time_slot(t):
    m = re.search(r'(\d{1,2}):(\d{2})\s*[––\-\s–]\s*(\d{1,2}):(\d{2})', t)
    return tuple(map(int, m.groups())) if m else None


def round_minutes_to_half_hour(minutes):
    return 30 if minutes >= 30 else 0


def hour_to_slot(h):
    return 1 if h == 0 else h + 1


def intervals_to_slots(time_strings):
    """Перетворює список рядків виду ['12:00-14:00', '18:00-20:00'] у слоти 1..24."""
    slots = {str(i): "yes" for i in range(1, 25)}
    for raw_t in time_strings:
        t = parse_time_slot(raw_t)
        if not t:
            continue

        start_hour, start_minute, end_hour, end_minute = t
        start_slot = hour_to_slot(start_hour)

        rounded_end_minute = round_minutes_to_half_hour(end_minute)
        actual_end_hour = end_hour + 1 if rounded_end_minute == 30 else end_hour
        end_slot = hour_to_slot(actual_end_hour)

        for slot in range(start_slot, end_slot):
            if 1 <= slot <= 24:
                slots[str(slot)] = "no"

        if start_minute != 0 and start_slot <= 24:
            slots[str(start_slot)] = "second" if start_minute >= 30 else "first"

        if end_minute != 0:
            last_full_hour = actual_end_hour - 1
            last_slot = hour_to_slot(last_full_hour)
            if last_slot <= 24 and not (end_hour == 23 and end_minute == 59):
                slots[str(last_slot)] = "first" if end_minute <= 30 else "second"

    return slots


def has_outages(slots):
    return bool(slots) and any(v != "yes" for v in slots.values())


# --- Парсер DOM (.day-timeline) ---

def extract_intervals_from_segments(timeline_div):
    """Резервний парсинг інтервалів зі style='left: X%; width: Y%;' у .outage-segment."""
    intervals = []
    for seg in timeline_div.select("span.outage-segment"):
        style = seg.get("style", "")
        m_left = re.search(r'left:\s*([\d.]+)%', style)
        m_width = re.search(r'width:\s*([\d.]+)%', style)
        if not (m_left and m_width):
            continue
        left_pct = float(m_left.group(1))
        width_pct = float(m_width.group(1))
        start_min = round((left_pct / 100.0) * 1440 / 30) * 30
        end_min = round(((left_pct + width_pct) / 100.0) * 1440 / 30) * 30
        sh, sm = divmod(start_min, 60)
        eh, em = divmod(min(end_min, 1440), 60)
        intervals.append(f"{sh:02d}:{sm:02d}-{eh:02d}:{em:02d}")
    return intervals


def parse_timeline_html(html, label=""):
    """
    Витягує інтервали відключень із <div class="day-timeline" aria-label="...">.
    Повертає словник слотів 1..24 або None, якщо блок .day-timeline не знайдено.
    """
    soup = BeautifulSoup(html, 'html.parser')
    timeline = soup.select_one('div.day-timeline')
    if not timeline:
        log(f"    [debug] {label}: div.day-timeline не знайдено")
        return None

    aria_label = timeline.get('aria-label', '').strip()
    segments_count = len(timeline.select('span.outage-segment'))
    intervals = []

    if aria_label:
        m = re.search(r'Відключення за графіком:\s*([^.]*)\.', aria_label, re.IGNORECASE | re.DOTALL)
        if m:
            intervals = re.findall(r'\d{1,2}:\d{2}\s*[––\-\s–]\s*\d{1,2}:\d{2}', m.group(1))
        elif 'відключень немає' in aria_label.lower() or 'не заплановано' in aria_label.lower():
            intervals = []
        else:
            all_matches = re.findall(r'\d{1,2}:\d{2}\s*[––\-\s–]\s*\d{1,2}:\d{2}', aria_label)
            intervals = [x for x in all_matches if not re.match(r'^00:00\s*[––\-–]\s*24:00$', x)]

    if not intervals and segments_count > 0:
        intervals = extract_intervals_from_segments(timeline)

    log(f"    [debug] {label}: segments={segments_count} | intervals={intervals} | aria='{aria_label[:120]}'")

    return intervals_to_slots(intervals)


def fetch_page_slots(page, url, label=""):
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_selector("div.day-timeline", timeout=15000)
        page.wait_for_timeout(800)
        return parse_timeline_html(page.content(), label=label)
    except Exception as e:
        title = ""
        try:
            title = page.title()
        except Exception:
            pass
        log(f"  [error] {label}: {type(e).__name__}: {e} | title='{title}'")
        return None


def fetch_all_queues():
    empty_res = {q: {'today': None, 'tomorrow': None} for q in ALL_QUEUE_KEYS}
    if not HAS_PLAYWRIGHT:
        log("❌ Playwright не встановлено")
        return empty_res

    proxy_cfg = get_playwright_proxy()
    if proxy_cfg:
        log(f"🌐 Використовуємо проксі: {proxy_cfg['server']}")
    else:
        log("⚠️ CHERNIVTSI_PROXY не задано — запит піде напряму")

    res = {}
    try:
        with sync_playwright() as p:
            launch_kwargs = {
                "headless": True,
                "args": [
                    "--disable-http2",
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                ],
            }
            if proxy_cfg:
                launch_kwargs["proxy"] = proxy_cfg

            browser = p.chromium.launch(**launch_kwargs)
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                locale="uk-UA",
                viewport={"width": 1280, "height": 900},
            )
            context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            page = context.new_page()

            for q in ALL_QUEUE_KEYS:
                u_today = f"{BASE_URL}{q}"
                u_tomorrow = f"{BASE_URL}{q}/zavtra"

                today_slots = fetch_page_slots(page, u_today, label=f"{q} today")
                tomorrow_slots = fetch_page_slots(page, u_tomorrow, label=f"{q} tomorrow")

                res[q] = {
                    'today': today_slots,
                    'tomorrow': tomorrow_slots,
                }
                t_status = "OK" if today_slots is not None else "FAIL"
                tm_status = "OK" if tomorrow_slots is not None else "FAIL"
                log(
                    f"  Черга {q:3s} | "
                    f"Сьогодні: {t_status} ({'є відкл.' if has_outages(today_slots) else 'світло'}) | "
                    f"Завтра: {tm_status} ({'є відкл.' if has_outages(tomorrow_slots) else 'світло'})"
                )

            browser.close()
            return res

    except Exception as e:
        log(f"❌ Playwright error: {type(e).__name__}: {e}")
        return empty_res


# --- Завантаження та збереження JSON ---

def load_previous_data():
    if not os.path.exists(OUTPUT_FILE):
        return {}
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw.get("fact", {}).get("data", {})
    except Exception:
        return {}


def transform_to_gpv(qd, now, include_tomorrow=False):
    td = now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=KYIV_TZ)
    tts = int(td.timestamp())
    tmt = int((td + timedelta(days=1)).timestamp())

    target_timestamps = [tts, tmt] if include_tomorrow else [tts]
    data = {}

    for ts in target_timestamps:
        data[str(ts)] = {}
        for qk in ALL_QUEUE_KEYS:
            gpv_key = QUEUE_TO_GPV[qk]
            queue_data = next((qd2 for qd2 in qd if qd2 and qd2['queue_key'] == qk), None)
            if queue_data:
                slots = queue_data['today_slots'] if ts == tts else queue_data['tomorrow_slots']
            else:
                slots = {str(i): "yes" for i in range(1, 25)}
            data[str(ts)][gpv_key] = slots

    return data


def save_results(qd_list, now, had_prev_tomorrow=False):
    has_tomorrow_outages = any(
        q and has_outages(q.get('tomorrow_slots')) for q in qd_list
    )
    include_tomorrow = has_tomorrow_outages or had_prev_tomorrow

    data = transform_to_gpv(qd_list, now, include_tomorrow=include_tomorrow)
    last_updated_iso = now.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')

    result = {
        "regionId": "vinnytsia",
        "lastUpdated": last_updated_iso,
        "fact": {
            "data": data,
            "update": now.strftime('%d.%m.%Y %H:%M'),
            "today": int(now.replace(hour=0, minute=0, second=0, tzinfo=KYIV_TZ).timestamp())
        },
        "preset": {
            "time_zone": PRESET_TIME_ZONE,
            "time_type": PRESET_TIME_TYPE
        }
    }

    os.makedirs("data", exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    days_label = "сьогодні + завтра" if include_tomorrow else "тільки сьогодні"
    log(f"✅ SAVED: {OUTPUT_FILE} ({len([q for q in qd_list if q])}/12, {days_label})")
    return True


def main():
    if not BASE_URL:
        log("❌ SOURCE_ALERTS_URL не задано у змінних оточення (GitHub Secrets)")
        sys.exit(1)

    log("🔌 GPV ВОЕ ВІННИЦЯ - Parser (Playwright DOM + Proxy)")

    now = datetime.now(KYIV_TZ)
    td = now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=KYIV_TZ)
    tm = td + timedelta(days=1)

    tts_str = str(int(td.timestamp()))
    tmt_str = str(int(tm.timestamp()))

    prev_data = load_previous_data()
    had_prev_tomorrow = tmt_str in prev_data

    all_res = fetch_all_queues()
    empty_day = {str(i): "yes" for i in range(1, 25)}

    qdata = []
    for q in ALL_QUEUE_KEYS:
        gpv_key = QUEUE_TO_GPV[q]
        prev_today = prev_data.get(tts_str, {}).get(gpv_key)
        prev_tomorrow = prev_data.get(tmt_str, {}).get(gpv_key)

        r_today = all_res[q]['today']
        r_tomorrow = all_res[q]['tomorrow']

        final_today = r_today if r_today is not None else (prev_today or dict(empty_day))
        final_tomorrow = r_tomorrow if r_tomorrow is not None else (prev_tomorrow or dict(empty_day))

        qdata.append({
            'queue_key': q,
            'today_slots': final_today,
            'tomorrow_slots': final_tomorrow,
        })

    save_results(qdata, now, had_prev_tomorrow=had_prev_tomorrow)
    log("🎉 ГОТОВО!")


if __name__ == "__main__":
    main()
