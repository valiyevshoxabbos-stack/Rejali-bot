"""
AltronBek 4.0.1 — Variant C: Kichik kod o'zgarishlari + Blind Review Key + `/qaytarish`.

Qat'iy xavfsizlik qoidalari:
1. Qizil zona (TAQIQLANGAN): `main.py`, `db.py`, `feat_profile.py`, `.env` / token / secret fayllar.
2. Faqat Whitelist'dagi kichik modullar va ko'pi bilan 50 qatorlik o'zgarishlarga ruxsat beriladi.
   50 qatordan katta o'zgarish -> "Bu katta o'zgarish, Antigravity orqali bajaring".
3. Blind Review Key: kod ichiga `# REVIEW-KEY: XXX-XXX` yashiriladi va `code_patches` jadvalida
   `pending` holatda (TTL = 1 soat) saqlanadi. Foydalanuvchi kalitni yubormaguncha
   `[🚀 GitHub'ga yuklash]` tugmasi ochilmaydi.
4. Yuklashdan oldin `# REVIEW-KEY: ...` olib tashlanadi, `ast.parse()` orqali sintaksis tekshiriladi,
   eski nusxa va commit SHA `code_backups` ga yoziladi va GitHub API orqali commit qilinadi.
5. `/qaytarish`: oxirgi `code_backups` nusxasini GitHub'ga qayta commit qilib tiklaydi.
"""

import ast
import base64
import difflib
import json
import os
import re
import secrets
from datetime import datetime, timedelta
from typing import Any

import requests
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import app
import db
import messenger

router = Router()

CODE_DIR = os.path.dirname(os.path.abspath(__file__))

MAX_CHANGED_LINES = 50
PATCH_TTL_HOURS = 1
LARGE_PATCH_ERROR = "Bu katta o'zgarish, Antigravity orqali bajaring"

# Qizil zona: AI hech qachon tegishi mumkin bo'lmagan fayllar
RED_ZONE_FILES: frozenset[str] = frozenset({
    "main.py",
    "db.py",
    "feat_profile.py",
    "feat_patch.py",
    ".env",
    ".env.example",
    "requirements.txt",
    "procfile",
    "dockerfile",
    "railway.json",
})

RED_ZONE_KEYWORDS: tuple[str, ...] = (
    ".env",
    "token",
    "secret",
    "credential",
    ".key",
    ".pem",
    ".db",
    ".sqlite",
)

# Qat'iy Whitelist: faqat arxitekturaga ta'sir qilmaydigan ruxsat etilgan modullar
ALLOWED_PATCH_FILES: frozenset[str] = frozenset({
    "services.py",
    "jobs.py",
    "messenger.py",
    "scoring.py",
    "qazo.py",
    "schedule_data.py",
    "feat_weather.py",
    "feat_settings.py",
    "feat_summary.py",
    "feat_reminders.py",
    "feat_qazo.py",
    "feat_sleep.py",
    "feat_birthdays.py",
    "feat_weight.py",
    "feat_stats.py",
    "feat_status.py",
    "feat_cleanup.py",
    "feat_journal.py",
    "feat_calculator.py",
    "feat_challenges.py",
    "feat_finance.py",
    "feat_market.py",
    "feat_health.py",
    "feat_education.py",
    "feat_uni.py",
    "feat_schedules.py",
    "feat_ai_core.py",
    "feat_ai_router.py",
    "feat_ai_chat.py",
    "feat_ai_tools.py",
})

REVIEW_KEY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
REVIEW_KEY_LINE_RE = re.compile(r"^\s*#\s*REVIEW-KEY:\s*[A-Z0-9]{3}-[A-Z0-9]{3}\s*$", re.IGNORECASE)
REVIEW_KEY_INPUT_RE = re.compile(r"^(?:#\s*REVIEW-KEY:\s*|REVIEW-KEY:\s*)?([A-Za-z0-9]{3}-[A-Za-z0-9]{3})$", re.IGNORECASE)


def btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


# ------------------------------------------------------------------ Validation & Helpers

def normalize_repo_path(file_path: str) -> str:
    s = (file_path or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def validate_target_path(file_path: str) -> tuple[bool, str]:
    """
    Qizil zona va Whitelist tekshiruvi.
    Returns: (is_allowed, reason_if_blocked)
    """
    raw = (file_path or "").strip().replace("\\", "/")
    if not raw:
        return False, "Fayl nomi bo'sh."
    if ".." in raw.split("/") or raw.startswith("/") or ":" in raw:
        return False, "⛔ Xavfsizlik bloki: ruxsat etilmagan fayl yo'li."

    norm = normalize_repo_path(raw)
    if not norm:
        return False, "Fayl nomi bo'sh."

    low = norm.lower()
    base = os.path.basename(low)

    if base in RED_ZONE_FILES:
        return False, f"⛔ Qizil zona: `{os.path.basename(norm)}` faylini AI orqali o'zgartirish taqiqlangan."

    if any(kw in low for kw in RED_ZONE_KEYWORDS):
        return False, f"⛔ Qizil zona: maxfiy/tizim faylini (`{norm}`) o'zgartirish taqiqlangan."

    if not base.endswith(".py"):
        return False, "⛔ Faqat ruxsat etilgan `.py` modullariga kichik patch kiritish mumkin."

    if base not in ALLOWED_PATCH_FILES:
        return False, f"⛔ Whitelist bloki: `{os.path.basename(norm)}` fayli kichik patch ro'yxatida yo'q."

    return True, ""


def generate_review_key() -> str:
    """Bir martalik tasodifiy Blind Review kalitini yaratadi (masalan: X9K-42M)."""
    p1 = "".join(secrets.choice(REVIEW_KEY_ALPHABET) for _ in range(3))
    p2 = "".join(secrets.choice(REVIEW_KEY_ALPHABET) for _ in range(3))
    return f"{p1}-{p2}"


def strip_review_key(code: str) -> str:
    """Kod ichidagi `# REVIEW-KEY: ...` qatorini avtomatik olib tashlaydi."""
    lines = code.splitlines(keepends=True)
    kept = [ln for ln in lines if not REVIEW_KEY_LINE_RE.match(ln.rstrip("\r\n"))]
    return "".join(kept)


def inject_review_key(original_code: str, patched_code: str, review_key: str) -> str:
    """
    `# REVIEW-KEY: {review_key}` qatorini o'zgargan joyga yaqin qatorga yashiradi
    (shunda ham to'liq kodda, ham diff ichida ko'rinadi).
    """
    clean = strip_review_key(patched_code)
    orig_lines = original_code.splitlines(keepends=True)
    new_lines = clean.splitlines(keepends=True)

    insert_idx = 0
    sm = difflib.SequenceMatcher(None, orig_lines, new_lines)
    for tag, _i1, _i2, j1, _j2 in sm.get_opcodes():
        if tag != "equal":
            insert_idx = j1
            break

    indent = ""
    if 0 <= insert_idx < len(new_lines):
        m = re.match(r"^([ \t]*)", new_lines[insert_idx])
        if m:
            indent = m.group(1)

    marker = f"{indent}# REVIEW-KEY: {review_key}\n"
    if not new_lines:
        return marker
    result_lines = new_lines[:insert_idx] + [marker] + new_lines[insert_idx:]
    return "".join(result_lines)


def count_changed_lines(original_code: str, patched_code: str) -> int:
    """`# REVIEW-KEY` qatorini hisobga olmasdan o'zgargan (qo'shilgan + o'chirilgan) qatorlar sonini hisoblaydi."""
    orig_clean = strip_review_key(original_code).splitlines()
    new_clean = strip_review_key(patched_code).splitlines()
    diff = difflib.unified_diff(orig_clean, new_clean, lineterm="")
    changed = 0
    for ln in diff:
        if ln.startswith(("+++", "---", "@@")):
            continue
        if ln.startswith("+") or ln.startswith("-"):
            changed += 1
    return changed


def build_unified_diff(file_path: str, original_code: str, patched_code_with_key: str) -> str:
    diff_lines = difflib.unified_diff(
        original_code.splitlines(),
        patched_code_with_key.splitlines(),
        fromfile=f"a/{file_path}",
        tofile=f"b/{file_path}",
        lineterm="",
    )
    return "\n".join(diff_lines)


def validate_python_syntax(code: str, filename: str = "<patch>") -> tuple[bool, str]:
    """`ast.parse()` orqali Python sintaksisini qat'iy tekshiradi."""
    try:
        ast.parse(code, filename=filename)
        return True, ""
    except SyntaxError as exc:
        line_no = exc.lineno or "?"
        msg = exc.msg or str(exc)
        return False, f"Sintaksis xatoligi (qator {line_no}): {msg}"


# ------------------------------------------------------------------ GitHub API Client (Mockable)

class GitHubAPIError(RuntimeError):
    pass


class GitHubClient:
    """GitHub Contents API (GITHUB_TOKEN, GITHUB_REPO, GITHUB_BRANCH) orqali commit qiluvchi mijoz."""

    def __init__(
        self,
        token: str | None = None,
        repo: str | None = None,
        branch: str | None = None,
        path_prefix: str | None = None,
        timeout: int = 15,
    ):
        self.token = (token if token is not None else os.getenv("GITHUB_TOKEN", "")).strip()
        self.repo = (repo if repo is not None else os.getenv("GITHUB_REPO", "")).strip()
        self.branch = (branch if branch is not None else os.getenv("GITHUB_BRANCH", "main")).strip() or "main"
        self.path_prefix = (path_prefix if path_prefix is not None else os.getenv("GITHUB_PATH_PREFIX", "")).strip().strip("/")
        self.timeout = timeout

    def _full_path(self, file_path: str) -> str:
        norm = normalize_repo_path(file_path)
        if self.path_prefix and not norm.startswith(self.path_prefix + "/"):
            return f"{self.path_prefix}/{norm}"
        return norm

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def get_file(self, file_path: str) -> dict:
        if not self.token:
            raise GitHubAPIError("GITHUB_TOKEN sozlanmagan.")
        if not self.repo:
            raise GitHubAPIError("GITHUB_REPO sozlanmagan (masalan: user/repo).")
        full = self._full_path(file_path)
        url = f"https://api.github.com/repos/{self.repo}/contents/{full}"
        resp = requests.get(url, headers=self._headers(), params={"ref": self.branch}, timeout=self.timeout)
        if not resp.ok:
            raise GitHubAPIError(f"GitHub GET xato ({resp.status_code}): {(resp.text or '')[:160]}")
        data = resp.json()
        content_raw = base64.b64decode(data.get("content", "")).decode("utf-8", errors="replace")
        return {"content": content_raw, "sha": data.get("sha", ""), "path": full}

    def update_file(self, file_path: str, new_content: str, sha: str, message: str) -> dict:
        if not self.token:
            raise GitHubAPIError("GITHUB_TOKEN sozlanmagan.")
        if not self.repo:
            raise GitHubAPIError("GITHUB_REPO sozlanmagan (masalan: user/repo).")
        full = self._full_path(file_path)
        url = f"https://api.github.com/repos/{self.repo}/contents/{full}"
        payload: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(new_content.encode("utf-8")).decode("ascii"),
            "branch": self.branch,
        }
        if sha:
            payload["sha"] = sha
        resp = requests.put(url, headers=self._headers(), json=payload, timeout=self.timeout)
        if not resp.ok:
            raise GitHubAPIError(f"GitHub PUT xato ({resp.status_code}): {(resp.text or '')[:160]}")
        data = resp.json()
        commit_sha = ((data.get("commit") or {}).get("sha")) or ""
        content_sha = ((data.get("content") or {}).get("sha")) or ""
        return {"commit_sha": commit_sha, "content_sha": content_sha, "path": full}


_CUSTOM_GITHUB_CLIENT: Any | None = None


def set_github_client(client: Any | None):
    """Testlar uchun mock GitHub client ulash."""
    global _CUSTOM_GITHUB_CLIENT
    _CUSTOM_GITHUB_CLIENT = client


def reset_github_client():
    global _CUSTOM_GITHUB_CLIENT
    _CUSTOM_GITHUB_CLIENT = None


def get_github_client(override_client: Any | None = None) -> Any:
    if override_client is not None:
        return override_client
    if _CUSTOM_GITHUB_CLIENT is not None:
        return _CUSTOM_GITHUB_CLIENT
    return GitHubClient()


# ------------------------------------------------------------------ Patch Lifecycle (SQLite `code_patches` & `code_backups`)

def _expire_stale_patches():
    now_iso = app.now().isoformat()
    db.ex(
        "UPDATE code_patches SET status = 'expired' WHERE status IN ('pending', 'verified') AND expires_at <= ?",
        (now_iso,),
    )


def create_pending_patch(
    file_path: str,
    original_content: str,
    patched_content: str,
    summary: str = "",
) -> dict:
    """
    Kichik patch tayyorlaydi:
    - Qizil zona va Whitelist tekshiruvi;
    - 50 qatorlik chegara tekshiruvi;
    - Tasodifiy `# REVIEW-KEY: XXX-XXX` yashirish;
    - `code_patches` jadvalida `pending` (TTL = 1 soat) saqlash.
    """
    ok_path, path_err = validate_target_path(file_path)
    if not ok_path:
        return {"ok": False, "error": path_err, "blocked": True}

    norm_path = normalize_repo_path(file_path)
    changed_lines = count_changed_lines(original_content, patched_content)
    if changed_lines == 0:
        return {"ok": False, "error": "Kodda hech qanday o'zgarish topilmadi."}
    if changed_lines > MAX_CHANGED_LINES:
        return {
            "ok": False,
            "error": LARGE_PATCH_ERROR,
            "changed_lines": changed_lines,
            "too_large": True,
        }

    _expire_stale_patches()

    patch_id = secrets.token_hex(4)
    review_key = generate_review_key()
    code_with_key = inject_review_key(original_content, patched_content, review_key)
    diff_text = build_unified_diff(norm_path, original_content, code_with_key)

    created_dt = app.now()
    expires_dt = created_dt + timedelta(hours=PATCH_TTL_HOURS)

    db.ex(
        "INSERT INTO code_patches "
        "(id, file_path, original_content, patched_content, diff_text, summary, review_key, status, created_at, expires_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
        (
            patch_id,
            norm_path,
            original_content,
            code_with_key,
            diff_text,
            (summary or f"{norm_path} uchun kichik tuzatish").strip()[:300],
            review_key,
            created_dt.isoformat(),
            expires_dt.isoformat(),
        ),
    )

    return {
        "ok": True,
        "patch_id": patch_id,
        "file_path": norm_path,
        "review_key": review_key,
        "diff_text": diff_text,
        "code_with_key": code_with_key,
        "changed_lines": changed_lines,
        "summary": (summary or f"{norm_path} uchun kichik tuzatish").strip(),
        "expires_at": expires_dt.isoformat(),
    }


def get_patch(patch_id: str) -> dict | None:
    return db.q1("SELECT * FROM code_patches WHERE id = ?", (patch_id,))


def verify_review_key(submitted_key: str) -> dict:
    """
    Foydalanuvchi yuborgan Blind Review Key ni tekshiradi.
    To'g'ri va muddati o'tmagan (TTL <= 1 soat) bo'lsa `verified` holatiga o'tkazadi.
    """
    _expire_stale_patches()
    raw = (submitted_key or "").strip()
    m = REVIEW_KEY_INPUT_RE.match(raw)
    if not m:
        return {"ok": False, "error": "Kalit formati noto'g'ri (masalan: X9K-42M)."}

    key_upper = m.group(1).upper()
    now_iso = app.now().isoformat()
    row = db.q1(
        "SELECT * FROM code_patches WHERE UPPER(review_key) = ? AND status = 'pending' AND expires_at > ? "
        "ORDER BY created_at DESC LIMIT 1",
        (key_upper, now_iso),
    )
    if not row:
        exp_row = db.q1(
            "SELECT id, status FROM code_patches WHERE UPPER(review_key) = ? ORDER BY created_at DESC LIMIT 1",
            (key_upper,),
        )
        if exp_row and exp_row["status"] == "expired":
            return {"ok": False, "error": "⏳ Bu review kalitining muddati (1 soat) tugagan."}
        return {"ok": False, "error": "❌ Review kaliti noto'g'ri yoki faol patch topilmadi."}

    db.ex(
        "UPDATE code_patches SET status = 'verified', verified_at = ? WHERE id = ?",
        (now_iso, row["id"]),
    )
    updated = get_patch(row["id"])
    return {"ok": True, "patch": updated}


def apply_patch_to_github(patch_id: str, github_client: Any | None = None) -> dict:
    """
    Tasdiqlangan (`verified`) patchni GitHub'ga yuklaydi:
    1) Holat va TTL tekshiruvi (`verified` bo'lishi shart);
    2) Qizil zona / Whitelist va 50-qator qayta tekshiruvi;
    3) `# REVIEW-KEY: ...` qatorini avtomatik olib tashlash;
    4) `ast.parse()` orqali Python sintaksisini tekshirish (xato bo'lsa commit qilinmaydi!);
    5) Eski fayl nusxasi + commit SHA ni `code_backups` jadvaliga saqlash;
    6) GitHub API orqali commit qilish.
    """
    _expire_stale_patches()
    patch = get_patch(patch_id)
    if not patch:
        return {"ok": False, "error": "Patch topilmadi."}
    if patch["status"] == "expired":
        return {"ok": False, "error": "⏳ Patch muddati (1 soat) tugagan."}
    if patch["status"] == "applied":
        return {"ok": False, "error": "Bu patch allaqachon GitHub'ga yuklangan."}
    if patch["status"] != "verified":
        return {"ok": False, "error": "🔒 Avval Blind Review Key orqali tasdiqlang!"}

    ok_path, path_err = validate_target_path(patch["file_path"])
    if not ok_path:
        return {"ok": False, "error": path_err}

    clean_code = strip_review_key(patch["patched_content"])
    if count_changed_lines(patch["original_content"], clean_code) > MAX_CHANGED_LINES:
        return {"ok": False, "error": LARGE_PATCH_ERROR}

    ok_ast, ast_err = validate_python_syntax(clean_code, filename=patch["file_path"])
    if not ok_ast:
        db.log_error("PatchSyntaxError", f"{patch['file_path']}: {ast_err}", "", f"feat_patch:{patch_id}")
        return {"ok": False, "error": f"❌ {ast_err}. Commit bekor qilindi."}

    client = get_github_client(github_client)
    try:
        current = client.get_file(patch["file_path"])
        prev_content = current.get("content", patch["original_content"])
        prev_sha = current.get("sha", "")
        commit_msg = f"fix({os.path.basename(patch['file_path'])}): {patch['summary'][:72]}"
        res = client.update_file(patch["file_path"], clean_code, sha=prev_sha, message=commit_msg)
    except Exception as exc:
        db.log_error("PatchGitHubError", str(exc), "", f"feat_patch:{patch_id}")
        return {"ok": False, "error": f"⚠️ GitHub commit xatoligi: {exc}"}

    commit_sha = str(res.get("commit_sha") or "")
    now_iso = app.now().isoformat()

    backup_id = db.ins(
        "INSERT INTO code_backups "
        "(patch_id, file_path, previous_content, previous_sha, commit_sha, commit_message, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (patch_id, patch["file_path"], prev_content, prev_sha, commit_sha, commit_msg, now_iso),
    )
    db.ex("UPDATE code_patches SET status = 'applied', applied_at = ? WHERE id = ?", (now_iso, patch_id))

    return {
        "ok": True,
        "patch_id": patch_id,
        "backup_id": backup_id,
        "file_path": patch["file_path"],
        "commit_sha": commit_sha,
        "clean_code": clean_code,
    }


def rollback_last_backup(github_client: Any | None = None) -> dict:
    """
    `/qaytarish`: SQLite `code_backups` jadvalidagi oxirgi faol zaxirani GitHub'ga qayta commit qilib tiklaydi.
    """
    row = db.q1("SELECT * FROM code_backups WHERE rolled_back_at IS NULL ORDER BY id DESC LIMIT 1")
    if not row:
        return {"ok": False, "error": "ℹ️ Qaytarish uchun saqlangan kod zaxirasi topilmadi."}

    ok_path, path_err = validate_target_path(row["file_path"])
    if not ok_path:
        return {"ok": False, "error": path_err}

    prev_content = row["previous_content"]
    ok_ast, ast_err = validate_python_syntax(prev_content, filename=row["file_path"])
    if not ok_ast:
        return {"ok": False, "error": f"Zaxira nusxada sintaksis xatosi: {ast_err}"}

    client = get_github_client(github_client)
    try:
        current = client.get_file(row["file_path"])
        cur_sha = current.get("sha", "")
        revert_msg = f"revert({os.path.basename(row['file_path'])}): restore backup #{row['id']}"
        res = client.update_file(row["file_path"], prev_content, sha=cur_sha, message=revert_msg)
    except Exception as exc:
        db.log_error("RollbackGitHubError", str(exc), "", f"feat_patch.rollback:{row['id']}")
        return {"ok": False, "error": f"⚠️ GitHub'ga qaytarishda xatolik: {exc}"}

    now_iso = app.now().isoformat()
    db.ex("UPDATE code_backups SET rolled_back_at = ? WHERE id = ?", (now_iso, row["id"]))

    return {
        "ok": True,
        "backup_id": row["id"],
        "file_path": row["file_path"],
        "revert_commit_sha": str(res.get("commit_sha") or ""),
        "restored_content": prev_content,
    }


# ------------------------------------------------------------------ AI Small Patch Proposal (On-Demand)

def _read_local_file(file_path: str) -> str | None:
    norm = normalize_repo_path(file_path)
    full = os.path.join(CODE_DIR, os.path.basename(norm))
    if not os.path.exists(full):
        return None
    with open(full, "r", encoding="utf-8") as f:
        return f.read()


async def propose_ai_patch(
    issue_description: str,
    target_file: str | None = None,
    router_instance: Any | None = None,
) -> dict:
    """
    AI orqali kichik (<= 50 qator) kod tuzatishini taklif qiladi.
    Qizil zona va Whitelist qat'iy tekshiriladi.
    """
    if target_file:
        ok_path, err = validate_target_path(target_file)
        if not ok_path:
            return {"ok": False, "error": err, "blocked": True}

    import feat_ai_core as ai_core
    import feat_ai_router as ai_router

    allowed_list = ", ".join(sorted(ALLOWED_PATCH_FILES))
    file_ctx = ""
    if target_file:
        src = _read_local_file(target_file)
        if src is None:
            return {"ok": False, "error": f"Fayl topilmadi: {target_file}"}
        file_ctx = f"\n\nFayl (`{target_file}`) matni (qisqartirilgan):\n```python\n{src[:6000]}\n```"

    sys_inst = (
        "Sen AltronBek boti uchun FAQAT kichik (50 qatordan kichik) kod tuzatishi taklif qiluvchi yordamchisan.\n"
        "TAQIQLANGAN (Qizil zona): main.py, db.py, feat_profile.py, .env fayllariga TEGMA.\n"
        f"Ruxsat etilgan fayllar: {allowed_list}.\n"
        "Javobni FAQAT JSON formatida ber:\n"
        '{"file_path": "services.py", "summary": "qisqa izoh", "old_snippet": "aniq eski kod", "new_snippet": "yangi kod"}'
    )
    prompt = f"Muammo tavsifi:\n{issue_description}{file_ctx}"
    contents = [{"role": "user", "parts": [{"text": prompt}]}]
    config = ai_core._build_light_diagnostic_config(sys_inst)

    router = router_instance or ai_router.SmartModelRouter()
    try:
        resp, _model, _lat = await router.generate_content(contents=contents, tier="light", config=config)
        raw_txt = ai_core._extract_text(resp)
    except Exception as exc:
        return {"ok": False, "error": f"⚠️ AI patch taklif qila olmadi: {exc}"}

    # JSON ni ajratib olish
    m = re.search(r"\{.*\}", raw_txt, re.DOTALL)
    if not m:
        return {"ok": False, "error": "AI javobidan yaroqli JSON patch ajratib bo'lmadi."}
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"AI JSON xatosi: {exc}"}

    fpath = str(data.get("file_path") or target_file or "").strip()
    ok_path, err = validate_target_path(fpath)
    if not ok_path:
        return {"ok": False, "error": err, "blocked": True}

    orig = _read_local_file(fpath)
    if orig is None:
        return {"ok": False, "error": f"Lokal fayl topilmadi: {fpath}"}

    old_snip = str(data.get("old_snippet") or "")
    new_snip = str(data.get("new_snippet") or "")
    if not old_snip or old_snip not in orig:
        return {"ok": False, "error": f"`{fpath}` ichida almashtiriladigan eski kod bo'lagi aniq topilmadi."}

    patched = orig.replace(old_snip, new_snip, 1)
    return create_pending_patch(fpath, orig, patched, summary=str(data.get("summary") or ""))


# ------------------------------------------------------------------ Telegram Handlers

def _has_active_pending_patch() -> bool:
    _expire_stale_patches()
    row = db.q1(
        "SELECT 1 FROM code_patches WHERE status = 'pending' AND expires_at > ? LIMIT 1",
        (app.now().isoformat(),),
    )
    return row is not None


async def _send_patch_for_blind_review(res: dict):
    """Foydalanuvchiga kod/diffni yuboradi (kalit kod ichida yashirilgan, GitHub tugmasi hali yo'q!)."""
    diff_txt = res["diff_text"]
    header = (
        f"🩹 <b>Kichik patch tayyorlandi</b> (<code>{app.esc(res['file_path'])}</code>, "
        f"{res['changed_lines']} qator)\n"
        f"📝 <b>Izoh:</b> {app.esc(res['summary'])}\n"
        "⏳ <b>Amal qilish muddati:</b> 1 soat\n\n"
        "🔍 <i>Kodni tashqi tekshiruvga (Gemini / Antigravity) yuboring va ichiga yashirilgan "
        "review kalitini shu yerga yozib yuboring — shundagina «🚀 GitHub'ga yuklash» tugmasi ochiladi.</i>"
    )
    if len(diff_txt) <= 2800:
        await messenger.send(f"{header}\n\n<pre>{app.esc(diff_txt)}</pre>", "info", bind_trigger=False)
    else:
        await messenger.send(header, "info", bind_trigger=False)
        await app.bot.send_document(
            app.CHAT_ID,
            BufferedInputFile(diff_txt.encode("utf-8"), filename=f"patch_{res['patch_id']}.diff"),
            caption=f"Patch diff: {res['file_path']}",
        )


@router.message(Command("qaytarish"))
async def cmd_rollback(message: Message):
    res = rollback_last_backup()
    if res.get("ok"):
        sha_s = f" (<code>{app.esc(res['revert_commit_sha'][:8])}</code>)" if res.get("revert_commit_sha") else ""
        await messenger.send(
            f"⏪ <b>Oldingi holat muvaffaqiyatli tiklandi!</b>\n"
            f"📄 Fayl: <code>{app.esc(res['file_path'])}</code>\n"
            f"🛡 Zaxira #{res['backup_id']} GitHub'ga qayta commit qilindi{sha_s}.",
            "confirm",
        )
    else:
        await messenger.send(app.esc(res.get("error") or "Qaytarib bo'lmadi."), "confirm")


@router.callback_query(F.data == "patch:from_diag")
async def cb_patch_from_diag(cb: CallbackQuery):
    await cb.answer("🩹 Kichik tuzatish tayyorlanmoqda...")
    rows, _ = db.get_recent_errors(limit=5, offset=0)
    if not rows:
        await cb.message.edit_text("ℹ️ Xatolar jurnali bo'sh, patch talab qilinmaydi.", reply_markup=messenger.with_delete(None))
        return
    err_summary = "\n".join(f"- {r['error_type']}: {r['error_message'][:180]} ({r.get('context_info', '')[:60]})" for r in rows)
    res = await propose_ai_patch(err_summary)
    if not res.get("ok"):
        await messenger.send(f"⚠️ {app.esc(res.get('error') or 'Patch yaratib bo‘lmadi.')}", "confirm", bind_trigger=False)
        return
    await _send_patch_for_blind_review(res)


@router.message(Command("patch"))
async def cmd_patch(message: Message):
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await messenger.send(
            "🩹 <b>Kichik kod tuzatishi (Variant C)</b>\n"
            "Foydalanish: <code>/patch services.py xatoni tavsiflang</code>\n"
            "Qaytarish: <code>/qaytarish</code>",
            "info",
        )
        return
    target_file, desc = parts[1].strip(), parts[2].strip()
    res = await propose_ai_patch(desc, target_file=target_file)
    if not res.get("ok"):
        await messenger.send(f"⚠️ {app.esc(res.get('error') or 'Patch yaratib bo‘lmadi.')}", "confirm")
        return
    await _send_patch_for_blind_review(res)


@router.message(F.text.regexp(REVIEW_KEY_INPUT_RE), F.func(lambda _m: _has_active_pending_patch()))
async def msg_review_key(message: Message):
    res = verify_review_key(message.text or "")
    if not res.get("ok"):
        await messenger.send(app.esc(res.get("error") or "Kalit tasdiqlanmadi."), "confirm")
        return
    p = res["patch"]
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [btn("🚀 GitHub'ga yuklash", f"patch:push:{p['id']}")],
        [btn("❌ Bekor qilish", f"patch:cancel:{p['id']}")],
    ])
    await messenger.send(
        f"✅ <b>Blind Review Key tasdiqlandi!</b>\n"
        f"📄 Fayl: <code>{app.esc(p['file_path'])}</code>\n"
        f"📝 Izoh: {app.esc(p['summary'])}\n\n"
        "<i>Yuklashdan oldin `# REVIEW-KEY` olib tashlanadi, `ast.parse()` tekshiriladi va `code_backups` ga zaxira saqlanadi.</i>",
        "confirm",
        kb,
        actionable=True,
    )


@router.callback_query(F.data.startswith("patch:push:"))
async def cb_patch_push(cb: CallbackQuery):
    patch_id = cb.data.split(":")[2]
    await cb.answer("🚀 Tekshirilmoqda va GitHub'ga yuklanmoqda...")
    res = apply_patch_to_github(patch_id)
    if res.get("ok"):
        sha_s = f" (<code>{app.esc(res['commit_sha'][:8])}</code>)" if res.get("commit_sha") else ""
        await cb.message.edit_text(
            f"🚀 <b>GitHub'ga muvaffaqiyatli yuklandi!</b>\n"
            f"📄 Fayl: <code>{app.esc(res['file_path'])}</code>\n"
            f"🔖 Commit: {sha_s or 'OK'}\n"
            f"🛡 Zaxira #{res['backup_id']} saqlandi. Muammo bo'lsa <code>/qaytarish</code> buyrug'ini yuboring.",
            reply_markup=messenger.with_delete(None),
        )
    else:
        await cb.message.edit_text(
            f"⚠️ <b>Yuklash bekor qilindi:</b>\n{app.esc(res.get('error') or 'Noma’lum xatolik')}",
            reply_markup=messenger.with_delete(None),
        )


@router.callback_query(F.data.startswith("patch:cancel:"))
async def cb_patch_cancel(cb: CallbackQuery):
    patch_id = cb.data.split(":")[2]
    db.ex("UPDATE code_patches SET status = 'cancelled' WHERE id = ? AND status IN ('pending', 'verified')", (patch_id,))
    await cb.answer("Bekor qilindi")
    await cb.message.edit_text("❌ Patch bekor qilindi.", reply_markup=messenger.with_delete(None))
