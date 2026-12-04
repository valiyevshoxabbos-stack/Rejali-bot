"""
AltronBek 4.0.1 — Test Telegram Profil (Userbot: Faqat qabul qilish va o'rganish / learn_only)
uchun unit va integratsiya testlari (real Telegram tarmog'i va asyncio.sleep yo'q).
"""

import asyncio
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

from harness import Harness

import app
import db
import feat_common as common
import feat_profile as profile
import feat_settings as settings


def _btn_callbacks(reply_markup) -> list[str]:
    if not reply_markup or not getattr(reply_markup, "inline_keyboard", None):
        return []
    return [b.callback_data for row in reply_markup.inline_keyboard for b in row if getattr(b, "callback_data", None)]


class SpyMockSession(profile.MockUserbotSession):
    """Tashqi yuborish/javob metodlari chaqirilmasligini qat'iy tekshiruvchi mock sessiya."""

    async def send_message(self, *args, **kwargs):
        self.outbound_calls.append({"method": "send_message", "args": args, "kwargs": kwargs})
        raise AssertionError("QAT'IY BUZILISH: learn_only rejimida send_message chaqirildi!")

    async def forward_messages(self, *args, **kwargs):
        self.outbound_calls.append({"method": "forward_messages", "args": args, "kwargs": kwargs})
        raise AssertionError("QAT'IY BUZILISH: learn_only rejimida forward_messages chaqirildi!")

    async def send_reaction(self, *args, **kwargs):
        self.outbound_calls.append({"method": "send_reaction", "args": args, "kwargs": kwargs})
        raise AssertionError("QAT'IY BUZILISH: learn_only rejimida send_reaction chaqirildi!")

    async def reply(self, *args, **kwargs):
        self.outbound_calls.append({"method": "reply", "args": args, "kwargs": kwargs})
        raise AssertionError("QAT'IY BUZILISH: learn_only rejimida reply chaqirildi!")


async def test_profile_ui_and_watched_chats_crud(check):
    print("  [Profile-1] Sozlamalar menyusi, chat tanlash, yoqish/o'chirish va o'chirish...")
    h = Harness()
    await h.boot()
    profile.reset_session_factory()

    try:
        # 1) Sozlamalar menyusida "👤 Profil (Test: O'rganish)" tugmasi mavjud
        await h.say("/sozlamalar")
        se_mid, se_msg = h.last_bot_msg()
        check("pf:home" in _btn_callbacks(se_msg["reply_markup"]),
              "⚙️ Sozlamalar menyusida «👤 Profil (Test: O'rganish)» (`pf:home`) tugmasi mavjud")

        # 2) Profil menyusini ochish
        await h.press(se_mid, "pf:home")
        pf_text = h.session.messages[se_mid]["text"]
        check("Profil (Test: O'rganish)" in pf_text and "learn_only" in pf_text,
              "Profil bosh sahifasi `learn_only` rejimi bilan ochildi")

        # 3) FSM orqali yangi chat qo'shish
        await h.press(se_mid, "pf:add")
        await h.say("-1009988776655 | Fizika kafedrasi")
        await h.press(se_mid, "pf:nt:auto")

        chat_row = profile.get_watched_chat(-1009988776655)
        check(
            chat_row is not None
            and chat_row["title"] == "Fizika kafedrasi"
            and chat_row["chat_type"] == "supergroup"
            and chat_row["mode"] == "learn_only"
            and int(chat_row["is_enabled"]) == 1,
            "Yangi supergroup chat `profile_watched_chats` ga `learn_only` va `is_enabled=1` bilan saqlandi",
        )

        # 4) Ikkinchi chatni qo'shib, toggle (`is_enabled`) va delete tekshirish
        temp_chat = profile.add_watched_chat(554433221, title="Vaqtincha chat", chat_type="private")
        await h.press(se_mid, "pf:chats")
        await h.press(se_mid, f"pf:chat:{temp_chat['id']}")
        await h.press(se_mid, f"pf:tg:{temp_chat['id']}")
        toggled = profile.get_watched_chat_by_id(temp_chat["id"])
        check(toggled is not None and int(toggled["is_enabled"]) == 0,
              "Chat detail oynasidan `is_enabled = 0` ga o'chirildi")

        await h.press(se_mid, f"pf:tg:{temp_chat['id']}")
        toggled_back = profile.get_watched_chat_by_id(temp_chat["id"])
        check(toggled_back is not None and int(toggled_back["is_enabled"]) == 1,
              "Chat qayta `is_enabled = 1` ga yoqildi")

        await h.press(se_mid, f"pf:del:{temp_chat['id']}")
        check(profile.get_watched_chat_by_id(temp_chat["id"]) is None,
              "Tanlangan chat ro'yxatdan o'chirildi")
    finally:
        await profile.stop_listener()
        profile.reset_session_factory()
        h.cleanup()


async def test_profile_accept_learn_ignore_and_strict_learn_only(check):
    print("  [Profile-2] Qabul qilish, o'rganish, rad etish (`is_enabled=0`/tanlanmagan) va strict `learn_only`...")
    h = Harness()
    await h.boot()
    profile.reset_session_factory()

    mock_sess = SpyMockSession()
    profile.set_session_factory(lambda: mock_sess)

    try:
        st = await profile.start_listener()
        check(st["ok"] is True and st["connected"] is True and st["mode"] == "learn_only",
              "Mock userbot sessiyasi tarmoq/sleep'siz ulandi (`learn_only`)")

        # Kuzatiladigan faol chat
        watched = profile.add_watched_chat(-100777888999, title="Dars guruhi", chat_type="supergroup", is_enabled=True)
        # O'chirilgan chat (`is_enabled = 0`)
        disabled = profile.add_watched_chat(99887766, title="Jim chat", chat_type="private", is_enabled=False)

        bot_calls_before = len(h.session.calls)

        # 1) Tanlangan va faol chatdan xabar kelishi -> bazaga yoziladi va o'rganiladi
        res_ok = await mock_sess.emit_incoming(
            chat_id=-100777888999,
            message_text="Ertaga soat 14:30 da fizika kafedrasida nazorat darsi bor, konspektni oling",
            sender_label="Sardor (@sardor)",
        )
        learned_rows, total_learned = profile.list_learned_messages()
        check(
            res_ok["accepted"] is True
            and total_learned == 1
            and learned_rows[0]["chat_id"] == -100777888999
            and learned_rows[0]["sender_label"] == "Sardor (@sardor)"
            and learned_rows[0]["topic_tag"] == "dars"
            and "14:30" in (learned_rows[0]["learned_summary"] or ""),
            "Tanlangan chatdagi xabar qabul qilinib, `profile_learned_messages` ga mavzu va xulosa bilan yozildi",
        )

        # 2) Ixtiyoriy AI hook (muvaffaqiyatli va xato fallback)
        async def fake_ai_hook(msg_text, w_chat, base_tag, base_sum):
            return {"topic_tag": "xarid", "learned_summary": "Bozorlik: olma va non olish kerak"}

        mock_sess.ai_hook = fake_ai_hook
        res_ai = await mock_sess.emit_incoming(
            chat_id=-100777888999,
            message_text="Uyga qaytayotganda olma bilan non olvol",
            sender_label="Uydan",
        )
        check(
            res_ai["accepted"] is True
            and res_ai["topic_tag"] == "xarid"
            and "olma va non" in res_ai["learned_summary"],
            "Ixtiyoriy AI hook mavzu va xulosani boyitib saqladi",
        )

        def broken_ai_hook(*args):
            raise RuntimeError("Simulated AI error")

        mock_sess.ai_hook = broken_ai_hook
        res_fallback = await mock_sess.emit_incoming(
            chat_id=-100777888999,
            message_text="Eslatma: 18:00 da uchrashuv bor",
            sender_label="Hamkasb",
        )
        check(
            res_fallback["accepted"] is True and res_fallback["topic_tag"] == "eslatma",
            "AI hook xato berganda ham mahalliy o'rganish ishladi va xabar bazaga saqlandi",
        )
        mock_sess.ai_hook = None

        # 3) Tanlanmagan chatdagi xabar e'tiborsiz qoldirilishi
        before_cnt = profile.list_learned_messages()[1]
        res_unwatched = await mock_sess.emit_incoming(
            chat_id=-100444555666,
            message_text="Begona kanal xabari",
            sender_label="Begona",
        )
        check(
            res_unwatched["accepted"] is False
            and res_unwatched["reason"] == "not_watched_or_disabled"
            and profile.list_learned_messages()[1] == before_cnt,
            "Tanlanmagan chatdagi xabar e'tiborsiz qoldirildi",
        )

        # 4) O'chirilgan (`is_enabled = 0`) chatdagi xabar e'tiborsiz qoldirilishi
        res_disabled = await mock_sess.emit_incoming(
            chat_id=disabled["chat_id"],
            message_text="O'chirilgan chat xabari",
            sender_label="Do'st",
        )
        check(
            res_disabled["accepted"] is False
            and res_disabled["reason"] == "not_watched_or_disabled"
            and profile.list_learned_messages()[1] == before_cnt,
            "O'chirilgan (`is_enabled = 0`) chatdagi xabar e'tiborsiz qoldirildi",
        )

        # 5) Faol chat o'chirilgach (`is_enabled = 0`) undan kelgan keyingi xabar ham rad etilishi
        profile.set_watched_chat_enabled(watched["id"], False)
        res_after_off = await mock_sess.emit_incoming(
            chat_id=-100777888999,
            message_text="O'chirilgandan keyingi xabar",
        )
        check(
            res_after_off["accepted"] is False and profile.list_learned_messages()[1] == before_cnt,
            "Chat o'chirilgandan keyin kelgan xabar ham qabul qilinmadi",
        )

        # 6) Strict `learn_only`: hech qanday tashqi yuborish/javob/forward/reaksiya amali bajarilmagan!
        check(
            len(mock_sess.outbound_calls) == 0 and len(h.session.calls) == bot_calls_before,
            "Strict `learn_only`: xabarlarni o'rganish davomida hech qanday tashqi yuborish yoki javob amali bajarilmadi",
        )

        # 7) UI orqali o'rganilgan ma'lumotlarni ko'rish
        await h.say("/profil")
        p_mid, _ = h.last_bot_msg()
        await h.press(p_mid, "pf:learned:0")
        learned_ui = h.session.messages[p_mid]["text"]
        check(
            "O'rganilgan ma'lumotlar" in learned_ui and "14:30" in learned_ui,
            "Foydalanuvchi UI orqali tanlangan chatlardan o'rganilgan ma'lumotlarni ko'ra oldi",
        )
    finally:
        await profile.stop_listener()
        profile.reset_session_factory()
        h.cleanup()


async def test_profile_isolation_without_session_or_library(check):
    print("  [Profile-3] Sessiya/kutubxona yo'q holatda to'liq izolyatsiya va bot barqarorligi...")
    h = Harness()
    await h.boot()
    profile.reset_session_factory()

    orig_env = {k: os.environ.pop(k, None) for k in ("TG_API_ID", "TELEGRAM_API_ID", "TG_API_HASH", "TELEGRAM_API_HASH", "TG_USERBOT_SESSION", "USERBOT_SESSION")}
    try:
        # 1) Sessiya sozlanmagan holatda start_listener qulamaydi va kutmaydi
        st_none = await profile.start_listener()
        check(st_none["ok"] is False and st_none["connected"] is False and st_none["mode"] == "learn_only",
              "Sessiya yo'q holatda `start_listener()` xatosiz izolyatsiyada yakunlandi")

        # 2) Buzilgan session factory bo'lsa ham bot yiqilmaydi
        def broken_factory():
            raise RuntimeError("Simulated userbot connection failure")

        profile.set_session_factory(broken_factory)
        st_err = await profile.start_listener()
        check(st_err["ok"] is False and st_err["connected"] is False,
              "Xato bergan userbot ulanishida bot qulamadi")
        profile.reset_session_factory()

        # 3) Botning qolgan barcha asosiy funksiyalari 100% ishlaydi
        await h.say("/holat")
        _, holat_msg = h.last_bot_msg()
        check("AltronBek 4.0.1" in holat_msg["text"], "Userbot sessiyasisiz /holat normal ishlaydi")

        await h.say(common.T_TODAY)
        _, today_msg = h.last_bot_msg()
        check("kuni rejasi" in today_msg["text"], "Userbot sessiyasisiz 📅 Bugun menyusi normal ishlaydi")

        await h.say(common.T_FINANCE)
        _, fin_msg = h.last_bot_msg()
        check("Moliya" in fin_msg["text"], "Userbot sessiyasisiz 💰 Moliya menyusi normal ishlaydi")

        await h.say("! Sinov qaydi")
        note_row = db.q1("SELECT * FROM notes WHERE text = 'Sinov qaydi'")
        check(note_row is not None, "Userbot sessiyasisiz `!` tezkor eslatma normal saqlandi")

        await h.say(common.T_AI)
        _, ai_msg = h.last_bot_msg()
        check("AI Suhbat" in ai_msg["text"], "Userbot sessiyasisiz 🤖 AI Suhbat menyusi normal ishlaydi")
    finally:
        for k, v in orig_env.items():
            if v is not None:
                os.environ[k] = v
        await profile.stop_listener()
        profile.reset_session_factory()
        h.cleanup()


async def run_profile_tests(check):
    print("\n--- Test: Telegram Profil (Userbot: Faqat O'rganish / learn_only) (`tests/test_profile.py`) ---")
    await test_profile_ui_and_watched_chats_crud(check)
    await test_profile_accept_learn_ignore_and_strict_learn_only(check)
    await test_profile_isolation_without_session_or_library(check)
    print("--- Profil (Userbot) testlari yakunlandi! ---\n")


if __name__ == "__main__":
    p = 0
    f = 0

    def _chk(cond: bool, lbl: str):
        global p, f
        if cond:
            p += 1
        else:
            f += 1
            print(f"  [FAIL] {lbl}")

    asyncio.run(run_profile_tests(_chk))
    print(f"test_profile NATIJA — PASSED: {p}, FAILED: {f}")
    if f:
        raise SystemExit(1)
