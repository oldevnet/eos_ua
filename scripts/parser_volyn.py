#!/usr/bin/env python3
"""
🔌 GPV Волиньобленерго - Image API Parser (OpenCV + Cache)
Опитує API опцій (pw_gpv_image_today / pw_gpv_image_tomorrow),
завантажує PNG-графіки, розпізнає сітку відключень за яскравістю комірок,
зберігає кеш у data/sources_cache_volyn.json,
а результуючий графік → data/Volynoblenerho.json
"""
import json
import os
import sys
import re
from datetime import datetime, timezone, timedelta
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


API_BASE_URL = "https://api-voe-poweron.inneti.net"
API_TODAY_URL = f"{API_BASE_URL}/api/options?option_key=pw_gpv_image_today"
API_TOMORROW_URL = f"{API_BASE_URL}/api/options?option_key=pw_gpv_image_tomorrow"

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

OUTPUT_FILE = "data/Volynoblenerho.json"
SOURCES_CACHE_FILE = "data/sources_cache_volyn.json"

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
        'Accept': 'application/json, image/png, */*',
        'Cache-Control': 'no-cache, no-store, must-revalidate',
        'Pragma': 'no-cache',
    })
    return s


def has_outages(slots):
    return bool(slots) and any(v != "yes" for v in slots.values())


# --- Робота з API та розпізнавання зображення ---

def find_value_in_json(obj, target_key):
    """Рекурсивно шукає поле 'value' у будь-якій структурі відповіді API."""
    if isinstance(obj, dict):
        if "value" in obj and (not target_key or obj.get("option_key", target_key) == target_key):
            return obj.get("value")
        for v in obj.values():
            res = find_value_in_json(v, target_key)
            if res is not None:
                return res
    elif isinstance(obj, list):
        for item in obj:
            res = find_value_in_json(item, target_key)
            if res is not None:
                return res
    return None


def get_image_url(s, api_url, option_key, label):
    """Отримує відносний шлях із JSON API та повертає повний URL до PNG або None."""
    try:
        resp = s.get(api_url, timeout=20)
        if not resp.ok:
            log(f"  [{label}] HTTP {resp.status_code}")
            return None
        payload = resp.json()
        raw_val = find_value_in_json(payload, option_key)

        if raw_val is None:
            log(f"  [{label}] ⚠️ Не знайдено поле 'value' у відповіді: {str(payload)[:200]}")
            return None

        val = str(raw_val).strip()
        if not val:
            log(f"  [{label}] Графік відсутній (value == '')")
            return None

        full_url = val if val.startswith("http") else f"{API_BASE_URL}{val if val.startswith('/') else '/' + val}"
        log(f"  [{label}] Знайдено URL: {full_url}")
        return full_url
    except Exception as e:
        log(f"  [{label}] API error: {type(e).__name__}: {e}")
        return None


def download_image(s, img_url, label):
    """Завантажує картинку в пам'ять та декодує через OpenCV."""
    try:
        resp = s.get(img_url, timeout=30)
        if not resp.ok:
            log(f"  [{label}] Image download HTTP {resp.status_code}")
            return None
        arr = np.frombuffer(resp.content, np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            log(f"  [{label}] Не вдалося декодувати зображення")
        else:
            log(f"  [{label}] Зображення завантажено ({img.shape[1]}x{img.shape[0]})")
        return img
    except Exception as e:
        log(f"  [{label}] Image download error: {type(e).__name__}")
        return None


def extract_header_info(img, fallback_dt, fallback_now):
    """
    Читає дату графіка ('ГПВ на DD.MM.YYYY') та час оновлення ('HH:MM DD.MM.YYYY').
    """
    gpv_ts = int(fallback_dt.timestamp())
    update_str = fallback_now.strftime('%d.%m.%Y %H:%M')

    if not HAS_TESSERACT:
        return gpv_ts, update_str

    try:
        h, w, _ = img.shape
        crop = img[0:int(h * 0.14), 0:int(w * 0.45)]
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        text = pytesseract.image_to_string(gray, lang="ukr")

        m_date = re.search(r"ГПВ\s+на\s+(\d{2}\.\d{2}\.\d{4})", text)
        if m_date:
            dt = datetime.strptime(m_date.group(1), "%d.%m.%Y").replace(
                hour=0, minute=0, second=0, microsecond=0, tzinfo=KYIV_TZ
            )
            gpv_ts = int(dt.timestamp())

        m_upd = re.search(r"(\d{2}:\d{2})\s+(\d{2}\.\d{2}\.\d{4})", text)
        if m_upd:
            update_str = f"{m_upd.group(2)} {m_upd.group(1)}"
    except Exception as e:
        log(f"  [OCR] Помилка розпізнавання шапки: {e}")

    return gpv_ts, update_str


def detect_grid_regions(img):
    """
    Знаходить межі двох таблиць (00:00-12:00 та 12:00-24:00)
    по небілих кольорових прямокутниках таблиць (gray < 235).
    """
    h, w, _ = img.shape
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    # Маска зафарбованих комірок (як світло-сірих ~198, так і темно-синіх ~102; білий фон > 240)
    colored = (gray < 235).astype(np.uint8)

    # 1. Знаходимо горизонтальні інтервали двох великих таблиць (у правій частині 15%..95% ширини)
    row_fill = colored[:, int(w * 0.15):int(w * 0.95)].mean(axis=1)
    is_table_row = row_fill > 0.60

    # Знаходимо неперервні вертикальні сегменти (блоки таблиць)
    segments = []
    in_seg = False
    start_y = 0
    for y in range(int(h * 0.12), int(h * 0.94)):
        if is_table_row[y] and not in_seg:
            in_seg = True
            start_y = y
        elif not is_table_row[y] and in_seg:
            in_seg = False
            if y - start_y > int(h * 0.20):  # Таблиця займає ~35% висоти зображення
                segments.append((start_y, y - 1))
    if in_seg and (int(h * 0.94) - start_y > int(h * 0.20)):
        segments.append((start_y, int(h * 0.94) - 1))

    # 2. Знаходимо горизонтальні межі колонок даних (24 колонки праворуч від 'Черга'/'Підчерга')
    if len(segments) >= 2:
        t1_top, t1_bot = segments[0]
        t2_top, t2_bot = segments[1]

        # Кожна таблиця має 13 однакових за висотою рядків: 1 рядок заголовка часу + 12 рядків підчерг
        t1_row_h = (t1_bot - t1_top) / 13.0
        t2_row_h = (t2_bot - t2_top) / 13.0

        top_h_lines = [int(t1_top + (i + 1) * t1_row_h) for i in range(13)]
        bot_h_lines = [int(t2_top + (i + 1) * t2_row_h) for i in range(13)]

        # Знаходимо ліву і праву межу всієї таблиці по горизонталі
        col_fill = colored[t1_top:t1_bot, :].mean(axis=0)
        table_cols = np.where(col_fill > 0.60)[0]
        table_x0, table_x1 = int(table_cols[0]), int(table_cols[-1])

        # Відрізаємо ліві колонки 'Черга' + 'Підчерга' за білими вертикальними лініями
        white = (gray > 245).astype(np.uint8)
        v_profile = white[t1_top:t1_bot, table_x0:table_x1].mean(axis=0)
        v_white = np.where(v_profile > 0.70)[0] + table_x0
        if len(v_white) >= 24:
            splits = np.where(np.diff(v_white) > 3)[0] + 1
            v_centers = [int(np.mean(g)) for g in np.split(v_white, splits)]
            if len(v_centers) >= 24:
                # 23 внутрішні лінії між 24 колонками + правий край таблиці
                inner_23 = v_centers[-23:]
                col_w = np.median(np.diff(inner_23))
                first_x = int(inner_23[0] - col_w)
                last_x = int(inner_23[-1] + col_w)
                v_lines = [first_x] + inner_23 + [last_x]
                return v_lines, top_h_lines, bot_h_lines

    # Fallback на точні пропорції шаблону ВОЕ
    x0, x1 = 0.0995 * w, 0.9915 * w
    v_lines = [int(x0 + i * (x1 - x0) / 24.0) for i in range(25)]

    t1_y0, t1_y1 = 0.1815 * h, 0.5060 * h
    t2_y0, t2_y1 = 0.5780 * h, 0.9025 * h
    top_h_lines = [int(t1_y0 + i * (t1_y1 - t1_y0) / 12.0) for i in range(13)]
    bot_h_lines = [int(t2_y0 + i * (t2_y1 - t2_y0) / 12.0) for i in range(13)]
    return v_lines, top_h_lines, bot_h_lines


def classify_cell(gray_img, x1, y1, x2, y2):
    """
    Визначає статус світла за яскравістю центру комірки:
    - світло-сірий (#B3C3D4, світло є) -> яскравість ~198 (>= 150) -> 'yes'
    - темно-синій (#37608F, світла немає) -> яскравість ~102 (< 150) -> 'no'
    """
    cx1 = x1 + max(2, int((x2 - x1) * 0.25))
    cx2 = x2 - max(2, int((x2 - x1) * 0.25))
    cy1 = y1 + max(2, int((y2 - y1) * 0.25))
    cy2 = y2 - max(2, int((y2 - y1) * 0.25))

    patch = gray_img[cy1:cy2, cx1:cx2]
    brightness = float(patch.mean()) if patch.size > 0 else float(gray_img[(y1 + y2) // 2, (x1 + x2) // 2])
    return "no" if brightness < 150.0 else "yes"


def combine_half_hours(first_half, second_half):
    if first_half == "yes" and second_half == "yes":
        return "yes"
    if first_half == "no" and second_half == "no":
        return "no"
    if first_half == "no" and second_half == "yes":
        return "first"
    return "second"


def parse_schedule_image(img, fallback_dt, fallback_now):
    gpv_ts, update_str = extract_header_info(img, fallback_dt, fallback_now)
    v_lines, top_h_lines, bot_h_lines = detect_grid_regions(img)
    gray_img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    queues_data = {}
    outage_slots_count = 0

    for row_idx, q_key in enumerate(ALL_QUEUE_KEYS):
        slots = {}

        # 1. Перша половина доби: години 1..12 (00:00 - 12:00)
        y1_top, y2_top = top_h_lines[row_idx], top_h_lines[row_idx + 1]
        for hour in range(1, 13):
            c1 = (hour - 1) * 2
            c2 = c1 + 1
            s1 = classify_cell(gray_img, v_lines[c1], y1_top, v_lines[c1 + 1], y2_top)
            s2 = classify_cell(gray_img, v_lines[c2], y1_top, v_lines[c2 + 1], y2_top)
            val = combine_half_hours(s1, s2)
            if val != "yes":
                outage_slots_count += 1
            slots[str(hour)] = val

        # 2. Друга половина доби: години 13..24 (12:00 - 24:00)
        y1_bot, y2_bot = bot_h_lines[row_idx], bot_h_lines[row_idx + 1]
        for hour in range(13, 25):
            c1 = (hour - 13) * 2
            c2 = c1 + 1
            s1 = classify_cell(gray_img, v_lines[c1], y1_bot, v_lines[c1 + 1], y2_bot)
            s2 = classify_cell(gray_img, v_lines[c2], y1_bot, v_lines[c2 + 1], y2_bot)
            val = combine_half_hours(s1, s2)
            if val != "yes":
                outage_slots_count += 1
            slots[str(hour)] = val

        queues_data[q_key] = slots

    log(f"  [parse] Розпізнано слотів з відключеннями: {outage_slots_count}/288")
    return {
        "gpv_ts": gpv_ts,
        "update_str": update_str,
        "queues": queues_data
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
        "regionId": "volyn",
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


def fetch_and_parse_day(s, api_url, option_key, label, target_dt, now, day_cache):
    img_url = get_image_url(s, api_url, option_key, label)
    if not img_url:
        return None, None, None

    cached_url = day_cache.get("_image_url")
    # Перевіряємо, чи в кеші збережений непорожній графік для цього URL
    has_cached_outages = any(
        has_outages(day_cache.get(QUEUE_TO_GPV[q], {}).get("image_api"))
        for q in ALL_QUEUE_KEYS
    )
    if cached_url == img_url and has_cached_outages:
        log(f"  [{label}] Картинка не змінилась ({img_url.split('/')[-1]}), беремо з кешу")
        queues = {q: day_cache[QUEUE_TO_GPV[q]]["image_api"] for q in ALL_QUEUE_KEYS}
        return queues, day_cache.get("_update_str"), img_url

    img = download_image(s, img_url, label)
    if img is None:
        return None, None, None

    parsed = parse_schedule_image(img, target_dt, now)
    expected_ts = int(target_dt.timestamp())

    if parsed["gpv_ts"] != expected_ts:
        parsed_date = datetime.fromtimestamp(parsed["gpv_ts"], tz=KYIV_TZ).strftime("%d.%m.%Y")
        expected_date = target_dt.strftime("%d.%m.%Y")
        log(f"  [{label}] ⚠️ Дата на картинці ({parsed_date}) != очікуваній ({expected_date}), ігноруємо")
        return None, None, None

    return parsed["queues"], parsed["update_str"], img_url


def main():
    log("🔌 GPV ВОЛИНЬОБЛЕНЕРГО - Image API Parser")

    now = datetime.now(KYIV_TZ)
    td = now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=KYIV_TZ)
    tm = td + timedelta(days=1)

    tts_str = str(int(td.timestamp()))
    tmt_str = str(int(tm.timestamp()))

    prev_data = load_previous_data()
    had_prev_tomorrow = tmt_str in prev_data
    sources_cache = load_sources_cache()

    valid_ts = {tts_str, tmt_str}
    clean_cache = {ts: val for ts, val in sources_cache.items() if ts in valid_ts}
    clean_cache.setdefault(tts_str, {})
    clean_cache.setdefault(tmt_str, {})

    s = create_session()

    today_queues, today_upd, today_url = fetch_and_parse_day(
        s, API_TODAY_URL, "pw_gpv_image_today", "today", td, now, clean_cache[tts_str]
    )
    tomorrow_queues, tomorrow_upd, tomorrow_url = fetch_and_parse_day(
        s, API_TOMORROW_URL, "pw_gpv_image_tomorrow", "tomorrow", tm, now, clean_cache[tmt_str]
    )

    if today_url:
        clean_cache[tts_str]["_image_url"] = today_url
    if today_upd:
        clean_cache[tts_str]["_update_str"] = today_upd

    if tomorrow_url:
        clean_cache[tmt_str]["_image_url"] = tomorrow_url
    if tomorrow_upd:
        clean_cache[tmt_str]["_update_str"] = tomorrow_upd

    final_update_str = tomorrow_upd or today_upd or now.strftime('%d.%m.%Y %H:%M')

    qdata = []
    for q in ALL_QUEUE_KEYS:
        gpv_key = QUEUE_TO_GPV[q]
        prev_today = prev_data.get(tts_str, {}).get(gpv_key)
        prev_tomorrow = prev_data.get(tmt_str, {}).get(gpv_key)
        cache_today_q = clean_cache[tts_str].get(gpv_key, {})
        cache_tomorrow_q = clean_cache[tmt_str].get(gpv_key, {})

        today_candidates = {
            'image_api': today_queues[q] if today_queues else None,
        }
        tomorrow_candidates = {
            'image_api': tomorrow_queues[q] if tomorrow_queues else None,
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
