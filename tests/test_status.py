"""The ten cases the spec asks for, plus the ones that protect against a wrong
message going to someone who actually delivered.

All data is faked. Times are naive UTC; the session window and the deadline are
written in UTC so they compare the way the database stores them.
"""
from datetime import datetime, timedelta

import pytest

from app.drive import FileInfo
from app.status import TaskSpec, days_ar, evaluate, mine

MONA = "mona@example.com"
TAREK = "tarek@example.com"

DUE = datetime(2026, 8, 17, 10, 0)          # 12:00 القاهرة
NOW_BEFORE = datetime(2026, 8, 15, 7, 0)    # يومين قبل
NOW_AFTER = datetime(2026, 8, 19, 7, 0)     # يومين بعد


def f(name, *, size=240_000, at="2026-08-17T08:00:00Z", by=MONA, folder=False):
    return FileInfo(
        id=name, name=name,
        mime_type="application/vnd.google-apps.folder" if folder else "image/png",
        size=None if folder else size, modified_at=at, modified_by_email=by)


def task(**kw):
    kw.setdefault("owner_emails", {MONA})
    kw.setdefault("due_at", DUE)
    return TaskSpec(**kw)


# ── الحالات العشرة من المواصفة ──────────────────────────────────────


def test_empty_folder_past_due_is_late():
    r = evaluate(task(), [], NOW_AFTER)
    assert r.status == "late"
    assert "الفولدر فاضي" in r.evidence
    assert "يومين" in r.evidence          # العدد الصح للأيام


def test_empty_folder_before_due_is_pending():
    r = evaluate(task(), [], NOW_BEFORE)
    assert r.status == "pending"
    assert "باقي يومين" in r.evidence


def test_zero_byte_file_is_bad_file():
    r = evaluate(task(), [f("poster.png", size=0)], NOW_AFTER)
    assert r.status == "bad_file"
    assert "اترفع فاضي" in r.evidence and "poster.png" in r.evidence


@pytest.mark.parametrize("name", [
    "نسخة من poster.png", "poster (2).png", "poster - Copy.png", "Copy of poster.png",
])
def test_duplicate_looking_name_is_needs_fix(name):
    r = evaluate(task(), [f(name)], NOW_AFTER)
    assert r.status == "needs_fix"
    assert "نسخة مكررة" in r.evidence


def test_fewer_files_than_required_is_needs_fix():
    files = [f(f"photo{i}.png") for i in range(25)]
    r = evaluate(task(expected={"min_count": 30}), files, NOW_AFTER)
    assert r.status == "needs_fix"
    assert "25 ملف والمطلوب 30" in r.evidence


def test_uploaded_one_minute_after_the_deadline_is_needs_fix():
    late = (DUE + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = evaluate(task(), [f("poster.png", at=late)], NOW_AFTER)
    assert r.status == "needs_fix"
    assert "بعد الميعاد بـ دقيقة" in r.evidence


def test_good_file_is_ok():
    r = evaluate(task(), [f("poster.png")], NOW_AFTER)
    assert r.status == "ok"
    assert "11:00" in r.evidence          # 08:00 UTC → 11:00 القاهرة
    assert "قبل الميعاد" in r.evidence


def test_confirm_is_always_unverifiable():
    # حتى لو الفولدر مليان والميعاد عدى
    r = evaluate(task(kind="confirm"), [f("anything.png")], NOW_AFTER)
    assert r.status == "unverifiable"
    assert "مش قادر أتحقق" in r.evidence


def test_another_persons_file_does_not_count():
    r = evaluate(task(), [f("poster.png", by=TAREK)], NOW_AFTER)
    assert r.status == "late"
    assert "من ناس تانية" in r.evidence    # الدليل بيقول إن فيه ملف بس مش بتاعه


def test_google_doc_without_size_is_ok():
    doc = FileInfo(id="g1", name="خطة المحتوى",
                   mime_type="application/vnd.google-apps.document",
                   size=None, modified_at="2026-08-17T08:00:00Z", modified_by_email=MONA)
    r = evaluate(task(), [doc], NOW_AFTER)
    assert r.status == "ok"               # None ≠ 0 — ده مش ملف فاضي


# ── حالات إضافية بتحمي من رسالة غلط ─────────────────────────────────


def test_unattributable_files_are_unverifiable_not_late():
    """أخطر حالة: الدرايف مرجّعش مين رفع. `late` هنا = رسالة عتاب لحد سلّم."""
    r = evaluate(task(), [f("poster.png", by=None)], NOW_AFTER)
    assert r.status == "unverifiable"
    assert "مش مرجّع مين رفعهم" in r.evidence


def test_naming_pattern_violation_is_needs_fix():
    r = evaluate(task(expected={"naming_pattern": r"^poster[-_]"}),
                 [f("final-design.png")], NOW_AFTER)
    assert r.status == "needs_fix"
    assert "قاعدة التسمية" in r.evidence


def test_naming_pattern_satisfied_is_ok():
    r = evaluate(task(expected={"naming_pattern": r"^poster[-_]"}),
                 [f("poster-main.png")], NOW_AFTER)
    assert r.status == "ok"


def test_file_below_min_kb_is_bad_file():
    r = evaluate(task(expected={"min_kb": 50}), [f("poster.png", size=10_000)], NOW_AFTER)
    assert r.status == "bad_file"
    assert "على الأقل" in r.evidence


def test_folders_are_never_counted_as_deliverables():
    r = evaluate(task(), [f("التصميم", folder=True)], NOW_AFTER)
    assert r.status == "late"


def test_no_due_date_never_reports_late():
    r = evaluate(task(due_at=None), [], NOW_AFTER)
    assert r.status == "pending"
    assert "مفيش ميعاد" in r.evidence


def test_due_today_is_pending_not_late():
    r = evaluate(task(), [], DUE - timedelta(hours=2))
    assert r.status == "pending"
    assert "النهاردة" in r.evidence


def test_a_broken_naming_pattern_does_not_blame_the_person():
    """نمط غلط في الشيت = غلطتنا. متحولش needs_fix بسببه."""
    r = evaluate(task(expected={"naming_pattern": "[unclosed"}), [f("poster.png")], NOW_AFTER)
    assert r.status == "ok"


def test_evaluate_is_pure():
    files = [f("poster.png")]
    a = evaluate(task(), files, NOW_AFTER)
    b = evaluate(task(), files, NOW_AFTER)
    assert (a.status, a.evidence) == (b.status, b.evidence)


def test_mine_matches_case_insensitively():
    assert len(mine([f("x.png", by="MONA@Example.com")], {MONA})) == 1


def test_days_ar_reads_like_arabic():
    assert (days_ar(1), days_ar(2), days_ar(3), days_ar(11)) == (
        "يوم", "يومين", "3 أيام", "11 يوم")
