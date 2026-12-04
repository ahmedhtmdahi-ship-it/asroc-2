"""The loop: read the sheet → look in Drive → decide → save.

    python -m app.scan            # full scan
    python -m app.scan --dry      # same, but prints instead of saving

Sends nothing. Writes nothing to Drive or the sheet. It only records what is
true right now, with the evidence, so the page can show it and messages can be
prepared.
"""
import sys
from dataclasses import dataclass
from datetime import UTC, datetime

from app import config, db, drive, sheet
from app.status import TaskSpec, evaluate


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def iso(dt: datetime | None) -> str | None:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


@dataclass
class ScanResult:
    checked: int = 0
    by_status: dict[str, int] | None = None
    problems: list[str] | None = None

    def __post_init__(self):
        self.by_status = self.by_status or {}
        self.problems = self.problems or []


def upsert_person(conn, name: str, email: str | None = None,
                  phone: str | None = None) -> int:
    """People come from the sheet by name. If the sheet also has an email or
    phone column, those fill in automatically; otherwise set them once with
    `python -m app.people`. Values already in the database are never
    overwritten with blanks."""
    row = conn.execute("SELECT id, drive_email, phone FROM person WHERE name = ?",
                       (name,)).fetchone()
    if row:
        if (email and not row["drive_email"]) or (phone and not row["phone"]):
            conn.execute(
                "UPDATE person SET drive_email = COALESCE(?, drive_email), "
                "phone = COALESCE(?, phone) WHERE id = ?",
                (email or None, phone or None, row["id"]))
        return row["id"]
    return conn.execute("INSERT INTO person(name, drive_email, phone) VALUES(?,?,?)",
                        (name, email or None, phone or None)).lastrowid


def owner_emails(conn, person_id: int) -> set[str]:
    row = conn.execute("SELECT drive_email FROM person WHERE id = ?",
                       (person_id,)).fetchone()
    return {row["drive_email"]} if row and row["drive_email"] else set()


def upsert_task(conn, t: sheet.TaskRow, person_id: int) -> int:
    """Keyed on sheet_row, so a re-scan updates the task instead of adding one."""
    existing = conn.execute("SELECT id FROM task WHERE sheet_row = ?",
                            (t.sheet_row,)).fetchone()
    values = (person_id, t.title, t.project, t.folder, t.kind,
              db.dumps(t.expected), iso(t.due_at))
    if existing:
        conn.execute(
            "UPDATE task SET person_id=?, title=?, project=?, folder_path=?, "
            "kind=?, expected=?, due_at=? WHERE id=?", (*values, existing["id"]))
        return existing["id"]
    return conn.execute(
        "INSERT INTO task(person_id, title, project, folder_path, kind, expected, "
        "due_at, sheet_row) VALUES(?,?,?,?,?,?,?,?)", (*values, t.sheet_row)).lastrowid


def save_files(conn, task_id: int, files: list[drive.FileInfo]) -> None:
    """Replace this task's known files with what Drive reports now."""
    conn.execute("DELETE FROM deliverable WHERE task_id = ?", (task_id,))
    for f in files:
        if f.is_folder:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO deliverable(task_id, drive_file_id, name, "
            "size_bytes, modified_at, modified_by_email) VALUES(?,?,?,?,?,?)",
            (task_id, f.id, f.name, f.size, f.modified_at, f.modified_by_email))


def scan(root_folder: str | None = None, dry: bool = False,
         values: list[list[str]] | None = None,
         lister=None) -> ScanResult:
    """`values` and `lister` are injected by tests; in real use they come from
    Google."""
    now = utcnow()
    result = ScanResult()

    values = values if values is not None else sheet.fetch()
    tasks, cols, unknown = sheet.read_tasks(values)
    missing = [f for f in sheet.REQUIRED if f not in cols]
    if missing:
        result.problems.append(f"أعمدة أساسية ناقصة في الشيت: {'، '.join(missing)}")
        return result

    root = drive.folder_id(root_folder) if root_folder else None
    list_files = lister or (lambda fid: drive.list_files(fid))
    resolve = (lambda rid, path: drive.resolve_path(rid, path)) if lister is None \
        else (lambda rid, path: path or rid)

    conn = db.connect()
    try:
        for t in tasks:
            person_id = (upsert_person(conn, t.person, t.email, t.phone)
                         if t.person else None)
            task_id = upsert_task(conn, t, person_id)
            emails = owner_emails(conn, person_id) if person_id else set()

            files: list[drive.FileInfo] = []
            note = None

            if t.kind == "file":
                if not emails:
                    note = (f"مفيش drive_email متسجّل لـ «{t.person}» — "
                            "مش قادر أعرف أنهي ملف بتاعه")
                folder_id = None
                if t.folder and t.folder.strip().startswith("http"):
                    folder_id = drive.folder_id(t.folder)
                elif t.folder and root:
                    folder_id = resolve(root, t.folder)
                elif t.folder and not root:
                    note = note or ("الفولدر مكتوب كمسار بس مفيش فولدر جذر — "
                                    "شغّل: python -m app.scan <لينك-فولدر-المشروع>")
                if folder_id:
                    try:
                        files = list_files(folder_id)
                    except Exception as e:  # noqa: BLE001 — one bad folder must not stop the scan
                        note = f"مقدرتش أقرا الفولدر: {e}"
                elif t.folder and root and not note:
                    note = f"الفولدر «{t.folder}» مش موجود في الدرايف"

            spec = TaskSpec(kind=t.kind, due_at=t.due_at, expected=t.expected,
                            owner_emails=emails, title=t.title)

            if note:
                # we could not check properly — say that, never guess `late`
                status, evidence = "unverifiable", note
            else:
                r = evaluate(spec, files, now)
                status, evidence = r.status, r.evidence

            for p in t.problems:
                evidence += f" · ⚠ {p}"

            result.checked += 1
            result.by_status[status] = result.by_status.get(status, 0) + 1

            if dry:
                print(f"{t.person[:12]:<12} {t.title[:26]:<26} {status:<13} {evidence}")
            else:
                save_files(conn, task_id, files)
                conn.execute(
                    "UPDATE task SET status=?, evidence=?, last_checked_at=? WHERE id=?",
                    (status, evidence, iso(now), task_id))
        if not dry:
            conn.commit()
    finally:
        conn.close()

    return result


def main() -> None:
    db.init_db()
    args = [a for a in sys.argv[1:] if a != "--dry"]
    dry = "--dry" in sys.argv
    root = args[0] if args else None

    try:
        res = scan(root_folder=root, dry=dry)
    except Exception as e:  # noqa: BLE001
        from app.google_auth import explain
        print(explain(e))
        raise SystemExit(1) from None

    for p in res.problems:
        print(f"⚠ {p}")
    if res.problems:
        raise SystemExit(1)

    ar = {"ok": "تمام", "late": "متأخر", "bad_file": "ملف بايظ",
          "needs_fix": "محتاج تظبيط", "pending": "لسه بدري",
          "unverifiable": "مش قادر أتحقق"}
    print(f"\nاتفحص {res.checked} مهمة"
          + (f" · آخر فحص {utcnow().strftime('%H:%M')} UTC" if res.checked else ""))
    for s, n in sorted(res.by_status.items(), key=lambda x: -x[1]):
        print(f"  {ar.get(s, s):<14} {n}")
    if not dry:
        print("\nشوف التفاصيل: uvicorn app.main:app")


if __name__ == "__main__":
    main()
