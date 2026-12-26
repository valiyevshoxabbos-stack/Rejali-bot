"""
Sozlamalar (3.5.1): joylashuv, eslatma rejimlari, uyqu, vazn, pauza,
ma'lumotlar (zaxira, tiklash, CSV eksport, hammasini o'chirish).
Xabarlarni tozalash ekrani feat_cleanup.py da, zaxiradan tiklash oqimi feat_restore.py da.
"""

import asyncio
import csv
import io
import os
import tempfile
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile, CallbackQuery, FSInputFile, InlineKeyboardButton,
    InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup,
)
from apscheduler.triggers.cron import CronTrigger

import app
import db
import feat_common as common
import feat_journal as journal
import feat_reminders as reminders
import feat_status as status
import messenger
import services as sv

router = Router()
BACK = InlineKeyboardButton(text="⬅️ Sozlamalar", callback_data="se:home")
WIPE_WORD = "OCHIRISH"


def btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def home_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [btn("⏰ Tizim vaqtlari", "sc:home"), btn("🤖 AI Sozlamalari", "ai:settings")],
        [btn("👤 Profil (Test: O'rganish)", "pf:home")],
        [btn("📍 Joylashuv", "se:loc"), btn("🔔 Eslatmalar", "se:rem")],
        [btn("🧹 Xabarlarni tozalash", "se:clean"), btn("😴 Uyqu", "se:sleep")],
        [btn("⚖️ Vazn", "se:weight"), btn("⏸ Pauza", "se:pause")],
        [btn("🗂 Ma'lumotlar", "se:data"), btn("ℹ️ Holat", "se:status")],
        [btn("🛠 Texnik diagnostika", "se:diag")],
    ])


HOME_TEXT = "⚙️ <b>Sozlamalar</b>"


async def send_home():
    await messenger.send(HOME_TEXT, "info", home_kb())


async def nav(cb: CallbackQuery, text: str, rows: list):
    await cb.answer()
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    await cb.message.edit_text(text, reply_markup=messenger.with_delete(kb))


@router.message(Command("sozlamalar"))
async def cmd_settings(message: Message):
    await send_home()


@router.callback_query(F.data == "se:home")
async def cb_home(cb: CallbackQuery):
    await cb.answer()
    await cb.message.edit_text(HOME_TEXT, reply_markup=messenger.with_delete(home_kb()))


@router.callback_query(F.data == "se:status")
async def cb_status(cb: CallbackQuery):
    await nav(cb, status.build_text(), [[BACK]])


# ------------------------------------------------------------------ texnik diagnostika (/diagnostika)

def render_diagnostics() -> tuple[str, InlineKeyboardMarkup]:
    uptime = app.now() - app.STARTED_AT
    days = uptime.days
    hours = uptime.seconds // 3600
    minutes = (uptime.seconds % 3600) // 60
    uptime_s = f"{days} kun, {hours} soat, {minutes} daqiqa" if days else f"{hours} soat, {minutes} daqiqa"

    db_p = db.path()
    db_size = os.path.getsize(db_p) if os.path.exists(db_p) else 0
    if db_size >= 1024 * 1024:
        db_size_s = f"{round(db_size / (1024 * 1024), 2)} MB"
    else:
        db_size_s = f"{round(db_size / 1024, 1)} KB"

    try:
        integrity_row = db.q1("PRAGMA integrity_check")
        integrity = integrity_row["integrity_check"] if integrity_row else "noma'lum"
    except Exception:
        integrity = "tekshirib bo'lmadi"

    all_jobs = app.scheduler.get_jobs()
    rem_cnt = sum(1 for j in all_jobs if j.id.startswith("rem_"))
    edu_cnt = sum(1 for j in all_jobs if j.id.startswith("edu_"))
    uni_cnt = sum(1 for j in all_jobs if j.id.startswith("uni_"))
    qazo_cnt = sum(1 for j in all_jobs if j.id.startswith("qazo_"))
    other_cnt = max(0, len(all_jobs) - (rem_cnt + edu_cnt + uni_cnt + qazo_cnt))

    h24 = (app.now() - timedelta(hours=24)).isoformat()
    try:
        total_errs = db.q1("SELECT COUNT(*) AS c FROM system_error_logs")["c"]
        err_24h = db.q1("SELECT COUNT(*) AS c FROM system_error_logs WHERE occurred_at >= ?", (h24,))["c"]
    except Exception:
        total_errs = 0
        err_24h = 0

    lines = [
        f"🛠 <b>AltronBek Tizim Diagnostikasi (v{app.VERSION})</b>\n",
        f"⏱ <b>Uptime:</b> {uptime_s}",
        f"💾 <b>Baza hajmi:</b> {db_size_s}",
        f"🛡 <b>Baza yaxlitligi:</b> <code>{integrity}</code>",
        f"⏰ <b>Faol scheduler joblar:</b> {len(all_jobs)} ta",
        f"   • 🔔 Eslatmalar (rem_*): {rem_cnt} ta",
        f"   • 🏫 Maktab (edu_*): {edu_cnt} ta",
        f"   • 🏛 Universitet (uni_*): {uni_cnt} ta",
        f"   • 🕌 Qazo (qazo_*): {qazo_cnt} ta",
        f"   • ⚙️ Boshqa / Cron: {other_cnt} ta",
        f"⚠️ <b>Xatolar:</b> oxirgi 24 soatda {err_24h} ta (jami: {total_errs} ta)",
    ]

    try:
        import feat_ai_router as _ai_router
        lines.append(_ai_router.format_ai_diagnostics_block())
    except Exception as ai_exc:
        reason = app.AI_LOAD_ERROR or f"{type(ai_exc).__name__}: {ai_exc}"
        app.log.error(f"/diagnostika AI modulini o'qishda xatolik: {reason}")
        db.log_error("AIDiagnosticsError", reason, "", "feat_settings.render_diagnostics")
        lines.append(
            "\n🤖 <b>Gemini AI Core:</b> izolyatsiya holatida (yuklanmagan)\n"
            f"• ⚠️ <b>Sabab:</b> <code>{app.esc(reason[:220])}</code>"
        )

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [btn("📍 Lokatsiya va API ni tekshirish", "diag:loc_api")],
        [btn(f"⚠️ Xatolar jurnali ({total_errs} ta)", "diag:errs:0")],
        [btn("🔄 Bugungi eslatmalarni qayta yuklash", "diag:reload")],
        [btn("💾 Zaxira nusxa olish", "diag:bk")],
        [BACK],
    ])
    return "\n".join(lines), kb


@router.message(Command("diagnostika"))
async def cmd_diagnostics(message: Message):
    text, kb = render_diagnostics()
    await messenger.send(text, "info", kb)


@router.callback_query(F.data == "se:diag")
async def cb_settings_diag(cb: CallbackQuery):
    await cb.answer()
    text, kb = render_diagnostics()
    await cb.message.edit_text(text, reply_markup=messenger.with_delete(kb))


@router.callback_query(F.data == "diag:reload")
async def cb_diag_reload(cb: CallbackQuery):
    await cb.answer("Eslatmalar qayta rejalashtirilmoqda...", show_alert=False)
    import jobs
    await jobs.schedule_today()
    job_cnt = len(app.scheduler.get_jobs())
    text, kb = render_diagnostics()
    confirm_text = f"✅ <b>Bugungi barcha eslatmalar qayta yuklandi!</b> (Faol joblar: {job_cnt} ta)\n\n" + text
    await cb.message.edit_text(confirm_text, reply_markup=messenger.with_delete(kb))


@router.callback_query(F.data == "diag:bk")
async def cb_diag_bk(cb: CallbackQuery):
    await cb.answer("Zaxira nusxa yuborilmoqda...")
    await send_backup("💾 Diagnostika: SQLite zaxira nusxasi")


def _fmt_probe_line(label: str, res: dict | None) -> str:
    if res is None:
        return f"• {label}: <i>koordinata kiritilmagan</i>"
    icon = "✅" if res.get("ok") else "❌"
    code = res.get("status_code")
    code_s = f"HTTP {code}" if code is not None else "tarmoq xatosi"
    detail = app.esc(str(res.get("detail") or "")[:90])
    return f"• {label}: {icon} <code>{code_s}</code>" + (f" — <i>{detail}</i>" if not res.get("ok") and detail else "")


@router.callback_query(F.data == "diag:loc_api")
async def cb_diag_loc_api(cb: CallbackQuery):
    await cb.answer("Lokatsiya va API holati tekshirilmoqda...")
    probe = await asyncio.to_thread(sv.probe_location_apis)
    loc = probe["location"]
    coords_s = (
        f"<code>{loc['lat']}, {loc['lon']}</code>"
        if (loc.get("lat") is not None and loc.get("lon") is not None)
        else "<i>kiritilmagan (shahar nomi ishlatiladi)</i>"
    )
    lines = [
        "📍 <b>Lokatsiya va API Jonli Tekshiruvi</b>\n",
        f"🏙 <b>Bazadagi shahar (system_configs):</b> <b>{app.esc(loc['city_name'])}</b>",
        f"🧭 <b>Koordinata:</b> {coords_s}",
        "",
        "🌐 <b>Jonli HTTP holati:</b>",
        _fmt_probe_line("Namoz API (koordinata)", probe.get("prayer_coords")),
        _fmt_probe_line("Namoz API (shahar nomi)", probe.get("prayer_city")),
        _fmt_probe_line("Ob-havo API (Open-Meteo)", probe.get("weather")),
    ]
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [btn("🔄 Qayta tekshirish", "diag:loc_api")],
        [btn("📍 Joylashuvni o'zgartirish", "se:loc")],
        [btn("⬅️ Diagnostikaga qaytish", "se:diag")],
    ])
    await cb.message.edit_text("\n".join(lines), reply_markup=messenger.with_delete(kb))


@router.callback_query(F.data.startswith("diag:errs:"))
async def cb_diag_errors(cb: CallbackQuery):
    offset = int(cb.data.split(":")[2])
    limit = 5
    rows, total = db.get_recent_errors(limit=limit, offset=offset)

    lines = [f"⚠️ <b>Tizim Xatoliklari Jurnali</b> (Jami: {total} ta)\n"]
    if not rows:
        lines.append("<i>Jurnalda hech qanday xatolik qayd etilmagan. Tizim barqaror ishlamoqda!</i>")
    else:
        for idx, r in enumerate(rows, start=offset + 1):
            t_s = r["occurred_at"][:16].replace("T", " ")
            lines.append(f"<b>#{idx}. [{t_s}] {app.esc(r['error_type'])}</b>")
            lines.append(f"<code>{app.esc(r['error_message'][:150])}</code>")
            if r.get("context_info"):
                lines.append(f"📍 <i>{app.esc(r['context_info'][:60])}</i>")
            lines.append("")

    kb_rows = []
    nav = []
    if offset > 0:
        nav.append(btn("⬅️ Oldingi", f"diag:errs:{max(0, offset - limit)}"))
    if offset + limit < total:
        nav.append(btn("Keyingi ➡️", f"diag:errs:{offset + limit}"))
    if nav:
        kb_rows.append(nav)

    if total > 0:
        kb_rows.append([btn("🤖 AI bilan tahlil qilish", "diag:ai_analyze")])
        kb_rows.append([btn("🧹 Jurnalni tozalash", "diag:clear_errs")])
    kb_rows.append([btn("⬅️ Diagnostikaga qaytish", "se:diag")])

    await cb.answer()
    await cb.message.edit_text("\n".join(lines), reply_markup=messenger.with_delete(InlineKeyboardMarkup(inline_keyboard=kb_rows)))


@router.callback_query(F.data == "diag:ai_analyze")
async def cb_diag_ai_analyze(cb: CallbackQuery):
    await cb.answer("🤖 Xatolar AI orqali tahlil qilinmoqda...")
    try:
        import feat_ai_core
        res = await feat_ai_core.analyze_recent_errors(limit=8)
    except Exception as exc:
        res = {"ok": False, "analysis": f"⚠️ AI diagnostika moduli yuklanmadi: {exc}", "error_count": 0, "model_used": None}

    header = f"🤖 <b>On-Demand AI Diagnostika</b> (oxirgi {res.get('error_count', 0)} ta xato)\n\n"
    body = app.esc(res.get("analysis") or "Natija yo'q.")
    footer = ""
    if res.get("model_used"):
        footer = f"\n\n<i>⚡ Model: {app.esc(res['model_used'])} · {int(round(res.get('latency_ms') or 0))} ms</i>"

    kb_rows = []
    if res.get("ok") and res.get("error_count", 0) > 0 and "patch" in app.OPTIONAL:
        kb_rows.append([btn("🩹 Kichik tuzatish taklif qilish", "patch:from_diag")])
    kb_rows.append([btn("⚠️ Xatolar jurnali", "diag:errs:0"), btn("⬅️ Diagnostika", "se:diag")])

    await cb.message.edit_text(
        header + body + footer,
        reply_markup=messenger.with_delete(InlineKeyboardMarkup(inline_keyboard=kb_rows)),
    )


@router.callback_query(F.data == "diag:clear_errs")
async def cb_diag_clear_errs(cb: CallbackQuery):
    db.clear_error_logs()
    await cb.answer("Xatolar jurnali tozalandi!", show_alert=True)
    text, kb = render_diagnostics()
    await cb.message.edit_text(text, reply_markup=messenger.with_delete(kb))


# ------------------------------------------------------------------ joylashuv

class City(StatesGroup):
    waiting = State()


_PENDING_GPS: dict[int, dict] = {}


async def _apply_location_update(
    city_name: str,
    lat: float | None = None,
    lon: float | None = None,
    *,
    clear_coords_if_none: bool = False,
) -> dict:
    """Yagona lokatsiyani saqlaydi, api_cache ni tozalaydi va jobs.schedule_today() ni darhol ishga tushiradi."""
    loc = sv.set_location_config(city_name, lat=lat, lon=lon, clear_coords_if_none=clear_coords_if_none)
    import jobs
    await jobs.schedule_today()
    return loc


@router.callback_query(F.data == "se:loc")
async def cb_loc(cb: CallbackQuery):
    cfg = sv.get_location_config()
    wloc = sv.weather_location()
    coords = (
        f"{cfg['lat']}, {cfg['lon']}"
        if (cfg.get("lat") is not None and cfg.get("lon") is not None)
        else f"{wloc['lat']}, {wloc['lon']} (shahar/standart zaxira)"
    )
    elev_s = f"{wloc['elevation']} m" if wloc["elevation"] is not None else "avto (DEM)"
    await nav(
        cb,
        f"📍 <b>Joylashuv (Yagona manba)</b>\n\n"
        f"Shahar: <b>{app.esc(cfg['city_name'])}</b>\n"
        f"Koordinata: <code>{coords}</code>\n"
        f"Balandlik: {elev_s} (<code>/balandlik</code>)",
        [[btn("🏙 Shaharni o'zgartirish", "se:city")], [btn("📍 Joylashuvni yuborish", "se:geo")], [BACK]],
    )


@router.callback_query(F.data == "se:city")
async def cb_city(cb: CallbackQuery, state: FSMContext):
    await cb.answer()
    _PENDING_GPS.pop(app.CHAT_ID, None)
    await state.clear()
    await state.set_state(City.waiting)
    await common.ask(state, "Shahar nomini yozing (masalan: <code>To'rtko'l</code> yoki <code>Tashkent</code>):")


@router.message(City.waiting)
async def process_city(message: Message, state: FSMContext):
    await common.track_user(state, message)
    name = (message.text or "").strip()
    if not name or len(name) > 60:
        await messenger.send("Shahar nomini yozing.", "confirm", bind_trigger=False)
        return
    pending_gps = _PENDING_GPS.pop(app.CHAT_ID, None)
    coords = await asyncio.to_thread(sv.geocode_city, name)
    if coords:
        lat, lon = coords
    elif pending_gps:
        lat, lon = pending_gps["lat"], pending_gps["lon"]
    else:
        lat, lon = None, None

    await _apply_location_update(name, lat=lat, lon=lon, clear_coords_if_none=(lat is None))
    await common.clear_prompts(state)
    await state.clear()
    await messenger.send(
        f"📍 Shahar yangilandi: <b>{app.esc(name)}</b>. Bugungi namoz vaqtlari va ob-havo qayta yuklandi.",
        "confirm",
        bind_trigger=False,
    )


@router.message(Command("shahar"))
async def cmd_city(message: Message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await messenger.send(f"Hozirgi shahar: <b>{app.esc(sv.get_city())}</b>\nO'zgartirish: /shahar Tashkent", "info")
        return
    name = parts[1].strip()
    coords = await asyncio.to_thread(sv.geocode_city, name)
    lat, lon = coords if coords else (None, None)
    await _apply_location_update(name, lat=lat, lon=lon, clear_coords_if_none=(lat is None))
    await messenger.send(
        f"📍 Shahar yangilandi: <b>{app.esc(name)}</b>. Bugungi namoz vaqtlari va ob-havo qayta yuklandi.",
        "confirm",
    )


@router.callback_query(F.data == "se:geo")
async def cb_geo(cb: CallbackQuery):
    await cb.answer()
    kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📍 Joylashuvni yuborish", request_location=True)],
                  [KeyboardButton(text="⬅️ Bekor")]], resize_keyboard=True, one_time_keyboard=True)
    await messenger.send("Pastdagi tugma orqali joylashuvingizni yuboring (shahar nomi avtomatik aniqlanadi).",
                         "flow", kb, deletable=False, bind_trigger=False)


@router.message(F.location)
async def got_location(message: Message):
    lat = round(float(message.location.latitude), 4)
    lon = round(float(message.location.longitude), 4)
    detected_name = await asyncio.to_thread(sv.reverse_geocode, lat, lon)
    _PENDING_GPS[app.CHAT_ID] = {"lat": lat, "lon": lon, "detected_name": detected_name}
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [btn("✅ Ha, to'g'ri", "se:gps_ok"), btn("✏️ Yo'q, boshqa shahar", "se:gps_edit")],
    ])
    await messenger.send(
        f"📍 Aniqlangan manzil: <b>{app.esc(detected_name)}</b>. To'g'rimi?",
        "confirm",
        kb,
        actionable=True,
    )


@router.callback_query(F.data == "se:gps_ok")
async def cb_gps_confirm(cb: CallbackQuery):
    pending = _PENDING_GPS.pop(app.CHAT_ID, None)
    if not pending:
        await cb.answer("GPS ma'lumoti topilmadi. Qaytadan yuboring.", show_alert=True)
        return
    await cb.answer("Saqlanmoqda...")
    city_name = pending["detected_name"]
    await _apply_location_update(city_name, lat=pending["lat"], lon=pending["lon"])
    await cb.message.edit_text(
        f"📍 Shahar yangilandi: <b>{app.esc(city_name)}</b>. Bugungi namoz vaqtlari va ob-havo qayta yuklandi.",
        reply_markup=messenger.with_delete(None),
    )
    await messenger.send("Asosiy menyu:", "system", common.main_kb(), deletable=False, bind_trigger=False)


@router.callback_query(F.data == "se:gps_edit")
async def cb_gps_edit(cb: CallbackQuery, state: FSMContext):
    await cb.answer()
    await state.clear()
    await state.set_state(City.waiting)
    await cb.message.edit_text("✏️ Shahar nomini qo'lda kiriting (masalan: <code>To'rtko'l</code>).")
    await common.ask(state, "Shahar nomini yozing (masalan: <code>To'rtko'l</code>):")


@router.message(F.text == "⬅️ Bekor")
async def geo_cancel(message: Message):
    await messenger.send("Asosiy menyu:", "system", common.main_kb(), deletable=False, bind_trigger=False)


# ------------------------------------------------------------------ eslatma rejimlari

def _groups() -> list[dict]:
    std = db.q("SELECT slug, MIN(id) AS id FROM reminders WHERE source='standard' AND active=1 AND slug IS NOT NULL "
               "GROUP BY slug ORDER BY MIN(id)")
    out = []
    for g in std:
        r = db.q1("SELECT title, mode, off_until FROM reminders WHERE id = ?", (g["id"],))
        out.append({"key": f"s:{g['slug']}", **r})
    for r in db.q("SELECT id, title, mode, off_until FROM reminders WHERE source='custom' AND active=1 ORDER BY id"):
        out.append({"key": f"c:{r['id']}", "title": r["title"], "mode": r["mode"], "off_until": r["off_until"]})
    return out


def _group(key: str) -> dict | None:
    return next((g for g in _groups() if g["key"] == key), None)


@router.callback_query(F.data == "se:rem")
async def cb_rem(cb: CallbackQuery):
    rows = []
    for g in _groups():
        until = f" ({g['off_until'][5:]} gacha)" if g["mode"] == "off" and g["off_until"] else ""
        rows.append([btn(f"{sv.MODE_ICON[g['mode']]} {g['title'][:30]}{until}", f"se:rm:{g['key']}")])
    rows.append([BACK])
    await nav(cb, "🔔 <b>Eslatmalar</b>\n\n✅ majburiy · 💡 ixtiyoriy (yumshoq taklif, foizga ta'sir qilmaydi) · "
                  "🔕 o'chirilgan.\nVaqtni o'zgartirish: /vaqt, ballni: /ball", rows)


@router.callback_query(F.data.startswith("se:rm:"))
async def cb_rem_item(cb: CallbackQuery):
    key = cb.data[len("se:rm:"):]
    g = _group(key)
    if not g:
        await cb.answer("Topilmadi")
        return
    await nav(cb, f"<b>{app.esc(g['title'])}</b>\nHozir: {sv.MODE_ICON[g['mode']]} {sv.MODE_NAME[g['mode']]}",
              [[btn("✅ Majburiy", f"se:rs:{key}:required"), btn("💡 Ixtiyoriy", f"se:rs:{key}:optional")],
               [btn("🔕 O'chirish...", f"se:ro:{key}")], [btn("⬅️ Orqaga", "se:rem")]])


async def _apply_mode(cb: CallbackQuery, key: str, mode: str, days: int = 0):
    reminders.set_mode(key, mode, days)
    await cb.answer("Saqlandi")
    import jobs
    await jobs.schedule_today()
    today = app.today()
    if db.get_setting(f"journal_{today.isoformat()}"):
        await journal.sync(today)
    rows = []
    for g in _groups():
        until = f" ({g['off_until'][5:]} gacha)" if g["mode"] == "off" and g["off_until"] else ""
        rows.append([btn(f"{sv.MODE_ICON[g['mode']]} {g['title'][:30]}{until}", f"se:rm:{g['key']}")])
    rows.append([BACK])
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    await cb.message.edit_text(
        "🔔 <b>Eslatmalar</b>\n\n✅ majburiy · 💡 ixtiyoriy (yumshoq taklif, foizga ta'sir qilmaydi) · "
        "🔕 o'chirilgan.\nVaqtni o'zgartirish: /vaqt, ballni: /ball",
        reply_markup=messenger.with_delete(kb),
    )


@router.callback_query(F.data.regexp(r"^se:rs:(s|c):[^:]+:(required|optional)$"))
async def cb_rem_set(cb: CallbackQuery):
    rest = cb.data[len("se:rs:"):]
    key, mode = rest.rsplit(":", 1)
    await _apply_mode(cb, key, mode)


@router.callback_query(F.data.startswith("se:ro:"))
async def cb_rem_off(cb: CallbackQuery):
    key = cb.data[len("se:ro:"):]
    await nav(cb, "Qancha muddatga o'chiramiz? Muddat tugagach o'zi qaytadi va bir marta xabar beradi.",
              [[btn("1 hafta", f"se:rd:{key}:7"), btn("2 hafta", f"se:rd:{key}:14")],
               [btn("1 oy", f"se:rd:{key}:30"), btn("Muddatsiz", f"se:rd:{key}:0")],
               [btn("⬅️ Orqaga", f"se:rm:{key}")]])


@router.callback_query(F.data.regexp(r"^se:rd:(s|c):[^:]+:\d+$"))
async def cb_rem_off_days(cb: CallbackQuery):
    rest = cb.data[len("se:rd:"):]
    key, days = rest.rsplit(":", 1)
    await _apply_mode(cb, key, "off", int(days))


# ------------------------------------------------------------------ uyqu, vazn

@router.callback_query(F.data == "se:sleep")
async def cb_sleep(cb: CallbackQuery):
    lat = int(db.get_setting("sleep_latency", "20"))
    await nav(cb, f"😴 <b>Uyqu</b>\n\nYotishni tasdiqlagandan keyin uyqu hisobi <b>{lat} daqiqa</b>dan boshlanadi.",
              [[btn("−5", "se:sl:-5"), btn("+5", "se:sl:5")], [BACK]])


@router.callback_query(F.data.regexp(r"^se:sl:-?\d+$"))
async def cb_sleep_change(cb: CallbackQuery):
    new = max(5, min(45, int(db.get_setting("sleep_latency", "20")) + int(cb.data.split(":")[2])))
    db.set_setting("sleep_latency", str(new))
    await cb_sleep(cb)


@router.callback_query(F.data == "se:weight")
async def cb_weight(cb: CallbackQuery):
    on = db.get_setting("weight_weekly", "1") == "1"
    await nav(cb, f"⚖️ <b>Vazn</b>\n\nHaftalik so'rov (dushanba 11:00): <b>{'yoqilgan' if on else 'o‘chirilgan'}</b>\n"
                  "Istalgan vaqtda: /vazn 72,4",
              [[btn("🔕 O'chirish" if on else "🔔 Yoqish", "se:wt")], [BACK]])


@router.callback_query(F.data == "se:wt")
async def cb_weight_toggle(cb: CallbackQuery):
    db.set_setting("weight_weekly", "0" if db.get_setting("weight_weekly", "1") == "1" else "1")
    await cb_weight(cb)


# ------------------------------------------------------------------ pauza

def pause_text_rows():
    p = sv.pause_until()
    active = p is not None and p >= app.today()
    text = ("⏸ <b>Pauza rejimi</b>\n\nKasallik yoki safar vaqtida eslatmalar to'xtaydi va statistika buzilmaydi. "
            "Namoz vaqtlari ishlashda davom etadi.\n\n"
            + (f"Hozir: <b>{p.strftime('%d.%m.%Y')} gacha</b> pauzada." if active else "Hozir: pauza yo'q."))
    rows = [[btn("1 kun", "se:pz:1"), btn("3 kun", "se:pz:3")], [btn("1 hafta", "se:pz:7"), btn("2 hafta", "se:pz:14")]]
    if active:
        rows.append([btn("▶️ Pauzani tugatish", "se:pz:0")])
    return text, rows


@router.callback_query(F.data == "pz:open")
async def cb_pause_open(cb: CallbackQuery):
    await cb.answer()
    text, rows = pause_text_rows()
    await messenger.send(text, "info", InlineKeyboardMarkup(inline_keyboard=rows + [[BACK]]), bind_trigger=False)


@router.callback_query(F.data == "se:pause")
async def cb_pause(cb: CallbackQuery):
    text, rows = pause_text_rows()
    await nav(cb, text, rows + [[BACK]])


@router.callback_query(F.data.regexp(r"^se:pz:\d+$"))
async def cb_pause_set(cb: CallbackQuery):
    days = int(cb.data.split(":")[2])
    sv.end_pause() if days == 0 else sv.set_pause(days)
    await cb.answer("Saqlandi")
    import jobs
    await jobs.schedule_today()
    today = app.today()
    if db.get_setting(f"journal_{today.isoformat()}"):
        await journal.sync(today)
    text, rows = pause_text_rows()
    kb = InlineKeyboardMarkup(inline_keyboard=rows + [[BACK]])
    await cb.message.edit_text(text, reply_markup=messenger.with_delete(kb))


# ------------------------------------------------------------------ ma'lumotlar

class Wipe(StatesGroup):
    waiting = State()


def make_backup() -> str:
    """Bazaning izchil nusxasini vaqtincha faylga yozadi (sqlite backup API)."""
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db.backup_to(db.path(), tmp)
    return tmp


async def send_backup(caption: str = "📤 Zaxira nusxa"):
    tmp = make_backup()
    try:
        name = f"altronbek_{app.today().isoformat()}.db"
        await app.bot.send_document(app.CHAT_ID, FSInputFile(tmp, filename=name), caption=caption)
        db.set_setting("last_backup", app.now().strftime("%d.%m.%Y %H:%M"))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _csv(headers: list[str], rows: list[list]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")


@router.callback_query(F.data == "se:data")
async def cb_data(cb: CallbackQuery):
    auto = db.get_setting("auto_backup", "1") == "1"
    await nav(
        cb,
        f"🗂 <b>Ma'lumotlar</b>\n\nOxirgi zaxira: {app.esc(db.get_setting('last_backup', 'hali yo‘q'))}\n"
        f"Haftalik avtomatik zaxira (yakshanba 21:00): <b>{'yoqilgan' if auto else 'o‘chirilgan'}</b>\n"
        "Zaxiradan tiklash: /tiklash",
        [
            [btn("📤 Zaxira nusxa", "se:bk"), btn("📥 Zaxiradan tiklash", "rs:start")],
            [btn("📊 CSV eksport", "se:csv")],
            [btn("🔕 Avto-zaxirani o'chirish" if auto else "🔔 Avto-zaxirani yoqish", "se:abk")],
            [btn("🗑 Hammasini o'chirish", "se:wipe")],
            [BACK],
        ],
    )


@router.callback_query(F.data == "se:bk")
async def cb_backup(cb: CallbackQuery):
    await cb.answer("Yuborilmoqda...")
    await send_backup()


@router.callback_query(F.data == "se:abk")
async def cb_auto_backup(cb: CallbackQuery):
    db.set_setting("auto_backup", "0" if db.get_setting("auto_backup", "1") == "1" else "1")
    await cb_data(cb)


@router.callback_query(F.data == "se:csv")
async def cb_csv(cb: CallbackQuery):
    await cb.answer("Yuborilmoqda...")
    w = db.q("SELECT at, kg, is_primary FROM weight_log ORDER BY at")
    b = db.q("SELECT name, day, month, year FROM birthdays ORDER BY month, day, name")
    s = db.q("SELECT bed_confirmed_at, sleep_start, wake_at, duration_min, wake_source FROM sleep_log ORDER BY id")
    o = db.q("SELECT date, title, status, late_minutes, points FROM occurrences WHERE prayer IS NULL ORDER BY date, scheduled_at")
    n = db.q("SELECT date, text, created_at FROM notes ORDER BY id")
    ex = db.q(
        "SELECT e.created_at, ss.name AS sname, ss.type AS stype, e.title, e.amount, e.payer, "
        "e.qty, e.unit, e.unit_price FROM expenses e LEFT JOIN sessions ss ON ss.id = e.session_id ORDER BY e.id"
    )
    ch_rows = db.q(
        "SELECT c.title AS ctitle, t.title AS ttitle, l.log_date, l.value, l.status "
        "FROM challenge_logs l JOIN challenges c ON c.id = l.challenge_id "
        "JOIN challenge_tasks t ON t.id = l.task_id ORDER BY l.log_date, l.id"
    )
    fn_rows = db.q(
        "SELECT tx.created_at, tx.category, tx.amount, a1.name AS from_acc, a2.name AS to_acc, tx.note "
        "FROM finance_transactions tx "
        "LEFT JOIN finance_accounts a1 ON a1.id = tx.from_account_id "
        "LEFT JOIN finance_accounts a2 ON a2.id = tx.to_account_id ORDER BY tx.id"
    )
    files = [
        ("vazn.csv", ["vaqt", "kg", "asosiy"], [[r["at"], r["kg"], r["is_primary"]] for r in w]),
        ("tugilgan_kunlar.csv", ["ism", "kun", "oy", "yil"], [[r["name"], r["day"], r["month"], r["year"] or ""] for r in b]),
        ("uyqu.csv", ["yotish_tasdiq", "uyqu_boshi", "uyg'onish", "daqiqa", "manba"],
         [[r["bed_confirmed_at"], r["sleep_start"], r["wake_at"], r["duration_min"], r["wake_source"]] for r in s]),
        ("reja.csv", ["sana", "nomi", "holat", "kechikish_daq", "ball"],
         [[r["date"], r["title"], r["status"], r["late_minutes"], r["points"]] for r in o]),
        ("izohlar.csv", ["sana", "matn", "yaratilgan"], [[r["date"], r["text"], r["created_at"]] for r in n]),
        ("xarajatlar.csv", ["vaqt", "sessiya", "tur", "nomi", "summa", "tolovchi", "miqdor", "birlik", "birlik_narx"],
         [[r["created_at"], r["sname"] or "", r["stype"] or "", r["title"], r["amount"], r["payer"],
           r["qty"] if r["qty"] is not None else "", r["unit"] or "", r["unit_price"] if r["unit_price"] is not None else ""]
          for r in ex]),
        ("chelenjlar.csv", ["sana", "chelenj", "vazifa", "qiymat", "holat"],
         [[r["log_date"], r["ctitle"], r["ttitle"], r["value"], r["status"]] for r in ch_rows]),
        ("moliya_amaliyotlar.csv", ["vaqt", "tur", "summa", "qayerdan", "qayerga", "izoh"],
         [[r["created_at"], r["category"], r["amount"], r["from_acc"] or "", r["to_acc"] or "", r["note"] or ""]
          for r in fn_rows]),
    ]
    for name, headers, rows in files:
        await app.bot.send_document(app.CHAT_ID, BufferedInputFile(_csv(headers, rows), filename=name),
                                    caption=f"{name}: {len(rows)} qator")


@router.callback_query(F.data == "se:wipe")
async def cb_wipe(cb: CallbackQuery):
    await nav(cb, "⚠️ <b>Hammasini o'chirish</b>\n\nReja tarixi, ballar, uyqu, vazn, tug'ilgan kunlar, qazolar va "
                  "maxsus eslatmalar o'chadi. Sozlamalar (shahar va h.k.) va standart reja qoladi.\n"
                  "Bu amalni qaytarib bo'lmaydi. Avval zaxira nusxa oling.",
              [[btn("Davom etish", "se:wipe2")], [btn("❌ Bekor", "se:data")]])


@router.callback_query(F.data == "se:wipe2")
async def cb_wipe2(cb: CallbackQuery, state: FSMContext):
    await cb.answer()
    await state.clear()
    await state.set_state(Wipe.waiting)
    await common.ask(state, f"Tasdiqlash uchun <code>{WIPE_WORD}</code> deb yozing:")


@router.message(Wipe.waiting)
async def process_wipe(message: Message, state: FSMContext):
    await common.track_user(state, message)
    if (message.text or "").strip() != WIPE_WORD:
        await messenger.send(f"Tasdiqlanmadi. <code>{WIPE_WORD}</code> deb yozing yoki ❌ Bekor bosing.",
                             "confirm", bind_trigger=False)
        return
    for table in ("occurrences", "qazo", "notes", "checkpoint_status", "overrides", "sleep_log", "weight_log",
                  "birthdays", "birthday_notices", "msg_log", "cleanup_events", "checkpoints",
                  "expense_splits", "expenses", "sessions",
                  "challenge_freezes", "challenge_bonuses", "challenge_logs", "challenge_tasks", "challenges",
                  "market_logs", "market_basket_items", "market_baskets", "market_items", "market_locations",
                  "finance_transactions", "finance_recurring", "finance_loans", "finance_debts", "finance_accounts"):
        db.ex(f"DELETE FROM {table}")
    db.ex("DELETE FROM finance_categories WHERE is_default = 0")
    db.ex("UPDATE finance_categories SET usage_count = 0, is_active = 1")
    if "finance" in app.OPTIONAL:
        app.OPTIONAL["finance"].seed_finance_categories()
    db.ex("DELETE FROM reminders WHERE source = 'custom'")
    db.ex("UPDATE reminders SET mode = 'required', off_until = NULL")
    db.ex("DELETE FROM settings WHERE key LIKE 'journal_%' OR key LIKE 'trg_%' OR key LIKE 'fwarn_%'")
    for key in ("pause_until", "weight_prompt_until", "weight_pending", "last_archive"):
        db.del_setting(key)
    await common.clear_prompts(state)
    await state.clear()
    import jobs
    await jobs.schedule_today()
    await messenger.send("🗑 Barcha ma'lumotlar o'chirildi.", "confirm", bind_trigger=False)


async def weekly_backup():
    if db.get_setting("auto_backup", "1") == "1":
        try:
            await send_backup("📤 Haftalik avtomatik zaxira")
        except Exception as e:
            app.log.error(f"Zaxirada xatolik: {e}")
    # 30 kundan eski xatolar logini tozalash
    try:
        cutoff = (app.now() - timedelta(days=30)).isoformat()
        db.ex("DELETE FROM system_error_logs WHERE occurred_at < ?", (cutoff,))
    except Exception as e:
        app.log.error(f"Eski loglarni tozalashda xatolik: {e}")


def register_jobs(scheduler):
    scheduler.add_job(weekly_backup, CronTrigger(day_of_week="sun", hour=22, minute=0),
                      id="weekly_backup", replace_existing=True)
