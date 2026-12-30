import json
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import requests

BASE_URL = "https://off.energy.mk.ua/api"
OUTPUT_FILE = "data/Mykolaivoblenerho.json"
REGION_ID = "mykolaiv"
KYIV_TZ = ZoneInfo("Europe/Kyiv")

GROUPS = [
    "1.1", "1.2",
    "2.1", "2.2",
    "3.1", "3.2",
    "4.1", "4.2",
    "5.1", "5.2",
    "6.1", "6.2",
]

OFF_TYPES = {"OFF", "SURE_OFF", "PROBABLY_OFF"}

PRESET = {
    "time_zone": {
        str(i): [
            f"{i-1:02d}-{i:02d}",
            f"{i-1:02d}:00",
            f"{i:02d}:00",
        ]
        for i in range(1, 25)
    },
    "time_type": {
        "yes": "Світло є",
        "maybe": "Можливе відключення",
        "no": "Світла немає",
        "first": "Світла не буде перші 30 хв.",
        "second": "Світла не буде другі 30 хв",
    },
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://off.energy.mk.ua/",
}


def fetch_json(session: requests.Session, path: str):
    url = f"{BASE_URL}{path}"
    resp = session.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.json()


def load_queue_map(session: requests.Session) -> dict[int, str]:
    """Отримує мапу queue_id -> '1.1'..'6.2' з /api/outage-queue/by-type/{1,2,3}."""
    queue_map: dict[int, str] = {}
    for q_type in (1, 2, 3):
        try:
            items = fetch_json(session, f"/outage-queue/by-type/{q_type}")
        except Exception as e:
            print(f"[WARN] Не вдалося завантажити by-type/{q_type}: {e}")
            continue

        for item in items:
            if item.get("deleted", 0) != 0:
                continue
            name = str(item.get("name", "")).strip()
            qid = item.get("id")
            if qid is not None and name in GROUPS:
                queue_map[int(qid)] = name

    return queue_map


def load_time_series_map(session: requests.Session) -> dict[int, tuple[int, bool]]:
    """
    Отримує мапу time_series_id -> (hour_1_24, is_second_half).
    Наприклад: id=1 (00:00:00) -> (1, False), id=2 (00:30:00) -> (1, True).
    """
    ts_items = fetch_json(session, "/schedule/time-series")
    ts_map: dict[int, tuple[int, bool]] = {}

    for item in ts_items:
        ts_id = int(item["id"])
        start_str = str(item["start"]).strip()  # "HH:MM:SS"
        parts = start_str.split(":")
        hour = int(parts[0])
        minute = int(parts[1])
        ts_map[ts_id] = (hour + 1, minute == 30)

    return ts_map


def parse_iso_to_kyiv_midnight_unix(iso_str: str) -> int:
    """Перетворює '2026-12-13T22:00:00.000000Z' у Unix timestamp початку доби за Києвом."""
    dt_utc = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    dt_kyiv = dt_utc.astimezone(KYIV_TZ)
    midnight_kyiv = dt_kyiv.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(midnight_kyiv.timestamp())


def build_day_schedule(
    series: list[dict],
    queue_map: dict[int, str],
    ts_map: dict[int, tuple[int, bool]],
) -> dict[str, dict[str, str]]:
    """Формує словник GPV1.1..GPV6.2 зі статусами 'yes' / 'no' / 'first' / 'second'."""
    # Зберігаємо півгодинні стани: off_slots[(group_name, hour_1_24, is_second_half)] = True
    off_slots: set[tuple[str, int, bool]] = set()

    for entry in series:
        entry_type = str(entry.get("type", "")).strip().upper()
        if entry_type not in OFF_TYPES:
            continue

        q_id = int(entry.get("outage_queue_id", -1))
        ts_id = int(entry.get("time_series_id", -1))

        group_name = queue_map.get(q_id)
        slot_info = ts_map.get(ts_id)
        if not group_name or not slot_info:
            continue

        hour_1_24, is_second_half = slot_info
        off_slots.add((group_name, hour_1_24, is_second_half))

    result: dict[str, dict[str, str]] = {}
    for g in GROUPS:
        gpv_key = f"GPV{g}"
        result[gpv_key] = {}
        for hour in range(1, 25):
            off_first = (g, hour, False) in off_slots
            off_second = (g, hour, True) in off_slots

            if not off_first and not off_second:
                status = "yes"
            elif off_first and off_second:
                status = "no"
            elif off_first and not off_second:
                status = "first"
            else:
                status = "second"

            result[gpv_key][str(hour)] = status

    return result


def main():
    now_utc = datetime.now(timezone.utc)
    now_kyiv = now_utc.astimezone(KYIV_TZ)
    today_midnight_kyiv = now_kyiv.replace(hour=0, minute=0, second=0, microsecond=0)
    today_unix = int(today_midnight_kyiv.timestamp())

    with requests.Session() as session:
        queue_map = load_queue_map(session)
        if not queue_map:
            raise RuntimeError("Не вдалося отримати довідник черг (/api/outage-queue/by-type)")

        ts_map = load_time_series_map(session)
        if not ts_map:
            raise RuntimeError("Не вдалося отримати сітку часу (/api/schedule/time-series)")

        active_schedules = fetch_json(session, "/v2/schedule/active")

    parsed_days: dict[str, dict] = {}
    for sched in (active_schedules or []):
        from_iso = sched.get("from")
        if not from_iso:
            continue

        day_unix = parse_iso_to_kyiv_midnight_unix(from_iso)
        if day_unix < today_unix:
            continue

        series = sched.get("series") or []
        day_schedule = build_day_schedule(series, queue_map, ts_map)
        parsed_days[str(day_unix)] = day_schedule
        date_label = datetime.fromtimestamp(day_unix, tz=KYIV_TZ).strftime("%d.%m.%Y")
        print(f"[INFO] Спарсено графік на {date_label} (ts={day_unix}), записів відключень: {len(series)}")

    if not parsed_days:
        print(
            "[WARN] У /api/v2/schedule/active немає актуальних графіків. "
            "Записуємо 'yes' (Світло є) на поточну добу для всіх черг."
        )
        parsed_days[str(today_unix)] = build_day_schedule([], queue_map, ts_map)

    sorted_days = {ts: parsed_days[ts] for ts in sorted(parsed_days.keys(), key=int)}

    output_payload = {
        "regionId": REGION_ID,
        "lastUpdated": now_utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now_utc.microsecond // 1000:03d}Z",
        "fact": {
            "data": sorted_days,
            "update": now_kyiv.strftime("%d.%m.%Y %H:%M"),
            "today": today_unix,
        },
        "preset": PRESET,
    }

    os.makedirs(os.path.dirname(OUTPUT_FILE), exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output_payload, f, ensure_ascii=False, indent=2)

    print(f"[OK] Збережено {OUTPUT_FILE}. Днів у fact.data: {list(sorted_days.keys())}")


if __name__ == "__main__":
    main()
