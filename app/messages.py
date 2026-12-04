"""Prepare the follow-up message and its wa.me link.

Nothing here sends. It renders text and builds a link; clicking it is Hatem's
approval, and WhatsApp is what actually sends.

Templates are a plain dict — every placeholder is checked before formatting, so
a missing value fails here instead of arriving as a literal `{name}` in
somebody's chat.
"""
import re
from datetime import UTC, datetime
from urllib.parse import quote

from app.config import TZ

TEMPLATES: dict[str, str] = {
    "late": (
        "صباح الخير {name} 🌤\n\n"
        "«{title}» لسه مترفعش والميعاد كان {due}.\n"
        "{where}\n\n"
        "لو فيه حاجة واقفاك قولي."
    ),
    "bad_file": (
        "{name}،\n\n"
        "الملف اللي رفعته في «{title}» فيه مشكلة:\n"
        "{detail}\n\n"
        "ياريت ترفعه تاني."
    ),
    "needs_fix": (
        "{name}،\n\n"
        "استلمت «{title}» ✓\n"
        "بس {detail} — ياريت تظبطه."
    ),
    "unverifiable": (
        "{name}،\n\n"
        "«{title}» خلصت؟\n"
        "مالهاش ملف فمش قادر أتحقق لوحدي. لو تمام رد بـ «تم»."
    ),
}

# statuses that are not worth a message
SILENT = {"ok", "pending"}

PLACEHOLDER = re.compile(r"\{(\w+)\}")


class MissingVariable(Exception):
    pass


def render(template: str, variables: dict) -> str:
    """Format only when every placeholder has a value. A half-filled follow-up
    is worse than none."""
    needed = set(PLACEHOLDER.findall(template))
    missing = [k for k in needed if not str(variables.get(k, "")).strip()]
    if missing:
        raise MissingVariable("، ".join(missing))
    return template.format(**variables)


def normalize_phone(phone: str | None) -> str | None:
    """wa.me wants digits only, international, no '+'. An Egyptian 01xxxxxxxxx
    becomes 201xxxxxxxxx."""
    digits = re.sub(r"\D", "", (phone or "").translate(
        str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
    if not digits:
        return None
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("0"):
        digits = "20" + digits[1:]
    return digits if len(digits) >= 10 else None


def wame(phone: str | None, body: str) -> str | None:
    p = normalize_phone(phone)
    return f"https://wa.me/{p}?text={quote(body)}" if p else None


def _due_ar(due_at: str | None) -> str:
    if not due_at:
        return "مفيش ميعاد محدد"
    try:
        dt = datetime.fromisoformat(due_at.replace("Z", "+00:00")).astimezone(TZ)
    except ValueError:
        return due_at
    return dt.strftime("%-d/%-m الساعة %H:%M")


def build(task: dict, person: dict) -> tuple[str, str | None] | None:
    """(body, wame_link). None when this status needs no message.

    `task` and `person` are sqlite3.Row or plain dicts.
    """
    status = task["status"]
    if status in SILENT:
        return None
    template = TEMPLATES.get(status)
    if not template:
        return None

    first = (person["name"] or "").split(" ")[0]
    where = f"الفولدر: {task['folder_path']}" if task["folder_path"] else ""
    # the evidence is already the specific, checkable sentence — reuse it rather
    # than inventing a second description that could disagree with the screen
    detail = task["evidence"] or ""

    body = render(template, {
        "name": first,
        "title": task["title"],
        "due": _due_ar(task["due_at"]),
        "where": where or "—",
        "detail": detail,
    })
    return body, wame(person["phone"], body)


def save(conn, task_id: int, person_id: int, body: str, link: str | None) -> int:
    """One open draft per task — re-running the scan refreshes it, never piles up."""
    conn.execute("DELETE FROM message WHERE task_id = ? AND status = 'draft'",
                 (task_id,))
    return conn.execute(
        "INSERT INTO message(task_id, person_id, body, wame_link) VALUES(?,?,?,?)",
        (task_id, person_id, body, link or "")).lastrowid


def rebuild_all(conn) -> int:
    """Refresh the drafts for every task that currently needs one."""
    rows = conn.execute(
        "SELECT t.*, p.name AS p_name, p.phone AS p_phone, p.id AS p_id "
        "FROM task t LEFT JOIN person p ON p.id = t.person_id "
        "WHERE t.status NOT IN ('ok','pending')").fetchall()
    n = 0
    for r in rows:
        if not r["p_id"]:
            continue
        out = build(dict(r), {"name": r["p_name"], "phone": r["p_phone"]})
        if not out:
            continue
        body, link = out
        save(conn, r["id"], r["p_id"], body, link)
        n += 1
    conn.commit()
    return n
