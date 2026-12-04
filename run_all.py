"""
AltronBek 3.5.1 barcha funksiyalari uchun tezkor avtomatik testlar (FakeScheduler + set_time mock, 0 kutish):
1. Smoke, OwnerOnly, Stale Epoch, 0% Hardcode + Standart kategoriyalar va /holat (3.5.1, sxema v5)
2. Eslatmalar (`note`, ixtiyoriy 'Boraman', /shahar, /izohlar) va Kunlik jurnal
3. 3.1/3.2 Regressiya: Tungi uyqu oqimi, Ob-havo moduli va Xarajatlar kalkulyatori
4. Chelenj Dvigateli (3.5 + 3.5.1):
   - Dinamik FSM CRUD, 4 vazifa turi (`binary`, `numeric`, `weekly_quota`, `schedule`), 30 kunlik uzluksizlik, `scoring.py`
   - 3.5.1: Boshlanish sanasi («🟢 Bugundan» / «⏳ Ertadan» — bugungi 21:45 da hisoblanmasligi va uzilish yozilmasligi)
   - 3.5.1: «🧊 Muzlatish (Skip Day)» — har bir chelenjda ko'pi bilan 2 marta dam/skip kuni
5. Universal Moliya Tizimi (3.5 asosi):
   - Hisoblar, Minglik va `500` tasdig'i, Kreditlar `'paid'` lifecycle, Qarzlar `'settled'` lifecycle,
     Kvartira 8–15 qisman to'lov, Kredit karta 5/7/8 <=17:00 ogohlantirish, `<=3 kun` filtri, Start-up sync, `06:30` xulosa
6. 3.5.1 — Kategoriyalar, Tizimli integratsiya, «📜 Tarix» sahifalash, 1 daqiqalik «↩️ Undo» va 90 kunlik Avto-Arxiv + VACUUM:
   - Standart va tizimli kategoriyalar + dinamik CRUD (`[➕ Yangi kategoriya]`, `[⚙️ Tahrirlash]`, tizimli himoyasi)
   - Chiqim: «🏦 Kredit to'lovi», «🏠 Ijara/Kvartira», «🤝 Qarzni qaytarish» va Kirim: «🤝 Qarz qaytishi»
   - 1 daqiqalik «↩️ Bekor qilish» (balans + kredit qoldig'ini qaytarish va 60s dan keyin rad etish)
   - «📜 Tarix» (`fn:hist:0` / `fn:hist:1`) In-place pagination (`⬅️ Oldingi` / `Keyingi ➡️`)
   - Har 90 kunda Avto-Arxiv (JSON + CSV Telegramga zaxira, o'chirish, `VACUUM;` va karta/naqd balanslar daxlsizligi)
7. Qo'shimcha qulayliklar (`!` tezkor qayd, `feat_cleanup.py` In-place UX, 28/29/30/31 sanalar, Qazo, CSV eksport)
8. Tranzaksiyali baza migratsiyasi (`v4 -> v5`, `.pre-v5.bak`, atomik ROLLBACK) va `/tiklash`
"""

import asyncio
import os
import sqlite3
import sys
import tempfile
from datetime import date, datetime

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

from harness import TZ, Harness

import app
import db
import feat_calculator as calc
import feat_challenges as ch
import feat_common as common
import feat_finance as fin
import feat_qazo
import feat_reminders
import feat_summary
import jobs
import messenger
import scoring
import services as sv

PASSED = 0
FAILED = 0


def check(cond: bool, label: str):
    global PASSED, FAILED
    if cond:
        PASSED += 1
    else:
        FAILED += 1
        print(f"  [FAIL] {label}")


def _btn_callbacks(reply_markup) -> list[str]:
    if not reply_markup or not getattr(reply_markup, "inline_keyboard", None):
        return []
    return [b.callback_data for row in reply_markup.inline_keyboard for b in row if getattr(b, "callback_data", None)]


def _btn_texts(reply_markup) -> list[str]:
    if not reply_markup or not getattr(reply_markup, "inline_keyboard", None):
        return []
    return [b.text for row in reply_markup.inline_keyboard for b in row]


async def test_1_smoke_security_zero_hardcode():
    print("1. Smoke, xavfsizlik, 0% hardcode + standart kategoriyalar va /holat (3.7, sxema v7)...")
    h = Harness()
    await h.boot()

    # Foydalanuvchi shaxsiy hisoblari, chelenjlari, kredit, qarz va bozorlik yozuvlari 0% hardcode bo'lishi shart!
    for tbl in ("challenges", "challenge_tasks", "challenge_logs", "challenge_freezes",
                "finance_accounts", "finance_debts", "finance_loans",
                "finance_recurring", "finance_transactions",
                "market_locations", "market_items", "market_baskets", "market_basket_items", "market_logs",
                "health_courses", "health_course_items", "system_error_logs", "api_cache"):
        cnt = db.q1(f"SELECT COUNT(*) AS c FROM {tbl}")["c"]
        check(cnt == 0, f"0% hardcode: `{tbl}` jadvali bo'sh (0 yozuv)")

    # Standart va tizimli kategoriyalar esa bazaga xavfsiz seed qilingan bo'lishi kerak
    exp_cats = fin.list_categories("expense")
    inc_cats = fin.list_categories("income")
    check(len(exp_cats) == 11 and len(inc_cats) == 6,
          "Standart + tizimli kategoriyalar yuklangan (11 ta chiqim, 6 ta kirim)")

    before = len(h.session.calls)
    await h.say("/start", user_id=999999)
    check(len(h.session.calls) == before, "Begona user update'i jimgina tashlanadi")

    await h.say("/holat")
    _, m = h.last_bot_msg()
    check("AltronBek 4.0.1" in m["text"], "/holat 4.0.1 versiyani ko'rsatadi")
    check("sxema v13" in m["text"], "/holat sxema v13 ni ko'rsatadi")
    check(all(k in m["text"] for k in ("weather", "calculator", "challenges", "finance", "market", "health", "education", "uni", "ai", "profile")),
          "Barcha ixtiyoriy modullar (weather, calculator, challenges, finance, market, health, education, uni, ai, profile) yuklangan")
    check("/data" in m["text"] and "Diqqat" in m["text"], "/data ichida bo'lmasa Volume ogohlantiradi")

    await h.say("/bugun")
    mid, _ = h.last_bot_msg()
    old_dt = datetime(2026, 10, 25, 10, 0, tzinfo=TZ)
    await h.press(mid, "ql:list", sent_at=old_dt)
    check(any("oldingi baza/versiyadan" in (a["text"] or "") for a in h.session.cb_answers), "Stale tugma bloklanadi")
    h.cleanup()


async def test_2_journal_and_reminders():
    print("2. Eslatmalar (`note`, ixtiyoriy 'Boraman', /shahar, /izohlar) va Kunlik jurnal...")
    h = Harness()
    await h.boot()

    yotish = db.q1("SELECT * FROM reminders WHERE slug = 'yotish'")
    occ_y = feat_reminders.schedule_reminder_today(yotish, app.today())
    h.set_time(2026, 10, 26, 22, 1)
    await feat_reminders.send_reminder(occ_y)
    _, y_msg = h.last_bot_msg()
    check("Ertaga bomdodga turish uchun muhim" in y_msg["text"], "Eslatma xabarida `note` ko'rsatiladi")
    check(any("Uxladim / Yotdim" in t for t in _btn_texts(y_msg["reply_markup"])),
          "Yotish eslatmasida «😴 Uxladim / Yotdim» tugmasi chiqadi")

    zal = db.q1("SELECT * FROM reminders WHERE slug = 'zal' AND weekday = 0")
    zal_occ = feat_reminders.schedule_reminder_today(zal, app.today())
    h.set_time(2026, 10, 26, 9, 10)
    await feat_reminders.send_reminder(zal_occ)
    zal_mid, _ = h.last_bot_msg()
    await h.press(zal_mid, f"done:{zal_occ}")
    check(zal_mid in h.session.deleted_ids, "Javob berilgan oddiy eslatma xabari o'chirildi")
    j_mid = int(db.get_setting(f"journal_{app.today().isoformat()}"))
    check("+10" in h.session.messages[j_mid]["text"], "Jurnalda bajarilgan ish va ball bor")

    h.set_time(2026, 10, 27, 17, 50)
    feat_reminders.set_mode("s:basseyn", "optional")
    await jobs.schedule_today()
    bas_occ = db.q1("SELECT id FROM occurrences WHERE date = '2026-10-27' AND title = 'Basseyn'")["id"]
    h.set_time(2026, 10, 27, 18, 0)
    await feat_reminders.send_reminder(bas_occ)
    opt_mid, _ = h.last_bot_msg()
    await h.press(opt_mid, f"opt:plan:{bas_occ}")
    check(h.scheduler.get_job(f"rem_plan_{bas_occ}") is not None, "Ixtiyoriy 'Boraman' uchun 19:00 ga job qo'yildi")
    h.cleanup()


async def test_3_sleep_weather_calculator_regression():
    print("3. 3.1/3.2 Regressiya: Uyqu oqimi, Ob-havo va Xarajatlar kalkulyatori...")
    h = Harness()
    h.set_time(2026, 10, 26, 20, 45)
    await h.boot()

    yotish = db.q1("SELECT * FROM reminders WHERE slug = 'yotish'")
    occ_id = sv.ensure_occurrence(yotish, app.today())
    await h.say("/uyqu")
    sleep_mid, _ = h.last_bot_msg()
    check(h.scheduler.get_job(f"rem_{occ_id}") is None, "22:00 dan avval uyqu chaqirilganda 22:00 job bekor bo'ldi")
    await h.press(sleep_mid, "sl:bed")
    check(_btn_callbacks(h.session.messages[sleep_mid]["reply_markup"]) == ["wk:0"],
          "Uyqu xabari joyida «☀️ Uyg'ondim» ga aylandi")
    h.set_time(2026, 10, 27, 5, 45)
    await h.press(sleep_mid, "wk:0")
    check(db.q1("SELECT duration_min FROM sleep_log ORDER BY id DESC LIMIT 1")["duration_min"] == 520,
          "Uyqu davomiyligi 520 daq hisoblandi")

    await h.say(common.T_WEATHER)
    _, wx_msg = h.last_bot_msg()
    check("Open-Meteo.com" in wx_msg["text"] and "Shamol kuchli, qo'lqop oling" in wx_msg["text"],
          "Ob-havo kiyim tavsiyasi va Open-Meteo.com ishlayapti")

    await h.say("450000 / 4")
    _, qm = h.last_bot_msg()
    check("112 500 so'm" in qm["text"], "Kalkulyator tezkor bo'lish `450000 / 4` ishlayapti")

    await h.say(common.T_CALC)
    c_mid, _ = h.last_bot_msg()
    await h.press(c_mid, "ca:new:trip")
    await h.say("Men, Ali, Vali")
    t_sid = db.q1("SELECT id FROM sessions WHERE type = 'trip' ORDER BY id DESC LIMIT 1")["id"]
    await h.say("Benzin 150 Men\nYo'l 50 Ali")
    st_trip = calc.compute_settlement(t_sid)
    check(st_trip["share"] == {"Men": 66600, "Ali": 66700, "Vali": 66700},
          "Safar 100 so'm yaxlitlash va eng ko'p to'lagan qoldig'i saqlangan")
    h.cleanup()


async def test_4_challenge_engine_3_5_and_3_5_1():
    print("4. Chelenj Dvigateli (3.5 + 3.5.1: «🟢 Bugundan» / «⏳ Ertadan» va «🧊 Muzlatish (Skip Day)» max 2)...")
    h = Harness()
    h.set_time(2026, 10, 26, 10, 0)  # Dushanba (mon), 2026-10-26
    await h.boot()

    # A) «🟢 Bugundan» varianti orqali 4 xil vazifa turiga ega 30 kunlik chelenj yaratish
    await h.say(common.T_CHALLENGES)
    ch_mid, ch_home = h.last_bot_msg()
    check("Hozir faol chelenj yo'q" in ch_home["text"], "Boshlang'ich holatda chelenjlar ro'yxati bo'sh")

    await h.press(ch_mid, "ch:new")
    await h.say("Kuzgi Intizom")
    await h.press(ch_mid, "ch:dur:30")
    start_cbs = _btn_callbacks(h.session.messages[ch_mid]["reply_markup"])
    check("ch:st:today" in start_cbs and "ch:st:tomorrow" in start_cbs,
          "Yangi chelenjda «🟢 Bugundan» va «⏳ Ertadan» tugmalari ko'rsatildi")
    await h.press(ch_mid, "ch:st:today")
    await h.say("Tonggi zikr")
    await h.press(ch_mid, "ch:tt:binary")

    cid = db.q1("SELECT id FROM challenges WHERE title = 'Kuzgi Intizom'")["id"]
    check(cid is not None, "FSM orqali «🟢 Bugundan» 30 kunlik chelenj yaratildi")

    # 2-vazifa: numeric ("Kitob o'qish", 20 bet)
    await h.press(ch_mid, f"ch:addt:{cid}")
    await h.say("Kitob o'qish")
    await h.press(ch_mid, "ch:tt:numeric")
    await h.say("20 bet")

    # 3-vazifa: weekly_quota ("BMI mashq", haftada 3 kun)
    await h.press(ch_mid, f"ch:addt:{cid}")
    await h.say("BMI mashq")
    await h.press(ch_mid, "ch:tt:weekly_quota")
    await h.say("3")

    # 4-vazifa: schedule ("Sport zali", Du-Chor-Ju -> mon,wed,fri)
    await h.press(ch_mid, f"ch:addt:{cid}")
    await h.say("Sport zali")
    await h.press(ch_mid, "ch:tt:schedule")
    await h.press(ch_mid, "ch:sdok")

    tasks = {t["task_type"]: t for t in db.q("SELECT * FROM challenge_tasks WHERE challenge_id = ?", (cid,))}
    check(set(tasks) == {"binary", "numeric", "weekly_quota", "schedule"},
          "Barcha 4 turdagi vazifa (`binary`, `numeric`, `weekly_quota`, `schedule`) dinamik qo'shildi")

    # B) 1-kun vazifalari va scoring.py bonus balli
    pts_before = scoring.day_summary(app.today())["points"]
    await h.press(ch_mid, f"ch:tg:{tasks['binary']['id']}:o")
    await h.press(ch_mid, f"ch:num:{tasks['numeric']['id']}:o")
    await h.press(ch_mid, f"ch:nq:{tasks['numeric']['id']}:+10:o")
    await h.press(ch_mid, f"ch:num:{tasks['numeric']['id']}:o")
    await h.say("+10")
    await h.press(ch_mid, f"ch:tg:{tasks['schedule']['id']}:o")
    pts_after = scoring.day_summary(app.today())["points"]
    check(pts_after == pts_before + scoring.DEFAULT_CHALLENGE_BONUS,
          "Kunlik barcha talab qilingan vazifalar yopilganda `scoring.py` +10 bonus ball qo'shdi")
    await h.press(ch_mid, f"ch:tg:{tasks['weekly_quota']['id']}:o")

    # C) 3.5.1 — «⏳ Ertadan» varianti: start_date ertangi kun bo'lsin, bugungi 21:45 da hisoblanmasin va uzilish yozilmasin!
    await h.press(ch_mid, "ch:home")
    await h.press(ch_mid, "ch:new")
    await h.say("Ertangi Yugurish")
    await h.press(ch_mid, "ch:dur:14")
    await h.press(ch_mid, "ch:st:tomorrow")
    await h.say("3 km yugurish")
    await h.press(ch_mid, "ch:tt:binary")

    tom_row = db.q1("SELECT * FROM challenges WHERE title = 'Ertangi Yugurish'")
    tom_cid = tom_row["id"]
    check(tom_row["start_date"] == "2026-10-27", "«⏳ Ertadan» tanlanganda `start_date` ertangi kun (`2026-10-27`) bo'ldi")

    prog_today_tom = ch.challenge_progress(tom_cid, date(2026, 10, 26))
    check(prog_today_tom["not_started"] is True and prog_today_tom["incomplete_days"] == 0,
          "Bugun «Ertadan» chelenji hali boshlanmagan va uzilish/jarima yozilmagan (`incomplete_days = 0`)")

    # Bugun 21:45 kechki xulosa: «Kuzgi Intizom» chiqadi, lekin «Ertangi Yugurish» kirmaydi!
    h.set_time(2026, 10, 26, 21, 45)
    await feat_summary.send_evening()
    _, eve_d1 = h.last_bot_msg()
    check("Kuzgi Intizom" in eve_d1["text"] and "Ertangi Yugurish" not in eve_d1["text"],
          "Bugungi 21:45 kechki xulosada «⏳ Ertadan» chelenji hisoblanmadi")

    # Ertaga (`2026-10-27`) o'tganda 1-kun sifatida faollashadi va uzilish = 0!
    h.set_time(2026, 10, 27, 10, 0)
    prog_tom_d1 = ch.challenge_progress(tom_cid, date(2026, 10, 27))
    check(prog_tom_d1["not_started"] is False and prog_tom_d1["day_index"] == 1 and prog_tom_d1["incomplete_days"] == 0,
          "Ertasi kuni chelenj 1/14-kun sifatida uzilishsiz boshlandi")

    # D) 3.5.1 — «🧊 Muzlatish (Skip Day)»: ko'pi bilan 2 marta!
    # 1-muzlatish (`2026-10-27`)
    await h.press(ch_mid, f"ch:open:{tom_cid}")
    check(f"ch:frz:{tom_cid}:o" in _btn_callbacks(h.session.messages[ch_mid]["reply_markup"]),
          "Chelenj ekranida «🧊 Muzlatish (Skip Day)» tugmasi chiqdi")
    await h.press(ch_mid, f"ch:frz:{tom_cid}:o")
    ev_f1 = ch.evaluate_day(tom_cid, date(2026, 10, 27))
    check(ev_f1["day_status"] == "frozen" and ev_f1["frozen"] is True, "1-kun muvaffaqiyatli muzlatildi (`1/2`)")

    # 2-muzlatish (`2026-10-28`)
    h.set_time(2026, 10, 28, 12, 0)
    await h.press(ch_mid, f"ch:open:{tom_cid}")
    await h.press(ch_mid, f"ch:frz:{tom_cid}:o")
    prog_f2 = ch.challenge_progress(tom_cid, date(2026, 10, 28))
    check(prog_f2["freezes_used"] == 2 and prog_f2["frozen_days"] == 2 and prog_f2["incomplete_days"] == 0,
          "2-kun ham muzlatildi (`2/2`), ikkala muzlatilgan kun uzilish deb yozilmadi")

    # 3-urinish (`2026-10-29`): limit 2/2 to'lgani uchun rad etilishi SHART!
    h.set_time(2026, 10, 29, 12, 0)
    await h.press(ch_mid, f"ch:open:{tom_cid}")
    check(f"ch:frz:{tom_cid}:o" not in _btn_callbacks(h.session.messages[ch_mid]["reply_markup"]),
          "Limit 2/2 to'lgach 3-kunda «🧊 Muzlatish» tugmasi chiqmaydi")
    await h.press(ch_mid, f"ch:frz:{tom_cid}:o")  # to'g'ridan-to'g'ri callback yuborsak ham bloklaydi
    check(any("Muzlatish limiti tugagan" in (a["text"] or "") for a in h.session.cb_answers),
          "3-marta muzlatish urinishi `Muzlatish limiti tugagan` alert bilan rad etildi")

    # 4-kun (`2026-10-30`) ga o'tganda: 1 va 2-kunlar muzlatilgan (uzilish emas), faqat 3-kun `incomplete_days = 1`!
    h.set_time(2026, 10, 30, 12, 0)
    prog_d4_tom = ch.challenge_progress(tom_cid, date(2026, 10, 30))
    check(prog_d4_tom["frozen_days"] == 2 and prog_d4_tom["incomplete_days"] == 1,
          "Muzlatilgan 2 kun uzilishga kirmadi, faqat muzlatilmagan 3-kun «to'liq emas» deb yozildi")

    # E) 30 kunlik davomiylik qoidasi + tahrirlash + `completed` / `cancelled`
    prog_main = ch.challenge_progress(cid, date(2026, 10, 30))
    check(prog_main["day_index"] == 5 and prog_main["complete_days"] == 1 and prog_main["incomplete_days"] == 3,
          "Asosiy chelenj o'tkazib yuborilgan kunlarda noldan boshlanmadi (5/30-kun davom etmoqda)")

    h.set_time(2026, 11, 26, 9, 0)
    ch.sync_lifecycle(app.today())
    check(db.q1("SELECT status FROM challenges WHERE id = ?", (cid,))["status"] == "completed",
          "30 kunlik muddat tugagach chelenj avtomatik `completed` holatiga o'tdi")

    await h.press(ch_mid, f"ch:stop:{tom_cid}")
    await h.press(ch_mid, f"ch:stopok:{tom_cid}")
    check(db.q1("SELECT status FROM challenges WHERE id = ?", (tom_cid,))["status"] == "cancelled",
          "Chelenjni to'xtatish (`cancelled`) ishlaydi")
    h.cleanup()


async def test_5_finance_engine_3_5():
    print("5. Universal Moliya Tizimi (3.5 asosi: Smart Lifecycle, Partial Payment, 5/7/8 <=17:00, <=3 kun, Sync)...")
    h = Harness()
    h.set_time(2026, 11, 5, 9, 30)
    await h.boot()

    # A) Start-up sync
    await fin.startup_sync()
    sync_mid, sync_msg = h.last_bot_msg()
    cbs = _btn_callbacks(sync_msg["reply_markup"])
    check("Start-up sync" in sync_msg["text"] and {"fn:sync:ok", "fn:add", "fn:home"}.issubset(set(cbs)),
          "Start-up sync xabari va [✅ To'g'ri / ➕ Qo'shish / ✏️ Tahrirlash] tugmalari yuborildi")
    await h.press(sync_mid, "fn:sync:ok")
    check("tasdiqlandi" in h.session.messages[sync_mid]["text"], "`[✅ To'g'ri]` bosilganda xabar joyida tasdiqlandi")

    # B) Hisoblar va Minglik + `500` tasdig'i
    await h.say(common.T_FINANCE)
    fn_mid, _ = h.last_bot_msg()
    check("fn:hist:0" in _btn_callbacks(h.session.messages[fn_mid]["reply_markup"]),
          "Moliya bosh menyusida «📜 Tarix» inline tugmasi mavjud")
    await h.press(fn_mid, "fn:accs")

    await h.press(fn_mid, "fn:anew")
    await h.say("Hamyon")
    await h.press(fn_mid, "fn:at:cash")
    await h.say("500")
    check("fn:cf:500000" in _btn_callbacks(h.session.messages[fn_mid]["reply_markup"]),
          "Moliya Minglik qoidasi: `500` kiritilganda `500 000` / `50 000` / `500` tasdig'i so'raldi")
    await h.press(fn_mid, "fn:cf:500000")

    await h.press(fn_mid, "fn:anew")
    await h.say("Asosiy karta")
    await h.press(fn_mid, "fn:at:debit")
    await h.say("8600")
    await h.say("1.5mln")
    deb_acc = db.q1("SELECT * FROM finance_accounts WHERE name = 'Asosiy karta'")
    check(deb_acc["balance"] == 1_500_000 and deb_acc["last_4"] == "8600", "Debet karta (*8600, 1 500 000) yaratildi")

    cc_id = fin.create_account("Kredit karta", "credit", balance=3_000_000, credit_limit=5_000_000, last_4="4411")

    # Chiqim amaliyoti (kategoriya tanlash + `25 -> 25 000`)
    food_cat = db.q1("SELECT id FROM finance_categories WHERE type = 'expense' AND name = 'Oziq-ovqat/Bozorlik'")["id"]
    await h.press(fn_mid, "fn:home")
    await h.press(fn_mid, "fn:tx:exp")
    await h.press(fn_mid, f"fn:txa1:{deb_acc['id']}")
    await h.press(fn_mid, f"fn:txc:{food_cat}")
    await h.say("25")  # 25 -> 25 000!
    await h.press(fn_mid, "fn:txsave")
    deb_after = db.q1("SELECT balance, usage_count FROM finance_accounts WHERE id = ?", (deb_acc["id"],))
    check(deb_after["balance"] == 1_475_000 and deb_after["usage_count"] == 1,
          "Chiqimda kategoriya + `25 -> 25 000` Minglik ishladi, balans va `usage_count` yangilandi")

    # C) Kredit karta ogohlantirishlari: 5, 7 va 8-sanalarda (8-sanada <= 17:00!)
    check(await fin.check_finance_alerts() >= 1, "5-sanada kredit karta ogohlantirishi yuborildi")
    h.set_time(2026, 11, 6, 10, 0)
    check(await fin.check_finance_alerts() == 0, "6-sanada kredit karta ogohlantirishi yuborilmadi")
    h.set_time(2026, 11, 7, 10, 0)
    check(await fin.check_finance_alerts() == 1, "7-sanada kredit karta ogohlantirishi yuborildi")
    h.set_time(2026, 11, 8, 17, 30)
    check(await fin.check_finance_alerts() == 0, "8-sana 17:00 dan keyin ogohlantirish to'xtadi")
    h.set_time(2026, 11, 8, 15, 0)
    check(await fin.check_finance_alerts() == 1, "8-sana 15:00 da (<= 17:00) yakuniy ogohlantirish ketdi")
    db.ex("UPDATE finance_accounts SET balance = 5000000 WHERE id = ?", (cc_id,))

    # D) Kreditlar Smart Lifecycle (`status = 'paid'`)
    h.set_time(2026, 11, 5, 10, 0)
    lid = fin.create_loan("Avtokredit", 2_000_000, 800_000, 400_000, 8, 5, remaining_installments=2,
                          grace_deadline_day=8, grace_deadline_time="17:00")
    fin.pay_loan(lid, 400_000, from_account_id=deb_acc["id"])
    h.set_time(2026, 12, 5, 10, 0)
    r2 = fin.pay_loan(lid, 400_000, from_account_id=deb_acc["id"])
    check(r2["status"] == "paid" and r2["remaining_debt"] == 0 and r2["remaining_installments"] == 0,
          "Kredit yopilgach avtomatik `status = 'paid'` bo'ldi")
    h.set_time(2027, 1, 5, 9, 30)
    check(await fin.check_finance_alerts() == 0, "`paid` kredit qayta eslatilmadi")

    # E) Qarzlar `'settled'` lifecycle va `<= 3 kun` filtri
    h.set_time(2026, 11, 5, 11, 0)
    fin.create_debt("Sardor", +300_000, "2026-11-10")
    qarz_id = fin.create_debt("Akmal", -400_000, "2026-11-07")   # 2 kun
    fin.create_debt("Jasur", -200_000, "2026-11-12")             # 7 kun (> 3 kun)
    upc_titles = [u["title"] for u in fin.upcoming_payments(date(2026, 11, 5), max_days=3)]
    check(any("Akmal" in t for t in upc_titles) and not any("Jasur" in t for t in upc_titles),
          "Yaqin to'lovlar filtri FAQAT `<= 3 kun` qolgan to'lovni ko'rsatdi")
    fin.settle_debt(qarz_id, 400_000)
    check(db.q1("SELECT status FROM finance_debts WHERE id = ?", (qarz_id,))["status"] == "settled",
          "To'liq yopilgan qarz `status = 'settled'` ga o'tdi")

    # F) Davriy to'lov qisman to'lash + yangi oyda yangilanish + `06:30` Moliya bloki
    h.set_time(2026, 11, 6, 10, 0)
    rec_id = fin.create_recurring("Kvartira ijara", 500_000, 8, 15)
    fin.pay_recurring(rec_id, 200_000)
    pr2 = fin.pay_recurring(rec_id, 300_000)
    check(pr2["closed_this_month"] is True, "Kvartira qisman to'lovlar jamlanib 500 000 da yopildi")
    h.set_time(2026, 12, 6, 6, 30)
    await feat_summary.send_morning()
    morn_msgs = [h.session.messages[m]["text"] for m in h.live_bot_mids() if "Xayrli tong!" in h.session.messages[m]["text"]]
    check(len(morn_msgs) == 1 and "Moliya holati:" in morn_msgs[0] and "Kvartira ijara" in morn_msgs[0],
          "Yangi oyda Kvartira rejasi 0 dan yangilandi va 06:30 xulosada chiqdi")
    h.cleanup()


async def test_6_categories_systemic_history_undo_archive_3_5_1():
    print("6. 3.5.1 — Kategoriyalar CRUD, Tizimli kategoriyalar, 📜 Tarix sahifalash, ↩️ Undo (1 daq) va Avto-Arxiv + VACUUM...")
    h = Harness()
    h.set_time(2026, 11, 10, 10, 0, 0)
    await h.boot()

    card_id = fin.create_account("Uzcard", "debit", balance=3_000_000, last_4="7788")
    cash_id = fin.create_account("Naqd", "cash", balance=400_000)

    await h.say(common.T_FINANCE)
    fn_mid, _ = h.last_bot_msg()

    # A) Dinamik Kategoriyalar boshqaruvi (`[➕ Yangi kategoriya]`, `[⚙️ Tahrirlash]`, tizimli himoyasi)
    await h.press(fn_mid, "fn:cmng:exp:home")
    await h.press(fn_mid, "fn:cnew:exp:home")
    await h.say("☕ Qahva")
    qahva = db.q1("SELECT * FROM finance_categories WHERE name = 'Qahva' AND is_active = 1")
    check(qahva is not None and qahva["icon"] == "☕", "Yangi maxsus kategoriya (`☕ Qahva`) dinamik qo'shildi")

    await h.press(fn_mid, f"fn:cren:{qahva['id']}:exp:home")
    await h.say("🧋 Qahva va Choy")
    check(db.q1("SELECT name, icon FROM finance_categories WHERE id = ?", (qahva["id"],))["name"] == "Qahva va Choy",
          "Kategoriya nomi va ikonkasi tahrirlandi")

    await h.press(fn_mid, f"fn:cdel:{qahva['id']}:exp:home")
    check(db.q1("SELECT is_active FROM finance_categories WHERE id = ?", (qahva["id"],))["is_active"] == 0,
          "Foydalanuvchi kategoriyasi o'chirildi (arxivlandi)")

    sys_loan_cat = db.q1("SELECT * FROM finance_categories WHERE system_key = 'sys_loan'")
    await h.press(fn_mid, f"fn:cdel:{sys_loan_cat['id']}:exp:home")
    check(db.q1("SELECT is_active FROM finance_categories WHERE id = ?", (sys_loan_cat["id"],))["is_active"] == 1,
          "Tizimli kategoriyani (`🏦 Kredit to'lovi`) o'chirish himoyalangan")

    # B) TIZIMLI KATEGORIYALAR INTEGRATSIYASI (4 ta oqim)
    tbc_id = fin.create_loan("TBC", 1_500_000, 900_000, 300_000, 15, 5, remaining_installments=3)
    ishonch_id = fin.create_loan("Ishonch", 600_000, 200_000, 200_000, 20, 3, remaining_installments=1)
    owe_id = fin.create_debt("Vali", -250_000, "2026-11-20")     # men berishim kerak (I owe)
    haq_id = fin.create_debt("Olim", +180_000, "2026-11-18")     # menga berishlari kerak (Owe me)

    sys_rent_cat = db.q1("SELECT * FROM finance_categories WHERE system_key = 'sys_rent'")
    sys_dout_cat = db.q1("SELECT * FROM finance_categories WHERE system_key = 'sys_debt_out'")
    sys_din_cat = db.q1("SELECT * FROM finance_categories WHERE system_key = 'sys_debt_in'")

    # 1) Chiqim -> «🏦 Kredit to'lovi» -> TBC tanlash -> 300 000 to'lash
    await h.press(fn_mid, "fn:home")
    await h.press(fn_mid, "fn:tx:exp")
    await h.press(fn_mid, f"fn:txa1:{card_id}")
    await h.press(fn_mid, f"fn:txc:{sys_loan_cat['id']}")
    loan_btns = _btn_callbacks(h.session.messages[fn_mid]["reply_markup"])
    check(f"fn:txln:{tbc_id}" in loan_btns and f"fn:txln:{ishonch_id}" in loan_btns,
          "«🏦 Kredit to'lovi» tanlanganda faol kreditlar ro'yxati (`TBC`, `Ishonch`) chiqdi")
    await h.press(fn_mid, f"fn:txln:{tbc_id}")
    await h.press(fn_mid, "fn:txsok")  # 300 000 oylik to'lov

    tbc_after = db.q1("SELECT * FROM finance_loans WHERE id = ?", (tbc_id,))
    card_after_1 = db.q1("SELECT balance FROM finance_accounts WHERE id = ?", (card_id,))["balance"]
    check(tbc_after["remaining_debt"] == 600_000 and tbc_after["remaining_installments"] == 2 and card_after_1 == 2_700_000,
          "«🏦 Kredit to'lovi» TBC qarzini (900k->600k, 3->2 oy) va karta balansini (3m->2.7m) kamaytirdi")

    # 2) Chiqim -> «🏠 Ijara/Kvartira» -> 500 000 oylik rejadan 200 000 to'lash
    await h.press(fn_mid, "fn:home")
    await h.press(fn_mid, "fn:tx:exp")
    await h.press(fn_mid, f"fn:txa1:{card_id}")
    await h.press(fn_mid, f"fn:txc:{sys_rent_cat['id']}")
    await h.say("200")  # 200 -> 200 000
    rec_row = db.q1("SELECT * FROM finance_recurring WHERE status = 'active' ORDER BY id LIMIT 1")
    card_after_2 = db.q1("SELECT balance FROM finance_accounts WHERE id = ?", (card_id,))["balance"]
    check(rec_row["target_amount"] == 500_000 and rec_row["paid_amount_this_month"] == 200_000 and card_after_2 == 2_500_000,
          "«🏠 Ijara/Kvartira» 500 000 so'mlik oylik rejadan 200 000 chegirdi (qoldiq 300 000) va kartadan yechdi")

    # 3) Chiqim -> «🤝 Qarzni qaytarish» -> Vali (-250 000) ga 150 000 qaytarish
    await h.press(fn_mid, "fn:home")
    await h.press(fn_mid, "fn:tx:exp")
    await h.press(fn_mid, f"fn:txa1:{card_id}")
    await h.press(fn_mid, f"fn:txc:{sys_dout_cat['id']}")
    check(f"fn:txdb:{owe_id}" in _btn_callbacks(h.session.messages[fn_mid]["reply_markup"]),
          "«🤝 Qarzni qaytarish» da qarzdorliklar (`I owe`: Vali) ro'yxati chiqdi")
    await h.press(fn_mid, f"fn:txdb:{owe_id}")
    await h.say("150")  # 150 -> 150 000
    owe_after = db.q1("SELECT * FROM finance_debts WHERE id = ?", (owe_id,))
    card_after_3 = db.q1("SELECT balance FROM finance_accounts WHERE id = ?", (card_id,))["balance"]
    check(owe_after["amount"] == -100_000 and owe_after["status"] == "active" and card_after_3 == 2_350_000,
          "«🤝 Qarzni qaytarish» Vali qarzidan 150 000 chegirdi (-100 000 qoldi) va kartadan yechdi")

    # 4) Kirim -> «🤝 Qarz qaytishi» -> Olim (+180 000) haqini to'liq olish
    await h.press(fn_mid, "fn:home")
    await h.press(fn_mid, "fn:tx:inc")
    await h.press(fn_mid, f"fn:txa1:{card_id}")
    await h.press(fn_mid, f"fn:txc:{sys_din_cat['id']}")
    check(f"fn:txdb:{haq_id}" in _btn_callbacks(h.session.messages[fn_mid]["reply_markup"]),
          "Kirimda «🤝 Qarz qaytishi» tanlanganda haqlar (`Owe me`: Olim) ro'yxati chiqdi")
    await h.press(fn_mid, f"fn:txdb:{haq_id}")
    await h.press(fn_mid, "fn:txsok")  # 180 000 to'liq
    haq_after = db.q1("SELECT * FROM finance_debts WHERE id = ?", (haq_id,))
    card_after_4 = db.q1("SELECT balance FROM finance_accounts WHERE id = ?", (card_id,))["balance"]
    check(haq_after["amount"] == 0 and haq_after["status"] == "settled" and card_after_4 == 2_530_000,
          "«🤝 Qarz qaytishi» Olim haqini to'liq yopdi (`settled`) va kartaga +180 000 qo'shdi")

    # C) 1 DAQIQALIK BEKOR QILISH («↩️ Bekor qilish» — Undo)
    # 1) 60 soniya ichida Undo: Ishonch kreditini (200 000, oxirgi oy -> `paid`) to'lab, 30 soniyadan keyin bekor qilamiz!
    h.set_time(2026, 11, 10, 10, 5, 0)
    await h.press(fn_mid, "fn:home")
    await h.press(fn_mid, "fn:tx:exp")
    await h.press(fn_mid, f"fn:txa1:{card_id}")
    await h.press(fn_mid, f"fn:txc:{sys_loan_cat['id']}")
    await h.press(fn_mid, f"fn:txln:{ishonch_id}")
    await h.press(fn_mid, "fn:txsok")  # 200 000 -> Ishonch `status = 'paid'`, karta 2 330 000

    last_tx = db.q1("SELECT id FROM finance_transactions ORDER BY id DESC LIMIT 1")["id"]
    check(f"fn:undo:{last_tx}" in _btn_callbacks(h.session.messages[fn_mid]["reply_markup"])
          and h.scheduler.get_job(f"undo_exp_{last_tx}") is not None,
          "Tasdiq xabarida «↩️ Bekor qilish (1 daq)» tugmasi va 60 soniyalik job o'rnatildi")
    check(db.q1("SELECT status FROM finance_loans WHERE id = ?", (ishonch_id,))["status"] == "paid",
          "Undo'dan oldin Ishonch krediti `paid` bo'ldi")

    h.set_time(2026, 11, 10, 10, 5, 30)  # +30 soniya (<= 60s)
    await h.press(fn_mid, f"fn:undo:{last_tx}")
    ish_restored = db.q1("SELECT * FROM finance_loans WHERE id = ?", (ishonch_id,))
    card_restored = db.q1("SELECT balance FROM finance_accounts WHERE id = ?", (card_id,))["balance"]
    check(db.q1("SELECT id FROM finance_transactions WHERE id = ?", (last_tx,)) is None
          and card_restored == 2_530_000
          and ish_restored["status"] == "active"
          and ish_restored["remaining_debt"] == 200_000
          and ish_restored["remaining_installments"] == 1,
          "1 daqiqa ichida Undo bosilganda tranzaksiya o'chirildi, karta balansi va kredit holati 100% tiklandi")

    # 2) 60 soniyadan KEYIN Undo rad etilishi:
    cafe_cat = db.q1("SELECT id FROM finance_categories WHERE name = 'Kafe/Tushlik'")["id"]
    h.set_time(2026, 11, 10, 10, 10, 0)
    await h.press(fn_mid, "fn:tx:exp")
    await h.press(fn_mid, f"fn:txa1:{cash_id}")
    await h.press(fn_mid, f"fn:txc:{cafe_cat}")
    await h.say("40")  # 40 000
    await h.press(fn_mid, "fn:txsave")
    exp_tx = db.q1("SELECT id FROM finance_transactions ORDER BY id DESC LIMIT 1")["id"]

    h.set_time(2026, 11, 10, 10, 11, 5)  # +65 soniya (> 60s!)
    await h.press(fn_mid, f"fn:undo:{exp_tx}")
    check(any("1 daqiqa) tugagan" in (a["text"] or "") for a in h.session.cb_answers)
          and db.q1("SELECT id FROM finance_transactions WHERE id = ?", (exp_tx,)) is not None
          and db.q1("SELECT balance FROM finance_accounts WHERE id = ?", (cash_id,))["balance"] == 360_000,
          "1 daqiqa o'tgach Undo rad etildi va balans o'zgarmadi")

    # D) TRANZAKSIYALAR TARIXI («📜 Tarix») VA SAHIFALASH (In-place Pagination)
    for i in range(6):
        fin.record_transaction(10_000 * (i + 1), "🚕 Yo'l/Transport", f"Safar #{i+1}", from_account_id=cash_id)
    total_tx = db.q1("SELECT COUNT(*) AS c FROM finance_transactions")["c"]
    check(total_tx == 11, "Tarix sahifalash testi uchun 11 ta tranzaksiya mavjud (2 sahifa: 8 + 3)")

    sends_before = sum(1 for c in h.session.calls if c[0] == "SendMessage")
    await h.press(fn_mid, "fn:hist:0")
    p1_text = h.session.messages[fn_mid]["text"]
    p1_cbs = _btn_callbacks(h.session.messages[fn_mid]["reply_markup"])
    check("sahifa 1/2" in p1_text and "fn:hist:1" in p1_cbs and "fn:hist:0" not in p1_cbs,
          "📜 Tarix 1-sahifada oxirgi 8 ta tranzaksiya va «Keyingi ➡️» tugmasini ko'rsatdi")

    await h.press(fn_mid, "fn:hist:1")
    p2_text = h.session.messages[fn_mid]["text"]
    p2_cbs = _btn_callbacks(h.session.messages[fn_mid]["reply_markup"])
    sends_after = sum(1 for c in h.session.calls if c[0] == "SendMessage")
    check("sahifa 2/2" in p2_text and "fn:hist:0" in p2_cbs and "fn:hist:1" not in p2_cbs and sends_after == sends_before,
          "📜 Tarix sahifalash (`Keyingi ➡️` / `⬅️ Oldingi`) yangi xabar yubormasdan mavjud xabarni edit qildi")

    # E) HAR 90 KUNDA AVTO-ARXIV VA BAZA TOZALASH (`VACUUM;`)
    check(h.scheduler.get_job("quarterly_archive") is not None,
          "APScheduler'da har 90 kunlik `quarterly_archive` job ro'yxatdan o'tgan")

    # 100 kun eski tranzaksiya va chelenj logini qo'shamiz (`2026-07-20`, hozir `2026-11-10` -> > 90 kun!)
    db.ins(
        "INSERT INTO finance_transactions (from_account_id, to_account_id, amount, category, note, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (card_id, None, 75_000, "🛒 Oziq-ovqat/Bozorlik", "Eski yozgi xarid", "2026-07-20T12:00:00+05:00"),
    )
    arch_cid = ch.create_challenge("Yozgi Chelenj", 30, date(2026, 7, 1))
    arch_tid = ch.add_task(arch_cid, "Yugurish", "binary")
    db.ins(
        "INSERT INTO challenge_logs (challenge_id, task_id, log_date, value, status) VALUES (?,?,?,?,?)",
        (arch_cid, arch_tid, "2026-07-15", 1, "done"),
    )
    # Yangi (bugungi) chelenj logi o'chib ketmasligi kerak:
    db.ins(
        "INSERT INTO challenge_logs (challenge_id, task_id, log_date, value, status) VALUES (?,?,?,?,?)",
        (arch_cid, arch_tid, "2026-11-05", 1, "done"),
    )

    bals_before = {
        r["id"]: r["balance"] for r in db.q("SELECT id, balance FROM finance_accounts ORDER BY id")
    }
    docs_before = len(h.session.documents)
    arch_res = await fin.run_auto_archive_and_vacuum()

    sent_docs = [d["filename"] for d in h.session.documents[docs_before:]]
    bals_after = {
        r["id"]: r["balance"] for r in db.q("SELECT id, balance FROM finance_accounts ORDER BY id")
    }
    check(arch_res["archived_tx"] == 1 and arch_res["archived_ch_logs"] == 1 and arch_res["vacuumed"] is True,
          "Avto-arxiv 90 kundan eski 1 ta tranzaksiya va 1 ta chelenj logini arxivlab `VACUUM` qildi")
    check(any(f.endswith(".json") for f in sent_docs)
          and any(f.startswith("arxiv_moliya_") for f in sent_docs)
          and any(f.startswith("arxiv_chelenj_") for f in sent_docs),
          "Avto-arxiv JSON va CSV zaxira fayllarini Telegramga yubordi")
    check(db.q1("SELECT COUNT(*) AS c FROM finance_transactions WHERE note = 'Eski yozgi xarid'")["c"] == 0
          and db.q1("SELECT COUNT(*) AS c FROM finance_transactions")["c"] == 11,
          "90 kundan eski tranzaksiya o'chirildi, so'nggi 90 kundagi 11 ta tranzaksiya saqlandi")
    check(db.q1("SELECT COUNT(*) AS c FROM challenge_logs WHERE log_date = '2026-07-15'")["c"] == 0
          and db.q1("SELECT COUNT(*) AS c FROM challenge_logs WHERE log_date = '2026-11-05'")["c"] == 1,
          "90 kundan eski chelenj logi o'chirildi, yangi chelenj logi saqlandi")
    check(bals_after == bals_before, "VACUUM va arxivdan keyin asosiy kartalar va naqd pul balansi 100% daxlsiz qoldi")
    check(db.q1("PRAGMA integrity_check")["integrity_check"] == "ok", "`VACUUM;` dan so'ng SQLite baza butunligi `ok`")
    h.cleanup()


async def test_7_conveniences_qazo_csv():
    print("7. '!' tezkor qayd, In-place `feat_cleanup.py`, 28/29/30/31 sanalar, Qazo va CSV eksport...")
    h = Harness()
    h.set_time(2026, 10, 26, 14, 0)
    await h.boot()

    await h.say("! Elektr hisoblagichni rasmga olish")
    note_row = db.q1("SELECT * FROM notes WHERE date = '2026-10-26' ORDER BY id DESC LIMIT 1")
    check(note_row is not None and note_row["text"] == "Elektr hisoblagichni rasmga olish",
          "`!` tezkor qayd `notes` jadvaliga tushdi")

    h.set_time(2026, 10, 26, 21, 45)
    await feat_summary.send_evening()
    _, eve_msg = h.last_bot_msg()
    check("Elektr hisoblagichni rasmga olish" in eve_msg["text"], "21:45 kechki xulosada `!` tezkor qayd eslatildi")

    await h.say("/izoh Test xabar 1")
    note_bot_mid, _ = h.last_bot_msg()
    await h.press(note_bot_mid, "del")
    del_log_id = messenger.recent_deleted()[0]["id"]

    await h.say("/sozlamalar")
    se_mid, _ = h.last_bot_msg()
    await h.press(se_mid, "se:clean")
    sends_before = sum(1 for c in h.session.calls if c[0] == "SendMessage")
    await h.press(se_mid, "cl:u")
    await h.press(se_mid, "cl:r")
    await h.press(se_mid, f"cl:x:{del_log_id}")
    sends_after = sum(1 for c in h.session.calls if c[0] == "SendMessage")
    check(sends_after == sends_before and "Tiklangan xabar:" in h.session.messages[se_mid]["text"],
          "`feat_cleanup.py` In-place (`edit_text`) rejimida ishlaydi")

    check(sv.add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
          and sv.add_months(date(2028, 1, 31), 1) == date(2028, 2, 29)
          and sv.add_months(date(2026, 3, 31), 1) == date(2026, 4, 30),
          "28, 29, 30, 31 kunlik oylar sanalar arifmetikasi xavfsiz ishlaydi")

    docs_before = len(h.session.documents)
    await h.press(se_mid, "se:home")
    await h.press(se_mid, "se:data")
    await h.press(se_mid, "se:csv")
    sent_names = [d["filename"] for d in h.session.documents[docs_before:]]
    check(len(sent_names) == 8 and "moliya_amaliyotlar.csv" in sent_names, "CSV eksport 8 ta faylni yubordi")

    h.set_time(2026, 9, 21, 6, 0)
    await jobs.schedule_today()
    h.set_time(2026, 9, 21, 12, 46)
    await feat_qazo.check_qazo()
    check(len(db.q("SELECT * FROM qazo WHERE status = 'open'")) == 1, "Qazo tekshiruvi ishlaydi")
    h.cleanup()


async def test_8_migration_v7_to_v8_and_restore():
    print("8. Tranzaksiyali migratsiya (`v7 -> v9`, `.pre-v8.bak`, `.pre-v9.bak`, ROLLBACK) va `/tiklash`...")
    tmp = tempfile.mkdtemp(prefix="mig_v8_test_")
    p_v7_live = os.path.join(tmp, "v7_live.db")

    # Haqiqiy 3.7 (v7) bazasini yaratamiz
    conn = sqlite3.connect(p_v7_live)
    conn.executescript(db.MIGRATION_1)
    conn.executescript(db.MIGRATION_2)
    conn.executescript(db.MIGRATION_3)
    conn.executescript(db.MIGRATION_4)
    conn.executescript(db.MIGRATION_5)
    conn.executescript(db.MIGRATION_6)
    conn.executescript(db.MIGRATION_7)
    conn.execute("PRAGMA user_version = 7")
    conn.execute("INSERT INTO birthdays (name, day, month, year) VALUES ('Ali', 10, 5, 1998)")
    conn.execute("INSERT INTO finance_accounts (name, last_4, type, balance, credit_limit, is_active, usage_count) "
                 "VALUES ('Humo', '1234', 'debit', 1850000, 0, 1, 3)")
    conn.execute("INSERT INTO finance_loans (title, total_debt, remaining_debt, monthly_payment, due_day, "
                 "total_installments, remaining_installments, status) VALUES ('Ko''zoynak', 600000, 400000, 200000, 10, 3, 2, 'active')")
    conn.execute("INSERT INTO challenges (title, duration_days, start_date, end_date, status) "
                 "VALUES ('Kitob 30', 30, '2026-10-20', '2026-11-18', 'active')")
    conn.execute("INSERT INTO market_locations (name) VALUES ('bozor')")
    conn.execute("INSERT INTO health_items (name, kind, location, remaining_quantity, is_active) VALUES ('Paratsetamol', 'medicine', 'home', 10, 1)")
    conn.commit()
    conn.close()

    v7_backup_copy = os.path.join(tmp, "backup_from_3_7.db")
    db.backup_to(p_v7_live, v7_backup_copy)

    os.environ["DB_PATH"] = p_v7_live
    db.close_db()

    # 1) Buzilgan v8 migratsiyada atomik ROLLBACK
    orig_migrations = list(db.MIGRATIONS)
    db.MIGRATIONS = [
        db.MIGRATION_1, db.MIGRATION_2, db.MIGRATION_3, db.MIGRATION_4, db.MIGRATION_5, db.MIGRATION_6, db.MIGRATION_7,
        "CREATE TABLE temp_bad_v8 (x INT);\nSELECT * FROM yoq_jadval_v8;",
    ]
    rolled_back = False
    try:
        db.migrate()
    except sqlite3.OperationalError:
        rolled_back = True
    finally:
        db.MIGRATIONS = orig_migrations

    check(rolled_back and db.schema_version() == 7, "Xato migratsiyada user_version=7 o'zgarmadi (ROLLBACK)")
    check(db.q1("SELECT name FROM sqlite_master WHERE type='table' AND name='temp_bad_v8'") is None,
          "Yarim yaratilgan v8 jadval ham atomik ROLLBACK qilindi")

    # 2) Haqiqiy v7 -> v13 migratsiya: `.pre-v8.bak` .. `.pre-v13.bak` yaratiladi va barcha 3.7 ma'lumotlari saqlanadi
    backups = db.init_db()
    fin.seed_finance_categories()
    db.seed_health_data()
    db.seed_edu_data()
    check(len(backups) == 6 and any(b.endswith(".pre-v8.bak") for b in backups) and any(b.endswith(".pre-v9.bak") for b in backups) and any(b.endswith(".pre-v10.bak") for b in backups) and any(b.endswith(".pre-v11.bak") for b in backups) and any(b.endswith(".pre-v12.bak") for b in backups) and any(b.endswith(".pre-v13.bak") for b in backups),
          "v7 -> v13 migratsiyadan oldin `.pre-v8.bak`..`.pre-v13.bak` zaxira fayllari yaratildi")
    check(db.schema_version() == 13, "Baza v13 sxemaga yangilandi")
    check(db.q1("SELECT balance FROM finance_accounts WHERE name = 'Humo'")["balance"] == 1_850_000
          and db.q1("SELECT remaining_debt FROM finance_loans")["remaining_debt"] == 400_000
          and db.q1("SELECT max_freezes FROM challenges WHERE title = 'Kitob 30'")["max_freezes"] == 2
          and db.q1("SELECT remaining_quantity FROM health_items WHERE name = 'Paratsetamol'")["remaining_quantity"] == 10,
          "3.7 bazadagi karta balansi, kredit, chelenj va dorixona yozuvlari 100% saqlanib qoldi")
    tables = {r["name"] for r in db.q("SELECT name FROM sqlite_master WHERE type='table'")}
    check({"edu_courses", "edu_topics", "edu_timetable", "edu_class_notes", "edu_calendar_off_days"}.issubset(tables),
          "Barcha yangi `edu_*` ta'lim jadvallari yaratildi")
    check({"uni_subjects", "uni_timetable", "uni_homeworks", "uni_works", "uni_work_steps"}.issubset(tables),
          "Barcha yangi `uni_*` universitet jadvallari yaratildi")
    check("api_cache" in tables, "`api_cache` jadvali yaratildi")
    check({"system_schedules", "schedule_notes", "dynamic_reminders", "ai_settings", "ai_model_stats", "ai_chat_history", "ai_pending_actions"}.issubset(tables),
          "Barcha 7 ta v4.0.1 AI va Dinamik Jadval jadvallari yaratildi")
    check({"profile_watched_chats", "profile_learned_messages"}.issubset(tables),
          "Profil (Userbot) `profile_watched_chats` va `profile_learned_messages` jadvallari yaratildi")
    db.close_db()

    # 3) `/tiklash` orqali 3.7 (v7) zaxira faylini 4.0.1 botga tiklash (avto v13 migratsiyasi bilan!)
    h = Harness()
    await h.boot()
    h.set_time(2026, 10, 26, 9, 30)
    await h.say("/tiklash")
    await h.send_doc(v7_backup_copy, "altronbek_3_7_backup.db")
    conf_mid, conf_msg = h.last_bot_msg()
    check("sxema v7" in conf_msg["text"], "3.7 (v7) zaxira fayli tekshiruvdan o'tdi")
    await h.press(conf_mid, "rs:ok")
    check(db.schema_version() == 13
          and db.q1("SELECT balance FROM finance_accounts WHERE name = 'Humo'")["balance"] == 1_850_000
          and db.q1("SELECT COUNT(*) AS c FROM edu_calendar_off_days")["c"] >= 10,
          "Tiklangan v7 zaxira avtomatik v13 ga ko'tarildi, balanslar saqlandi va ta'lim taqvimi yuklandi")
    h.cleanup()


async def main_suite():
    import test_ai_v4
    import test_dynamic_schedules
    import test_education
    import test_health
    import test_market
    import test_profile
    import test_resilience_v39
    import test_uni
    await test_1_smoke_security_zero_hardcode()
    await test_2_journal_and_reminders()
    await test_3_sleep_weather_calculator_regression()
    await test_4_challenge_engine_3_5_and_3_5_1()
    await test_5_finance_engine_3_5()
    await test_6_categories_systemic_history_undo_archive_3_5_1()
    await test_7_conveniences_qazo_csv()
    await test_8_migration_v7_to_v8_and_restore()
    print("9. 3.6 — Smart Bozorlik (`tests/test_market.py`)...")
    await test_market.run_market_tests(check)
    await test_health.run_health_tests(check)
    await test_education.run_education_tests(check)
    await test_uni.run_uni_tests(check)
    await test_resilience_v39.run_v39_tests(check)
    await test_ai_v4.run_ai_v4_tests(check)
    await test_dynamic_schedules.run_dynamic_schedule_tests(check)
    await test_profile.run_profile_tests(check)
    print(f"\nNATIJA — PASSED: {PASSED}, FAILED: {FAILED}")
    if FAILED:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main_suite())
