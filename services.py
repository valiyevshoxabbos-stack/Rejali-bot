"""AltronBek 3.5: biznes mantiq (Telegramga bog'liq emas, shuning uchun sinash oson)."""

import asyncio
import calendar
import inspect
import math
import os
import re
from datetime import date, datetime, timedelta

import requests

import app
import db
import qazo
import schedule_data as sd
import scoring

METHOD = os.environ.get("PRAYER_METHOD", "2")
WEEKDAY_NAMES = ["Dushanba", "Seshanba", "Chorshanba", "Payshanba", "Juma", "Shanba", "Yakshanba"]
WEEKDAY_LOOKUP = {n.lower(): i for i, n in enumerate(WEEKDAY_NAMES)}
MODE_ICON = {"required": "✅", "optional": "💡", "off": "🔕"}
MODE_NAME = {"required": "majburiy", "optional": "ixtiyoriy", "off": "o'chirilgan"}

# O'zbekistonning asosiy shahar/tumanlari (oflayn/zaxira geokoding va eng yaqin manzil uchun):
# key -> (display_name, api_city_name, lat, lon, default_elevation)
UZ_KNOWN_CITIES: dict[str, tuple[str, str, float, float, int]] = {
    "chirchiq": ("Chirchiq", "Chirchiq", 41.4689, 69.5822, 582),
    "toshkent": ("Toshkent", "Tashkent", 41.2995, 69.2401, 455),
    "tashkent": ("Tashkent", "Tashkent", 41.2995, 69.2401, 455),
    "to'rtko'l": ("To'rtko'l", "Turtkul", 41.5522, 61.0033, 94),
    "turtkul": ("To'rtko'l", "Turtkul", 41.5522, 61.0033, 94),
    "tortkol": ("To'rtko'l", "Turtkul", 41.5522, 61.0033, 94),
    "samarqand": ("Samarqand", "Samarkand", 39.6542, 66.9597, 705),
    "samarkand": ("Samarqand", "Samarkand", 39.6542, 66.9597, 705),
    "buxoro": ("Buxoro", "Bukhara", 39.7747, 64.4286, 225),
    "bukhara": ("Buxoro", "Bukhara", 39.7747, 64.4286, 225),
    "nukus": ("Nukus", "Nukus", 42.4619, 59.6166, 76),
    "urganch": ("Urganch", "Urgench", 41.5500, 60.6333, 101),
    "urgench": ("Urganch", "Urgench", 41.5500, 60.6333, 101),
    "xiva": ("Xiva", "Khiva", 41.3783, 60.3639, 98),
    "khiva": ("Xiva", "Khiva", 41.3783, 60.3639, 98),
    "beruniy": ("Beruniy", "Beruniy", 41.6911, 60.7525, 92),
    "ellikqal'a": ("Ellikqal'a", "Buston", 41.8458, 60.9589, 96),
    "namangan": ("Namangan", "Namangan", 40.9983, 71.6726, 476),
    "andijon": ("Andijon", "Andijan", 40.7821, 72.3442, 490),
    "andijan": ("Andijon", "Andijan", 40.7821, 72.3442, 490),
    "farg'ona": ("Farg'ona", "Fergana", 40.3842, 71.7843, 580),
    "fergana": ("Farg'ona", "Fergana", 40.3842, 71.7843, 580),
    "qo'qon": ("Qo'qon", "Kokand", 40.5286, 70.9425, 409),
    "kokand": ("Qo'qon", "Kokand", 40.5286, 70.9425, 409),
    "qarshi": ("Qarshi", "Karshi", 38.8606, 65.7891, 374),
    "karshi": ("Qarshi", "Karshi", 38.8606, 65.7891, 374),
    "termiz": ("Termiz", "Termez", 37.2242, 67.2783, 302),
    "termez": ("Termiz", "Termez", 37.2242, 67.2783, 302),
    "jizzax": ("Jizzax", "Jizzakh", 40.1158, 67.8422, 378),
    "jizzakh": ("Jizzax", "Jizzakh", 40.1158, 67.8422, 378),
    "navoiy": ("Navoiy", "Navoi", 40.0844, 65.3792, 382),
    "navoi": ("Navoiy", "Navoi", 40.0844, 65.3792, 382),
    "guliston": ("Guliston", "Gulistan", 40.4897, 68.7842, 271),
    "gulistan": ("Guliston", "Gulistan", 40.4897, 68.7842, 271),
    "olmaliq": ("Olmaliq", "Almalyk", 40.8447, 69.5983, 620),
    "angren": ("Angren", "Angren", 41.0167, 70.1436, 961),
    "marg'ilon": ("Marg'ilon", "Margilan", 40.4711, 71.7247, 487),
}


def _norm_city_key(name: str | None) -> str:
    if not name:
        return ""
    s = re.sub(r"[ʻ’`‘ʼ']", "'", str(name).strip().lower())
    return re.sub(r"\s+", " ", s)


def _api_city_alias(city_name: str) -> str:
    info = UZ_KNOWN_CITIES.get(_norm_city_key(city_name))
    if info:
        return info[1]
    return re.sub(r"[ʻ’`‘ʼ']", "", city_name.strip())


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    )
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def find_nearest_known_city(lat: float, lon: float, max_km: float = 250.0) -> tuple[str, str, float, float, int] | None:
    best = None
    best_dist = max_km
    seen_display: set[str] = set()
    for info in UZ_KNOWN_CITIES.values():
        if info[0] in seen_display:
            continue
        seen_display.add(info[0])
        dist = _haversine_km(lat, lon, info[2], info[3])
        if dist <= best_dist:
            best_dist = dist
            best = info
    return best


class APIRequestError(RuntimeError):
    """Tashqi API (Namoz / Ob-havo) uchun aniq URL, HTTP status va qisqa xato matnli xatolik."""

    def __init__(
        self,
        message: str,
        *,
        url: str = "",
        status_code: int | None = None,
        response_snippet: str = "",
        city: str = "",
        lat: float | None = None,
        lon: float | None = None,
    ):
        super().__init__(message)
        self.url = url
        self.status_code = status_code
        self.response_snippet = response_snippet
        self.city = city
        self.lat = lat
        self.lon = lon


def _extract_http_error_details(exc: Exception, fallback_url: str = "") -> tuple[str, int | None, str]:
    if isinstance(exc, APIRequestError):
        return exc.url or fallback_url, exc.status_code, exc.response_snippet or str(exc)
    resp = getattr(exc, "response", None)
    status_code = getattr(resp, "status_code", None) if resp is not None else None
    url = getattr(resp, "url", None) or getattr(getattr(exc, "request", None), "url", None) or fallback_url
    snippet = ""
    if resp is not None:
        try:
            snippet = (resp.text or "").strip().replace("\n", " ")[:180]
        except Exception:
            snippet = ""
    if not snippet:
        snippet = str(exc)[:180]
    return str(url), status_code, snippet


def parse_hhmm(s: str):
    h, m = s.split(":")
    return int(h), int(m)


def days_in_month(year: int, month: int) -> int:
    """Oy ichidagi kunlar soni (28, 29, 30 yoki 31 — kabisa yili hisobga olingan)."""
    return calendar.monthrange(year, month)[1]


def clamp_day(year: int, month: int, day: int) -> date:
    """28, 29, 30, 31 kunlik oylarda sanani oyning oxirgi kuniga xavfsiz moslaydi."""
    safe_day = min(max(1, int(day)), days_in_month(year, month))
    return date(year, month, safe_day)


def add_months(d: date, months: int) -> date:
    """Berilgan sanaga `months` oyni xavfsiz qo'shadi (31-yanvar + 1 oy -> 28/29-fevral)."""
    try:
        from dateutil.relativedelta import relativedelta  # ixtiyoriy
        return d + relativedelta(months=months)
    except ImportError:
        total_m = (d.year * 12 + (d.month - 1)) + int(months)
        ny, nm0 = divmod(total_m, 12)
        return clamp_day(ny, nm0 + 1, d.day)


def next_monthly_due_date(ref_today: date, due_day: int, skip_this_month: bool = False) -> date:
    """
    Har oyning `due_day` (1..31) kuniga to'g'ri keladigan keyingi sanani hisoblaydi.
    `skip_this_month=True` bo'lsa (shu oy allaqachon to'langan bo'lsa), keyingi oyni qaytaradi.
    """
    if not skip_this_month:
        cand = clamp_day(ref_today.year, ref_today.month, due_day)
        if cand >= ref_today:
            return cand
    nxt_first = add_months(date(ref_today.year, ref_today.month, 1), 1)
    return clamp_day(nxt_first.year, nxt_first.month, due_day)


# ------------------------------------------------------------------ Yagona Shahar / Lokatsiya (Single Source of Truth)

def _parse_float(val: str | None) -> float | None:
    if val is None or str(val).strip() == "":
        return None
    try:
        return float(str(val).strip())
    except ValueError:
        return None


def get_location_config() -> dict:
    """
    Yagona manba: SQLite `system_configs` jadvalidan shahar nomi va koordinatalarni qaytaradi.
    Railway env o'zgaruvchilari faqat baza birinchi marta bo'sh bo'lganda seed qilinadi.
    """
    city_name = db.get_system_config("city_name")
    if city_name is None or not city_name.strip():
        db.seed_location_config()
        city_name = db.get_system_config("city_name") or "Chirchiq"

    lat = _parse_float(db.get_system_config("lat"))
    lon = _parse_float(db.get_system_config("lon"))
    elev_s = db.get_system_config("elevation")
    elev = int(elev_s) if (elev_s and elev_s.lstrip("-").isdigit()) else None

    if elev is None and lat is not None and lon is not None:
        c_lat, c_lon, default_elev = CHIRCHIQ_COORDS
        if abs(lat - c_lat) < 0.08 and abs(lon - c_lon) < 0.08:
            elev = default_elev

    return {
        "city_name": city_name.strip(),
        "lat": lat,
        "lon": lon,
        "elevation": elev,
    }


def get_city() -> str:
    return get_location_config()["city_name"]


def clear_location_caches() -> int:
    """Instant Reset: namoz va ob-havo uchun ham xotira, ham SQLite `api_cache` ni darhol tozalaydi."""
    _prayer_cache.clear()
    _fail_until.clear()
    _weather_cache.clear()
    _weather_fail_until.clear()
    return db.clear_api_cache_prefix(("prayers_", "weather_"))


def set_location_config(
    city_name: str,
    lat: float | None = None,
    lon: float | None = None,
    elevation: int | None = None,
    *,
    clear_coords_if_none: bool = False,
) -> dict:
    """
    Shahar va koordinatalarni YAGONA joyda (`system_configs`) yangilaydi,
    eski `settings` nusxalarini o'chiradi va namoz/ob-havo keshini darhol tozalaydi.
    """
    clean_city = (city_name or "").strip() or "Chirchiq"
    db.set_system_config("city_name", clean_city)

    if lat is not None and lon is not None:
        db.set_system_config("lat", f"{float(lat):.4f}")
        db.set_system_config("lon", f"{float(lon):.4f}")
    elif clear_coords_if_none:
        db.del_system_config("lat")
        db.del_system_config("lon")

    if elevation is not None:
        db.set_system_config("elevation", str(int(elevation)))

    # Eski `settings` dagi dublikatlarni tozalash (Single Source of Truth)
    for legacy_key in ("city", "lat", "lon"):
        db.del_setting(legacy_key)

    clear_location_caches()
    return get_location_config()


def reverse_geocode_raw(lat: float, lon: float, timeout: int = 5) -> str | None:
    """GPS koordinatalardan shahar/tuman nomini aniqlash (OpenStreetMap Nominatim)."""
    resp = requests.get(
        "https://nominatim.openstreetmap.org/reverse",
        params={"format": "json", "lat": f"{lat:.5f}", "lon": f"{lon:.5f}", "zoom": 10, "accept-language": "uz,en"},
        headers={"User-Agent": f"AltronBekBot/{app.VERSION}"},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json() or {}
    addr = data.get("address") or {}
    for field in ("city", "town", "village", "municipality", "county", "state_district", "state"):
        val = (addr.get(field) or "").strip()
        if val:
            return val
    disp = (data.get("display_name") or "").split(",")[0].strip()
    return disp or None


def reverse_geocode(lat: float, lon: float, timeout: int = 5) -> str:
    """Reverse-geocoding: avval API, xato bo'lsa eng yaqin ma'lum shahar, aks holda koordinata matni."""
    try:
        detected = reverse_geocode_raw(lat, lon, timeout=timeout)
        if detected and str(detected).strip():
            return str(detected).strip()
    except Exception as e:
        app.log.warning(f"Reverse-geocoding xatoligi ({lat}, {lon}): {e}")
    nearest = find_nearest_known_city(lat, lon, max_km=200.0)
    if nearest:
        return nearest[0]
    return f"{lat:.4f}, {lon:.4f}"


def geocode_city_raw(city_name: str, timeout: int = 5) -> tuple[float, float] | None:
    """Shahar nomidan koordinata topish (Open-Meteo Geocoding API)."""
    resp = requests.get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": city_name, "count": 1, "language": "en", "format": "json"},
        timeout=timeout,
    )
    resp.raise_for_status()
    results = (resp.json() or {}).get("results") or []
    if results:
        r0 = results[0]
        if r0.get("latitude") is not None and r0.get("longitude") is not None:
            return float(r0["latitude"]), float(r0["longitude"])
    return None


def geocode_city(city_name: str, timeout: int = 5) -> tuple[float, float] | None:
    """Avval mahalliy O'zbekiston katalogidan, topilmasa Open-Meteo Geocoding API dan koordinata oladi."""
    known = UZ_KNOWN_CITIES.get(_norm_city_key(city_name))
    if known:
        return known[2], known[3]
    try:
        return geocode_city_raw(city_name, timeout=timeout)
    except Exception as e:
        app.log.warning(f"Geokoding xatoligi ({city_name}): {e}")
        return None


# ------------------------------------------------------------------ namoz vaqtlari

RETRY_TIMEOUTS = [5, 10, 15, 30, 90]
PROGRESS_BARS = {
    1: "[▓░░░░]",
    2: "[▓▓░░░]",
    3: "[▓▓▓░░]",
    4: "[▓▓▓▓░]",
    5: "[▓▓▓▓▓]",
}


def format_progress_text(attempt: int, total: int, wait_sec: int) -> str:
    bar = PROGRESS_BARS.get(attempt, "[▓▓░░░]")
    return f"⏳ Server bilan bog'lanilmoqda...\n{bar} {attempt}/{total}-urinish ({wait_sec} soniya kutilmoqda...)"


_prayer_cache: dict = {}
_fail_until: dict = {}
_last_prayer_error: dict | None = None
_last_weather_error: dict | None = None


def record_prayer_error(
    *,
    url: str = "",
    city: str = "",
    lat: float | None = None,
    lon: float | None = None,
    status_code: int | None = None,
    error: str = "",
):
    global _last_prayer_error
    _last_prayer_error = {
        "url": url,
        "city": city,
        "lat": lat,
        "lon": lon,
        "status_code": status_code,
        "error": str(error)[:240],
    }


def get_last_prayer_error() -> dict | None:
    return dict(_last_prayer_error) if _last_prayer_error else None


def format_last_prayer_error(fallback_exc: Exception | None = None) -> str:
    info = _last_prayer_error or {}
    loc = get_location_config()
    city = info.get("city") or loc.get("city_name") or "?"
    lat = info.get("lat") if info.get("lat") is not None else loc.get("lat")
    lon = info.get("lon") if info.get("lon") is not None else loc.get("lon")
    coords_s = f"{lat},{lon}" if (lat is not None and lon is not None) else "yo'q"
    url = info.get("url") or "https://api.aladhan.com/v1/timings"
    status = info.get("status_code")
    status_s = str(status) if status is not None else "n/a"
    err = info.get("error") or (str(fallback_exc) if fallback_exc else "noma'lum xatolik")
    return f"URL={url} | shahar={city} | koord={coords_s} | HTTP={status_s} | xato={str(err)[:220]}"


def _parse_aladhan_timings(data: dict, url: str, status_code: int, *, city: str = "", lat: float | None = None, lon: float | None = None) -> dict:
    timings = (data.get("data") or {}).get("timings") if isinstance(data, dict) else None
    if not isinstance(timings, dict) or not all(k in timings for k in ("Fajr", "Sunrise", "Dhuhr", "Asr", "Maghrib", "Isha")):
        snippet = str(data)[:180]
        raise APIRequestError(
            f"Aladhan noto'g'ri javob qaytardi (HTTP {status_code}): {snippet}",
            url=url,
            status_code=status_code,
            response_snippet=snippet,
            city=city,
            lat=lat,
            lon=lon,
        )
    return {
        "Bomdod": timings["Fajr"][:5],
        "Quyosh": timings["Sunrise"][:5],
        "Peshin": timings["Dhuhr"][:5],
        "Asr": timings["Asr"][:5],
        "Shom": timings["Maghrib"][:5],
        "Xufton": timings["Isha"][:5],
    }


def fetch_prayer_times_by_coords_raw(lat: float, lon: float, d: date, timeout: int = 10) -> dict:
    url = f"https://api.aladhan.com/v1/timings/{d.strftime('%d-%m-%Y')}"
    params = {"latitude": lat, "longitude": lon, "method": METHOD}
    try:
        resp = requests.get(url, params=params, timeout=timeout)
        if not resp.ok:
            snippet = (resp.text or "").strip().replace("\n", " ")[:180]
            raise APIRequestError(
                f"HTTP {resp.status_code}: {snippet}",
                url=str(resp.url),
                status_code=resp.status_code,
                response_snippet=snippet,
                lat=lat,
                lon=lon,
            )
        return _parse_aladhan_timings(resp.json(), str(resp.url), resp.status_code, lat=lat, lon=lon)
    except APIRequestError:
        raise
    except Exception as exc:
        err_url, status_code, snippet = _extract_http_error_details(exc, url)
        raise APIRequestError(
            f"Koordinata so'rovi xatoligi ({lat},{lon}): {snippet}",
            url=err_url,
            status_code=status_code,
            response_snippet=snippet,
            lat=lat,
            lon=lon,
        ) from exc


def fetch_prayer_times_raw(city: str, country: str, d: date, timeout: int = 10) -> dict:
    url = "https://api.aladhan.com/v1/timingsByCity"
    params = {"city": city, "country": country, "method": METHOD, "date": d.strftime("%d-%m-%Y")}
    try:
        resp = requests.get(url, params=params, timeout=timeout)
        if not resp.ok:
            snippet = (resp.text or "").strip().replace("\n", " ")[:180]
            raise APIRequestError(
                f"HTTP {resp.status_code}: {snippet}",
                url=str(resp.url),
                status_code=resp.status_code,
                response_snippet=snippet,
                city=city,
            )
        return _parse_aladhan_timings(resp.json(), str(resp.url), resp.status_code, city=city)
    except APIRequestError:
        raise
    except Exception as exc:
        err_url, status_code, snippet = _extract_http_error_details(exc, url)
        raise APIRequestError(
            f"Shahar so'rovi xatoligi ({city}): {snippet}",
            url=err_url,
            status_code=status_code,
            response_snippet=snippet,
            city=city,
        ) from exc


_DEFAULT_FETCH_PRAYER_RAW = fetch_prayer_times_raw
_DEFAULT_FETCH_PRAYER_COORDS_RAW = fetch_prayer_times_by_coords_raw


def _save_prayer_caches(res: dict, mem_key, city_cache_key: str, geo_cache_key: str | None):
    _prayer_cache[mem_key] = res
    db.set_api_cache(city_cache_key, res)
    if geo_cache_key:
        db.set_api_cache(geo_cache_key, res)
    db.set_api_cache("prayers_latest", res)


def fetch_prayer_times(
    city: str | None = None,
    country: str | None = None,
    d: date | None = None,
    timeout: int | None = None,
    on_progress=None,
    lat: float | None = None,
    lon: float | None = None,
) -> dict:
    """
    Namoz vaqtlarini Fallback Chain orqali oladi:
    1) Avval aniq `lat`/`lon` koordinatalari bilan;
    2) Xato bersa yoki topilmasa `city_name` (va ASCII aliasi) bilan;
    3) U ham topilmasa eng yaqin ma'lum manzil yoki `api_cache` dagi oxirgi muvaffaqiyatli kesh.
    """
    global _last_prayer_error
    loc = get_location_config()
    eff_city = (city or loc["city_name"]).strip()
    eff_country = (country or app.COUNTRY).strip()
    eff_date = d or app.today()

    if lat is not None and lon is not None:
        eff_lat, eff_lon = float(lat), float(lon)
    elif city is None or _norm_city_key(eff_city) == _norm_city_key(loc["city_name"]):
        eff_lat, eff_lon = loc.get("lat"), loc.get("lon")
    else:
        known = UZ_KNOWN_CITIES.get(_norm_city_key(eff_city))
        eff_lat, eff_lon = (known[2], known[3]) if known else (None, None)

    mem_key = (
        eff_city.lower(),
        eff_country.lower(),
        round(eff_lat, 4) if eff_lat is not None else None,
        round(eff_lon, 4) if eff_lon is not None else None,
        eff_date.isoformat(),
    )
    if mem_key in _prayer_cache:
        return _prayer_cache[mem_key]

    city_cache_key = f"prayers_{eff_city.lower()}_{eff_country.lower()}_{eff_date.isoformat()}"
    geo_cache_key = (
        f"prayers_geo_{round(eff_lat, 4)}_{round(eff_lon, 4)}_{eff_date.isoformat()}"
        if (eff_lat is not None and eff_lon is not None)
        else None
    )

    timeouts = [timeout] if timeout is not None else list(RETRY_TIMEOUTS)
    # Eski testlar faqat `fetch_prayer_times_raw` ni mock qilgan bo'lsa, real tarmoqqa chiqib ketmaslik uchun:
    skip_default_coords = (
        fetch_prayer_times_by_coords_raw is _DEFAULT_FETCH_PRAYER_COORDS_RAW
        and fetch_prayer_times_raw is not _DEFAULT_FETCH_PRAYER_RAW
        and lat is None
        and lon is None
    )

    last_exc: Exception | None = None
    last_url = ""
    last_status: int | None = None
    last_snippet = ""

    for attempt, t_sec in enumerate(timeouts, 1):
        if attempt > 1 and on_progress:
            try:
                if inspect.iscoroutinefunction(on_progress):
                    asyncio.create_task(on_progress(attempt, len(timeouts), t_sec))
                else:
                    on_progress(attempt, len(timeouts), t_sec)
            except Exception:
                pass

        # 1-bosqich: Aniq lat/lon koordinatalari
        if eff_lat is not None and eff_lon is not None and not skip_default_coords:
            try:
                res = fetch_prayer_times_by_coords_raw(eff_lat, eff_lon, eff_date, timeout=t_sec)
                _last_prayer_error = None
                _save_prayer_caches(res, mem_key, city_cache_key, geo_cache_key)
                return res
            except Exception as e:
                last_exc = e
                last_url, last_status, last_snippet = _extract_http_error_details(
                    e, f"https://api.aladhan.com/v1/timings/{eff_date.strftime('%d-%m-%Y')}"
                )
                app.log.warning(
                    f"Namoz API (koord {eff_lat},{eff_lon}) {attempt}/{len(timeouts)} muvaffaqiyatsiz: {last_snippet}"
                )

        # 2-bosqich: Shahar nomi (city_name + kerak bo'lsa ASCII alias)
        city_candidates = [eff_city]
        alias = _api_city_alias(eff_city)
        if alias and alias.lower() != eff_city.lower():
            city_candidates.append(alias)

        for cand_city in city_candidates:
            try:
                res = fetch_prayer_times_raw(cand_city, eff_country, eff_date, timeout=t_sec)
                _last_prayer_error = None
                _save_prayer_caches(res, mem_key, city_cache_key, geo_cache_key)
                return res
            except Exception as e:
                last_exc = e
                last_url, last_status, last_snippet = _extract_http_error_details(
                    e, "https://api.aladhan.com/v1/timingsByCity"
                )
                app.log.warning(
                    f"Namoz API (shahar={cand_city}) {attempt}/{len(timeouts)} muvaffaqiyatsiz: {last_snippet}"
                )

    # 3a-bosqich: Eng yaqin ma'lum shahar orqali so'nggi urinish (agar boshqa shahar bo'lsa)
    if eff_lat is not None and eff_lon is not None:
        nearest = find_nearest_known_city(eff_lat, eff_lon, max_km=250.0)
        if nearest and nearest[1].lower() not in {c.lower() for c in (eff_city, _api_city_alias(eff_city))}:
            try:
                res = fetch_prayer_times_raw(nearest[1], eff_country, eff_date, timeout=timeouts[0])
                _last_prayer_error = None
                res_with_meta = {**res, "nearest_fallback": nearest[0]}
                _save_prayer_caches(res_with_meta, mem_key, city_cache_key, geo_cache_key)
                return res_with_meta
            except Exception as e:
                last_exc = e
                last_url, last_status, last_snippet = _extract_http_error_details(
                    e, "https://api.aladhan.com/v1/timingsByCity"
                )

    # 3b-bosqich: Persistent SQLite `api_cache` dan oxirgi muvaffaqiyatli kesh
    cache_candidates = []
    if geo_cache_key:
        cache_candidates.append(geo_cache_key)
    cache_candidates.append(city_cache_key)
    cache_candidates.append("prayers_latest")

    cached_payload, cached_at = None, None
    for ckey in cache_candidates:
        cached_payload, cached_at = db.get_api_cache(ckey)
        if cached_payload:
            break
    if not cached_payload:
        cached_payload, cached_at = db.get_latest_api_cache("prayers_")

    if cached_payload:
        app.log.info(f"Namoz vaqtlari api_cache dan olindi ({cached_at})")
        res = {**cached_payload, "from_cache": True, "cached_at": cached_at}
        _prayer_cache[mem_key] = res
        return res

    record_prayer_error(
        url=last_url or "https://api.aladhan.com/v1/timings",
        city=eff_city,
        lat=eff_lat,
        lon=eff_lon,
        status_code=last_status,
        error=last_snippet or str(last_exc),
    )
    _fail_until[mem_key] = app.now() + timedelta(minutes=5)
    raise APIRequestError(
        format_last_prayer_error(last_exc),
        url=last_url,
        status_code=last_status,
        response_snippet=last_snippet,
        city=eff_city,
        lat=eff_lat,
        lon=eff_lon,
    )


fetch_prayer_times_with_retry = fetch_prayer_times


# ------------------------------------------------------------------ shablonlarni yuklash

def seed_standard_reminders():
    """Standart shablonlarni bazaga bir marta yuklaydi (keyin /vaqt o'zgartirishlari buzilmaydi)."""
    if db.q1("SELECT COUNT(*) AS c FROM reminders WHERE source = 'standard'")["c"] > 0:
        return
    sql = (
        "INSERT INTO reminders (slug, source, kind, weekday, start, end, title, note, priority, scored, points) "
        "VALUES (?, 'standard', ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    )
    for item in sd.DAILY:
        db.ins(sql, (item["slug"], "daily", None, item["start"], item.get("end"), item["title"],
                     item.get("note", ""), item.get("priority", 1), int(item.get("scored", False)),
                     item.get("points", 0)))
    for weekday, items in sd.WEEKLY.items():
        for item in items:
            db.ins(sql, (item["slug"], "weekly", weekday, item["start"], item.get("end"), item["title"],
                         item.get("note", ""), item.get("priority", 1), int(item.get("scored", False)),
                         item.get("points", 0)))


# ------------------------------------------------------------------ pauza

def pause_until() -> date | None:
    raw = db.get_setting("pause_until")
    return date.fromisoformat(raw) if raw else None


def pause_active(d: date) -> bool:
    p = pause_until()
    return p is not None and d <= p


def set_pause(days: int):
    db.set_setting("pause_until", (app.today() + timedelta(days=days - 1)).isoformat())


def end_pause():
    db.del_setting("pause_until")


# ------------------------------------------------------------------ kunlik eslatmalar

def effective_mode(r: dict, d: date) -> str:
    """O'chirilgan eslatma muddati o'tgan bo'lsa, majburiy deb hisoblanadi."""
    if r["mode"] == "off" and r["off_until"] and r["off_until"] < d.isoformat():
        return "required"
    return r["mode"]


def reminders_for_day(d: date) -> list[dict]:
    """Kun uchun eslatmalar (standart + maxsus), bir kunlik o'zgartirishlar bilan. Pauzada bo'sh."""
    if pause_active(d):
        return []
    rows = db.q(
        "SELECT * FROM reminders WHERE active = 1 AND (kind = 'daily' "
        "OR (kind = 'weekly' AND weekday = ?) OR (kind = 'once' AND date = ?))",
        (d.weekday(), d.isoformat()),
    )
    overrides = {o["reminder_id"]: o for o in db.q("SELECT * FROM overrides WHERE date = ?", (d.isoformat(),))}
    result = []
    for r in rows:
        mode = effective_mode(r, d)
        if mode == "off":
            continue
        r["eff_mode"] = mode
        ov = overrides.get(r["id"])
        if ov:
            r["start"] = ov["start"] or r["start"]
            r["end"] = ov["end"] or r["end"]
        result.append(r)
    result.sort(key=lambda x: x["start"])
    return result


def disabled_for_day(d: date) -> list[dict]:
    """Shu kun uchun vaqtincha o'chirilgan (off) eslatmalar (jurnalda ko'rsatish uchun)."""
    if pause_active(d):
        return []
    rows = db.q(
        "SELECT * FROM reminders WHERE active = 1 AND mode = 'off' AND (kind = 'daily' "
        "OR (kind = 'weekly' AND weekday = ?) OR (kind = 'once' AND date = ?))",
        (d.weekday(), d.isoformat()),
    )
    return [r for r in rows if effective_mode(r, d) == "off"]


def resume_expired_off() -> list[str]:
    """Muddati o'tgan 'o'chirilgan' eslatmalarni qayta yoqadi. Nomlar ro'yxatini qaytaradi."""
    rows = db.q(
        "SELECT DISTINCT title FROM reminders WHERE mode = 'off' AND off_until IS NOT NULL AND off_until < ?",
        (app.today().isoformat(),),
    )
    if rows:
        db.ex(
            "UPDATE reminders SET mode = 'required', off_until = NULL "
            "WHERE mode = 'off' AND off_until IS NOT NULL AND off_until < ?",
            (app.today().isoformat(),),
        )
    return [r["title"] for r in rows]


def ensure_occurrence(reminder: dict, d: date) -> int:
    scheduled = app.at(d, reminder["start"]).isoformat()
    optional = 1 if reminder.get("eff_mode", reminder.get("mode")) == "optional" else 0
    row = db.q1(
        "SELECT id, status, is_optional FROM occurrences WHERE reminder_id = ? AND date = ? AND scheduled_at = ? AND prayer IS NULL",
        (reminder["id"], d.isoformat(), scheduled),
    )
    if row:
        if row["status"] == "pending" and row["is_optional"] != optional:
            db.ex("UPDATE occurrences SET is_optional = ? WHERE id = ?", (optional, row["id"]))
        return row["id"]
    return db.ins(
        "INSERT INTO occurrences (reminder_id, date, scheduled_at, title, scored, is_optional) VALUES (?,?,?,?,?,?)",
        (reminder["id"], d.isoformat(), scheduled, reminder["title"], reminder["scored"], optional),
    )


def ensure_prayer_occurrence(prayer: str, d: date, hhmm: str) -> int:
    scheduled = app.at(d, hhmm).isoformat()
    row = db.q1("SELECT id, status, scheduled_at FROM occurrences WHERE prayer = ? AND date = ?", (prayer, d.isoformat()))
    if row:
        if row["status"] == "pending" and row["scheduled_at"] != scheduled:
            db.ex("UPDATE occurrences SET scheduled_at = ? WHERE id = ?", (scheduled, row["id"]))
        return row["id"]
    return db.ins(
        "INSERT INTO occurrences (prayer, date, scheduled_at, title, scored) VALUES (?,?,?,?,0)",
        (prayer, d.isoformat(), scheduled, f"{prayer} namozi"),
    )


# ------------------------------------------------------------------ holatlar

def get_occurrence(occ_id: int) -> dict | None:
    return db.q1("SELECT * FROM occurrences WHERE id = ?", (occ_id,))


def get_reminder_of(occ: dict) -> dict | None:
    if occ.get("reminder_id") is None:
        return None
    return db.q1("SELECT * FROM reminders WHERE id = ?", (occ["reminder_id"],))


def get_priority(occ: dict) -> int:
    r = get_reminder_of(occ)
    return r["priority"] if r else 1


def get_points(occ: dict) -> int:
    r = get_reminder_of(occ)
    return r["points"] if r else 0


def mark_done(occ_id: int) -> dict:
    """Bajarildi. Kechikish faqat ma'lumot (jarima yo'q). {'late_minutes','points','was_postponed','date'}"""
    occ = get_occurrence(occ_id)
    if occ is None:
        return {"error": "topilmadi"}
    if occ["status"] == "done":
        return {"error": "allaqachon belgilangan"}
    current = app.now()
    late = max(0, int((current - datetime.fromisoformat(occ["scheduled_at"])).total_seconds() // 60))
    was_postponed = bool(occ.get("is_rescheduled"))
    db.ex("UPDATE occurrences SET status='done', done_at=?, late_minutes=? WHERE id=?",
          (current.isoformat(), late, occ_id))
    points = 0
    if occ["scored"] and not occ["is_subtask"]:
        points = scoring.award_points(occ_id, get_points(occ), was_postponed)
    return {"late_minutes": late, "points": points, "was_postponed": was_postponed, "date": occ["date"]}


def mark_skipped(occ_id: int) -> bool:
    occ = get_occurrence(occ_id)
    if occ is None or occ["status"] == "done":
        return False
    db.ex("UPDATE occurrences SET status='skipped' WHERE id=?", (occ_id,))
    return True


def set_optional_status(occ_id: int, status: str) -> bool:
    """Ixtiyoriy eslatma: 'planned' (boraman) yoki 'declined' (bugun emas)."""
    occ = get_occurrence(occ_id)
    if occ is None or occ["status"] == "done":
        return False
    db.ex("UPDATE occurrences SET status=? WHERE id=?", (status, occ_id))
    return True


def postpone(occ_id: int, target: datetime) -> int:
    occ = get_occurrence(occ_id)
    if occ is None or occ["status"] in ("done", "qazo", "qazo_done"):
        return 0
    db.ex("UPDATE occurrences SET status='postponed', postponed_to=? WHERE id=?",
          (target.isoformat(), occ_id))
    return db.ins(
        "INSERT INTO occurrences (reminder_id, prayer, date, scheduled_at, title, status, scored, is_optional, is_rescheduled) "
        "VALUES (?,?,?,?,?, 'pending', ?, ?, 1)",
        (occ["reminder_id"], None, target.date().isoformat(), target.isoformat(), occ["title"],
         occ["scored"], occ["is_optional"]),
    )


def quick_log_choices() -> list[dict]:
    """Tezkor belgilash uchun: ballli eslatmalar (standart slug bo'yicha guruhlangan)."""
    today_wd = app.today().weekday()
    rows = db.q("SELECT * FROM reminders WHERE active = 1 AND scored = 1 ORDER BY id")
    groups: dict = {}
    for r in rows:
        key = ("s", r["slug"]) if r["source"] == "standard" and r["slug"] else ("c", r["id"])
        best = groups.get(key)
        fits_today = r["kind"] == "daily" or r["weekday"] == today_wd
        if best is None or (fits_today and not best[1]):
            groups[key] = (r, fits_today)
    return [g[0] for g in groups.values()]


def quick_log(reminder_id: int) -> dict:
    """Ro'yxatdan tashqari bajarilgan ishni qayd etish. Bugun eslatma bo'lsa shuni, bo'lmasa yangisini belgilaydi."""
    rem = db.q1("SELECT * FROM reminders WHERE id = ?", (reminder_id,))
    if not rem:
        return {"error": "topilmadi"}
    today = app.today().isoformat()
    occ = db.q1(
        "SELECT * FROM occurrences WHERE reminder_id = ? AND date = ? AND prayer IS NULL "
        "ORDER BY (status = 'done') DESC, id DESC",
        (reminder_id, today),
    )
    if occ and occ["status"] == "done":
        return {"error": "bugun allaqachon belgilangan", "title": rem["title"]}
    if occ is None:
        optional = 1 if effective_mode(rem, app.today()) != "required" else 0
        occ_id = db.ins(
            "INSERT INTO occurrences (reminder_id, date, scheduled_at, title, scored, is_optional, is_manual) "
            "VALUES (?,?,?,?,?,?,1)",
            (reminder_id, today, app.now().isoformat(), rem["title"], rem["scored"], optional),
        )
    else:
        occ_id = occ["id"]
    result = mark_done(occ_id)
    result["title"] = rem["title"]
    return result


# ------------------------------------------------------------------ qazo avtomatik aniqlash

def has_pending_past_prayers(current: datetime) -> bool:
    """Tezkor tekshiruv: kutilayotgan namoz bo'lmasa HTTP va thread ochilmaydi."""
    d0 = current.date().isoformat()
    d1 = (current.date() - timedelta(days=1)).isoformat()
    row = db.q1(
        "SELECT 1 FROM occurrences WHERE prayer IS NOT NULL AND date IN (?, ?) "
        "AND status = 'pending' AND scheduled_at <= ? LIMIT 1",
        (d0, d1, current.isoformat()),
    )
    return row is not None


def find_new_qazo(current: datetime, city: str, country: str) -> list[dict]:
    """Muddati o'tgan, belgilanmagan namozlar uchun qazo yaratadi (bloklovchi: thread'da chaqiring)."""
    created = []
    for offset in (0, -1):
        d = (current + timedelta(days=offset)).date()
        rows = db.q("SELECT id, prayer, status FROM occurrences WHERE prayer IS NOT NULL AND date = ? AND status = 'pending'",
                    (d.isoformat(),))
        if not rows:
            continue
        try:
            today_t = fetch_prayer_times(city, country, d)
            next_t = fetch_prayer_times(city, country, d + timedelta(days=1))
        except Exception:
            continue
        dts = [app.at(d, today_t[p]) for p in sd.PRAYER_NAMES]
        next_fajr = app.at(d + timedelta(days=1), next_t["Bomdod"])
        for row in rows:
            deadline = qazo.qazo_deadline(sd.PRAYER_NAMES.index(row["prayer"]), dts, next_fajr)
            if deadline and current >= deadline:
                made = qazo.create_qazo(row["id"], row["prayer"], d, current.isoformat())
                if made:
                    created.append(made)
    return created


# ------------------------------------------------------------------ ob-havo (Open-Meteo, 3.1)

CHIRCHIQ_COORDS = (41.4689, 69.5822, 582)  # (lat, lon, elevation_m)
WEATHER_TTL_MIN = 75                        # 60–90 daqiqalik kesh
WEATHER_TIMEOUT_SEC = 5
ACTIVE_START_HOUR = 7                       # 07:00
ACTIVE_END_HOUR = 21                        # 07:00–21:30 faol oyna
RAIN_THRESHOLD_PCT = 25
WIND_GLOVE_KMH = 15.0
SPREAD_SPLIT_C = 8.0

_weather_cache: dict = {}
_weather_fail_until: dict = {}


def clear_weather_cache():
    _weather_cache.clear()
    _weather_fail_until.clear()


def weather_location() -> dict:
    loc = get_location_config()
    city = loc["city_name"]
    c_lat, c_lon, default_elev = CHIRCHIQ_COORDS
    lat, lon, elev = loc.get("lat"), loc.get("lon"), loc.get("elevation")

    if lat is None or lon is None:
        known = UZ_KNOWN_CITIES.get(_norm_city_key(city))
        if known:
            lat, lon = known[2], known[3]
            if elev is None:
                elev = known[4]
        else:
            lat, lon = c_lat, c_lon
            if elev is None:
                elev = default_elev
    elif elev is None and abs(lat - c_lat) < 0.08 and abs(lon - c_lon) < 0.08:
        elev = default_elev

    return {
        "lat": float(lat),
        "lon": float(lon),
        "elevation": elev,
        "city": city,
        "city_name": city,
        "has_saved_coords": loc.get("lat") is not None and loc.get("lon") is not None,
    }


def fetch_weather_raw(lat: float, lon: float, elevation: int | None, timeout: int = 5) -> dict:
    """Open-Meteo API so'rovi (bloklovchi: asyncio.to_thread orqali chaqiring)."""
    url = "https://api.open-meteo.com/v1/forecast"
    params: dict = {
        "latitude": lat,
        "longitude": lon,
        "hourly": "temperature_2m,apparent_temperature,precipitation_probability,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "timezone": os.environ.get("TZ", "Asia/Tashkent"),
        "forecast_days": 2,
    }
    if elevation is not None:
        params["elevation"] = elevation
    try:
        resp = requests.get(url, params=params, timeout=timeout)
        if not resp.ok:
            snippet = (resp.text or "").strip().replace("\n", " ")[:180]
            raise APIRequestError(
                f"HTTP {resp.status_code}: {snippet}",
                url=str(resp.url),
                status_code=resp.status_code,
                response_snippet=snippet,
                lat=lat,
                lon=lon,
            )
        return resp.json()
    except APIRequestError:
        raise
    except Exception as exc:
        err_url, status_code, snippet = _extract_http_error_details(exc, url)
        raise APIRequestError(
            f"Ob-havo so'rovi xatoligi ({lat},{lon}): {snippet}",
            url=err_url,
            status_code=status_code,
            response_snippet=snippet,
            lat=lat,
            lon=lon,
        ) from exc


def _call_weather_raw(lat: float, lon: float, elevation: int | None, timeout: int) -> dict:
    try:
        return fetch_weather_raw(lat, lon, elevation, timeout=timeout)
    except TypeError:
        return fetch_weather_raw(lat, lon, elevation)


def get_weather_data(force: bool = False, on_progress=None) -> dict:
    """
    Ob-havo ma'lumotini Fallback Chain orqali oladi:
    1) Aniq `lat`/`lon` koordinatalari bilan;
    2) Xato bersa `city_name` geokoding koordinatalari bilan;
    3) U ham bo'lmasa eng yaqin ma'lum shahar yoki SQLite `api_cache` keshidan.
    """
    global _last_weather_error
    loc = weather_location()
    mem_key = (round(loc["lat"], 4), round(loc["lon"], 4), loc["elevation"], app.today().isoformat())
    cache_key = f"weather_{round(loc['lat'], 4)}_{round(loc['lon'], 4)}_{loc['elevation']}_{app.today().isoformat()}"
    city_cache_key = f"weather_city_{_norm_city_key(loc['city_name'])}_{app.today().isoformat()}"
    now = app.now()

    cached = _weather_cache.get(mem_key)
    if not force and cached and timedelta(0) <= (now - cached["fetched_at"]) < timedelta(minutes=WEATHER_TTL_MIN):
        return {**cached, "loc": loc, "from_cache": True}

    def _store_and_return(raw_data: dict, use_loc: dict) -> dict:
        global _last_weather_error
        _last_weather_error = None
        entry = {"raw": raw_data, "fetched_at": now}
        _weather_cache[mem_key] = entry
        db.set_api_cache(cache_key, raw_data)
        db.set_api_cache(city_cache_key, raw_data)
        db.set_api_cache("weather_latest", raw_data)
        db.set_api_cache("weather_forecast", raw_data)
        return {**entry, "loc": use_loc, "from_cache": False}

    last_exc: Exception | None = None
    last_url = "https://api.open-meteo.com/v1/forecast"
    last_status: int | None = None
    last_snippet = ""

    # 2-bosqich uchun shahar nomi bo'yicha zaxira koordinata (agar 1-bosqichdan farq qilsa)
    city_coords_checked = False
    city_fallback_coords: tuple[float, float] | None = None

    for attempt, t_sec in enumerate(RETRY_TIMEOUTS, 1):
        if attempt > 1 and on_progress:
            try:
                if inspect.iscoroutinefunction(on_progress):
                    asyncio.create_task(on_progress(attempt, len(RETRY_TIMEOUTS), t_sec))
                else:
                    on_progress(attempt, len(RETRY_TIMEOUTS), t_sec)
            except Exception:
                pass

        # 1-bosqich: Aniq lat/lon
        try:
            raw = _call_weather_raw(loc["lat"], loc["lon"], loc["elevation"], t_sec)
            return _store_and_return(raw, loc)
        except Exception as e:
            last_exc = e
            last_url, last_status, last_snippet = _extract_http_error_details(e, last_url)
            app.log.warning(f"Ob-havo API (koord {loc['lat']},{loc['lon']}) {attempt}/5 muvaffaqiyatsiz: {last_snippet}")

        # 2-bosqich: city_name geokoding orqali (faqat birinchi urinishda aniqlanadi va farq qilsa urinib ko'riladi)
        if not city_coords_checked:
            city_coords_checked = True
            gc = geocode_city(loc["city_name"], timeout=min(t_sec, 5))
            if gc and (abs(gc[0] - loc["lat"]) > 0.01 or abs(gc[1] - loc["lon"]) > 0.01):
                city_fallback_coords = gc

        if city_fallback_coords is not None:
            try:
                raw = _call_weather_raw(city_fallback_coords[0], city_fallback_coords[1], None, t_sec)
                fb_loc = {**loc, "lat": city_fallback_coords[0], "lon": city_fallback_coords[1]}
                return _store_and_return(raw, fb_loc)
            except Exception as e:
                last_exc = e
                last_url, last_status, last_snippet = _extract_http_error_details(e, last_url)
                app.log.warning(
                    f"Ob-havo API (shahar={loc['city_name']}) {attempt}/5 muvaffaqiyatsiz: {last_snippet}"
                )

    # 3-bosqich: Persistent SQLite `api_cache` dan oxirgi muvaffaqiyatli kesh
    cache_keys = [
        cache_key,
        f"weather_{round(loc['lat'], 4)}_{round(loc['lon'], 4)}",
        city_cache_key,
        "weather_latest",
        "weather_forecast",
    ]
    cached_payload, cached_at = None, None
    for ck in cache_keys:
        cached_payload, cached_at = db.get_api_cache(ck)
        if cached_payload:
            break
    if not cached_payload:
        cached_payload, cached_at = db.get_latest_api_cache("weather_")

    if cached_payload:
        app.log.info(f"Ob-havo api_cache dan olindi ({cached_at})")
        return {
            "raw": cached_payload,
            "fetched_at": now,
            "loc": loc,
            "from_cache": True,
            "cached_fallback": True,
            "cached_at": cached_at,
        }

    if cached:
        return {**cached, "loc": loc, "from_cache": True, "cached_fallback": True}

    _last_weather_error = {
        "url": last_url,
        "city": loc["city_name"],
        "lat": loc["lat"],
        "lon": loc["lon"],
        "status_code": last_status,
        "error": last_snippet or str(last_exc),
    }
    _weather_fail_until[mem_key] = now + timedelta(minutes=2)
    raise APIRequestError(
        f"URL={last_url} | shahar={loc['city_name']} | koord={loc['lat']},{loc['lon']} | "
        f"HTTP={last_status or 'n/a'} | xato={last_snippet or last_exc}",
        url=last_url,
        status_code=last_status,
        response_snippet=last_snippet,
        city=loc["city_name"],
        lat=loc["lat"],
        lon=loc["lon"],
    )


def probe_http_get(url: str, params: dict, timeout: int = 5) -> dict:
    """/diagnostika jonli API tekshiruvi uchun HTTP GET so'rovi (testlarda mock qilinadi)."""
    try:
        resp = requests.get(url, params=params, timeout=timeout)
        snippet = (resp.text or "").strip().replace("\n", " ")[:120]
        return {
            "ok": bool(resp.ok),
            "status_code": int(resp.status_code),
            "url": str(resp.url),
            "detail": "OK" if resp.ok else snippet,
        }
    except Exception as exc:
        err_url, status_code, snippet = _extract_http_error_details(exc, url)
        return {
            "ok": False,
            "status_code": status_code,
            "url": err_url,
            "detail": snippet[:120],
        }


def probe_location_apis(timeout: int = 5) -> dict:
    """Bazadagi joriy lokatsiya va Namoz/Ob-havo API'larining jonli HTTP holatini tekshiradi."""
    loc = get_location_config()
    wloc = weather_location()
    today_s = app.today().strftime("%d-%m-%Y")

    prayer_coords_res = None
    if loc.get("lat") is not None and loc.get("lon") is not None:
        prayer_coords_res = probe_http_get(
            f"https://api.aladhan.com/v1/timings/{today_s}",
            {"latitude": loc["lat"], "longitude": loc["lon"], "method": METHOD},
            timeout=timeout,
        )

    prayer_city_res = probe_http_get(
        "https://api.aladhan.com/v1/timingsByCity",
        {"city": _api_city_alias(loc["city_name"]), "country": app.COUNTRY, "method": METHOD, "date": today_s},
        timeout=timeout,
    )

    weather_res = probe_http_get(
        "https://api.open-meteo.com/v1/forecast",
        {
            "latitude": wloc["lat"],
            "longitude": wloc["lon"],
            "hourly": "temperature_2m",
            "forecast_days": 1,
            "timezone": os.environ.get("TZ", "Asia/Tashkent"),
        },
        timeout=timeout,
    )

    return {
        "location": loc,
        "weather_location": wloc,
        "prayer_coords": prayer_coords_res,
        "prayer_city": prayer_city_res,
        "weather": weather_res,
    }


def clothing_for_feels(feels_c: float) -> str:
    """His etilgan harorat (apparent_temperature) bo'yicha kiyinish tavsiyasi."""
    t = round(feels_c)
    if t <= 0:
        return "Katta uzun kurtka + sharf + qo'lqop (qo'l yorilishining oldini olish)"
    if t <= 7:
        return "Kalta kurtka + sharf + qo'lqop"
    if t <= 14:
        return "Yupqa kurtka (yoki qalin sviter + pidjak)"
    if t <= 19:
        return "Pidjak yoki yengil kiyim"
    return "Yengil kiyim"


def analyze_weather_for_date(raw: dict, target_date: date) -> dict | None:
    hourly = raw.get("hourly") or {}
    times = hourly.get("time") or []
    temps = hourly.get("temperature_2m") or []
    feels = hourly.get("apparent_temperature") or []
    precips = hourly.get("precipitation_probability") or []
    winds = hourly.get("wind_speed_10m") or []

    d_prefix = target_date.isoformat()
    win = []
    cur_hour = app.now().hour if target_date == app.today() else None
    cur_point = None

    for i, ts in enumerate(times):
        if not ts.startswith(d_prefix):
            continue
        hr = int(ts[11:13])
        pt = {
            "hour": hr,
            "temp": float(temps[i]),
            "feels": float(feels[i]),
            "precip": int(precips[i] or 0) if i < len(precips) and precips[i] is not None else 0,
            "wind": float(winds[i] or 0.0) if i < len(winds) and winds[i] is not None else 0.0,
        }
        if cur_hour is not None and hr == cur_hour:
            cur_point = pt
        if ACTIVE_START_HOUR <= hr <= ACTIVE_END_HOUR:
            win.append(pt)

    if not win:
        return None

    f_vals = [x["feels"] for x in win]
    t_vals = [x["temp"] for x in win]
    spread = max(max(f_vals) - min(f_vals), max(t_vals) - min(t_vals))
    split_day = spread >= SPREAD_SPLIT_C

    morn_pts = [x for x in win if 7 <= x["hour"] <= 11] or win[:4]
    day_pts = [x for x in win if 12 <= x["hour"] <= 18] or win[4:]
    morn_feels = sum(x["feels"] for x in morn_pts) / len(morn_pts)
    day_feels = sum(x["feels"] for x in day_pts) / len(day_pts)
    avg_feels = sum(f_vals) / len(f_vals)

    max_wind = max(x["wind"] for x in win)
    wind_alert = max_wind >= WIND_GLOVE_KMH and min(f_vals) < 20.0

    rain_pts = [x for x in win if x["precip"] >= RAIN_THRESHOLD_PCT]
    max_precip = max(x["precip"] for x in win)

    return {
        "date": target_date,
        "current": cur_point,
        "temp_min": round(min(t_vals)),
        "temp_max": round(max(t_vals)),
        "feels_min": round(min(f_vals)),
        "feels_max": round(max(f_vals)),
        "spread": round(spread, 1),
        "split_day": split_day,
        "morn_feels": round(morn_feels),
        "day_feels": round(day_feels),
        "morn_cloth": clothing_for_feels(morn_feels),
        "day_cloth": clothing_for_feels(day_feels),
        "cloth": clothing_for_feels(avg_feels),
        "max_wind": round(max_wind),
        "wind_alert": wind_alert,
        "umbrella": len(rain_pts) > 0,
        "max_precip": max_precip,
        "rain_span": f"{rain_pts[0]['hour']:02d}:00–{min(22, rain_pts[-1]['hour'] + 1):02d}:00" if rain_pts else None,
        "elevation": raw.get("elevation"),
    }
