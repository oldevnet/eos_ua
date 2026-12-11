#!/usr/bin/env python3
"""
🔌 GPV Сумиобленерго - Telegram Image OCR Parser (t.me/s/SumyEnergo)
Парсить останні пости з картинками графіків із публічного веб-прев'ю Telegram,
розпізнає дату ('ГПВ на DD.MM.YYYY') та білі картки з інтервалами для 12 підчерг (1.1..6.2),
зберігає кеш у data/sources_cache_sumy.json,
а результуючий графік → data/Sumyoblenerho.json
"""
import json
import os
import sys
import re
from datetime import datetime, timezone, timedelta
from bs4 import BeautifulSoup
import cv2
import numpy as np
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    import pytesseract
    HAS_TESSERACT = True
except ImportError:
    HAS_TESSERACT = False


def log(msg):
    print(msg)
    sys.stdout.flush()


TG_CHANNEL_URL = "https://t.me/s/SumyEnergo"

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

OUTPUT_FILE = "data/Sumyoblenerho.json"
SOURCES_CACHE_FILE = "data/sources_cache_sumy.json"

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


def create_session():
    s = requests.Session()
    retry_strategy = Retry(
        total=3,
        backoff_factor=0.5,
        status_forcelist=[429, 500, 502, 503, 504]
    )
    adapter = HTTPAdapter(max_retries=retry_strategy, pool_connections=10, pool_maxsize=10)
    s.mount('http://', adapter)
    s.mount('https://', adapter)
    s.headers.update({
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
        'Accept-Language': 'uk-UA,uk;q=0.9,en;q=0.8',
        'Cache-Control': 'no-cache, no-store, must-revalidate',
        'Pragma': 'no-cache',
    })
    return s


# --- Перетворення інтервалів часу у слоти 1..24 ---

def parse_time_slot(t):
    m = re.search(r'(\d{1,2})[:\.](\d{2})\s*[––\-\s–—]\s*(\d{1,2})[:\.](\d{2})', t)
    if not m:
        return None
    sh, sm, eh, em = map(int, m.groups())
    if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 24 and 0 <= em <= 59):
        return None
    return (sh, sm, eh, em)


def round_minutes_to_half_hour(minutes):
    return 30 if minutes >= 30 else 0


def hour_to_slot(h):
    return 1 if h == 0 else h + 1


def intervals_to_slots(time_strings):
    """Перетворює список рядків виду ['08:00 - 12:00', '20:00 - 00:00'] у слоти 1..24."""
    slots = {str(i): "yes" for i in range(1, 25)}
    for raw_t in time_strings:
        t = parse_time_slot(raw_t)
        if not t:
            continue

        start_hour, start_minute, end_hour, end_minute = t
        if end_hour == 0 and end_minute == 0:
            end_hour = 24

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


# --- Парсинг Telegram-каналу https://t.me/s/SumyEnergo ---

def fetch_telegram_posts(s):
    try:
        resp = s.get(TG_CHANNEL_URL, timeout=25)
        if not resp.ok:
            log(f"  [TG] HTTP {resp.status_code}")
            return []
    except Exception as e:
        log(f"  [TG] Помилка завантаження каналу: {type(e).__name__}: {e}")
        return []

    soup = BeautifulSoup(resp.text, 'html.parser')
    posts = []

    for msg in soup.select('div.tgme_widget_message'):
        post_id = msg.get('data-post', '')
        text_el = msg.select_one('.tgme_widget_message_text')
        text = text_el.get_text(" ", strip=True) if text_el else ""

        time_el = msg.select_one('time[datetime]')
        post_dt = None
        if time_el and time_el.get('datetime'):
            try:
                post_dt = datetime.fromisoformat(time_el['datetime']).astimezone(KYIV_TZ)
            except Exception:
                post_dt = None

        img_urls = []
        for photo_wrap in msg.select('a.tgme_widget_message_photo_wrap'):
            style = photo_wrap.get('style', '')
            m = re.search(r"background-image:\s*url\(['\"]?(https?://[^'\")]+)['\"]?\)", style)
            if m:
                img_urls.append(m.group(1))

        if img_urls:
            posts.append({
                'post_id': post_id,
                'dt': post_dt,
                'text': text,
                'image_urls': img_urls,
            })

    log(f"  [TG] Знайдено постів із зображеннями: {len(posts)}")
    return posts


def download_image(s, img_url):
    try:
        resp = s.get(img_url, timeout=30)
        if not resp.ok:
            return None
        arr = np.frombuffer(resp.content, np.uint8)
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)
    except Exception:
        return None


# --- OCR-розпізнавання картинки Сумиобленерго ---

def extract_date_from_sumy_image(img):
    """
    Витягує дату з заголовка 'ГПВ на DD.MM.YYYY' у верхній частині картинки.
    """
    if not HAS_TESSERACT:
        return None

    h, w, _ = img.shape
    crop = img[0:int(h * 0.11), int(h * 0.05):min(w, int(h * 0.55))]

    scale = 2.5
    resized = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
    _, thresh = cv2.threshold(gray, 165, 255, cv2.THRESH_BINARY_INV)

    text = pytesseract.image_to_string(thresh, config="--psm 6", lang="ukr+eng")
    m = re.search(r"(\d{2})[\.,](\d{2})[\.,](20\d{2})", text)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), tzinfo=KYIV_TZ)
        except ValueError:
            pass
    return None


def detect_sumy_table_bounds(img):
    """
    Знаходить точні межі 12 рядків таблиці (підчерги 1.1..6.2).
    """
    h, w, _ = img.shape
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    line_strip = gray[:, int(w * 0.04):int(w * 0.96)]
    row_light_ratio = (line_strip > 135).mean(axis=1)

    top_search = np.where(row_light_ratio[int(h * 0.10):int(h * 0.16)] > 0.75)[0]
    table_top = (int(h * 0.10) + int(top_search[-1])) if len(top_search) > 0 else int(h * 0.123)

    bot_search = np.where(row_light_ratio[int(h * 0.93):int(h * 0.99)] > 0.75)[0]
    table_bot = (int(h * 0.93) + int(bot_search[0])) if len(bot_search) > 0 else int(h * 0.960)

    row_h = (table_bot - table_top) / 12.0
    rows_bounds = [
        (int(round(table_top + i * row_h)), int(round(table_top + (i + 1) * row_h)))
        for i in range(12)
    ]
    return rows_bounds, table_top, table_bot, row_h


def build_white_cards_mask(img, table_top, table_bot):
    """
    Виділяє білі прямокутні картки відключень на синьому фоні через HSV,
    безпечно відсікаючи колонку 'Підчерга' без зачіпання першої картки.
    """
    h, _, _ = img.shape
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    _, s_ch, v_ch = cv2.split(hsv)

    mask = np.where((s_ch < 55) & (v_ch > 180), 255, 0).astype(np.uint8)
    mask[:table_top, :] = 0
    mask[table_bot:, :] = 0

    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)

    safe_left_cut = max(10, int(h * 0.095))
    mask[:, :safe_left_cut] = 0
    return mask


def ocr_card_interval(card_bgr):
    """
    Розпізнає інтервал відключення всередині білої картки (верхній рядок, напр. '08:00 - 12:00').
    """
    ch, cw, _ = card_bgr.shape

    x1 = max(2, int(cw * 0.04))
    x2 = max(x1 + 10, int(cw * 0.96))
    y1 = max(2, int(ch * 0.05))
    y2 = max(y1 + 10, int(ch * 0.56))

    top_half = card_bgr[y1:y2, x1:x2]

    scale = 4.0
    resized = cv2.resize(top_half, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)

    _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    padded = cv2.copyMakeBorder(thresh, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)

    config = "--psm 7 -c tessedit_char_whitelist=0123456789:-"
    raw_text = pytesseract.image_to_string(padded, config=config, lang="eng").strip()

    m = re.search(r"(\d{1,2})\s*:\s*(\d{2})\s*-\s*(\d{1,2})\s*:\s*(\d{2})", raw_text)
    if m:
        return f"{int(m.group(1)):02d}:{m.group(2)} - {int(m.group(3)):02d}:{m.group(4)}"

    digits_only = re.sub(r"[^0-9]", "", raw_text)
    if len(digits_only) == 8:
        return f"{digits_only[0:2]}:{digits_only[2:4]} - {digits_only[4:6]}:{digits_only[6:8]}"

    return raw_text


def parse_sumy_schedule_image(img):
    """
    Парсить картинку Сумиобленерго з будь-якою кількістю карток у рядку (0..10+).
    """
    if not HAS_TESSERACT:
        log("  [OCR] ❌ pytesseract не встановлено!")
        return None

    gpv_dt = extract_date_from_sumy_image(img)
    if gpv_dt is None:
        log("  [OCR] ⚠️ Не вдалося прочитати дату 'ГПВ на DD.MM.YYYY' у шапці картинки")
        return None

    rows_bounds, table_top, table_bot, row_h = detect_sumy_table_bounds(img)
    white_mask = build_white_cards_mask(img, table_top, table_bot)

    queues_slots = {}
    total_intervals = 0

    min_card_w = max(25, int(row_h * 0.70))
    min_card_h = max(18, int(row_h * 0.40))

    log(f"  [OCR] Дата на картинці: {gpv_dt.strftime('%d.%m.%Y')} (row_h={row_h:.1f}px)")

    for row_idx, q_key in enumerate(ALL_QUEUE_KEYS):
        y1, y2 = rows_bounds[row_idx]
        pad_y = 3
        row_mask = white_mask[y1 + pad_y:max(y1 + pad_y + 1, y2 - pad_y), :]

        contours, _ = cv2.findContours(row_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cards = []

        for cnt in contours:
            x, y, cw, ch = cv2.boundingRect(cnt)
            if cw >= min_card_w and ch >= min_card_h:
                cards.append((x, y + y1 + pad_y, cw, ch))

        cards.sort(key=lambda b: b[0])

        intervals = []
        for (cx, cy, cw, ch) in cards:
            card_crop = img[cy:cy + ch, cx:cx + cw]
            interval_str = ocr_card_interval(card_crop)
            if parse_time_slot(interval_str):
                intervals.append(interval_str)
            else:
                log(f"    [WARN] Черга {q_key}: не розпізнано '{interval_str}'")

        log(f"    Черга {q_key}: {intervals if intervals else 'немає відключень'}")
        total_intervals += len(intervals)
        queues_slots[q_key] = intervals_to_slots(intervals)

    log(f"  [OCR] Всього карток розпізнано: {total_intervals}")
    return {
        "gpv_dt": gpv_dt,
        "gpv_ts": int(gpv_dt.timestamp()),
        "queues": queues_slots,
    }


# --- Завантаження та збереження станів (окремо JSON і кеш джерел) ---

def load_previous_data():
    if not os.path.exists(OUTPUT_FILE):
        return {}
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw.get("fact", {}).get("data", {})
    except Exception:
        return {}


def load_sources_cache():
    if not os.path.exists(SOURCES_CACHE_FILE):
        return {}
    try:
        with open(SOURCES_CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_sources_cache(cache):
    os.makedirs("data", exist_ok=True)
    with open(SOURCES_CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2, sort_keys=True)


def pick_best_slots(sources_slots, prev_merged_slots, prev_per_source):
    valid_sources = {name: sl for name, sl in sources_slots.items() if sl is not None}
    non_empty = {name: sl for name, sl in valid_sources.items() if has_outages(sl)}

    changed_non_empty = []
    for name, sl in non_empty.items():
        old_src_sl = prev_per_source.get(name)
        if old_src_sl is None or sl != old_src_sl:
            changed_non_empty.append((name, sl))

    if changed_non_empty:
        for name, sl in changed_non_empty:
            if sl != prev_merged_slots:
                return sl, f"{name} (updated)"
        name, sl = changed_non_empty[0]
        return sl, f"{name} (synced)"

    if prev_merged_slots and has_outages(prev_merged_slots):
        if valid_sources and not non_empty and all(
            prev_per_source.get(name) is not None and valid_sources[name] != prev_per_source[name]
            for name in valid_sources
        ):
            first_name = next(iter(valid_sources))
            return valid_sources[first_name], f"{first_name} (cleared)"

        matching = [name for name, sl in non_empty.items() if sl == prev_merged_slots]
        src_label = "+".join(matching) if matching else "cached"
        return prev_merged_slots, src_label

    if non_empty:
        first_name = next(iter(non_empty))
        return non_empty[first_name], first_name

    if valid_sources:
        first_name = next(iter(valid_sources))
        return valid_sources[first_name], f"{first_name} (empty)"

    return {str(i): "yes" for i in range(1, 25)}, "fallback"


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


def save_results(qd_list, now, update_str, had_prev_tomorrow=False):
    has_tomorrow_outages = any(
        q and has_outages(q.get('tomorrow_slots')) for q in qd_list
    )
    include_tomorrow = has_tomorrow_outages or had_prev_tomorrow

    data = transform_to_gpv(qd_list, now, include_tomorrow=include_tomorrow)
    last_updated_iso = now.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')

    result = {
        "regionId": "sumy",
        "lastUpdated": last_updated_iso,
        "fact": {
            "data": data,
            "update": update_str,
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
    log("🔌 GPV СУМИОБЛЕНЕРГО - Telegram Image OCR Parser")

    now = datetime.now(KYIV_TZ)
    td = now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=KYIV_TZ)
    tm = td + timedelta(days=1)

    tts = int(td.timestamp())
    tmt = int(tm.timestamp())
    tts_str = str(tts)
    tmt_str = str(tmt)

    prev_data = load_previous_data()
    had_prev_tomorrow = tmt_str in prev_data
    sources_cache = load_sources_cache()

    valid_ts = {tts_str, tmt_str}
    clean_cache = {ts: val for ts, val in sources_cache.items() if ts in valid_ts}
    clean_cache.setdefault(tts_str, {})
    clean_cache.setdefault(tmt_str, {})

    processed_urls = {}
    for ts_key in valid_ts:
        for url_k, cached_entry in clean_cache[ts_key].get("_processed_posts", {}).items():
            processed_urls[url_k] = cached_entry

    s = create_session()
    posts = fetch_telegram_posts(s)

    latest_by_ts = {
        tts: None,
        tmt: None,
    }
    latest_post_dt = None

    for post in posts[-12:]:
        txt_lower = post['text'].lower()
        if post['text'] and ("гав" in txt_lower or "сгав" in txt_lower) and "гпв" not in txt_lower:
            continue

        for img_url in post['image_urls']:
            if img_url in processed_urls:
                cached = processed_urls[img_url]
                c_ts = cached.get("gpv_ts")
                if c_ts in latest_by_ts:
                    latest_by_ts[c_ts] = cached["queues"]
                    if post['dt']:
                        latest_post_dt = post['dt']
                continue

            img = download_image(s, img_url)
            if img is None:
                continue

            parsed = parse_sumy_schedule_image(img)
            if parsed is None:
                continue

            p_ts = parsed["gpv_ts"]
            if p_ts in latest_by_ts:
                latest_by_ts[p_ts] = parsed["queues"]
                if post['dt']:
                    latest_post_dt = post['dt']

                p_ts_str = str(p_ts)
                clean_cache[p_ts_str].setdefault("_processed_posts", {})[img_url] = {
                    "gpv_ts": p_ts,
                    "post_id": post["post_id"],
                    "queues": parsed["queues"],
                }

    today_queues = latest_by_ts[tts]
    tomorrow_queues = latest_by_ts[tmt]

    final_update_str = (latest_post_dt or now).strftime('%d.%m.%Y %H:%M')

    qdata = []
    for q in ALL_QUEUE_KEYS:
        gpv_key = QUEUE_TO_GPV[q]
        prev_today = prev_data.get(tts_str, {}).get(gpv_key)
        prev_tomorrow = prev_data.get(tmt_str, {}).get(gpv_key)
        cache_today_q = clean_cache[tts_str].get(gpv_key, {})
        cache_tomorrow_q = clean_cache[tmt_str].get(gpv_key, {})

        today_candidates = {
            'tg_image': today_queues[q] if today_queues else None,
        }
        tomorrow_candidates = {
            'tg_image': tomorrow_queues[q] if tomorrow_queues else None,
        }

        best_today, src_today = pick_best_slots(today_candidates, prev_today, cache_today_q)
        best_tomorrow, src_tomorrow = pick_best_slots(tomorrow_candidates, prev_tomorrow, cache_tomorrow_q)

        new_cache_today = dict(cache_today_q)
        for name, sl in today_candidates.items():
            if sl is not None:
                new_cache_today[name] = sl

        new_cache_tomorrow = dict(cache_tomorrow_q)
        for name, sl in tomorrow_candidates.items():
            if sl is not None:
                new_cache_tomorrow[name] = sl

        clean_cache[tts_str][gpv_key] = new_cache_today
        clean_cache[tmt_str][gpv_key] = new_cache_tomorrow

        log(f"Черга {q:3s} | Сьогодні: {src_today:24s} | Завтра: {src_tomorrow}")
        qdata.append({
            'queue_key': q,
            'today_slots': best_today,
            'tomorrow_slots': best_tomorrow,
        })

    save_sources_cache(clean_cache)
    save_results(qdata, now, final_update_str, had_prev_tomorrow=had_prev_tomorrow)
    log("🎉 ГОТОВО!")


if __name__ == "__main__":
    main()
