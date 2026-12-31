#!/usr/bin/env python3
"""
GPV VOE Вінниця — Dual-Source Parser (Web Chart OCR + Telegram Web)
Бере за основу повний графік із сайту, а якщо в Telegram є свіжіші пости,
накладає точкові правки з Telegram поверх графіка сайту.
Результат -> data/Vinnytsiaoblenerho.json (кеш -> data/sources_cache_vinnytsia.json).
"""
import argparse
import asyncio
import copy
import io
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytesseract
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageEnhance, ImageOps
from playwright.async_api import async_playwright

AREA = "vinnytsia"
SITE_URL = os.environ.get("Vinn_Data_Site", "").strip()
TG_URL = os.environ.get("SOURCE_TG_URL", "").strip()

QUEUE_KEYS = [
    "1.1", "1.2", "2.1", "2.2", "3.1", "3.2",
    "4.1", "4.2", "5.1", "5.2", "6.1", "6.2",
]
QUEUE_TO_GPV = {k: f"GPV{k}" for k in QUEUE_KEYS}
DAYS = ["today", "tomorrow"]

TZ_KYIV = ZoneInfo("Europe/Kyiv")
ROOT_DIR = Path(__file__).resolve().parent.parent
OUT_FILE = ROOT_DIR / "data" / "Vinnytsiaoblenerho.json"
CACHE_FILE = ROOT_DIR / "data" / "sources_cache_vinnytsia.json"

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
    "second": "Світла не буде другі 30 хв",
}


def log(msg: str) -> None:
    print(msg, flush=True)


def empty_day() -> dict[str, str]:
    return {str(i): "yes" for i in range(1, 25)}


def has_outages(slots: dict[str, str] | None) -> bool:
    return bool(slots) and any(v != "yes" for v in slots.values())


def day_start_dt(offset_days: int = 0) -> datetime:
    now_kyiv = datetime.now(TZ_KYIV)
    return now_kyiv.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=offset_days)


def load_cache() -> dict:
    if not CACHE_FILE.exists():
        return {"site": {}, "tg": {}}
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        return {"site": data.get("site", {}), "tg": data.get("tg", {})}
    except Exception:
        return {"site": {}, "tg": {}}


def save_cache(cache: dict) -> None:
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def load_previous_data() -> dict:
    if not OUT_FILE.exists():
        return {}
    try:
        return json.loads(OUT_FILE.read_text(encoding="utf-8")).get("fact", {}).get("data", {})
    except Exception:
        return {}


# ==============================================================================
# ДЖЕРЕЛО 1: САЙТ (ГРАФІК + OCR ДАТИ ОНОВЛЕННЯ)
# ==============================================================================

def is_yellow(r: int, g: int, b: int) -> bool:
    return r > 200 and g > 170 and b < 160


def is_outage_blue(r: int, g: int, b: int) -> bool:
    return b > r + 20 and b > g + 15 and b > 140


def is_bar_pixel(r: int, g: int, b: int) -> bool:
    return is_yellow(r, g, b) or is_outage_blue(r, g, b)


def has_schedule_bar(img: Image.Image, y: int) -> bool:
    w, _ = img.size
    hits = 0
    total = 0
    for x in range(int(w * 0.05), int(w * 0.95), 2):
        r, g, b = img.getpixel((x, y))
        total += 1
        if is_bar_pixel(r, g, b):
            hits += 1
    return total > 0 and (hits / total) > 0.30


def find_chart_row(img: Image.Image) -> int:
    w, h = img.size
    best_y = int(h * 0.35)
    best_score = -1
    for y in range(int(h * 0.15), int(h * 0.70)):
        hits = 0
        for x in range(int(w * 0.05), int(w * 0.95), 4):
            if is_bar_pixel(*img.getpixel((x, y))):
                hits += 1
        if hits > best_score:
            best_score = hits
            best_y = y
    return best_y


def find_bar_bounds(img: Image.Image, y: int) -> tuple[int, int]:
    w, _ = img.size
    xs = [x for x in range(w) if is_bar_pixel(*img.getpixel((x, y)))]
    if not xs:
        return 0, w - 1
    return xs[0], xs[-1]


def extract_site_updated_at(img: Image.Image, today_dt: datetime) -> datetime | None:
    """
    Витягує дату/час оновлення з нижнього лівого кута картинки,
    наприклад: "Оновлено 27.12 о 20:05" (або якщо OCR прочитає "о" як "0").
    Якщо текст/дата відсутні — повертає None.
    """
    w, h = img.size
    crop = img.crop((0, int(h * 0.80), int(w * 0.55), h)).convert("L")
    crop = crop.resize((crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS)

    avg_luma = sum(crop.get_flattened_data()) / max(1, crop.width * crop.height)
    if avg_luma < 128:
        crop = ImageOps.invert(crop)

    crop = ImageEnhance.Contrast(crop).enhance(2.5)
    crop = crop.point(lambda p: 0 if p < 210 else 255)

    try:
        text = pytesseract.image_to_string(crop, lang="ukr+eng", config="--psm 6")
    except Exception:
        text = pytesseract.image_to_string(crop, lang="eng", config="--psm 6")

    m = re.search(r'(\d{1,2})[.,](\d{1,2})\s*(?:[оoОO0в])?\s*(\d{1,2})[:.;](\d{2})', text)
    if not m:
        return None

    day, month, hour, minute = map(int, m.groups())
    if not (1 <= day <= 31 and 1 <= month <= 12 and 0 <= hour <= 23 and 0 <= minute <= 59):
        return None

    year = today_dt.year
    if month == 1 and today_dt.month == 12:
        year += 1
    elif month == 12 and today_dt.month == 1:
        year -= 1

    try:
        return datetime(year, month, day, hour, minute, tzinfo=TZ_KYIV)
    except ValueError:
        return None


def parse_chart_image(img_bytes: bytes, today_dt: datetime) -> tuple[dict[str, str] | None, datetime | None]:
    """
    Повертає (slots_dict, updated_dt).
    Якщо графіка немає (сіра заглушка) або відсутня дата оновлення — повертає (None, None).
    """
    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    w, h = img.size

    y_sample = find_chart_row(img)
    if not has_schedule_bar(img, y_sample):
        return None, None

    updated_dt = extract_site_updated_at(img, today_dt)
    if updated_dt is None:
        return None, None

    x_start, x_end = find_bar_bounds(img, y_sample)
    grid_w = max(1, x_end - x_start)
    cell_w = grid_w / 24.0

    hours: dict[str, str] = {}
    for hour_idx in range(24):
        cx1 = int(x_start + (hour_idx + 0.25) * cell_w)
        cx2 = int(x_start + (hour_idx + 0.75) * cell_w)

        def sample_zone(cx: int) -> str:
            votes = {"yes": 0, "no": 0}
            for dx in (-3, -1, 0, 1, 3):
                for dy in (-6, -3, 0, 3, 6):
                    px = max(0, min(w - 1, cx + dx))
                    py = max(0, min(h - 1, y_sample + dy))
                    r, g, b = img.getpixel((px, py))
                    if is_yellow(r, g, b):
                        votes["yes"] += 1
                    elif is_outage_blue(r, g, b):
                        votes["no"] += 1
            if votes["yes"] == 0 and votes["no"] == 0:
                return "yes"
            return "yes" if votes["yes"] >= votes["no"] else "no"

        first_half = sample_zone(cx1)
        second_half = sample_zone(cx2)

        if first_half == "no" and second_half == "yes":
            status = "first"
        elif first_half == "yes" and second_half == "no":
            status = "second"
        elif first_half == "no" and second_half == "no":
            status = "no"
        else:
            status = "yes"

        hours[str(hour_idx + 1)] = status

    return hours, updated_dt


async def wait_for_chart_update(page, prev_src: str | None, timeout_ms: int = 10000) -> None:
    try:
        await page.wait_for_function(
            """(prev) => {
                const el = document.querySelector('#chart');
                return el && el.src && el.src !== prev && el.complete && el.naturalWidth > 0;
            }""",
            arg=prev_src or "",
            timeout=timeout_ms,
        )
    except Exception:
        await page.wait_for_timeout(1500)


async def fetch_site_source(today_dt: datetime, tomorrow_dt: datetime) -> dict[str, dict]:
    if not SITE_URL:
        log("⚠️ [SITE] Vinn_Data_Site не задано — пропускаю джерело сайту")
        return {}

    result: dict[str, dict] = {}
    today_ts = str(int(today_dt.timestamp()))
    tomorrow_ts = str(int(tomorrow_dt.timestamp()))

    log("🌐 [SITE] Відкриваю джерело графіків...")
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(
                viewport={"width": 1280, "height": 800},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
                locale="uk-UA",
                timezone_id="Europe/Kyiv",
            )
            page = await context.new_page()
            await page.goto(SITE_URL, wait_until="networkidle", timeout=60000)

            await page.wait_for_selector("#area", timeout=30000)
            prev_src = await page.locator("#chart").get_attribute("src")
            await page.select_option("#area", value=AREA)
            await wait_for_chart_update(page, prev_src)

            for offset, day in enumerate(DAYS):
                ts_key = today_ts if offset == 0 else tomorrow_ts
                prev_src = await page.locator("#chart").get_attribute("src")
                await page.locator(f'button[data-day="{day}"]').click()
                await wait_for_chart_update(page, prev_src, timeout_ms=5000)

                day_data: dict[str, dict[str, str]] = {}
                day_updated_dt: datetime | None = None
                missing_date = False

                for q in QUEUE_KEYS:
                    prev_src = await page.locator("#chart").get_attribute("src")
                    await page.select_option("#queue", value=q)
                    await wait_for_chart_update(page, prev_src)

                    img_bytes = await page.locator("#chart").screenshot(type="png")
                    slots, upd_dt = parse_chart_image(img_bytes, today_dt)
                    no_hours = [k for k, v in slots.items() if v != "yes"] if slots else []
                    log(f"  [SITE] {day} | GPV{q}: upd={upd_dt} | outages={no_hours}")

                    if slots is None or upd_dt is None:
                        log(f"  [SITE] {day} | GPV{q}: графік або дата оновлення відсутні")
                        missing_date = True
                        break

                    day_data[QUEUE_TO_GPV[q]] = slots
                    if day_updated_dt is None or upd_dt > day_updated_dt:
                        day_updated_dt = upd_dt

                if not missing_date and day_updated_dt is not None and len(day_data) == len(QUEUE_KEYS):
                    result[ts_key] = {
                        "updated_at": int(day_updated_dt.timestamp()),
                        "updated_str": day_updated_dt.strftime("%d.%m.%Y %H:%M"),
                        "data": day_data,
                    }
                    log(f"  ✅ [SITE] {day} ({ts_key}): оновлено {day_updated_dt.strftime('%d.%m.%Y %H:%M')}")
                else:
                    log(f"  ℹ️ [SITE] {day} ({ts_key}): дані неповні або відсутні — ігнорую")

            await browser.close()
    except Exception as e:
        log(f"❌ [SITE] Помилка парсингу сайту: {e}")

    return result


# ==============================================================================
# ДЖЕРЕЛО 2: TELEGRAM WEB (ТОЧКОВІ ПРАВКИ ПОВЕРХ БАЗОВОГО ГРАФІКА)
# ==============================================================================

def parse_time_range(text: str):
    m = re.search(r'(\d{1,2}):(\d{2})\s*[––\-–]\s*(\d{1,2}):(\d{2})', text)
    if not m:
        return None
    return tuple(map(int, m.groups()))


def parse_single_time(text: str):
    m = re.search(r'(\d{1,2}):(\d{2})', text)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def to_minutes(h: int, m: int) -> int:
    return h * 60 + m


def extract_date_str(text: str, today_dt: datetime) -> str | None:
    m = re.search(r'(\d{2}\.\d{2}\.\d{4})', text)
    if m:
        return m.group(1)

    text_low = text.lower()
    m_ua = re.search(r'\b(\d{1,2})\s+(' + '|'.join(UA_MONTHS.keys()) + r')\b', text_low)
    if m_ua:
        day = int(m_ua.group(1))
        month = UA_MONTHS[m_ua.group(2)]
        year = today_dt.year
        if month == 1 and today_dt.month == 12:
            year += 1
        elif month == 12 and today_dt.month == 1:
            year -= 1
        return f"{day:02d}.{month:02d}.{year}"

    if "на завтра" in text_low:
        return (today_dt + timedelta(days=1)).strftime("%d.%m.%Y")
    if "на сьогодні" in text_low:
        return today_dt.strftime("%d.%m.%Y")

    return None


def extract_tg_updated_dt(text: str, fallback_dt: datetime | None, target_date_str: str) -> datetime | None:
    """
    Витягує час із рядка виду: "Станом на 08:51 за київським часом".
    Дату бере з fallback_dt (атрибут datetime поста в Telegram) або з target_date_str.
    """
    m = re.search(r'станом\s+на\s+(\d{1,2}):(\d{2})', text.lower())
    if not m:
        return fallback_dt

    hour, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return fallback_dt

    base_date = fallback_dt.date() if fallback_dt is not None else datetime.strptime(target_date_str, "%d.%m.%Y").date()
    return datetime(base_date.year, base_date.month, base_date.day, hour, minute, tzinfo=TZ_KYIV)


def apply_interval(slots: dict[str, str], time_range, value: str = "no") -> None:
    sh, sm, eh, em = time_range
    start_slot = 1 if sh == 0 else sh + 1
    end_h = eh + 1 if em >= 30 else eh
    end_slot = 1 if end_h == 0 else end_h + 1

    for slot in range(start_slot, end_slot):
        if 1 <= slot <= 24:
            slots[str(slot)] = value

    # Не перетираємо 'yes' та 'maybe' на 'first'/'second'
    if value == "no":
        if sm != 0 and 1 <= start_slot <= 24:
            slots[str(start_slot)] = "second" if sm >= 30 else "first"
        if em != 0:
            last_slot = 1 if (end_h - 1) == 0 else end_h
            if 1 <= last_slot <= 24 and not (eh == 23 and em == 59):
                slots[str(last_slot)] = "first" if em <= 30 else "second"


def extract_queues(line: str) -> list[str]:
    head = line.split("·")[0]
    return [q for q in re.findall(r'\b([1-6]\.[12])\b', head) if q in QUEUE_KEYS]


def parse_post_text(text: str, today_dt: datetime):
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

        # 1. Випадок: "за графіком відключень не заплановано" (без часу -> весь день "yes")
        if "не заплановано" in body_low and not parse_time_range(body_low):
            actions.append((queues, [], (0, 0, 23, 59), "yes"))
            continue

        main_part = body_low.split("(")[0]
        new_range = parse_time_range(main_part)
        if not new_range:
            continue

        clear_ranges = []
        m_old_full = re.search(r'раніше\s+(\d{1,2}:\d{2}\s*[––\-–]\s*\d{1,2}:\d{2})', body_low)
        if m_old_full:
            r_old = parse_time_range(m_old_full.group(1))
            if r_old:
                clear_ranges.append(r_old)
        else:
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

        # 2. Визначення статусу: скасування -> yes, можливе -> maybe, інакше -> no
        if "скасувал" in body_low:
            val = "yes"
        elif "можливе відключення" in body_low or "можливі відключення" in body_low:
            val = "maybe"
        else:
            val = "no"

        actions.append((queues, clear_ranges, new_range, val))

    return date_str, actions


def fetch_tg_posts(url: str) -> list[tuple[str, str, datetime | None]]:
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

        post_dt = None
        time_el = wrap.select_one("time[datetime]")
        if time_el and time_el.get("datetime"):
            try:
                post_dt = datetime.fromisoformat(time_el["datetime"].replace("Z", "+00:00")).astimezone(TZ_KYIV)
            except Exception:
                post_dt = None

        for br in text_el.find_all("br"):
            br.replace_with("\n")

        raw = text_el.get_text(" ")
        lines = [re.sub(r'[ \t]+', ' ', ln).strip() for ln in raw.splitlines()]
        text = "\n".join(ln for ln in lines if ln)
        posts.append((f"#{idx}", text, post_dt))

    return posts


def fetch_tg_source(today_dt: datetime, tomorrow_dt: datetime, base_by_ts: dict[str, dict]) -> dict[str, dict]:
    """
    Парсить пости Telegram. Якщо для дати є базовий графік із SITE (у base_by_ts),
    накладає правки з Telegram поверх нього (лише ті пости, які не старіші за SITE).
    """
    if not TG_URL:
        log("⚠️ [TG] SOURCE_TG_URL не задано — пропускаю Telegram")
        return {}

    result: dict[str, dict] = {}
    today_str = today_dt.strftime("%d.%m.%Y")
    tomorrow_str = tomorrow_dt.strftime("%d.%m.%Y")
    date_to_ts = {
        today_str: str(int(today_dt.timestamp())),
        tomorrow_str: str(int(tomorrow_dt.timestamp())),
    }

    by_date = {}
    for d_str, ts_key in date_to_ts.items():
        if ts_key in base_by_ts and base_by_ts[ts_key].get("data"):
            by_date[d_str] = copy.deepcopy(base_by_ts[ts_key]["data"])
        else:
            by_date[d_str] = {QUEUE_TO_GPV[q]: empty_day() for q in QUEUE_KEYS}

    latest_dt: dict[str, datetime | None] = {today_str: None, tomorrow_str: None}
    applied: dict[str, int] = {today_str: 0, tomorrow_str: 0}

    log("📥 [TG] Отримую записи...")
    try:
        posts = fetch_tg_posts(TG_URL)
        log(f"  [TG] Завантажено записів: {len(posts)}")

        for tag, text, post_dt in posts:
            clean_text = text.replace("\xa0", " ").replace("\u200b", "")
            date_str, actions = parse_post_text(clean_text, today_dt)
            if not date_str or not actions or date_str not in by_date:
                continue

            ts_key = date_to_ts[date_str]
            upd_dt = extract_tg_updated_dt(clean_text, post_dt, date_str)
            site_ts = base_by_ts.get(ts_key, {}).get("updated_at", 0)

            # Якщо маємо базовий графік із сайту і пост у TG старіший — не накладаємо його
            if site_ts and upd_dt is not None and int(upd_dt.timestamp()) < site_ts:
                log(
                    f"  [TG] Пропущено {tag} ({date_str}): "
                    f"tg={upd_dt.strftime('%H:%M')} < site={datetime.fromtimestamp(site_ts, TZ_KYIV).strftime('%H:%M')}"
                )
                continue

            for queues, clear_ranges, new_range, val in actions:
                for q in queues:
                    gpv_key = QUEUE_TO_GPV[q]
                    for cr in clear_ranges:
                        apply_interval(by_date[date_str][gpv_key], cr, "yes")
                    apply_interval(by_date[date_str][gpv_key], new_range, val)

            applied[date_str] += 1
            if upd_dt is not None:
                if latest_dt[date_str] is None or upd_dt > latest_dt[date_str]:
                    latest_dt[date_str] = upd_dt

        for d_str, ts_key in date_to_ts.items():
            if applied[d_str] > 0 and latest_dt[d_str] is not None:
                dt_obj = latest_dt[d_str]
                result[ts_key] = {
                    "updated_at": int(dt_obj.timestamp()),
                    "updated_str": dt_obj.strftime("%d.%m.%Y %H:%M"),
                    "data": by_date[d_str],
                }
                log(f"  ✅ [TG] {d_str} ({ts_key}): {applied[d_str]} постів, оновлено {dt_obj.strftime('%d.%m.%Y %H:%M')}")
            else:
                log(f"  ℹ️ [TG] {d_str} ({ts_key}): актуальних постів немає")
    except Exception as e:
        log(f"❌ [TG] Помилка парсингу Telegram: {e}")

    return result


# ==============================================================================
# ОБ'ЄДНАННЯ ТА ВИБІР СВІЖІШОГО ДЖЕРЕЛА
# ==============================================================================

async def main() -> None:
    log("🔌 GPV ВОЕ ВІННИЦЯ — Dual-Source Sync")
    now_kyiv = datetime.now(TZ_KYIV)
    today_dt = day_start_dt(0)
    tomorrow_dt = day_start_dt(1)
    today_ts = str(int(today_dt.timestamp()))
    tomorrow_ts = str(int(tomorrow_dt.timestamp()))

    cache = load_cache()
    prev_out = load_previous_data()

    site_fresh = await fetch_site_source(today_dt, tomorrow_dt)
    for ts_key, entry in site_fresh.items():
        old = cache["site"].get(ts_key)
        if not old or entry["updated_at"] >= old.get("updated_at", 0):
            cache["site"][ts_key] = entry

    # Накладаємо свіжі правки Telegram поверх базового графіка SITE
    tg_fresh = fetch_tg_source(today_dt, tomorrow_dt, cache["site"])
    for ts_key, entry in tg_fresh.items():
        old = cache["tg"].get(ts_key)
        if not old or entry["updated_at"] >= old.get("updated_at", 0):
            cache["tg"][ts_key] = entry

    keep_keys = {today_ts, tomorrow_ts}
    cache["site"] = {k: v for k, v in cache["site"].items() if k in keep_keys}
    cache["tg"] = {k: v for k, v in cache["tg"].items() if k in keep_keys}
    save_cache(cache)

    final_data: dict[str, dict[str, dict[str, str]]] = {}
    best_updated_ts = 0
    best_updated_str = now_kyiv.strftime("%d.%m.%Y %H:%M")

    for ts_key, label in ((today_ts, "СЬОГОДНІ"), (tomorrow_ts, "ЗАВТРА")):
        cand_site = cache["site"].get(ts_key)
        cand_tg = cache["tg"].get(ts_key)

        winner_name = None
        winner = None

        if cand_site and cand_tg:
            if cand_tg["updated_at"] > cand_site["updated_at"]:
                winner_name, winner = "SITE+TG", cand_tg
            else:
                winner_name, winner = "SITE", cand_site
        elif cand_site:
            winner_name, winner = "SITE", cand_site
        elif cand_tg:
            winner_name, winner = "TG", cand_tg

        if winner is not None:
            final_data[ts_key] = winner["data"]
            if winner["updated_at"] >= best_updated_ts:
                best_updated_ts = winner["updated_at"]
                best_updated_str = winner["updated_str"]
            log(f"🏆 [{label}] обрано {winner_name} (оновлено {winner['updated_str']})")
        elif ts_key == today_ts:
            if today_ts in prev_out:
                final_data[today_ts] = prev_out[today_ts]
                log(f"⚠️ [{label}] джерел немає — залишаю попередні дані")
            else:
                final_data[today_ts] = {QUEUE_TO_GPV[q]: empty_day() for q in QUEUE_KEYS}
                log(f"⚠️ [{label}] джерел немає — записую порожній день ('yes')")

    now_utc = datetime.now(timezone.utc)
    output = {
        "regionId": AREA,
        "lastUpdated": now_utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now_utc.microsecond // 1000:03d}Z",
        "fact": {
            "data": final_data,
            "update": best_updated_str,
            "today": int(today_ts),
        },
        "preset": {
            "time_zone": PRESET_TIME_ZONE,
            "time_type": PRESET_TIME_TYPE,
        },
    }

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")

    for q in QUEUE_KEYS:
        gpv_key = QUEUE_TO_GPV[q]
        st = "є відкл." if has_outages(final_data[today_ts][gpv_key]) else "світло"
        log(f"  Черга {q:3s}: {st}")

    log(f"✅ SAVED: {OUT_FILE} (update={best_updated_str})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Dual-source parser for Vinnytsiaoblenerho")
    parser.parse_args()
    asyncio.run(main())
