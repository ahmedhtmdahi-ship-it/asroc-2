"""The page.

    uvicorn app.main:app        # http://127.0.0.1:8000

One screen: who owes what, the status, and the evidence behind it. Every row
that needs a follow-up carries a wa.me link — clicking it is the approval, and
WhatsApp does the sending.
"""
from datetime import UTC, datetime

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from app import config, db, messages, scan
from app.config import TZ

app = FastAPI(title="حوتمة")
templates = Jinja2Templates(directory=str(config.ROOT / "app" / "templates"))

STATUS_AR = {
    "late": "متأخر", "bad_file": "ملف بايظ", "needs_fix": "محتاج تظبيط",
    "unverifiable": "مش قادر أتحقق", "ok": "تمام", "pending": "لسه بدري",
}
# red = needs chasing · amber = delivered but wrong · grey = ask · green = done
STATUS_CLASS = {
    "late": "red", "bad_file": "red", "needs_fix": "amber",
    "unverifiable": "grey", "ok": "green", "pending": "plain",
}
ORDER = {"late": 0, "bad_file": 1, "needs_fix": 2, "unverifiable": 3,
         "pending": 4, "ok": 5}


def local(iso: str | None, fmt: str = "%-d/%-m %H:%M") -> str:
    if not iso:
        return "—"
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TZ).strftime(fmt)
    except ValueError:
        return iso


def rows():
    conn = db.connect()
    try:
        data = conn.execute(
            "SELECT t.*, p.name AS person_name, p.phone AS person_phone, "
            "p.drive_email AS person_email, "
            "(SELECT m.wame_link FROM message m "
            "  WHERE m.task_id = t.id AND m.status = 'draft' "
            "  ORDER BY m.id DESC LIMIT 1) AS wame_link, "
            "(SELECT m.id FROM message m "
            "  WHERE m.task_id = t.id AND m.status = 'draft' "
            "  ORDER BY m.id DESC LIMIT 1) AS message_id, "
            "(SELECT count(*) FROM deliverable d WHERE d.task_id = t.id) AS files "
            "FROM task t LEFT JOIN person p ON p.id = t.person_id").fetchall()
        out = [dict(r) for r in data]
    finally:
        conn.close()

    for r in out:
        r["status_ar"] = STATUS_AR.get(r["status"], r["status"])
        r["status_class"] = STATUS_CLASS.get(r["status"], "plain")
        r["due_ar"] = local(r["due_at"], "%-d/%-m")
        r["checked_ar"] = local(r["last_checked_at"])
    out.sort(key=lambda r: (ORDER.get(r["status"], 9), r["person_name"] or ""))
    return out


@app.get("/")
def index(request: Request):
    data = rows()
    counts: dict[str, int] = {}
    for r in data:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    needs_action = [r for r in data if r["status"] not in ("ok", "pending")]
    last = max((r["last_checked_at"] or "" for r in data), default="")
    return templates.TemplateResponse(request, "index.html", {
        "rows": data, "counts": counts,
        "status_ar": STATUS_AR, "order": ORDER,
        "needs_action": len(needs_action),
        "no_phone": [r for r in needs_action if not r["wame_link"]],
        "last_checked": local(last) if last else None,
        "sheet_id": config.SHEET_ID,
    })


@app.post("/scan")
def run_scan(request: Request, root: str = Form(default="")):
    db.init_db()
    try:
        scan.scan(root_folder=root or None)
        conn = db.connect()
        try:
            messages.rebuild_all(conn)
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 — the page reports, it does not crash
        from app.google_auth import explain
        return templates.TemplateResponse(
            request, "error.html", {"error": explain(e)}, status_code=200)
    return RedirectResponse("/", status_code=303)


@app.post("/task/{task_id}/done")
def mark_done(task_id: int):
    """Hatem closes a task by hand — usually a `confirm` the person answered."""
    conn = db.connect()
    try:
        now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
        conn.execute(
            "UPDATE task SET status='ok', evidence=?, last_checked_at=? WHERE id=?",
            ("حاتم أكّدها يدويًا", now.strftime("%Y-%m-%dT%H:%M:%SZ"), task_id))
        conn.execute("DELETE FROM message WHERE task_id = ? AND status = 'draft'",
                     (task_id,))
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse("/", status_code=303)


@app.post("/message/{message_id}/copied")
def mark_copied(message_id: int):
    conn = db.connect()
    try:
        conn.execute("UPDATE message SET status='copied' WHERE id=?", (message_id,))
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse("/", status_code=303)
