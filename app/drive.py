"""Read Drive folders.

    python -m app.drive <folder-id-or-link>

Reads only. The app never writes to anyone's files.

Google is imported lazily inside the functions that call it, so `FileInfo` can
be imported by status.py — which must stay pure and testable without
credentials or the Google libraries installed.
"""
import re
import sys
from dataclasses import dataclass

# What each file tells us. `id` is unused for now but it is what a re-scan keys
# on, so it is worth carrying from the start.
FIELDS = ("nextPageToken, files(id, name, mimeType, size, modifiedTime, "
          "lastModifyingUser(emailAddress))")

FOLDER_MIME = "application/vnd.google-apps.folder"


@dataclass
class FileInfo:
    id: str
    name: str
    mime_type: str
    # None means Drive reported no size — native Docs/Sheets/Slides have none.
    # It is NOT zero. A genuinely empty upload comes back as 0.
    size: int | None
    # ISO-8601 UTC, same convention as the database
    modified_at: str | None
    # can be missing when we lack visibility on the editor
    modified_by_email: str | None

    @property
    def is_folder(self) -> bool:
        return self.mime_type == FOLDER_MIME

    @property
    def is_google_native(self) -> bool:
        return self.mime_type.startswith("application/vnd.google-apps")


def folder_id(value: str) -> str:
    """Accept a pasted Drive link or a bare id — one less thing to get wrong."""
    value = (value or "").strip()
    m = re.search(r"/folders/([A-Za-z0-9_-]+)", value)
    if m:
        return m.group(1)
    m = re.search(r"[?&]id=([A-Za-z0-9_-]+)", value)
    if m:
        return m.group(1)
    return value.split("?")[0].rstrip("/").split("/")[-1]


def _parse(f: dict) -> FileInfo:
    # Drive sends size as a *string* of bytes, and omits the key entirely for
    # native Google files.
    raw_size = f.get("size")
    return FileInfo(
        id=f["id"],
        name=f.get("name", ""),
        mime_type=f.get("mimeType", ""),
        size=int(raw_size) if raw_size is not None else None,
        modified_at=_iso(f.get("modifiedTime")),
        modified_by_email=(f.get("lastModifyingUser") or {}).get("emailAddress"),
    )


def _iso(value: str | None) -> str | None:
    """Drive gives 2026-08-17T10:30:00.123Z — drop the milliseconds so every
    timestamp in the database has the same shape and compares as a string."""
    if not value:
        return None
    return re.sub(r"\.\d+Z$", "Z", value)


def _files_api():
    from app.google_auth import service

    return service("drive", "v3").files()


def list_files(fid: str, files_api=None) -> list[FileInfo]:
    """Direct children of one folder. Follows pagination."""
    fid = folder_id(fid)
    files = files_api or _files_api()
    out: list[FileInfo] = []
    page = None
    while True:
        res = files.list(
            q=f"'{fid}' in parents and trashed = false",
            fields=FIELDS,
            pageSize=1000,
            pageToken=page,
            # Always on. Without these a Shared Drive folder returns an EMPTY
            # LIST AND NO ERROR — you think the folder is empty when it is full.
            # They are harmless on My Drive, so there is no switch to get wrong.
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        ).execute()
        out.extend(_parse(f) for f in res.get("files", []))
        page = res.get("nextPageToken")
        if not page:
            break
    return out


def resolve_path(root_id: str, path: str | None, files_api=None) -> str | None:
    """Walk "التصميم/البوسترات" down from a root folder to a folder id.

    Returns None when a segment does not exist — which the caller must report as
    "the folder is missing", never as "the folder is empty". Those are different
    facts and only one of them is the person's fault.
    """
    fid = folder_id(root_id)
    if not path or not path.strip():
        return fid
    files = files_api or _files_api()
    for segment in [s.strip() for s in re.split(r"[/\\]", path) if s.strip()]:
        children = [f for f in list_files(fid, files) if f.is_folder]
        match = next((f for f in children if f.name.strip() == segment), None)
        if match is None:
            # tolerate a different kind of space or a stray one
            norm = " ".join(segment.split())
            match = next((f for f in children if " ".join(f.name.split()) == norm), None)
        if match is None:
            return None
        fid = match.id
    return fid


def main() -> None:
    if len(sys.argv) < 2:
        print("الاستخدام: python -m app.drive <لينك-الفولدر-أو-الـ-id> [مسار/فرعي]")
        raise SystemExit(2)

    from app.google_auth import explain

    fid = folder_id(sys.argv[1])
    sub = sys.argv[2] if len(sys.argv) > 2 else None
    try:
        if sub:
            resolved = resolve_path(fid, sub)
            if resolved is None:
                print(f"المسار «{sub}» مش موجود تحت الفولدر ده.")
                raise SystemExit(1)
            fid = resolved
        print(f"الفولدر: {fid}\n")
        files = list_files(fid)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 — this command exists to explain failures
        print(explain(e))
        raise SystemExit(1) from None

    if not files:
        print("الفولدر فاضي (أو مفيش حاجة إنت شايفها جواه).")
        return

    for f in sorted(files, key=lambda x: (not x.is_folder, x.name)):
        if f.is_folder:
            size = "فولدر"
        elif f.size is None:
            size = "—"          # Google native: no size, and that is fine
        elif f.size == 0:
            size = "0 KB ⚠"     # a real empty upload
        else:
            size = f"{f.size / 1024:,.0f} KB"
        who = f.modified_by_email or "—"
        when = (f.modified_at or "—")[:16].replace("T", " ")
        print(f"{f.name[:44]:<44} {size:>11}  {when:<17} {who}")

    folders = sum(1 for f in files if f.is_folder)
    print(f"\n{len(files) - folders} ملف · {folders} فولدر جوّه")


if __name__ == "__main__":
    main()
