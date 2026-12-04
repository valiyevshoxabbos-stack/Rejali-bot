"""
AltronBek 4.0.1: Telegram Profil (Userbot) — Test: Faqat Qabul Qilish va O'rganish (Strict Read/Learn-Only).

Qat'iy xavfsizlik va izolyatsiya qoidalari:
- Ushbu test bosqichida profil orqali boshqa chatlarga xabar yuborish, forward qilish,
  reaksiya bosish yoki avto-javob berish MUTLAQO YO'Q (`mode = 'learn_only'`).
- Faqat `profile_watched_chats` jadvalida `is_enabled = 1` bo'lgan chatlardan keluvchi xabarlar
  qabul qilinib, `profile_learned_messages` jadvaliga saqlanadi va mavzu/xulosa ajratiladi.
- Agar Telethon kutubxonasi o'rnatilmagan yoki sessiya sozlanmagan bo'lsa,
  botning qolgan barcha bo'limlari 100% xatosiz ishlashda davom etadi (Full Isolation).
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import traceback
from typing import Any, Callable

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import app
import db
import feat_common as common
import messenger

router = Router()

MODE_LEARN_ONLY = "learn_only"
VALID_CHAT_TYPES = ("private", "group", "supergroup", "channel")
CHAT_TYPE_LABELS = {
    "private": "👤 Shaxsiy (private)",
    "group": "👥 Guruh (group)",
    "supergroup": "🏢 Superguruh (supergroup)",
    "channel": "📢 Kanal (channel)",
}

TOPIC_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("dars", (
        "dars", "maktab", "universitet", "para", "uy ishi", "vazifa", "imtihon",
        "ma'ruza", "maruza", "seminar", "tmr", "fizika", "astronomiya", "bmi", "auditoriya",
    )),
    ("xarid", (
        "bozor", "bozorlik", "xarid", "sotib", "olish", "olvol", "do'kon", "dokon",
        "narx", "mahsulot", "kg", "litr", "so'm", "som", "korzinka", "makro",
    )),
    ("moliya", (
        "pul", "karta", "to'lov", "tolov", "qarz", "kredit", "oylik", "summa",
        "o'tkazma", "otkazma", "ijara", "hisob", "balans",
    )),
    ("salomatlik", (
        "dori", "dorixona", "aptechka", "shifokor", "vrach", "kasal", "isitma",
        "og'riq", "ogriq", "tahlil", "analiz", "retsept", "tabletka", "sirop",
    )),
    ("eslatma", (
        "eslatma", "unutma", "esda tut", "ertaga", "bugun", "soat", "uchrashuv",
        "vaqt", "muddat", "kechqurun", "ertalab", "deadline",
    )),
    ("topshiriq", (
        "topshiriq", "bajar", "tayyorla", "yubor", "tekshir", "hisobot", "reja",
        "kerak", "qilish", "hal qil", "topshir",
    )),
)

TIME_HINT_RE = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b")
DATE_HINT_RE = re.compile(
    r"\b(?:ertaga|bugun|indin|dushanba|seshanba|chorshanba|payshanba|juma|shanba|yakshanba|"
    r"\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?)\b",
    re.IGNORECASE,
)


class ProfileError(Exception):
    """Profil/userbot qatlami xatolari uchun baza klass."""


class ProfileLibraryMissingError(ProfileError):
    """Telethon kutubxonasi o'rnatilmagan."""


class ProfileNotConfiguredError(ProfileError):
    """TG_API_ID / TG_API_HASH / TG_USERBOT_SESSION sozlanmagan."""


class ProfileNotAuthorizedError(ProfileError):
    """Userbot sessiyasi avtorizatsiyadan o'tmagan."""


class ProfileAddState(StatesGroup):
    waiting_chat = State()
    waiting_type = State()


def btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


async def _safe_edit(message, text: str, kb: InlineKeyboardMarkup | None = None, add_delete: bool = True):
    markup = messenger.with_delete(kb) if (add_delete and kb is not None) else kb
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e).lower():
            app.log.warning(f"feat_profile edit_text xatoligi: {e}")


# ------------------------------------------------------------------ 1. Watched Chats CRUD

def infer_chat_type(chat_id: int, explicit_type: str | None = None) -> str:
    if explicit_type and explicit_type in VALID_CHAT_TYPES:
        return explicit_type
    cid = int(chat_id)
    if str(cid).startswith("-100"):
        return "supergroup"
    if cid < 0:
        return "group"
    return "private"


def parse_chat_id(raw: Any) -> int:
    if isinstance(raw, bool):
        raise ValueError("Noto'g'ri chat_id")
    if isinstance(raw, int):
        return raw
    s = str(raw or "").strip()
    if not re.fullmatch(r"-?\d+", s):
        raise ValueError("chat_id faqat butun son bo'lishi kerak (masalan: -1001234567890 yoki 123456789)")
    return int(s)


def add_watched_chat(
    chat_id: int | str,
    title: str = "",
    chat_type: str | None = None,
    is_enabled: bool = True,
) -> dict:
    """
    Kuzatiladigan chatni `profile_watched_chats` ga qo'shadi yoki yangilaydi.
    Rejim doimo qat'iy `'learn_only'` bo'ladi.
    """
    cid = parse_chat_id(chat_id)
    ctype = infer_chat_type(cid, chat_type)
    clean_title = (title or "").strip()[:120] or f"Chat {cid}"
    enabled_int = 1 if is_enabled else 0
    now_iso = app.now().isoformat()

    db.ex(
        "INSERT INTO profile_watched_chats (chat_id, title, chat_type, mode, is_enabled, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(chat_id) DO UPDATE SET "
        "title = excluded.title, chat_type = excluded.chat_type, mode = 'learn_only', is_enabled = excluded.is_enabled",
        (cid, clean_title, ctype, MODE_LEARN_ONLY, enabled_int, now_iso),
    )
    return get_watched_chat(cid)  # type: ignore[return-value]


def get_watched_chat(chat_id: int | str) -> dict | None:
    cid = parse_chat_id(chat_id)
    return db.q1("SELECT * FROM profile_watched_chats WHERE chat_id = ?", (cid,))


def get_watched_chat_by_id(row_id: int) -> dict | None:
    return db.q1("SELECT * FROM profile_watched_chats WHERE id = ?", (int(row_id),))


def list_watched_chats(only_enabled: bool = False) -> list[dict]:
    sql = "SELECT * FROM profile_watched_chats "
    if only_enabled:
        sql += "WHERE is_enabled = 1 "
    sql += "ORDER BY is_enabled DESC, id DESC"
    return db.q(sql)


def set_watched_chat_enabled(row_id: int, enabled: bool) -> dict | None:
    db.ex(
        "UPDATE profile_watched_chats SET is_enabled = ?, mode = 'learn_only' WHERE id = ?",
        (1 if enabled else 0, int(row_id)),
    )
    return get_watched_chat_by_id(row_id)


def toggle_watched_chat(row_id: int) -> dict | None:
    row = get_watched_chat_by_id(row_id)
    if not row:
        return None
    new_val = 0 if int(row["is_enabled"]) else 1
    db.ex("UPDATE profile_watched_chats SET is_enabled = ? WHERE id = ?", (new_val, int(row_id)))
    return get_watched_chat_by_id(row_id)


def delete_watched_chat(row_id: int) -> bool:
    return db.ex("DELETE FROM profile_watched_chats WHERE id = ?", (int(row_id),)) > 0


def is_chat_watched_and_enabled(chat_id: int | str) -> dict | None:
    try:
        cid = parse_chat_id(chat_id)
    except ValueError:
        return None
    return db.q1(
        "SELECT * FROM profile_watched_chats WHERE chat_id = ? AND is_enabled = 1",
        (cid,),
    )


# ------------------------------------------------------------------ 2. Learning & Optional AI Hook

def extract_learning_insights(message_text: str) -> tuple[str, str]:
    """
    AI bo'lmagan holatda ham ishonchli ishlaydigan mahalliy o'rganish tahlilchisi.
    Matndan mavzu tegi (`topic_tag`) va qisqa xulosa (`learned_summary`) ajratadi.
    """
    clean = re.sub(r"\s+", " ", (message_text or "").strip())
    low = clean.lower()

    topic_tag = "umumiy"
    best_score = 0
    for tag, keywords in TOPIC_KEYWORDS:
        score = sum(1 for kw in keywords if kw in low)
        if score > best_score:
            best_score = score
            topic_tag = tag

    hints: list[str] = []
    times = TIME_HINT_RE.findall(clean)
    if times:
        hints.append(f"vaqt: {', '.join(dict.fromkeys(times[:3]))}")
    dates = DATE_HINT_RE.findall(clean)
    if dates:
        hints.append(f"sana/kun: {', '.join(dict.fromkeys(d.lower() for d in dates[:3]))}")

    snippet = clean[:150]
    if len(clean) > 150:
        snippet = snippet.rsplit(" ", 1)[0].rstrip(".,;:") + "..."

    hint_prefix = f" ({'; '.join(hints)})" if hints else ""
    learned_summary = f"[{topic_tag}]{hint_prefix} {snippet}"
    return topic_tag, learned_summary[:260]


def _parse_ai_hook_result(raw_res: Any, fallback_tag: str, fallback_summary: str) -> tuple[str, str]:
    if isinstance(raw_res, tuple) and len(raw_res) == 2:
        tag = str(raw_res[0] or "").strip() or fallback_tag
        summary = str(raw_res[1] or "").strip() or fallback_summary
        return tag[:40], summary[:300]
    if isinstance(raw_res, dict):
        tag = str(raw_res.get("topic_tag") or "").strip() or fallback_tag
        summary = str(raw_res.get("learned_summary") or "").strip() or fallback_summary
        return tag[:40], summary[:300]
    if isinstance(raw_res, str) and raw_res.strip():
        txt = raw_res.strip()
        m = re.search(r"\{.*\}", txt, re.DOTALL)
        if m:
            try:
                parsed = json.loads(m.group(0))
                if isinstance(parsed, dict):
                    tag = str(parsed.get("topic_tag") or "").strip() or fallback_tag
                    summary = str(parsed.get("learned_summary") or "").strip() or fallback_summary
                    return tag[:40], summary[:300]
            except Exception:
                pass
        return fallback_tag, txt[:300]
    return fallback_tag, fallback_summary


async def _run_optional_ai_hook(
    message_text: str,
    watched_chat: dict,
    base_tag: str,
    base_summary: str,
    ai_hook: Callable[..., Any] | None = None,
) -> tuple[str, str]:
    """
    AI Core mavjud va yoqilgan bo'lsa, xabardan qisqa kontekst/xulosa ajratadi.
    HECH QACHON xato chiqarmaydi va HECH QACHON tashqi yozish/javob amalini bajarmaydi.
    """
    if ai_hook is not None:
        try:
            res = ai_hook(message_text, watched_chat, base_tag, base_summary)
            if inspect.isawaitable(res):
                res = await res
            return _parse_ai_hook_result(res, base_tag, base_summary)
        except Exception as exc:
            app.log.warning(f"Profil AI hook xatoligi (fallback saqlandi): {exc}")
            return base_tag, base_summary

    if db.get_setting("profile_ai_learn", "1") != "1":
        return base_tag, base_summary

    try:
        import feat_ai_router as ai_router
        init_st = ai_router.verify_ai_client_init()
        if not init_st.get("ok"):
            return base_tag, base_summary

        router_inst = ai_router.SmartModelRouter()
        prompt = (
            "Quyidagi kiruvchi Telegram xabaridan faqat o'rganish uchun qisqa JSON qaytar:\n"
            '{"topic_tag": "<eslatma|topshiriq|xarid|dars|moliya|salomatlik|umumiy>", '
            '"learned_summary": "<1 jumlali qisqa fakt/xulosa>"}\n'
            f"Chat: {watched_chat.get('title', '')} ({watched_chat.get('chat_type', '')})\n"
            f"Xabar: {message_text[:800]}"
        )
        resp, _, _ = await router_inst.generate_content(contents=prompt, tier="light")
        txt = getattr(resp, "text", None) or ""
        return _parse_ai_hook_result(txt, base_tag, base_summary)
    except Exception as exc:
        app.log.warning(f"Profil ixtiyoriy AI tahlilida fallback ishlatildi: {exc}")
        return base_tag, base_summary


async def process_incoming_message(
    chat_id: int | str,
    message_text: str,
    sender_label: str | None = None,
    chat_title: str | None = None,
    chat_type: str | None = None,
    ai_hook: Callable[..., Any] | None = None,
) -> dict:
    """
    Userbot orqali kelgan xabarni qat'iy learn_only tartibida qayta ishlaydi:
    - Faqat `profile_watched_chats` da `is_enabled = 1` bo'lgan chatlardan qabul qiladi.
    - Tanlanmagan yoki o'chirilgan chatlar xabarini jimgina e'tiborsiz qoldiradi.
    - Boshqa chatlarga HECH QANDAY javob/forward/reaksiya yubormaydi.
    """
    try:
        cid = parse_chat_id(chat_id)
    except ValueError:
        return {"accepted": False, "reason": "invalid_chat_id"}

    clean_text = (message_text or "").strip()
    if not clean_text:
        return {"accepted": False, "reason": "empty_text", "chat_id": cid}

    watched = is_chat_watched_and_enabled(cid)
    if watched is None:
        return {"accepted": False, "reason": "not_watched_or_disabled", "chat_id": cid}

    base_tag, base_summary = extract_learning_insights(clean_text)
    topic_tag, learned_summary = await _run_optional_ai_hook(
        clean_text, watched, base_tag, base_summary, ai_hook=ai_hook
    )

    clean_sender = (sender_label or "").strip()[:120] or None
    now_iso = app.now().isoformat()
    rec_id = db.ins(
        "INSERT INTO profile_learned_messages "
        "(chat_id, sender_label, message_text, topic_tag, learned_summary, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (cid, clean_sender, clean_text[:4000], topic_tag, learned_summary, now_iso),
    )

    if chat_title and (not watched.get("title") or watched["title"] == f"Chat {cid}"):
        db.ex(
            "UPDATE profile_watched_chats SET title = ? WHERE id = ?",
            (chat_title.strip()[:120], watched["id"]),
        )

    return {
        "accepted": True,
        "record_id": rec_id,
        "chat_id": cid,
        "topic_tag": topic_tag,
        "learned_summary": learned_summary,
        "mode": MODE_LEARN_ONLY,
    }


def list_learned_messages(
    limit: int = 8,
    offset: int = 0,
    chat_id: int | None = None,
) -> tuple[list[dict], int]:
    where = ""
    args: tuple[Any, ...] = ()
    if chat_id is not None:
        where = "WHERE m.chat_id = ? "
        args = (int(chat_id),)
    total_row = db.q1(f"SELECT COUNT(*) AS c FROM profile_learned_messages m {where}", args)
    total = int(total_row["c"]) if total_row else 0
    rows = db.q(
        "SELECT m.*, w.title AS chat_title, w.chat_type "
        "FROM profile_learned_messages m "
        "LEFT JOIN profile_watched_chats w ON w.chat_id = m.chat_id "
        f"{where}"
        "ORDER BY m.id DESC LIMIT ? OFFSET ?",
        args + (int(limit), int(offset)),
    )
    return rows, total


def get_learned_counts_by_chat() -> dict[int, int]:
    rows = db.q("SELECT chat_id, COUNT(*) AS c FROM profile_learned_messages GROUP BY chat_id")
    return {int(r["chat_id"]): int(r["c"]) for r in rows}


# ------------------------------------------------------------------ 3. Pluggable Read-Only Session / Listener

class MockUserbotSession:
    """
    Testlar va oflayn tekshiruv uchun mock userbot sessiyasi (tarmoq va sleep'siz).
    Strict learn-only: tashqi yuborish metodlari chaqirilmasligi kafolatlanadi.
    """

    def __init__(self, ai_hook: Callable[..., Any] | None = None):
        self.connected = False
        self.started = False
        self.mode = MODE_LEARN_ONLY
        self.ai_hook = ai_hook
        self._on_message: Callable[..., Any] | None = None
        self.outbound_calls: list[dict] = []

    async def start(self, on_message: Callable[..., Any]):
        self._on_message = on_message
        self.connected = True
        self.started = True

    async def stop(self):
        self.connected = False
        self.started = False
        self._on_message = None

    async def emit_incoming(
        self,
        chat_id: int | str,
        message_text: str,
        sender_label: str | None = None,
        chat_title: str | None = None,
        chat_type: str | None = None,
    ) -> dict:
        if self._on_message is None:
            return await process_incoming_message(
                chat_id=chat_id,
                message_text=message_text,
                sender_label=sender_label,
                chat_title=chat_title,
                chat_type=chat_type,
                ai_hook=self.ai_hook,
            )
        return await self._on_message(
            chat_id=chat_id,
            message_text=message_text,
            sender_label=sender_label,
            chat_title=chat_title,
            chat_type=chat_type,
            ai_hook=self.ai_hook,
        )


class TelethonReadOnlySession:
    """
    Haqiqiy Telethon sessiyasi (faqat telethon o'rnatilgan va env sozlanganda ishlaydi).
    Qat'iy faqat o'qish: faqat incoming NewMessage tinglanadi, hech qanday javob/yozish API'si chaqirilmaydi.
    """

    def __init__(self, api_id: int, api_hash: str, session_str: str):
        self.api_id = api_id
        self.api_hash = api_hash
        self.session_str = session_str
        self.connected = False
        self.mode = MODE_LEARN_ONLY
        self._client = None
        self._task: asyncio.Task | None = None

    async def start(self, on_message: Callable[..., Any]):
        try:
            from telethon import TelegramClient, events
            from telethon.sessions import StringSession
        except ImportError as exc:
            raise ProfileLibraryMissingError("Telethon kutubxonasi o'rnatilmagan") from exc

        client = TelegramClient(StringSession(self.session_str), self.api_id, self.api_hash)
        await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect()
            raise ProfileNotAuthorizedError("Userbot sessiyasi avtorizatsiyadan o'tmagan")

        @client.on(events.NewMessage(incoming=True))
        async def _on_new_message(event):
            try:
                text = getattr(event, "raw_text", None) or getattr(event.message, "message", "") or ""
                if not text.strip():
                    return
                chat_id = event.chat_id
                chat = await event.get_chat()
                sender = await event.get_sender()
                chat_title = getattr(chat, "title", None) or getattr(chat, "first_name", None)
                if getattr(event, "is_channel", False) and not getattr(event, "is_group", False):
                    ctype = "channel"
                elif getattr(event, "is_group", False):
                    ctype = "supergroup" if str(chat_id).startswith("-100") else "group"
                else:
                    ctype = "private"
                sender_label = None
                if sender is not None:
                    fname = getattr(sender, "first_name", "") or ""
                    uname = getattr(sender, "username", "") or ""
                    sender_label = f"{fname} (@{uname})".strip() if uname else (fname or str(getattr(sender, "id", "")))
                await on_message(
                    chat_id=chat_id,
                    message_text=text,
                    sender_label=sender_label,
                    chat_title=chat_title,
                    chat_type=ctype,
                )
            except Exception as exc:
                app.log.warning(f"Telethon xabarini qayta ishlashda xatolik: {exc}")

        self._client = client
        self.connected = True
        self._task = asyncio.create_task(self._run_loop())

    async def _run_loop(self):
        if self._client is None:
            return
        try:
            await self._client.run_until_disconnected()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            app.log.warning(f"Telethon listener to'xtadi: {exc}")
        finally:
            self.connected = False

    async def stop(self):
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass
        self._client = None
        self.connected = False


_custom_session_factory: Callable[[], Any] | None = None
_active_session: Any = None
_last_status_reason: str | None = None


def set_session_factory(factory: Callable[[], Any] | None):
    """Testlarda mock userbot sessiyasini ulash uchun."""
    global _custom_session_factory
    _custom_session_factory = factory


def reset_session_factory():
    global _custom_session_factory, _active_session, _last_status_reason
    _custom_session_factory = None
    _active_session = None
    _last_status_reason = None


def _is_telethon_available() -> bool:
    try:
        import telethon  # noqa: F401
        return True
    except ImportError:
        return False


def _read_userbot_credentials() -> tuple[int, str, str] | None:
    raw_id = (os.getenv("TG_API_ID") or os.getenv("TELEGRAM_API_ID") or "").strip()
    api_hash = (os.getenv("TG_API_HASH") or os.getenv("TELEGRAM_API_HASH") or "").strip()
    sess = (os.getenv("TG_USERBOT_SESSION") or os.getenv("USERBOT_SESSION") or "").strip()
    if not (raw_id and api_hash and sess):
        return None
    if not raw_id.isdigit():
        return None
    return int(raw_id), api_hash, sess


def get_connection_status() -> dict:
    lib_ok = _is_telethon_available()
    creds = _read_userbot_credentials()
    has_factory = _custom_session_factory is not None
    connected = bool(_active_session is not None and getattr(_active_session, "connected", False))

    if connected:
        adapter = "mock" if isinstance(_active_session, MockUserbotSession) else "telethon"
        reason = "Ulangan (faqat o'qish va o'rganish)"
    elif has_factory:
        adapter = "mock"
        reason = _last_status_reason or "Mock sessiya tayyor (ulanish kutilmoqda)"
    elif not creds:
        adapter = "none"
        reason = _last_status_reason or "Sessiya sozlanmagan (TG_API_ID / TG_API_HASH / TG_USERBOT_SESSION yo'q)"
    elif not lib_ok:
        adapter = "none"
        reason = _last_status_reason or "Telethon kutubxonasi o'rnatilmagan (izolyatsiya rejimi)"
    else:
        adapter = "telethon"
        reason = _last_status_reason or "Tayyor (ulanish kutilmoqda)"

    return {
        "connected": connected,
        "configured": bool(creds is not None or has_factory),
        "library_available": lib_ok or has_factory,
        "mode": MODE_LEARN_ONLY,
        "adapter": adapter,
        "reason": reason,
    }


async def start_listener() -> dict:
    """
    Profil tinglovchisini xavfsiz ishga tushiradi.
    Sessiya yoki kutubxona bo'lmasa ham HECH QACHON exception chiqarmaydi.
    """
    global _active_session, _last_status_reason
    await stop_listener()

    if _custom_session_factory is not None:
        try:
            sess = _custom_session_factory()
            await sess.start(process_incoming_message)
            _active_session = sess
            _last_status_reason = "Mock sessiya ulandi (learn_only)"
            return {"ok": True, **get_connection_status()}
        except Exception as exc:
            _last_status_reason = f"Mock sessiya xatoligi: {exc}"
            app.log.warning(_last_status_reason)
            return {"ok": False, **get_connection_status()}

    creds = _read_userbot_credentials()
    if creds is None:
        _last_status_reason = "Sessiya sozlanmagan (botning qolgan qismlari normal ishlaydi)"
        return {"ok": False, **get_connection_status()}

    if not _is_telethon_available():
        _last_status_reason = "Telethon kutubxonasi o'rnatilmagan (izolyatsiya rejimi)"
        return {"ok": False, **get_connection_status()}

    try:
        api_id, api_hash, sess_str = creds
        sess = TelethonReadOnlySession(api_id, api_hash, sess_str)
        await sess.start(process_incoming_message)
        _active_session = sess
        _last_status_reason = "Telethon sessiyasi ulandi (learn_only)"
        return {"ok": True, **get_connection_status()}
    except Exception as exc:
        _active_session = None
        _last_status_reason = f"Ulanishda izolyatsiya xatoligi: {exc}"
        app.log.warning(f"Profil userbot ulanmadi (bot ishlashda davom etadi): {exc}")
        try:
            db.log_error("ProfileStartError", str(exc), traceback.format_exc(), "feat_profile.start_listener")
        except Exception:
            pass
        return {"ok": False, **get_connection_status()}


async def stop_listener():
    global _active_session
    if _active_session is not None:
        try:
            await _active_session.stop()
        except Exception as exc:
            app.log.warning(f"Profil listener to'xtatishda xatolik: {exc}")
        _active_session = None


# ------------------------------------------------------------------ 4. Bot UI ("👤 Profil (Test: O'rganish)")

def render_profile_home() -> tuple[str, InlineKeyboardMarkup]:
    st = get_connection_status()
    chats = list_watched_chats()
    enabled_cnt = sum(1 for c in chats if int(c["is_enabled"]))
    _, total_learned = list_learned_messages(limit=1, offset=0)
    ai_on = db.get_setting("profile_ai_learn", "1") == "1"

    conn_line = (
        f"🟢 <b>Ulangan</b> ({app.esc(st['adapter'])})"
        if st["connected"]
        else f"⏸ <b>Kutilmoqda / Izolyatsiya</b> — {app.esc(st['reason'])}"
    )

    lines = [
        "👤 <b>Profil (Test: O'rganish)</b>\n",
        f"• 🔌 <b>Holat:</b> {conn_line}",
        "• 🛡 <b>Rejim:</b> <code>learn_only</code> (faqat kiruvchi xabarlarni o'qiydi va o'rganadi; yozmaydi/javob bermaydi)",
        f"• 💬 <b>Tanlangan chatlar:</b> {enabled_cnt} ta faol / {len(chats)} ta jami",
        f"• 🧠 <b>O'rganilgan yozuvlar:</b> {total_learned} ta",
        f"• 🤖 <b>Ixtiyoriy AI tahlil:</b> {'✅ Yoqilgan' if ai_on else '⏸ O‘chirilgan'}",
    ]

    if chats:
        counts = get_learned_counts_by_chat()
        lines.append("\n<b>So'nggi tanlangan chatlar:</b>")
        for c in chats[:5]:
            icon = "🟢" if int(c["is_enabled"]) else "⏸"
            cnt = counts.get(int(c["chat_id"]), 0)
            lines.append(
                f"{icon} <b>{app.esc(c['title'])}</b> "
                f"(<code>{c['chat_id']}</code>, {app.esc(c['chat_type'])}) — {cnt} ta yozuv"
            )

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [btn("➕ Chat qo'shish", "pf:add"), btn(f"📋 Tanlangan chatlar ({len(chats)})", "pf:chats")],
        [btn(f"🧠 O'rganilgan ma'lumotlar ({total_learned})", "pf:learned:0")],
        [btn(f"🤖 AI tahlil: {'✅ Yoqilgan' if ai_on else '⏸ O‘chirilgan'}", "pf:aitoggle")],
        [btn("⬅️ Sozlamalar", "se:home")],
    ])
    return "\n".join(lines), kb


def render_watched_chats() -> tuple[str, InlineKeyboardMarkup]:
    chats = list_watched_chats()
    counts = get_learned_counts_by_chat()
    rows: list[list[InlineKeyboardButton]] = []
    if not chats:
        text = (
            "📋 <b>Tanlangan chatlar</b>\n\n"
            "Hali birorta ham chat qo'shilmagan.\n"
            "«➕ Chat qo'shish» tugmasi orqali <code>chat_id</code> kiriting."
        )
    else:
        lines = ["📋 <b>Tanlangan chatlar</b>\n<i>Faqat 🟢 yoqilgan chatlardan xabarlar o'rganiladi.</i>\n"]
        for c in chats:
            icon = "🟢" if int(c["is_enabled"]) else "⏸"
            cnt = counts.get(int(c["chat_id"]), 0)
            lines.append(
                f"{icon} <b>{app.esc(c['title'])}</b> — <code>{c['chat_id']}</code> "
                f"({app.esc(c['chat_type'])}, {cnt} ta)"
            )
            rows.append([btn(f"{icon} {c['title'][:26]} ({cnt})", f"pf:chat:{c['id']}")])
        text = "\n".join(lines)

    rows.append([btn("➕ Chat qo'shish", "pf:add"), btn("⬅️ Profil", "pf:home")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def render_chat_detail(row_id: int) -> tuple[str, InlineKeyboardMarkup] | None:
    c = get_watched_chat_by_id(row_id)
    if not c:
        return None
    enabled = bool(int(c["is_enabled"]))
    recent, total = list_learned_messages(limit=3, offset=0, chat_id=int(c["chat_id"]))
    lines = [
        f"💬 <b>{app.esc(c['title'])}</b>\n",
        f"• 🆔 <b>Chat ID:</b> <code>{c['chat_id']}</code>",
        f"• 📂 <b>Turi:</b> {app.esc(CHAT_TYPE_LABELS.get(c['chat_type'], c['chat_type']))}",
        f"• 🛡 <b>Rejim:</b> <code>{app.esc(c['mode'])}</code> (faqat o'rganish)",
        f"• 🔌 <b>Holati:</b> {'🟢 Yoqilgan (o‘rganmoqda)' if enabled else '⏸ O‘chirilgan (e’tiborsiz qoldiriladi)'}",
        f"• 🧠 <b>O'rganilgan xabarlar:</b> {total} ta",
    ]
    if recent:
        lines.append("\n<b>Oxirgi o'rganilganlar:</b>")
        for r in recent:
            tag = app.esc(r.get("topic_tag") or "umumiy")
            summ = app.esc((r.get("learned_summary") or r["message_text"])[:110])
            lines.append(f"• <code>#{tag}</code> {summ}")

    toggle_lbl = "⏸ O'chirish" if enabled else "▶️ Yoqish"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [btn(toggle_lbl, f"pf:tg:{c['id']}"), btn("🧠 Yozuvlar", f"pf:cl:{c['id']}:0")],
        [btn("🗑 Ro'yxatdan o'chirish", f"pf:del:{c['id']}")],
        [btn("⬅️ Chatlar ro'yxati", "pf:chats")],
    ])
    return "\n".join(lines), kb


def render_learned_view(page: int = 0, chat_row_id: int | None = None) -> tuple[str, InlineKeyboardMarkup]:
    per_page = 5
    offset = max(0, page) * per_page
    target_chat = get_watched_chat_by_id(chat_row_id) if chat_row_id is not None else None
    filter_cid = int(target_chat["chat_id"]) if target_chat else None

    rows, total = list_learned_messages(limit=per_page, offset=offset, chat_id=filter_cid)
    total_pages = max(1, (total + per_page - 1) // per_page)
    cur_page = min(max(0, page), total_pages - 1)

    header = (
        f"🧠 <b>O'rganilgan ma'lumotlar — {app.esc(target_chat['title'])}</b>"
        if target_chat
        else "🧠 <b>O'rganilgan ma'lumotlar (Barcha chatlar)</b>"
    )
    lines = [f"{header} (sahifa {cur_page + 1}/{total_pages}, jami {total} ta)\n"]
    if not rows:
        lines.append("<i>Hali o'rganilgan xabarlar yo'q.</i>")
    else:
        for r in rows:
            ts = str(r.get("created_at") or "")[:16].replace("T", " ")
            chat_lbl = app.esc(r.get("chat_title") or f"Chat {r['chat_id']}")
            sender = f" · {app.esc(r['sender_label'])}" if r.get("sender_label") else ""
            tag = app.esc(r.get("topic_tag") or "umumiy")
            summ = app.esc((r.get("learned_summary") or r["message_text"])[:180])
            lines.append(f"• <b>[{ts}] {chat_lbl}{sender}</b>\n  <code>#{tag}</code> {summ}")

    kb_rows: list[list[InlineKeyboardButton]] = []
    nav: list[InlineKeyboardButton] = []
    prefix = f"pf:cl:{chat_row_id}:" if chat_row_id is not None else "pf:learned:"
    if cur_page > 0:
        nav.append(btn("⬅️ Oldingi", f"{prefix}{cur_page - 1}"))
    if (cur_page + 1) * per_page < total:
        nav.append(btn("Keyingi ➡️", f"{prefix}{cur_page + 1}"))
    if nav:
        kb_rows.append(nav)
    back_cb = f"pf:chat:{chat_row_id}" if chat_row_id is not None else "pf:home"
    kb_rows.append([btn("⬅️ Orqaga", back_cb)])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)


@router.message(Command("profil"))
async def cmd_profile(message: Message, state: FSMContext):
    await state.clear()
    txt, kb = render_profile_home()
    await messenger.send(txt, "info", kb)


@router.callback_query(F.data == "pf:home")
async def cb_profile_home(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await cb.answer()
    txt, kb = render_profile_home()
    await _safe_edit(cb.message, txt, kb)


@router.callback_query(F.data == "pf:aitoggle")
async def cb_profile_ai_toggle(cb: CallbackQuery):
    cur = db.get_setting("profile_ai_learn", "1") == "1"
    db.set_setting("profile_ai_learn", "0" if cur else "1")
    await cb.answer("Saqlandi")
    txt, kb = render_profile_home()
    await _safe_edit(cb.message, txt, kb)


@router.callback_query(F.data == "pf:chats")
async def cb_profile_chats(cb: CallbackQuery):
    await cb.answer()
    txt, kb = render_watched_chats()
    await _safe_edit(cb.message, txt, kb)


@router.callback_query(F.data == "pf:add")
async def cb_profile_add(cb: CallbackQuery, state: FSMContext):
    await cb.answer()
    await state.clear()
    await state.set_state(ProfileAddState.waiting_chat)
    await common.ask(
        state,
        "➕ <b>Kuzatiladigan chat qo'shish</b> (faqat o'rganish rejimi)\n\n"
        "Chat ID va ixtiyoriy nom/tegni yuboring:\n"
        "Masalan: <code>-1001234567890 | Fizika guruhi</code> yoki <code>123456789</code>",
    )


@router.message(ProfileAddState.waiting_chat)
async def process_profile_add_chat(message: Message, state: FSMContext):
    await common.track_user(state, message)
    raw = (message.text or "").strip()
    if not raw:
        await messenger.send("Iltimos, chat_id kiriting (masalan: <code>-1001234567890 | Darslar</code>).", "confirm", bind_trigger=False)
        return

    if "|" in raw:
        cid_part, title_part = [p.strip() for p in raw.split("|", 1)]
    else:
        parts = raw.split(maxsplit=1)
        cid_part = parts[0].strip()
        title_part = parts[1].strip() if len(parts) > 1 else ""

    try:
        cid = parse_chat_id(cid_part)
    except ValueError as exc:
        await messenger.send(f"⚠️ {app.esc(exc)}", "confirm", bind_trigger=False)
        return

    detected = infer_chat_type(cid)
    await state.update_data(new_chat_id=cid, new_chat_title=title_part or f"Chat {cid}", detected_type=detected)
    await state.set_state(ProfileAddState.waiting_type)
    await common.ask(
        state,
        f"💬 Chat: <b>{app.esc(title_part or f'Chat {cid}')}</b> (<code>{cid}</code>)\n"
        f"Chat turini tanlang (avto-aniqlandi: <code>{detected}</code>):",
        [
            [(f"✅ Avto ({detected})", "pf:nt:auto")],
            [("👤 private", "pf:nt:private"), ("👥 group", "pf:nt:group")],
            [("🏢 supergroup", "pf:nt:supergroup"), ("📢 channel", "pf:nt:channel")],
        ],
    )


@router.callback_query(ProfileAddState.waiting_type, F.data.startswith("pf:nt:"))
async def cb_profile_pick_type(cb: CallbackQuery, state: FSMContext):
    chosen = cb.data.split(":", 2)[2]
    data = await state.get_data()
    cid = data.get("new_chat_id")
    title = data.get("new_chat_title", "")
    detected = data.get("detected_type", "private")
    if cid is None:
        await cb.answer("Sessiya eskirgan, qaytadan urinib ko'ring", show_alert=True)
        await common.clear_prompts(state)
        await state.clear()
        return

    ctype = detected if chosen == "auto" else chosen
    saved = add_watched_chat(cid, title=title, chat_type=ctype, is_enabled=True)
    await cb.answer("Chat qo'shildi!")
    await common.clear_prompts(state)
    await state.clear()
    txt, kb = render_watched_chats()
    await messenger.send(
        f"✅ Qo'shildi: <b>{app.esc(saved['title'])}</b> (<code>{saved['chat_id']}</code>, <code>{saved['mode']}</code>)\n\n"
        + txt,
        "info",
        kb,
        bind_trigger=False,
    )


@router.callback_query(F.data.regexp(r"^pf:chat:\d+$"))
async def cb_profile_chat_detail(cb: CallbackQuery):
    row_id = int(cb.data.split(":")[2])
    view = render_chat_detail(row_id)
    if not view:
        await cb.answer("Chat topilmadi", show_alert=True)
        return
    await cb.answer()
    txt, kb = view
    await _safe_edit(cb.message, txt, kb)


@router.callback_query(F.data.regexp(r"^pf:tg:\d+$"))
async def cb_profile_chat_toggle(cb: CallbackQuery):
    row_id = int(cb.data.split(":")[2])
    updated = toggle_watched_chat(row_id)
    if not updated:
        await cb.answer("Chat topilmadi", show_alert=True)
        return
    await cb.answer("Yoqildi" if int(updated["is_enabled"]) else "O'chirildi")
    view = render_chat_detail(row_id)
    if view:
        await _safe_edit(cb.message, view[0], view[1])


@router.callback_query(F.data.regexp(r"^pf:del:\d+$"))
async def cb_profile_chat_delete(cb: CallbackQuery):
    row_id = int(cb.data.split(":")[2])
    deleted = delete_watched_chat(row_id)
    await cb.answer("O'chirildi" if deleted else "Topilmadi")
    txt, kb = render_watched_chats()
    await _safe_edit(cb.message, txt, kb)


@router.callback_query(F.data.regexp(r"^pf:learned:\d+$"))
async def cb_profile_learned(cb: CallbackQuery):
    page = int(cb.data.split(":")[2])
    await cb.answer()
    txt, kb = render_learned_view(page=page)
    await _safe_edit(cb.message, txt, kb)


@router.callback_query(F.data.regexp(r"^pf:cl:\d+:\d+$"))
async def cb_profile_chat_learned(cb: CallbackQuery):
    parts = cb.data.split(":")
    row_id, page = int(parts[2]), int(parts[3])
    await cb.answer()
    txt, kb = render_learned_view(page=page, chat_row_id=row_id)
    await _safe_edit(cb.message, txt, kb)
