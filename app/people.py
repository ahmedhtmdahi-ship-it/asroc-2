"""Fill in who is who.

    python -m app.people                          # list the team
    python -m app.people "منى سمير" mona@x.com 01012345678
    python -m app.people "منى سمير" - 01012345678  # phone only, keep the email

Two fields the sheet usually does not carry, and the system is blind without
them:

* **drive_email** — the address Drive reports on a file. Without it, a task can
  never be attributed, so it stays `unverifiable` instead of becoming a wrong
  `late`.
* **phone** — international, no `+`. `01012345678` is fine; it is normalised.

People rows are created by the scan from the names in the sheet, so run a scan
first, then fill these in once.
"""
import sys

from app import db
from app.messages import normalize_phone


def listing() -> None:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT p.*, (SELECT count(*) FROM task t WHERE t.person_id = p.id) AS tasks "
            "FROM person p ORDER BY p.name").fetchall()
    finally:
        conn.close()
    if not rows:
        print("مفيش حد لسه — شغّل python -m app.scan الأول عشان يقرا الأسامي من الشيت.")
        return
    print(f"{'الاسم':<18} {'إيميل الدرايف':<28} {'الموبايل':<14} مهام")
    for r in rows:
        email = r["drive_email"] or "✗ ناقص"
        phone = r["phone"] or "✗ ناقص"
        print(f"{r['name'][:17]:<18} {email:<28} {phone:<14} {r['tasks']}")
    missing = [r["name"] for r in rows if not r["drive_email"]]
    if missing:
        print(f"\n⚠ من غير إيميل درايف مش هعرف أنسب الملفات لـ: {'، '.join(missing)}")


def set_person(name: str, email: str | None, phone: str | None) -> None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT id FROM person WHERE name = ?", (name,)).fetchone()
        if not row:
            conn.execute("INSERT INTO person(name) VALUES(?)", (name,))
            row = conn.execute("SELECT id FROM person WHERE name = ?", (name,)).fetchone()
            print(f"اتضاف: {name}")
        normalized = normalize_phone(phone) if phone else None
        if phone and not normalized:
            print(f"⚠ الرقم «{phone}» شكله مش مظبوط — اتجاهل.")
        conn.execute(
            "UPDATE person SET drive_email = COALESCE(?, drive_email), "
            "phone = COALESCE(?, phone) WHERE id = ?",
            (email, normalized, row["id"]))
        conn.commit()
        r = conn.execute("SELECT * FROM person WHERE id = ?", (row["id"],)).fetchone()
        print(f"{r['name']} → {r['drive_email'] or '—'} · {r['phone'] or '—'}")
    finally:
        conn.close()


def main() -> None:
    db.init_db()
    args = sys.argv[1:]
    if not args:
        listing()
        return
    name = args[0]
    # "-" means "leave this one as it is"
    email = args[1] if len(args) > 1 and args[1] != "-" else None
    phone = args[2] if len(args) > 2 and args[2] != "-" else None
    set_person(name, email, phone)


if __name__ == "__main__":
    main()
