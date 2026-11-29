"""Upload a verified local backup to an explicitly selected private Drive folder."""
import argparse
import hashlib
import re
from pathlib import Path
import sys
import zipfile

if __package__:
    from . import vault_backup
else:
    import vault_backup

KEEP = 8
BACKUP_MARKER = "obsidianSecondBrainBackup"

errors: list[str] = []


def log(msg: str) -> None:
    log_path = vault_backup.DEST / "drive_backup.log"
    try:
        from logging.handlers import RotatingFileHandler
        import logging
        import time
        log_path.parent.mkdir(parents=True, exist_ok=True)
        for n in range(1, 4):
            old = Path(str(log_path) + f".{n}")
            if old.exists() and time.time() - old.stat().st_mtime > 30 * 86400:
                old.unlink()
        handler = RotatingFileHandler(log_path, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8")
        try:
            handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
            handler.emit(logging.LogRecord("vault-backup", logging.INFO, "", 0, msg[:65536], (), None))
        finally:
            handler.close()
    except OSError as exc:
        print(f"WARNING drive log: {type(exc).__name__}", file=sys.stderr)


def check_private(svc, file_id: str, label: str) -> None:
    try:
        found = False
        token = None
        while True:
            opts = {"fileId": file_id, "fields": "nextPageToken,permissions(role)", "pageSize": 100}
            if token:
                opts["pageToken"] = token
            response = svc.permissions().list(**opts).execute()
            permissions = response.get("permissions", [])
            if any(permission.get("role") != "owner" for permission in permissions):
                errors.append(f"{label}: Use a destination accessible only to its owner")
                return
            found = found or bool(permissions)
            token = response.get("nextPageToken")
            if not token:
                break
        if not found:
            errors.append(f"{label}: Could not verify access permissions")
    except Exception as exc:
        errors.append(f"{label}: Could not verify access permissions ({type(exc).__name__})")


def latest_zip() -> Path:
    path = vault_backup._last_good()
    if path is None:
        raise ValueError("No local backup for the selected vault")
    return path


def md5(p: Path) -> str:
    h = hashlib.md5()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def drive(token_file: Path):
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_file(str(token_file))
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            raise SystemExit("ERROR: Google authorization expired. Reauthorize Drive access")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def backup_query(folder_id: str, identity: str) -> str:
    return (f"'{folder_id}' in parents and trashed = false and "
            f"appProperties has {{ key='{BACKUP_MARKER}' and value='{identity}' }}")


def upload(svc, folder_id: str, identity: str, p: Path) -> dict:
    from googleapiclient.http import MediaFileUpload
    media = MediaFileUpload(str(p), mimetype="application/zip", resumable=True)
    meta = {"name": p.name, "parents": [folder_id], "appProperties": {BACKUP_MARKER: identity}}
    return svc.files().create(body=meta, media_body=media,
                              fields="id,name,size,md5Checksum,createdTime").execute()


def rotate(svc, folder_id: str, identity: str, keep: int) -> int:
    files = []
    page = {}
    while True:
        result = svc.files().list(
            q=backup_query(folder_id, identity), orderBy="createdTime desc",
            fields="nextPageToken,incompleteSearch,files(id,appProperties)", pageSize=100, **page,
        ).execute()
        if result.get("incompleteSearch"):
            raise RuntimeError("The Drive backup list is incomplete")
        files.extend(record["id"] for record in result.get("files", [])
                     if (record.get("appProperties") or {}).get(BACKUP_MARKER) == identity)
        if not result.get("nextPageToken"):
            break
        page = {"pageToken": result["nextPageToken"]}
    old = list(dict.fromkeys(files))[keep:]
    for file_id in old:
        svc.files().update(fileId=file_id, body={"trashed": True}).execute()
    return len(old)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--vault", type=Path)
    ap.add_argument("--zip", type=Path, help="Local archive to verify")
    ap.add_argument("--folder-id", help="ID of a private Drive folder you own")
    ap.add_argument("--token-file", type=Path, help="OAuth credentials file for Drive access")
    ap.add_argument("--keep", type=int, default=KEEP)
    a = ap.parse_args()
    errors.clear()
    if a.keep < 1:
        ap.error("--keep must be at least 1")
    if not a.dry_run and (not re.fullmatch(r"[A-Za-z0-9_-]+", a.folder_id or "") or not a.token_file):
        ap.error("Uploads require --folder-id and --token-file")

    try:
        vault_backup.configure(a.vault)
        p = a.zip.expanduser() if a.zip else latest_zip()
        if not vault_backup.verify(p, allow_legacy=bool(a.zip and a.dry_run)):
            raise ValueError("Could not verify the local backup")
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    size = p.stat().st_size
    if a.dry_run:
        print(f"[dry-run] {p.name} ({size} bytes) verified. Backups to retain: {a.keep}.")
        return 0

    identity = vault_backup.vault_id(vault_backup.VAULT)
    local_md5 = md5(p)
    svc = drive(a.token_file.expanduser())
    folder_id = a.folder_id
    folder = svc.files().get(fileId=folder_id, fields="mimeType,trashed").execute()
    if folder.get("trashed") or folder.get("mimeType") != "application/vnd.google-apps.folder":
        raise SystemExit("ERROR: Choose a valid Drive folder")
    check_private(svc, folder_id, "folder")
    if errors:
        print("ERROR: " + "; ".join(errors))
        return 2

    # Reuse a previously uploaded archive with the same name.
    name = p.name.replace("\\", "\\\\").replace("'", "\\'")
    q = f"{backup_query(folder_id, identity)} and name = '{name}'"
    dup = svc.files().list(q=q, fields="files(id,name,size)").execute().get("files", [])
    if dup:
        log(f"already uploaded: {p.name} ({dup[0]['id']})")
        created = dup[0]
    else:
        created = upload(svc, folder_id, identity, p)
        log(f"uploaded: {created['name']} ({created.get('size')} bytes, id={created['id']})")

    # Check access permissions after upload.
    check_private(svc, created["id"], "file")

    # Verify the remote size and checksum.
    meta = svc.files().get(fileId=created["id"], fields="id,name,size,md5Checksum,trashed").execute()
    if meta.get("trashed"):
        errors.append("The uploaded file is in the trash")
    if str(meta.get("size")) != str(size):
        errors.append(f"Size mismatch: drive={meta.get('size')} local={size}")
    if not meta.get("md5Checksum"):
        errors.append("Missing md5Checksum. Verification failed")
    elif meta["md5Checksum"] != local_md5:
        errors.append(f"MD5 mismatch: drive={meta['md5Checksum'][:8]}… local={local_md5[:8]}…")
    log(f"verification: {'PASS' if not errors else 'FAIL ' + '; '.join(errors)}")

    if errors:
        log("rotation skipped after verification errors. Existing backups were retained")
    else:
        moved = rotate(svc, folder_id, identity, a.keep)
        if moved:
            log(f"rotation: moved {moved} older archives to the trash (keep={a.keep})")

    if errors:
        print("ERROR: Drive backup verification failed")
        for e in errors:
            print(f"- {e}")
        return 2
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
