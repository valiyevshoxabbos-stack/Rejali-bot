"""
AltronBek 4.0.1: Telegram Profil (Userbot) — Shaxsiy Akkauntga Kirish,
Kontaktlar/Chatlar Ro'yxati (chat_id bilan) va Qat'iy Faqat O'rganish (learn_only) Moduli.

Qat'iy xavfsizlik va izolyatsiya qoidalari:
- Akkaunt ulangach, boshqa chatlarga xabar yuborish, forward qilish, reaksiya bosish
  yoki avto-javob berish MUTLAQO YO'Q (`mode = 'learn_only'`).
- Faqat `profile_watched_chats` jadvalida `is_enabled = 1` bo'lgan `chat_id` lardan keluvchi
  xabarlar qabul qilinib, `profile_learned_messages` jadvaliga saqlanadi va o'rganiladi.
- Agar Telethon kutubxonasi o'rnatilmagan yoki sessiya/API ma'lumotlari sozlanmagan bo'lsa,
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
CHAT_TYPE_SHORT = {
    "private": "shaxsiy",
    "group": "guruh",
    "supergroup": "superguruh",
    "channel": "kanal",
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
    """TELEGRAM_API_ID / TELEGRAM_API_HASH / sessiya sozlanmagan."""


class ProfileNotAuthorizedError(ProfileError):
    """Userbot sessiyasi avtorizatsiyadan o'tmagan."""


class ProfileAddState(StatesGroup):
    waiting_chat = State()
    waiting_type = State()


class ProfileLoginState(StatesGroup):
    waiting_api_id = State()
    waiting_api_hash = State()
    waiting_phone = State()
    waiting_code = State()
    waiting_password = State()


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
    db.ex("UPDATE profile_watched_chats SET is_enabled = ?, mode = 'learn_only' WHERE id = ?", (new_val, int(row_id)))
    return get_watched_chat_by_id(row_id)


def toggle_or_add_watched_chat(
    chat_id: int | str,
    title: str = "",
    chat_type: str | None = None,
) -> dict:
    """Kontaktlar/chatlar ro'yxatidan chatni bir bosishda yoqadi/o'chiradi yoki qo'shadi."""
    cid = parse_chat_id(chat_id)
    existing = get_watched_chat(cid)
    if existing is None:
        return add_watched_chat(cid, title=title, chat_type=chat_type, is_enabled=True)
    new_val = 0 if int(existing["is_enabled"]) else 1
    new_title = (title or "").strip()[:120] or existing["title"]
    new_type = infer_chat_type(cid, chat_type or existing.get("chat_type"))
    db.ex(
        "UPDATE profile_watched_chats SET is_enabled = ?, title = ?, chat_type = ?, mode = 'learn_only' WHERE id = ?",
        (new_val, new_title, new_type, existing["id"]),
    )
    return get_watched_chat_by_id(existing["id"])  # type: ignore[return-value]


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


# ------------------------------------------------------------------ 3. Pluggable Login & Read-Only Session / Listener

def _merge_contacts_and_dialogs(dialogs: list[dict], contacts: list[dict]) -> list[dict]:
    merged: dict[int, dict] = {}
    for item in dialogs:
        cid = int(item["chat_id"])
        merged[cid] = {
            "chat_id": cid,
            "title": (item.get("title") or f"Chat {cid}").strip()[:120],
            "chat_type": infer_chat_type(cid, item.get("chat_type")),
            "source": item.get("source") or "dialog",
            "username": item.get("username"),
            "phone": item.get("phone"),
        }
    for item in contacts:
        cid = int(item["chat_id"])
        if cid in merged:
            if not merged[cid].get("phone") and item.get("phone"):
                merged[cid]["phone"] = item["phone"]
            if not merged[cid].get("username") and item.get("username"):
                merged[cid]["username"] = item["username"]
            continue
        merged[cid] = {
            "chat_id": cid,
            "title": (item.get("title") or f"Kontakt {cid}").strip()[:120],
            "chat_type": infer_chat_type(cid, item.get("chat_type") or "private"),
            "source": "contact",
            "username": item.get("username"),
            "phone": item.get("phone"),
        }
    return list(merged.values())


class MockLoginClient:
    """
    Testlar uchun Telegram login (send_code -> code -> optional 2FA password -> StringSession) mock klienti.
    Tarmoq va sleep ishlatmaydi.
    """

    def __init__(
        self,
        api_id: int,
        api_hash: str,
        *,
        valid_code: str = "12345",
        requires_password: bool = False,
        valid_password: str = "secret2fa",
        session_str: str = "MOCK-STRING-SESSION-v1",
        account_label: str = "Umarkhan (@umarkhan)",
    ):
        self.api_id = api_id
        self.api_hash = api_hash
        self.valid_code = valid_code
        self.requires_password = requires_password
        self.valid_password = valid_password
        self.session_str = session_str
        self.account_label = account_label
        self.phone: str | None = None
        self.phone_code_hash = "mock_hash_001"
        self.closed = False
        self.outbound_calls: list[dict] = []

    async def send_code(self, phone: str) -> dict:
        self.phone = phone
        return {"ok": True, "phone_code_hash": self.phone_code_hash}

    async def sign_in(self, phone: str, code: str, phone_code_hash: str | None = None) -> dict:
        if code != self.valid_code:
            raise ProfileError("Tasdiqlash kodi noto'g'ri.")
        if self.requires_password:
            return {"ok": False, "needs_password": True}
        return {
            "ok": True,
            "needs_password": False,
            "session_str": self.session_str,
            "account_label": self.account_label,
        }

    async def sign_in_password(self, password: str) -> dict:
        if password != self.valid_password:
            raise ProfileError("2FA parol noto'g'ri.")
        return {
            "ok": True,
            "session_str": self.session_str,
            "account_label": self.account_label,
        }

    async def close(self):
        self.closed = True


class TelethonLoginClient:
    """
    Haqiqiy Telethon orqali Telegram shaxsiy akkauntga kirish klienti.
    Faqat kirish va StringSession olish uchun ishlatiladi; hech qanday xabar yubormaydi.
    """

    def __init__(self, api_id: int, api_hash: str):
        self.api_id = int(api_id)
        self.api_hash = api_hash
        self._client = None

    async def _ensure_client(self):
        if self._client is not None:
            return self._client
        try:
            from telethon import TelegramClient
            from telethon.sessions import StringSession
        except ImportError as exc:
            raise ProfileLibraryMissingError("Telethon kutubxonasi o'rnatilmagan") from exc

        client = TelegramClient(StringSession(), self.api_id, self.api_hash)
        await client.connect()
        self._client = client
        return client

    async def send_code(self, phone: str) -> dict:
        client = await self._ensure_client()
        sent = await client.send_code_request(phone)
        return {"ok": True, "phone_code_hash": sent.phone_code_hash}

    @staticmethod
    async def _export_result(client) -> dict:
        me = await client.get_me()
        fname = getattr(me, "first_name", "") or ""
        lname = getattr(me, "last_name", "") or ""
        uname = getattr(me, "username", "") or ""
        phone = getattr(me, "phone", "") or ""
        full_name = f"{fname} {lname}".strip()
        if uname:
            label = f"{full_name} (@{uname})".strip()
        elif full_name:
            label = full_name
        else:
            label = phone or str(getattr(me, "id", "Profil"))
        return {
            "ok": True,
            "needs_password": False,
            "session_str": client.session.save(),
            "account_label": label[:120],
        }

    async def sign_in(self, phone: str, code: str, phone_code_hash: str | None = None) -> dict:
        client = await self._ensure_client()
        from telethon.errors import SessionPasswordNeededError
        try:
            await client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash)
        except SessionPasswordNeededError:
            return {"ok": False, "needs_password": True}
        return await self._export_result(client)

    async def sign_in_password(self, password: str) -> dict:
        client = await self._ensure_client()
        await client.sign_in(password=password)
        return await self._export_result(client)

    async def close(self):
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None


class MockUserbotSession:
    """
    Testlar va oflayn tekshiruv uchun mock userbot sessiyasi (tarmoq va sleep'siz).
    Strict learn-only: tashqi yuborish metodlari chaqirilmasligi kafolatlanadi.
    """

    def __init__(
        self,
        ai_hook: Callable[..., Any] | None = None,
        dialogs: list[dict] | None = None,
        contacts: list[dict] | None = None,
        account_label: str = "Umarkhan (@umarkhan)",
    ):
        self.connected = False
        self.started = False
        self.mode = MODE_LEARN_ONLY
        self.ai_hook = ai_hook
        self.dialogs: list[dict] = list(dialogs or [])
        self.contacts: list[dict] = list(contacts or [])
        self.account_label = account_label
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

    async def fetch_contacts_and_dialogs(self, limit: int = 100) -> list[dict]:
        return _merge_contacts_and_dialogs(self.dialogs, self.contacts)[:limit]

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
    Haqiqiy Telethon sessiyasi (faqat telethon o'rnatilgan va sessiya sozlanganda ishlaydi).
    Qat'iy faqat o'qish: faqat incoming NewMessage, dialoglar va kontaktlarni o'qiydi;
    hech qanday javob/yozish API'si chaqirilmaydi.
    """

    def __init__(self, api_id: int, api_hash: str, session_str: str):
        self.api_id = api_id
        self.api_hash = api_hash
        self.session_str = session_str
        self.connected = False
        self.mode = MODE_LEARN_ONLY
        self.account_label: str | None = None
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

        try:
            me = await client.get_me()
            if me is not None:
                fname = getattr(me, "first_name", "") or ""
                uname = getattr(me, "username", "") or ""
                self.account_label = f"{fname} (@{uname})".strip() if uname else (fname or str(getattr(me, "id", "")))
        except Exception:
            pass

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

    async def fetch_contacts_and_dialogs(self, limit: int = 100) -> list[dict]:
        if self._client is None or not self.connected:
            return []
        dialogs_out: list[dict] = []
        contacts_out: list[dict] = []

        try:
            dialogs = await self._client.get_dialogs(limit=limit)
            for d in dialogs:
                cid = getattr(d, "id", None)
                if cid is None:
                    continue
                if getattr(d, "is_channel", False) and not getattr(d, "is_group", False):
                    ctype = "channel"
                elif getattr(d, "is_group", False):
                    ctype = "supergroup" if str(cid).startswith("-100") else "group"
                else:
                    ctype = "private"
                ent = getattr(d, "entity", None)
                dialogs_out.append({
                    "chat_id": int(cid),
                    "title": getattr(d, "name", None) or getattr(d, "title", None) or f"Chat {cid}",
                    "chat_type": ctype,
                    "source": "dialog",
                    "username": getattr(ent, "username", None),
                    "phone": getattr(ent, "phone", None),
                })
        except Exception as exc:
            app.log.warning(f"Dialoglarni olishda xatolik: {exc}")

        try:
            from telethon.tl.functions.contacts import GetContactsRequest
            res = await self._client(GetContactsRequest(hash=0))
            for u in getattr(res, "users", []) or []:
                uid = getattr(u, "id", None)
                if uid is None:
                    continue
                fname = getattr(u, "first_name", "") or ""
                lname = getattr(u, "last_name", "") or ""
                full_name = f"{fname} {lname}".strip() or getattr(u, "username", None) or f"Kontakt {uid}"
                contacts_out.append({
                    "chat_id": int(uid),
                    "title": full_name,
                    "chat_type": "private",
                    "source": "contact",
                    "username": getattr(u, "username", None),
                    "phone": getattr(u, "phone", None),
                })
        except Exception as exc:
            app.log.warning(f"Kontaktlarni olishda xatolik: {exc}")

        return _merge_contacts_and_dialogs(dialogs_out, contacts_out)[:limit]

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
_custom_login_factory: Callable[[int, str], Any] | None = None
_active_session: Any = None
_last_status_reason: str | None = None
_PENDING_LOGINS: dict[int, dict[str, Any]] = {}
_CACHED_ACCOUNT_CHATS: list[dict] = []


def set_session_factory(factory: Callable[[], Any] | None):
    """Testlarda mock userbot sessiyasini ulash uchun."""
    global _custom_session_factory
    _custom_session_factory = factory


def set_login_factory(factory: Callable[[int, str], Any] | None):
    """Testlarda mock Telegram login klientini ulash uchun."""
    global _custom_login_factory
    _custom_login_factory = factory


def reset_session_factory():
    global _custom_session_factory, _custom_login_factory, _active_session, _last_status_reason
    _custom_session_factory = None
    _custom_login_factory = None
    _active_session = None
    _last_status_reason = None
    _PENDING_LOGINS.clear()
    _CACHED_ACCOUNT_CHATS.clear()


def _is_telethon_available() -> bool:
    try:
        import telethon  # noqa: F401
        return True
    except ImportError:
        return False


def _read_api_pair() -> tuple[int, str, str] | None:
    """
    TELEGRAM_API_ID / TELEGRAM_API_HASH (yoki TG_API_ID / TG_API_HASH) ni
    avval env'dan, bo'lmasa DB `settings` dan o'qiydi.
    Returns: (api_id, api_hash, source: 'env' | 'db')
    """
    env_id = (os.getenv("TELEGRAM_API_ID") or os.getenv("TG_API_ID") or "").strip()
    env_hash = (os.getenv("TELEGRAM_API_HASH") or os.getenv("TG_API_HASH") or "").strip()
    if env_id.isdigit() and env_hash:
        return int(env_id), env_hash, "env"

    db_id = (db.get_setting("profile_api_id") or "").strip()
    db_hash = (db.get_setting("profile_api_hash") or "").strip()
    if db_id.isdigit() and db_hash:
        return int(db_id), db_hash, "db"
    return None


def _read_userbot_credentials() -> tuple[int, str, str] | None:
    pair = _read_api_pair()
    if pair is None:
        return None
    api_id, api_hash, _ = pair
    sess = (
        os.getenv("TG_USERBOT_SESSION")
        or os.getenv("USERBOT_SESSION")
        or db.get_setting("profile_session_str")
        or ""
    ).strip()
    if not sess:
        return None
    return api_id, api_hash, sess


def save_userbot_credentials(
    api_id: int | None = None,
    api_hash: str | None = None,
    session_str: str | None = None,
    account_label: str | None = None,
):
    if api_id is not None:
        db.set_setting("profile_api_id", str(int(api_id)))
    if api_hash is not None:
        db.set_setting("profile_api_hash", str(api_hash).strip())
    if session_str is not None:
        db.set_setting("profile_session_str", str(session_str).strip())
    if account_label is not None:
        db.set_setting("profile_account_label", str(account_label).strip()[:120])


def clear_saved_session():
    for k in ("profile_session_str", "profile_account_label"):
        db.del_setting(k)
    _CACHED_ACCOUNT_CHATS.clear()


def _create_login_client(api_id: int, api_hash: str):
    if _custom_login_factory is not None:
        return _custom_login_factory(api_id, api_hash)
    return TelethonLoginClient(api_id, api_hash)


async def _cleanup_pending_login(uid: int):
    entry = _PENDING_LOGINS.pop(uid, None)
    if entry and entry.get("client") is not None:
        try:
            await entry["client"].close()
        except Exception:
            pass


def get_connection_status() -> dict:
    lib_ok = _is_telethon_available()
    creds = _read_userbot_credentials()
    has_factory = _custom_session_factory is not None
    connected = bool(_active_session is not None and getattr(_active_session, "connected", False))
    acc_label = (
        getattr(_active_session, "account_label", None)
        or db.get_setting("profile_account_label")
    )

    if connected:
        adapter = "mock" if isinstance(_active_session, MockUserbotSession) else "telethon"
        reason = "Ulangan (faqat o'qish va o'rganish)"
    elif has_factory:
        adapter = "mock"
        reason = _last_status_reason or "Mock sessiya tayyor (ulanish kutilmoqda)"
    elif not creds:
        adapter = "none"
        reason = _last_status_reason or "Akkauntga kirilmagan («🔐 Akkauntga kirish» orqali ulang)"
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
        "account_label": acc_label,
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
        if getattr(sess, "account_label", None):
            db.set_setting("profile_account_label", sess.account_label)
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
    _CACHED_ACCOUNT_CHATS.clear()
    if _active_session is not None:
        try:
            await _active_session.stop()
        except Exception as exc:
            app.log.warning(f"Profil listener to'xtatishda xatolik: {exc}")
        _active_session = None


async def get_account_chats_and_contacts(force_refresh: bool = False, limit: int = 100) -> dict:
    """
    Ulangan userbot akkauntidan kontaktlar va chatlar (dialoglar) ro'yxatini oladi.
    Ulanmagan bo'lsa ham xato chiqarmasdan `ok=False` qaytaradi.
    """
    global _CACHED_ACCOUNT_CHATS
    if _active_session is None or not getattr(_active_session, "connected", False):
        return {
            "ok": False,
            "items": [],
            "reason": "Akkaunt ulanmagan. Avval «🔐 Akkauntga kirish» orqali ulaning.",
        }
    if _CACHED_ACCOUNT_CHATS and not force_refresh:
        return {"ok": True, "items": list(_CACHED_ACCOUNT_CHATS)}
    try:
        fetcher = getattr(_active_session, "fetch_contacts_and_dialogs", None)
        if fetcher is None:
            return {"ok": False, "items": [], "reason": "Joriy sessiya kontakt/chat ro'yxatini qo'llab-quvvatlamaydi."}
        items = await fetcher(limit=limit)
        _CACHED_ACCOUNT_CHATS = list(items)
        return {"ok": True, "items": list(_CACHED_ACCOUNT_CHATS)}
    except Exception as exc:
        app.log.warning(f"Kontaktlar va chatlarni olishda xatolik: {exc}")
        return {"ok": False, "items": [], "reason": f"Ro'yxatni olib bo'lmadi: {exc}"}


# ------------------------------------------------------------------ 4. Bot UI ("👤 Profil (Test: O'rganish)")

def render_profile_home() -> tuple[str, InlineKeyboardMarkup]:
    st = get_connection_status()
    chats = list_watched_chats()
    enabled_cnt = sum(1 for c in chats if int(c["is_enabled"]))
    _, total_learned = list_learned_messages(limit=1, offset=0)
    ai_on = db.get_setting("profile_ai_learn", "1") == "1"

    acc_info = f" — <b>{app.esc(st['account_label'])}</b>" if st.get("account_label") else ""
    conn_line = (
        f"🟢 <b>Ulangan</b> ({app.esc(st['adapter'])}{acc_info})"
        if st["connected"]
        else f"⏸ <b>Ulanmagan / Izolyatsiya</b> — {app.esc(st['reason'])}"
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

    rows: list[list[InlineKeyboardButton]] = []
    if st["connected"]:
        rows.append([btn("📇 Kontaktlar va chatlar", "pf:browse:0"), btn("🔌 Chiqish", "pf:logout")])
    else:
        rows.append([btn("🔐 Akkauntga kirish", "pf:login")])
    rows.append([btn("➕ Qo'lda chat qo'shish", "pf:add"), btn(f"📋 Tanlangan chatlar ({len(chats)})", "pf:chats")])
    rows.append([btn(f"🧠 O'rganilgan ma'lumotlar ({total_learned})", "pf:learned:0")])
    rows.append([btn(f"🤖 AI tahlil: {'✅ Yoqilgan' if ai_on else '⏸ O‘chirilgan'}", "pf:aitoggle")])
    rows.append([btn("⬅️ Sozlamalar", "se:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def render_account_chats_browser(items: list[dict], page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    per_page = 6
    total = len(items)
    total_pages = max(1, (total + per_page - 1) // per_page)
    cur_page = min(max(0, page), total_pages - 1)
    start = cur_page * per_page
    chunk = items[start : start + per_page]

    watched_map = {int(c["chat_id"]): c for c in list_watched_chats()}
    lines = [
        f"📇 <b>Akkauntdagi kontaktlar va chatlar</b> (sahifa {cur_page + 1}/{total_pages}, jami {total} ta)\n"
        "<i>Kuzatish uchun kerakli chat tugmasini bosing (faqat <code>learn_only</code>):</i>\n"
    ]
    rows: list[list[InlineKeyboardButton]] = []

    if not chunk:
        lines.append("<i>Kontaktlar yoki chatlar topilmadi.</i>")
    else:
        for it in chunk:
            cid = int(it["chat_id"])
            w = watched_map.get(cid)
            if w and int(w["is_enabled"]):
                icon = "✅"
                state_lbl = "kuzatilmoqda"
            elif w:
                icon = "⏸"
                state_lbl = "o'chirilgan"
            else:
                icon = "➕"
                state_lbl = "tanlanmagan"

            t_short = CHAT_TYPE_SHORT.get(it["chat_type"], it["chat_type"])
            src_lbl = "kontakt" if it.get("source") == "contact" else "chat"
            uname = f" @{app.esc(it['username'])}" if it.get("username") else ""
            lines.append(
                f"{icon} <b>{app.esc(it['title'])}</b>{uname}\n"
                f"   <code>{cid}</code> · {t_short} ({src_lbl}) · {state_lbl}"
            )
            btn_title = it["title"][:22]
            rows.append([btn(f"{icon} {btn_title} | {cid}", f"pf:pick:{cid}:{cur_page}")])

    nav: list[InlineKeyboardButton] = []
    if cur_page > 0:
        nav.append(btn("⬅️ Oldingi", f"pf:browse:{cur_page - 1}"))
    if (cur_page + 1) * per_page < total:
        nav.append(btn("Keyingi ➡️", f"pf:browse:{cur_page + 1}"))
    if nav:
        rows.append(nav)

    rows.append([btn("🔄 Yangilash", "pf:browse_refresh"), btn("⬅️ Profil", "pf:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def render_watched_chats() -> tuple[str, InlineKeyboardMarkup]:
    chats = list_watched_chats()
    counts = get_learned_counts_by_chat()
    rows: list[list[InlineKeyboardButton]] = []
    if not chats:
        text = (
            "📋 <b>Tanlangan chatlar</b>\n\n"
            "Hali birorta ham chat qo'shilmagan.\n"
            "Akkaunt chatlaridan tanlang yoki «➕ Qo'lda chat qo'shish» orqali <code>chat_id</code> kiriting."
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

    rows.append([btn("➕ Qo'lda chat qo'shish", "pf:add"), btn("⬅️ Profil", "pf:home")])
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


# ------------------------------------------------------------------ 5. Handlers: Home, Login Flow, Browse & CRUD

@router.message(Command("profil"))
async def cmd_profile(message: Message, state: FSMContext):
    await _cleanup_pending_login(message.from_user.id)
    await state.clear()
    txt, kb = render_profile_home()
    await messenger.send(txt, "info", kb)


@router.callback_query(F.data == "pf:home")
async def cb_profile_home(cb: CallbackQuery, state: FSMContext):
    await _cleanup_pending_login(cb.from_user.id)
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


# ---- Login FSM: API ID/Hash (env yoki qo'lda) -> Telefon -> Kod -> 2FA Parol -> Sessiya

@router.callback_query(F.data == "pf:login")
async def cb_profile_login_start(cb: CallbackQuery, state: FSMContext):
    await cb.answer()
    uid = cb.from_user.id
    await _cleanup_pending_login(uid)
    await state.clear()

    if not _is_telethon_available() and _custom_login_factory is None:
        await messenger.send(
            "⚠️ <b>Telethon kutubxonasi o'rnatilmagan.</b>\n"
            "Real Telegram profilga ulanish uchun <code>telethon</code> paketi kerak.\n"
            "<i>Botning qolgan barcha funksiyalari odatdagidek ishlashda davom etadi.</i>",
            "info",
            bind_trigger=False,
        )
        return

    pair = _read_api_pair()
    if pair is not None:
        api_id, api_hash, src = pair
        await state.update_data(login_api_id=api_id, login_api_hash=api_hash)
        await state.set_state(ProfileLoginState.waiting_phone)
        await common.ask(
            state,
            f"🔐 <b>Telegram akkauntga kirish</b> (rejim: <code>learn_only</code>)\n\n"
            f"• API ID (<code>{src}</code>): <code>{api_id}</code>\n\n"
            "Telefon raqamingizni xalqaro formatda kiriting (masalan: <code>+998901234567</code>):",
            [[("✏️ Boshqa API ID/Hash kiritish", "pf:login:new_api")]],
        )
        return

    await state.set_state(ProfileLoginState.waiting_api_id)
    await common.ask(
        state,
        "🔐 <b>Telegram akkauntga kirish (1/4)</b>\n\n"
        "<code>TELEGRAM_API_ID</code> (my.telegram.org dan olinadigan raqamli ID) ni kiriting:",
    )


@router.callback_query(F.data == "pf:login:new_api")
async def cb_profile_login_new_api(cb: CallbackQuery, state: FSMContext):
    await cb.answer()
    await state.set_state(ProfileLoginState.waiting_api_id)
    await common.ask(
        state,
        "🔐 <b>Yangi API ma'lumotlari (1/4)</b>\n\n"
        "<code>TELEGRAM_API_ID</code> (raqam) ni kiriting:",
    )


@router.message(ProfileLoginState.waiting_api_id)
async def process_login_api_id(message: Message, state: FSMContext):
    await common.track_user(state, message)
    raw = (message.text or "").strip()
    if not raw.isdigit() or int(raw) <= 0:
        await messenger.send("⚠️ API ID musbat butun son bo'lishi kerak.", "confirm", bind_trigger=False)
        return
    await state.update_data(login_api_id=int(raw))
    await state.set_state(ProfileLoginState.waiting_api_hash)
    await common.ask(
        state,
        "🔐 <b>Telegram akkauntga kirish (2/4)</b>\n\n"
        "<code>TELEGRAM_API_HASH</code> ni kiriting:",
    )


@router.message(ProfileLoginState.waiting_api_hash)
async def process_login_api_hash(message: Message, state: FSMContext):
    await common.track_user(state, message)
    raw = (message.text or "").strip()
    if len(raw) < 10:
        await messenger.send("⚠️ API Hash noto'g'ri ko'rinadi (kamida 10 ta belgi).", "confirm", bind_trigger=False)
        return
    await state.update_data(login_api_hash=raw)
    await state.set_state(ProfileLoginState.waiting_phone)
    await common.ask(
        state,
        "📱 <b>Telegram akkauntga kirish (3/4)</b>\n\n"
        "Telefon raqamingizni xalqaro formatda kiriting (masalan: <code>+998901234567</code>):",
    )


@router.message(ProfileLoginState.waiting_phone)
async def process_login_phone(message: Message, state: FSMContext):
    await common.track_user(state, message)
    raw_phone = re.sub(r"[\s\-()]+", "", (message.text or "").strip())
    if not re.fullmatch(r"\+?\d{7,16}", raw_phone):
        await messenger.send("⚠️ Telefon raqam noto'g'ri. Masalan: <code>+998901234567</code>", "confirm", bind_trigger=False)
        return
    phone = raw_phone if raw_phone.startswith("+") else f"+{raw_phone}"

    data = await state.get_data()
    api_id = data.get("login_api_id")
    api_hash = data.get("login_api_hash")
    if not api_id or not api_hash:
        await messenger.send("⚠️ API ID/Hash topilmadi. Jarayonni qaytadan boshlang.", "confirm", bind_trigger=False)
        await common.clear_prompts(state)
        await state.clear()
        return

    uid = message.from_user.id
    await _cleanup_pending_login(uid)
    client = _create_login_client(int(api_id), str(api_hash))
    try:
        res = await client.send_code(phone)
    except Exception as exc:
        await client.close()
        app.log.warning(f"Telegram kod yuborishda xatolik: {exc}")
        await messenger.send(f"⚠️ Kod yuborib bo'lmadi: <code>{app.esc(exc)}</code>", "confirm", bind_trigger=False)
        return

    _PENDING_LOGINS[uid] = {
        "client": client,
        "api_id": int(api_id),
        "api_hash": str(api_hash),
        "phone": phone,
        "phone_code_hash": res.get("phone_code_hash"),
    }
    await state.set_state(ProfileLoginState.waiting_code)
    await common.ask(
        state,
        "📩 <b>Tasdiqlash kodi yuborildi!</b>\n\n"
        "Telegramdan kelgan kodni kiriting.\n"
        "<i>Maslahat: Telegram kodni yashirib qo'ymasligi uchun oraliq bilan yozishingiz mumkin (masalan: <code>12 345</code>).</i>",
    )


async def _finalize_login(uid: int, state: FSMContext, api_id: int, api_hash: str, session_str: str, account_label: str):
    save_userbot_credentials(
        api_id=api_id,
        api_hash=api_hash,
        session_str=session_str,
        account_label=account_label,
    )
    await _cleanup_pending_login(uid)
    await common.clear_prompts(state)
    await state.clear()

    listener_res = await start_listener()
    chats_res = await get_account_chats_and_contacts(force_refresh=True)

    status_txt = (
        f"✅ <b>Telegram akkaunt ulandi!</b>\n"
        f"• 👤 <b>Profil:</b> {app.esc(account_label)}\n"
        f"• 🛡 <b>Rejim:</b> <code>learn_only</code> (faqat qabul qilish va o'rganish)\n"
        f"• 🔌 <b>Tinglovchi:</b> {'🟢 Faol' if listener_res.get('connected') else '⚠️ Kutish holatida'}\n"
    )

    if chats_res["ok"] and chats_res["items"]:
        browser_txt, browser_kb = render_account_chats_browser(chats_res["items"], page=0)
        await messenger.send(status_txt + "\n" + browser_txt, "info", browser_kb, bind_trigger=False)
    else:
        txt, kb = render_profile_home()
        await messenger.send(status_txt + "\n" + txt, "info", kb, bind_trigger=False)


@router.message(ProfileLoginState.waiting_code)
async def process_login_code(message: Message, state: FSMContext):
    await common.track_user(state, message)
    code = re.sub(r"[\s.\-]+", "", (message.text or "").strip())
    if not code or not code.isdigit():
        await messenger.send("⚠️ Kod faqat raqamlardan iborat bo'lishi kerak (masalan: <code>12345</code> yoki <code>12 345</code>).", "confirm", bind_trigger=False)
        return

    uid = message.from_user.id
    pending = _PENDING_LOGINS.get(uid)
    if not pending:
        await messenger.send("⚠️ Kirish sessiyasi topilmadi. Qaytadan boshlang.", "confirm", bind_trigger=False)
        await common.clear_prompts(state)
        await state.clear()
        return

    client = pending["client"]
    try:
        res = await client.sign_in(
            phone=pending["phone"],
            code=code,
            phone_code_hash=pending.get("phone_code_hash"),
        )
    except Exception as exc:
        app.log.warning(f"Telegram kod tekshirishda xatolik: {exc}")
        await messenger.send(f"⚠️ Kod tasdiqlanmadi: <code>{app.esc(exc)}</code>", "confirm", bind_trigger=False)
        return

    if res.get("needs_password"):
        await state.set_state(ProfileLoginState.waiting_password)
        await common.ask(
            state,
            "🔒 <b>Ikki bosqichli tekshiruv (2FA) yoqilgan</b>\n\n"
            "Telegram bulutli parolingizni kiriting (xabar tekshiruvdan so'ng o'chiriladi):",
        )
        return

    await _finalize_login(
        uid=uid,
        state=state,
        api_id=pending["api_id"],
        api_hash=pending["api_hash"],
        session_str=res["session_str"],
        account_label=res.get("account_label") or pending["phone"],
    )


@router.message(ProfileLoginState.waiting_password)
async def process_login_password(message: Message, state: FSMContext):
    await common.track_user(state, message)
    pwd = (message.text or "").strip()
    if not pwd:
        await messenger.send("⚠️ 2FA parol bo'sh bo'lmasligi kerak.", "confirm", bind_trigger=False)
        return

    uid = message.from_user.id
    pending = _PENDING_LOGINS.get(uid)
    if not pending:
        await messenger.send("⚠️ Kirish sessiyasi topilmadi. Qaytadan boshlang.", "confirm", bind_trigger=False)
        await common.clear_prompts(state)
        await state.clear()
        return

    client = pending["client"]
    try:
        res = await client.sign_in_password(pwd)
    except Exception as exc:
        app.log.warning(f"Telegram 2FA tekshirishda xatolik: {exc}")
        await messenger.send(f"⚠️ 2FA parol tasdiqlanmadi: <code>{app.esc(exc)}</code>", "confirm", bind_trigger=False)
        return

    await _finalize_login(
        uid=uid,
        state=state,
        api_id=pending["api_id"],
        api_hash=pending["api_hash"],
        session_str=res["session_str"],
        account_label=res.get("account_label") or pending["phone"],
    )


@router.callback_query(F.data == "pf:logout")
async def cb_profile_logout(cb: CallbackQuery):
    await stop_listener()
    clear_saved_session()
    await cb.answer("Sessiya uzildi")
    txt, kb = render_profile_home()
    await _safe_edit(cb.message, txt, kb)


# ---- Contacts & Chats Browser + Selection

@router.callback_query(F.data.regexp(r"^pf:browse:\d+$"))
async def cb_profile_browse(cb: CallbackQuery):
    page = int(cb.data.split(":")[2])
    res = await get_account_chats_and_contacts(force_refresh=False)
    if not res["ok"]:
        await cb.answer(res.get("reason", "Ulanmagan"), show_alert=True)
        return
    await cb.answer()
    txt, kb = render_account_chats_browser(res["items"], page=page)
    await _safe_edit(cb.message, txt, kb)


@router.callback_query(F.data == "pf:browse_refresh")
async def cb_profile_browse_refresh(cb: CallbackQuery):
    res = await get_account_chats_and_contacts(force_refresh=True)
    if not res["ok"]:
        await cb.answer(res.get("reason", "Yangilab bo'lmadi"), show_alert=True)
        return
    await cb.answer("Ro'yxat yangilandi")
    txt, kb = render_account_chats_browser(res["items"], page=0)
    await _safe_edit(cb.message, txt, kb)


@router.callback_query(F.data.regexp(r"^pf:pick:-?\d+:\d+$"))
async def cb_profile_pick_from_browser(cb: CallbackQuery):
    parts = cb.data.split(":")
    cid = int(parts[2])
    page = int(parts[3])

    res = await get_account_chats_and_contacts(force_refresh=False)
    items = res.get("items") or []
    match = next((it for it in items if int(it["chat_id"]) == cid), None)
    title = match["title"] if match else f"Chat {cid}"
    ctype = match["chat_type"] if match else None

    saved = toggle_or_add_watched_chat(cid, title=title, chat_type=ctype)
    await cb.answer("Kuzatish yoqildi" if int(saved["is_enabled"]) else "Kuzatish o'chirildi")
    txt, kb = render_account_chats_browser(items, page=page)
    await _safe_edit(cb.message, txt, kb)


# ---- Watched Chats List, Manual Add, Detail, Toggle, Delete, Learned View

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
