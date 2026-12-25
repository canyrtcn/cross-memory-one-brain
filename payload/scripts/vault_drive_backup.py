"""Upload a verified local backup to an explicitly selected private Drive folder."""
import argparse
import hashlib
import json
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
FOLDER_MIME = "application/vnd.google-apps.folder"
ZIP_MIME = "application/zip"


class VerificationError(RuntimeError):
    pass


class CleanupError(RuntimeError):
    pass


def log(msg: str) -> None:
    log_path = vault_backup.DEST / "drive_backup.log"
    try:
        from logging.handlers import RotatingFileHandler
        import logging
        import time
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
    options = {"fileId": file_id, "fields": "nextPageToken,permissions(role,type)", "pageSize": 100}
    seen_tokens = set()
    owners = 0
    try:
        while True:
            response = svc.permissions().list(**options).execute()
            for permission in response.get("permissions", []):
                if permission.get("role") != "owner" or permission.get("type") != "user":
                    raise VerificationError(f"{label}: Use a destination accessible only to its owner")
                owners += 1
            token = response.get("nextPageToken")
            if not token:
                break
            if token in seen_tokens:
                raise VerificationError(f"{label}: The permissions list is incomplete")
            seen_tokens.add(token)
            options["pageToken"] = token
    except VerificationError:
        raise
    except Exception as exc:
        raise VerificationError(f"{label}: Could not verify access permissions ({type(exc).__name__})") from exc
    if owners != 1:
        raise VerificationError(f"{label}: Could not verify access permissions for a single owner")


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
    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise VerificationError(
            "Google Drive libraries are not installed. Install with: uv sync --extra drive"
        ) from exc

    try:
        raw = token_file.read_text(encoding="utf-8-sig")
        info = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise VerificationError(f"Could not read OAuth token JSON file: {type(exc).__name__}") from exc
    if not isinstance(info, dict):
        raise VerificationError("OAuth token file must contain a JSON object.")
    if ("installed" in info or "web" in info) and "refresh_token" not in info:
        raise VerificationError(
            "This file is a Google OAuth client secret, not an authorized token JSON with a refresh_token."
        )
    try:
        creds = Credentials.from_authorized_user_info(info)
    except ValueError as exc:
        raise VerificationError(f"Invalid OAuth token JSON: {exc}") from exc
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as exc:
                raise VerificationError(
                    f"Google authorization refresh failed ({type(exc).__name__}). Reauthorize Drive access."
                ) from exc
            try:
                from .review_queue import replace_private
                replace_private(token_file, (creds.to_json() + "\n").encode("utf-8"))
            except Exception:
                pass
        else:
            raise VerificationError("Google authorization expired. Reauthorize Drive access.")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def backup_query(folder_id: str, identity: str) -> str:
    return (f"'{folder_id}' in parents and trashed = false and "
            f"appProperties has {{ key='{BACKUP_MARKER}' and value='{identity}' }}")


def verify_remote(svc, file_id: str, folder_id: str, size: int, checksum: str) -> None:
    meta = svc.files().get(fileId=file_id, fields="id,size,md5Checksum,trashed,ownedByMe,parents").execute()
    if (meta.get("id") != file_id or meta.get("ownedByMe") is not True or meta.get("trashed") is not False
            or meta.get("parents") != [folder_id]):
        raise VerificationError("File: Could not verify ownership and location")
    if str(meta.get("size")) != str(size) or meta.get("md5Checksum") != checksum:
        raise VerificationError("File: Drive size or checksum differs from the local archive")
    check_private(svc, file_id, "File")


def upload(svc, folder_id: str, identity: str, p: Path, size: int, checksum: str) -> str:
    from googleapiclient.http import MediaIoBaseUpload

    files = svc.files()
    # Create an empty file so we know its ID and access rights before sending any data.
    staged = files.create(body={"name": f"{p.name}.pending", "mimeType": ZIP_MIME, "parents": [folder_id]},
                          fields="id,ownedByMe,capabilities(canDelete)").execute()
    file_id = staged["id"]
    try:
        if staged.get("ownedByMe") is not True or (staged.get("capabilities") or {}).get("canDelete") is not True:
            raise VerificationError("File: The current user must own the file and be able to delete it")
        check_private(svc, file_id, "Empty file")
        with p.open("rb") as stream:
            media = MediaIoBaseUpload(stream, mimetype=ZIP_MIME, resumable=True)
            files.update(fileId=file_id, media_body=media, fields="id").execute()
        verify_remote(svc, file_id, folder_id, size, checksum)
        # Only verified files participate in duplicate detection and retention.
        files.update(fileId=file_id, body={"name": p.name, "appProperties": {BACKUP_MARKER: identity}},
                     fields="id").execute()
    except (Exception, KeyboardInterrupt) as exc:
        try:
            # Shared files can remain accessible in the trash.
            files.delete(fileId=file_id).execute(num_retries=3)
        except (Exception, KeyboardInterrupt) as cleanup:
            raise CleanupError(f"Could not confirm permanent deletion of Drive file {file_id} "
                               f"({type(cleanup).__name__}). Check this file in Drive.") from exc
        reason = str(exc) if isinstance(exc, VerificationError) else type(exc).__name__
        raise VerificationError(f"{reason}. Unverified Drive file {file_id} was permanently deleted") from exc
    return file_id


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
    if a.keep < 1:
        ap.error("--keep must be at least 1")
    if not a.dry_run and (not re.fullmatch(r"[A-Za-z0-9_-]+", a.folder_id or "") or not a.token_file):
        ap.error("Uploads require --folder-id and --token-file")

    try:
        vault_backup.configure(a.vault)
        p = a.zip.expanduser() if a.zip else latest_zip()
        if not vault_backup.verify(p, allow_legacy=bool(a.zip and a.dry_run)):
            raise ValueError("Could not verify the local backup")
        size = p.stat().st_size
        if not a.dry_run:
            vault_backup.prepare_destination()
            local_md5 = md5(p)
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if a.dry_run:
        print(f"[dry-run] {p.name} ({size} bytes) verified. Backups to retain: {a.keep}.")
        return 0

    try:
        identity = vault_backup.vault_id(vault_backup.VAULT)
        svc = drive(a.token_file.expanduser())
        folder = svc.files().get(fileId=a.folder_id, fields="id,mimeType,trashed,ownedByMe").execute()
        folder_id = folder.get("id")
        if (not isinstance(folder_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", folder_id)
                or folder.get("trashed") is not False or folder.get("mimeType") != FOLDER_MIME
                or folder.get("ownedByMe") is not True):
            raise VerificationError("Choose a valid Drive folder you own")
        check_private(svc, folder_id, "Folder")

        name = p.name.replace("\\", "\\\\").replace("'", "\\'")
        q = f"{backup_query(folder_id, identity)} and name = '{name}'"
        matches = svc.files().list(q=q, fields="incompleteSearch,files(id)").execute()
        if matches.get("incompleteSearch"):
            raise VerificationError("The Drive backup list is incomplete")
        existing = matches.get("files", [])
        if existing:
            file_id = existing[0]["id"]
            try:
                verify_remote(svc, file_id, folder_id, size, local_md5)
            except VerificationError as exc:
                raise VerificationError(f"Existing Drive file {file_id}. {exc}") from exc
            log(f"verified existing archive: {p.name} ({file_id})")
        else:
            file_id = upload(svc, folder_id, identity, p, size, local_md5)
            log(f"uploaded and verified: {p.name} ({size} bytes, id={file_id})")

        moved = rotate(svc, folder_id, identity, a.keep)
        if moved:
            log(f"rotation: moved {moved} older archives to the trash (keep={a.keep})")
    except CleanupError as exc:
        log(f"CRITICAL: {exc}")
        print(f"CRITICAL: {exc}", file=sys.stderr)
        return 3
    except VerificationError as exc:
        log(f"ERROR: {exc}")
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        message = f"Drive backup failed ({type(exc).__name__})"
        log(f"ERROR: {message}")
        print(f"ERROR: {message}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
