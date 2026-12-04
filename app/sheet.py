"""Read the tasks sheet.

    python -m app.sheet          # prints the mapping it found and the rows

**Never reads by cell address.** It reads the header row and maps column *names*
to indices, so adding or moving a column does not break anything.

Column names are matched against the alias lists below. If a column is not
recognised, the command prints it and says which field is missing — fix it by
renaming the column in the sheet, or by adding the name to the right list here.
Read-only: nothing is written back in this version.
"""
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app import config
from app.config import TZ

# field → the header names it may appear under. Lowercased and space-collapsed
# before matching, so "المسؤول " and "المسؤول" are the same column.
ALIASES: dict[str, list[str]] = {
    "person": ["المسؤول", "المسئول", "المسؤل", "مسؤول", "الاسم", "اسم", "المكلف",
               "المنفذ", "owner", "assignee", "person", "name", "responsible"],
    "title": ["المهمة", "المهمه", "العنوان", "المطلوب عمله", "task", "title", "item"],
    "project": ["المشروع", "البرنامج", "project", "program"],
    "folder": ["الفولدر", "المجلد", "المسار", "لينك الفولدر", "اللينك", "الرابط",
               "folder", "path", "link", "drive"],
    "expected": ["المطلوب", "التسليم", "المخرجات", "expected", "deliverable", "output"],
    "due": ["الميعاد", "الموعد", "التاريخ", "موعد التسليم", "deadline", "due",
            "due date", "date"],
    "kind": ["النوع", "نوع المهمة", "kind", "type"],
    "status": ["الحالة", "الحاله", "status", "state"],
    "notes": ["ملاحظات", "notes", "comment"],
    # optional: if the sheet carries them, the scan fills person.* automatically
    "email": ["الإيميل", "الايميل", "إيميل الدرايف", "ايميل", "email", "drive email"],
    "phone": ["الموبايل", "التليفون", "الرقم", "phone", "mobile", "whatsapp"],
}

REQUIRED = ("person", "title")

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

# a task with no deliverable to check
CONFIRM_WORDS = re.compile(r"(تأكيد|تاكيد|تأكد|تاكد|متابعة|متابعه|مكالمة|اتصال|"
                           r"confirm|call|follow\s*up|verbal)", re.IGNORECASE)

AR_MONTHS = {
    "يناير": 1, "فبراير": 2, "مارس": 3, "ابريل": 4, "أبريل": 4, "مايو": 5,
    "يونيو": 6, "يونية": 6, "يوليو": 7, "يولية": 7, "اغسطس": 8, "أغسطس": 8,
    "سبتمبر": 9, "اكتوبر": 10, "أكتوبر": 10, "نوفمبر": 11, "ديسمبر": 12,
}


@dataclass
class TaskRow:
    sheet_row: int                 # 1-indexed, matches the sheet
    person: str
    title: str
    email: str | None = None
    phone: str | None = None
    project: str | None = None
    folder: str | None = None
    expected: dict = field(default_factory=dict)
    due_at: datetime | None = None     # naive UTC
    kind: str = "file"
    raw: dict = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def norm(s: str | None) -> str:
    return " ".join((s or "").replace("‏", "").split()).strip().lower()


def header_map(header: list[str]) -> tuple[dict[str, int], list[str]]:
    """{field: column index} plus the headers that matched nothing."""
    by_name = {norm(h): i for i, h in enumerate(header) if norm(h)}
    found: dict[str, int] = {}
    for fieldname, names in ALIASES.items():
        for alias in names:
            if norm(alias) in by_name:
                found[fieldname] = by_name[norm(alias)]
                break
    claimed = set(found.values())
    unknown = [h for i, h in enumerate(header) if norm(h) and i not in claimed]
    return found, unknown


def cell(row: list[str], idx: int | None) -> str:
    if idx is None or idx >= len(row):
        return ""
    return (row[idx] or "").strip()


def parse_due(value: str) -> datetime | None:
    """Accept what people actually type: 17/8/2026, 2026-08-17, 17 أغسطس, with
    an optional time. Returns naive UTC (the sheet is written in Cairo time)."""
    v = (value or "").translate(AR_DIGITS).strip()
    if not v:
        return None

    time_part = re.search(r"(\d{1,2}):(\d{2})", v)
    hour, minute = (int(time_part.group(1)), int(time_part.group(2))) if time_part else (23, 59)
    if time_part and re.search(r"(م|مساء|pm)", v, re.IGNORECASE) and hour < 12:
        hour += 12

    date = None
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", v)
    if m:
        date = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    if not date:
        m = re.search(r"(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})", v)
        if m:
            year = int(m.group(3))
            date = (year + 2000 if year < 100 else year, int(m.group(2)), int(m.group(1)))
    if not date:
        m = re.search(r"(\d{1,2})\s*([^\d\s]+)\s*(\d{4})?", v)
        if m and norm(m.group(2)) in {norm(k) for k in AR_MONTHS}:
            month = next(n for k, n in AR_MONTHS.items() if norm(k) == norm(m.group(2)))
            date = (int(m.group(3)) if m.group(3) else datetime.now().year,
                    month, int(m.group(1)))
    if not date:
        return None

    try:
        local = datetime(date[0], date[1], date[2], hour, minute, tzinfo=TZ)
    except ValueError:
        return None
    return local.astimezone(UTC).replace(tzinfo=None)


def parse_expected(value: str) -> dict:
    """"٣٠ صورة" → {"min_count": 30}. "٥٠ كيلو" → {"min_kb": 50}.
    A bare "poster-*" or /regex/ is read as a naming rule."""
    v = (value or "").translate(AR_DIGITS).strip()
    out: dict = {}
    if not v:
        return out

    kb = re.search(r"(\d+)\s*(kb|ك\.?ب|كيلو)", v, re.IGNORECASE)
    if kb:
        out["min_kb"] = int(kb.group(1))
        v = v.replace(kb.group(0), " ")

    count = re.search(r"(\d+)", v)
    if count:
        out["min_count"] = int(count.group(1))

    pattern = re.search(r"/(.+?)/", v)
    if pattern:
        out["naming_pattern"] = pattern.group(1)
    elif "*" in v:
        token = next((t for t in v.split() if "*" in t), None)
        if token:
            out["naming_pattern"] = "^" + re.escape(token).replace(r"\*", ".*") + "$"

    if not out:
        out["note"] = v
    return out


def parse_row(row: list[str], idx: int, cols: dict[str, int]) -> TaskRow | None:
    person = cell(row, cols.get("person"))
    title = cell(row, cols.get("title"))
    if not person and not title:
        return None                       # blank line

    expected_raw = cell(row, cols.get("expected"))
    folder = cell(row, cols.get("folder"))
    kind_raw = cell(row, cols.get("kind"))

    # explicit النوع column wins; otherwise a task with no folder, or whose
    # deliverable reads like "تأكيد", is one we cannot verify
    if kind_raw:
        kind = "confirm" if CONFIRM_WORDS.search(kind_raw) else "file"
    elif not folder or CONFIRM_WORDS.search(expected_raw) or CONFIRM_WORDS.search(title):
        kind = "confirm"
    else:
        kind = "file"

    due_raw = cell(row, cols.get("due"))
    due = parse_due(due_raw)

    t = TaskRow(
        sheet_row=idx, person=person, title=title or "(بدون عنوان)",
        email=cell(row, cols.get("email")) or None,
        phone=cell(row, cols.get("phone")) or None,
        project=cell(row, cols.get("project")) or None,
        folder=folder or None,
        expected=parse_expected(expected_raw) if kind == "file" else {},
        due_at=due, kind=kind,
        raw={k: cell(row, i) for k, i in cols.items()},
    )
    if due_raw and due is None:
        t.problems.append(f"مش فاهم الميعاد «{due_raw}»")
    if not person:
        t.problems.append("مفيش مسؤول")
    return t


def read_tasks(values: list[list[str]]) -> tuple[list[TaskRow], dict[str, int], list[str]]:
    """Rows in, tasks out. Pure — `fetch` is the part that talks to Google."""
    if not values:
        return [], {}, []
    cols, unknown = header_map(values[0])
    tasks = []
    for i, row in enumerate(values[1:], start=2):   # row 1 is the header
        t = parse_row(row, i, cols)
        if t:
            tasks.append(t)
    return tasks, cols, unknown


def fetch(sheet_id: str | None = None, tab: str | None = None) -> list[list[str]]:
    from app.google_auth import service

    sheet_id = sheet_id or config.SHEET_ID
    tab = tab or config.SHEET_TAB
    if not sheet_id:
        raise ValueError("SHEET_ID مش متظبط في .env")
    res = service("sheets", "v4").spreadsheets().values().get(
        spreadsheetId=sheet_id, range=tab).execute()
    return res.get("values", [])


def main() -> None:
    from app.google_auth import explain

    try:
        values = fetch()
    except Exception as e:  # noqa: BLE001
        print(explain(e))
        raise SystemExit(1) from None

    tasks, cols, unknown = read_tasks(values)

    print("الأعمدة اللي اتعرف عليها:")
    for fieldname in ALIASES:
        idx = cols.get(fieldname)
        name = values[0][idx] if idx is not None and idx < len(values[0]) else "—"
        mark = "✓" if idx is not None else ("✗" if fieldname in REQUIRED else "·")
        print(f"  {mark} {fieldname:<9} {name}")
    if unknown:
        print(f"\nأعمدة مش متعرّف عليها: {'، '.join(unknown)}")
        print("(لو واحد منهم مهم، ضيف اسمه في ALIASES في app/sheet.py)")

    missing = [f for f in REQUIRED if f not in cols]
    if missing:
        print(f"\n⚠ أعمدة أساسية ناقصة: {'، '.join(missing)} — مش هينفع نكمل.")
        raise SystemExit(1)

    print(f"\n{len(tasks)} مهمة:\n")
    for t in tasks:
        due = (t.due_at.replace(tzinfo=UTC).astimezone(TZ).strftime("%-d/%-m %H:%M")
               if t.due_at else "—")
        print(f"  صف {t.sheet_row:<3} {t.person[:14]:<14} {t.title[:28]:<28} "
              f"{t.kind:<8} {due:<12} {t.expected or ''}")
        for p in t.problems:
            print(f"         ⚠ {p}")


if __name__ == "__main__":
    main()
