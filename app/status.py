"""Decide a task's status and write the sentence that proves it.

**Pure. No I/O.** Takes what the sheet says is required and what Drive says
exists, and returns a status plus the Arabic evidence behind it. This is the
only module with tests, and the only one where a mistake sends a message to
someone who did deliver.

The governing rule: facts, never guesses. If the system cannot check something,
it says so (`unverifiable`) instead of assuming.
"""
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.config import TZ
from app.drive import FileInfo

# "نسخة من", "(2)", "- Copy", "copy of" — the shapes a duplicate upload takes
DUPLICATE_MARKERS = re.compile(
    r"(نسخ[هة]|\(\s*\d+\s*\)|\bcopy\b|\bنسخه من\b|-\s*copy)", re.IGNORECASE)


@dataclass
class TaskSpec:
    """What the sheet says this task requires."""

    kind: str = "file"                   # file | confirm
    due_at: datetime | None = None       # naive UTC
    expected: dict = field(default_factory=dict)
    # every address that counts as "this person" on a Drive file
    owner_emails: set[str] = field(default_factory=set)
    title: str = ""


@dataclass
class Result:
    status: str
    evidence: str
    issues: list[str] = field(default_factory=list)
    # the files that were counted as this person's — what the status is based on
    counted: list[FileInfo] = field(default_factory=list)


# ── small Arabic helpers ────────────────────────────────────────────


def days_ar(n: int) -> str:
    """Arabic counts the way people say them, not `N يوم` for everything."""
    n = abs(int(n))
    if n == 1:
        return "يوم"
    if n == 2:
        return "يومين"
    if 3 <= n <= 10:
        return f"{n} أيام"
    return f"{n} يوم"


def _gap_ar(delta_minutes: float) -> str:
    m = int(abs(delta_minutes))
    if m < 60:
        return f"{m} دقيقة" if m != 1 else "دقيقة"
    hours = m // 60
    if hours < 24:
        return "ساعة" if hours == 1 else ("ساعتين" if hours == 2 else f"{hours} ساعة")
    return days_ar(hours // 24)


def _local(dt: datetime) -> str:
    """UTC in, Cairo out — the evidence is read by a person, not a machine."""
    return dt.replace(tzinfo=UTC).astimezone(TZ).strftime("%H:%M")


def _date_local(dt: datetime) -> str:
    return dt.replace(tzinfo=UTC).astimezone(TZ).strftime("%-d/%-m")


def days_between(earlier: datetime, later: datetime) -> int:
    """Calendar days apart in Cairo, not 24-hour blocks.

    A deadline at noon Tuesday missed by Thursday morning is "two days late" to
    the person reading it, even though only 44 hours passed. The evidence has to
    match how he counts, or he stops trusting it.
    """
    a = earlier.replace(tzinfo=UTC).astimezone(TZ).date()
    b = later.replace(tzinfo=UTC).astimezone(TZ).date()
    return (b - a).days


def parse_iso(value: str | None) -> datetime | None:
    """`2026-08-17T10:30:00Z` → naive UTC datetime."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


# ── the decision ────────────────────────────────────────────────────


def mine(files: list[FileInfo], owner_emails: set[str]) -> list[FileInfo]:
    """Files this person uploaded. Folders and other people's files don't count."""
    owners = {e.strip().lower() for e in owner_emails if e and e.strip()}
    return [f for f in files
            if not f.is_folder
            and f.modified_by_email
            and f.modified_by_email.strip().lower() in owners]


def evaluate(task: TaskSpec, files: list[FileInfo], now: datetime) -> Result:
    exp = task.expected or {}

    # 1. No artefact to check — say so, never guess.
    if task.kind == "confirm":
        return Result("unverifiable",
                      "المهمة مالهاش ملف تسليم — مش قادر أتحقق لوحدي")

    real = [f for f in files if not f.is_folder]
    ours = mine(files, task.owner_emails)

    # Files exist but none can be attributed: that is a gap in what we can see,
    # not evidence the person did nothing. Reporting `late` here would send a
    # chasing message to someone who may well have delivered.
    if real and not ours and not any(f.modified_by_email for f in real):
        return Result("unverifiable",
                      f"فيه {len(real)} ملف في الفولدر بس الدرايف مش مرجّع مين رفعهم — "
                      "مش قادر أنسبهم لحد")

    # 2. Nothing from this person.
    if not ours:
        others = len(real)
        extra = f" · فيه {others} ملف من ناس تانية" if others else ""
        if task.due_at and now > task.due_at:
            late_days = max(1, days_between(task.due_at, now))
            return Result("late",
                          f"الفولدر فاضي · الميعاد عدى من {days_ar(late_days)}{extra}")
        if task.due_at:
            left = days_between(now, task.due_at)
            when = ("الميعاد النهاردة" if left <= 0
                    else f"باقي {days_ar(left)} على الميعاد")
            return Result("pending", f"الفولدر فاضي · {when}{extra}")
        return Result("pending", f"الفولدر فاضي · مفيش ميعاد محدد{extra}")

    issues: list[str] = []

    # 3. Broken uploads — a real 0 is empty; None just means Drive gave no size.
    empty = [f for f in ours if f.size == 0]
    if empty:
        names = "، ".join(f"«{f.name}»" for f in empty[:3])
        return Result("bad_file", f"{names} اترفع فاضي (0 KB)",
                      [f"empty:{f.name}" for f in empty], ours)

    # 4. Too small to be the real thing.
    min_kb = exp.get("min_kb")
    if min_kb:
        tiny = [f for f in ours if f.size is not None and f.size < int(min_kb) * 1024]
        if tiny:
            f = tiny[0]
            return Result("bad_file",
                          f"«{f.name}» حجمه {f.size / 1024:.0f} KB "
                          f"والمفروض {int(min_kb)} KB على الأقل",
                          [f"small:{f.name}" for f in tiny], ours)

    # 5. Names: the agreed pattern, and the duplicate shapes people leave behind.
    pattern = exp.get("naming_pattern")
    if pattern:
        try:
            rx = re.compile(pattern)
            off = [f for f in ours if not rx.search(f.name)]
        except re.error:
            off = []                       # a broken pattern is our bug, not his
        if off:
            names = "، ".join(f"«{f.name}»" for f in off[:3])
            return Result("needs_fix", f"{names} مش على قاعدة التسمية",
                          [f"name:{f.name}" for f in off], ours)

    dupes = [f for f in ours if DUPLICATE_MARKERS.search(f.name)]
    if dupes:
        names = "، ".join(f"«{f.name}»" for f in dupes[:3])
        return Result("needs_fix", f"{names} شكله نسخة مكررة",
                      [f"duplicate:{f.name}" for f in dupes], ours)

    # 6. Count.
    min_count = int(exp.get("min_count") or 0)
    if min_count and len(ours) < min_count:
        return Result("needs_fix",
                      f"{len(ours)} ملف والمطلوب {min_count} على الأقل",
                      ["count"], ours)

    # 7. Delivered, but after the deadline.
    stamps = [parse_iso(f.modified_at) for f in ours]
    stamps = [s for s in stamps if s]
    latest = max(stamps) if stamps else None
    if task.due_at and latest and latest > task.due_at:
        gap = _gap_ar((latest - task.due_at).total_seconds() / 60)
        return Result("needs_fix",
                      f"اترفع {_local(latest)} يوم {_date_local(latest)} — "
                      f"بعد الميعاد بـ {gap}",
                      ["after_due"], ours)

    # 8. Everything checks out.
    count = f"{len(ours)} ملف" if len(ours) != 1 else "ملف واحد"
    if latest:
        when = f"اترفع {_local(latest)} يوم {_date_local(latest)}"
        when += " قبل الميعاد" if task.due_at else ""
    else:
        when = "اترفع"
    return Result("ok", f"{when} · {count}", issues, ours)
