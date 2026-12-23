"""
Secure image attachment handling for complaints:
  - Content validation via Pillow (rejects renamed non-images, SVG, HTML, etc.)
  - Server-side size (<= 5 MB) and count (<= 3 per complaint) enforcement
  - EXIF/GPS stripping via pixel re-encoding & downscaling to max 1600 px
  - UUID-based storage inside uploads/<complaint_id>/ (outside any served path)
  - Scope-enforced get_images() and admin/super_admin soft remove_image()
"""

from contextlib import closing
from io import BytesIO
import os
from pathlib import Path
import re
import uuid

from PIL import Image, ImageOps, UnidentifiedImageError

import core.database as _db
from core.permissions import require
from core.utils import utc_now_str as _utc_now

MAX_IMAGES_PER_COMPLAINT = 3
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_IMAGE_DIMENSION = 1600


def get_storage_backend() -> str:
    """Return configured image storage backend: 'local' (default), 'db', or 'gcs'."""
    raw = os.environ.get("STORAGE_BACKEND", "").strip().lower()
    if raw in ("local", "db", "gcs"):
        return raw
    if os.environ.get("VERCEL"):
        return "db"
    return "local"


def _upload_gcs_bytes(key: str, data: bytes, mime_type: str) -> bool:
    bucket_name = os.environ.get("GCS_BUCKET_NAME", "").strip()
    if not bucket_name:
        return False
    try:
        from google.cloud import storage  # type: ignore

        client = storage.Client()
        bucket = client.bucket(bucket_name)
        blob = bucket.blob(key)
        blob.upload_from_string(data, content_type=mime_type)
        return True
    except Exception:
        return False


def _download_gcs_bytes(key: str) -> bytes | None:
    bucket_name = os.environ.get("GCS_BUCKET_NAME", "").strip()
    if not bucket_name or not key:
        return None
    try:
        from google.cloud import storage  # type: ignore

        client = storage.Client()
        blob = client.bucket(bucket_name).blob(key)
        return blob.download_as_bytes()
    except Exception:
        return None

_FORMAT_META: dict[str, tuple[str, str]] = {
    "JPEG": (".jpg", "image/jpeg"),
    "PNG":  (".png", "image/png"),
    "WEBP": (".webp", "image/webp"),
}

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def get_uploads_dir() -> Path:
    """Resolve uploads root directory (honors CGS_UPLOADS_DIR for isolated tests)."""
    override = os.environ.get("CGS_UPLOADS_DIR")
    return Path(override) if override else Path(__file__).parent.parent / "uploads"


def _sanitize_original_filename(filename: str | None) -> str:
    base = Path(str(filename or "photo")).name
    cleaned = _SAFE_NAME_RE.sub("_", base).strip("._")
    return (cleaned or "photo")[:120]


def _extract_file_bytes_and_name(file_obj) -> tuple[bytes, str]:
    """Support Streamlit UploadedFile, file-like objects, (name, bytes) tuples, or dicts."""
    if isinstance(file_obj, dict):
        raw = file_obj.get("data") or file_obj.get("bytes")
        name = file_obj.get("name") or file_obj.get("filename") or "photo"
        if isinstance(raw, (bytes, bytearray)):
            return bytes(raw), str(name)
    if isinstance(file_obj, tuple) and len(file_obj) == 2:
        a, b = file_obj
        if isinstance(a, str) and isinstance(b, (bytes, bytearray)):
            return bytes(b), a
        if isinstance(a, (bytes, bytearray)) and isinstance(b, str):
            return bytes(a), b
    if isinstance(file_obj, (bytes, bytearray)):
        return bytes(file_obj), "photo"
    if hasattr(file_obj, "getvalue"):
        return bytes(file_obj.getvalue()), str(getattr(file_obj, "name", "photo"))
    if hasattr(file_obj, "read"):
        pos = file_obj.tell() if hasattr(file_obj, "tell") else None
        if hasattr(file_obj, "seek"):
            file_obj.seek(0)
        raw = bytes(file_obj.read())
        if pos is not None and hasattr(file_obj, "seek"):
            file_obj.seek(pos)
        return raw, str(getattr(file_obj, "name", "photo"))
    raise ValueError("Unsupported file input.")


def _validate_and_reencode_image(raw_bytes: bytes, orig_name: str) -> tuple[bytes, str, str]:
    """
    Validate actual image content with Pillow, orient, downscale to max 1600 px,
    and re-encode pixel data without any EXIF/GPS/metadata chunks.
    Returns (clean_bytes, ext, mime_type).
    """
    if not raw_bytes:
        raise ValueError(f"Uploaded file '{orig_name}' is empty.")
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise ValueError(f"File '{orig_name}' exceeds the 5 MB size limit.")

    # Quick reject obvious SVG/HTML text payloads before Pillow even touches them
    head = raw_bytes[:512].lstrip().lower()
    if head.startswith((b"<svg", b"<?xml", b"<!doctype html", b"<html", b"<script")):
        raise ValueError(f"File '{orig_name}' is not a supported raster image.")

    try:
        with Image.open(BytesIO(raw_bytes)) as probe:
            probe.verify()
    except (UnidentifiedImageError, Exception) as exc:
        raise ValueError(f"File '{orig_name}' is not a valid image: {exc}")

    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            if fmt not in _FORMAT_META:
                raise ValueError(
                    f"Unsupported image format '{fmt or 'unknown'}'. Allowed: JPG, PNG, WebP."
                )

            ext, mime_type = _FORMAT_META[fmt]
            # Apply EXIF orientation before stripping EXIF tags
            img = ImageOps.exif_transpose(img)
            img.load()

            if max(img.size) > MAX_IMAGE_DIMENSION:
                img.thumbnail((MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION), Image.Resampling.LANCZOS)

            if fmt == "JPEG":
                if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                    rgba = img.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.split()[3])
                    clean = bg
                elif img.mode != "RGB":
                    clean = img.convert("RGB")
                else:
                    clean = Image.frombytes("RGB", img.size, img.tobytes())
            else:
                target_mode = "RGBA" if ("A" in img.mode or "transparency" in img.info) else "RGB"
                converted = img if img.mode == target_mode else img.convert(target_mode)
                clean = Image.frombytes(converted.mode, converted.size, converted.tobytes())

            out = BytesIO()
            if fmt == "JPEG":
                clean.save(out, format="JPEG", quality=88, optimize=True)
            elif fmt == "PNG":
                clean.save(out, format="PNG", optimize=True)
            else:
                clean.save(out, format="WEBP", quality=88)

            return out.getvalue(), ext, mime_type
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Could not process image '{orig_name}': {exc}")


def _assert_can_view_complaint(conn, actor: dict | None, complaint_id: int) -> dict:
    """Enforce role + jurisdiction/department/assignment scope for attachments."""
    row = conn.execute(
        "SELECT id, user_id, department_id, district_id, mandal_id, assigned_to, status, is_deleted "
        "FROM complaints WHERE id = ?",
        (complaint_id,),
    ).fetchone()

    if isinstance(actor, dict) and actor.get("role") == "user":
        require(actor, "view_own")
        if row is None or row["is_deleted"] or row["user_id"] != actor.get("id"):
            raise PermissionError("You do not have access to this complaint.")
        return dict(row)

    require(actor, "view_all")
    if row is None or row["is_deleted"]:
        raise ValueError(f"Complaint with id {complaint_id} not found.")
    if actor.get("role") == "employee":
        if actor.get("department_id") is None or row["department_id"] != actor.get("department_id"):
            raise PermissionError("Employees can only view attachments in their own department.")
        if row["assigned_to"] is not None and row["assigned_to"] != actor.get("id"):
            raise PermissionError("Employees cannot view attachments of tasks assigned to others.")
        if row["district_id"] is not None and row["assigned_to"] != actor.get("id"):
            raise PermissionError("Employees can only view attachments of tasks assigned to them.")
    elif actor.get("role") == "admin" and row["district_id"] is not None:
        j_rows = conn.execute(
            "SELECT district_id, department_id FROM admin_jurisdictions WHERE user_id = ?",
            (actor["id"],),
        ).fetchall()
        allowed = [(jr["district_id"], jr["department_id"]) for jr in j_rows]
        if not allowed and actor.get("district_id") is not None:
            allowed = [(actor["district_id"], None)]
        if not any(
            d_id == row["district_id"] and (dep_id is None or dep_id == row["department_id"])
            for d_id, dep_id in allowed
        ):
            raise PermissionError("Admins can only access complaints within their assigned jurisdiction.")
    return dict(row)


def count_images(complaint_id: int) -> int:
    """Return count of active (non-removed) images for complaint_id."""
    with closing(_db.get_connection()) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM complaint_images WHERE complaint_id = ? AND is_removed = 0",
            (complaint_id,),
        ).fetchone()[0]


def get_image_counts_map(complaint_ids: list[int]) -> dict[int, int]:
    """Batch-query active image counts for a list of complaint IDs."""
    if not complaint_ids:
        return {}
    placeholders = ",".join("?" for _ in complaint_ids)
    with closing(_db.get_connection()) as conn:
        rows = conn.execute(
            f"SELECT complaint_id, COUNT(*) AS cnt FROM complaint_images "
            f"WHERE is_removed = 0 AND complaint_id IN ({placeholders}) GROUP BY complaint_id",
            tuple(complaint_ids),
        ).fetchall()
    return {row["complaint_id"]: row["cnt"] for row in rows}


def prepare_images(files: list | tuple | None) -> list[tuple[bytes, str, str, str]]:
    """Validate and sanitize a batch of uploaded image files before DB insertion."""
    if not files:
        return []
    prepared: list[tuple[bytes, str, str, str]] = []
    for fobj in list(files):
        raw, raw_name = _extract_file_bytes_and_name(fobj)
        safe_orig = _sanitize_original_filename(raw_name)
        clean_bytes, ext, mime_type = _validate_and_reencode_image(raw, safe_orig)
        stored_name = f"{uuid.uuid4().hex}{ext}"
        prepared.append((clean_bytes, stored_name, safe_orig, mime_type))
    return prepared


def save_prepared_images_in_conn(
    conn,
    actor: dict,
    complaint_id: int,
    complaint_status: str,
    prepared: list[tuple[bytes, str, str, str]],
    now: str | None = None,
    photo_stage: str = "initial",
) -> list[dict]:
    """Write already-validated image bytes to disk and insert DB + audit records."""
    if not prepared:
        return []

    backend = get_storage_backend()
    target_dir = get_uploads_dir() / str(complaint_id)
    if backend == "local":
        target_dir.mkdir(parents=True, exist_ok=True)
    ts = now or _utc_now()
    created: list[dict] = []
    stage = "after" if photo_stage == "after" else "initial"
    src_tag = "staff_update" if stage == "after" else "citizen_upload"

    for clean_bytes, stored_name, safe_orig, mime_type in prepared:
        size_bytes = len(clean_bytes)
        used_backend = backend
        storage_key = f"complaints/{complaint_id}/{stored_name}"
        db_blob: bytes | None = None

        if backend == "gcs":
            if not _upload_gcs_bytes(storage_key, clean_bytes, mime_type):
                used_backend = "db"
                db_blob = clean_bytes
        elif backend == "db":
            db_blob = clean_bytes
        else:
            dest_path = target_dir / stored_name
            dest_path.write_bytes(clean_bytes)

        cursor = conn.execute(
            """
            INSERT INTO complaint_images
                (complaint_id, uploaded_by, stored_filename, original_filename,
                 mime_type, file_size, photo_stage, storage_backend, storage_key, image_bytes, created_at, is_removed)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                complaint_id,
                actor["id"],
                stored_name,
                safe_orig,
                mime_type,
                size_bytes,
                stage,
                used_backend,
                storage_key,
                db_blob,
                ts,
            ),
        )
        created.append({
            "id":                cursor.lastrowid,
            "complaint_id":      complaint_id,
            "uploaded_by":       actor["id"],
            "stored_filename":   stored_name,
            "original_filename": safe_orig,
            "mime_type":         mime_type,
            "file_size":         size_bytes,
            "photo_stage":       stage,
            "storage_backend":   used_backend,
            "created_at":        ts,
        })

        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'image_added', ?, ?, '', ?, ?, ?, ?)
            """,
            (
                complaint_id,
                actor["id"],
                actor.get("username", ""),
                complaint_status,
                complaint_status,
                safe_orig,
                src_tag,
                f"Photo attached ({stage}): {safe_orig}",
                ts,
            ),
        )

    return created


def add_images(actor: dict | None, complaint_id: int, files: list | tuple) -> list[dict]:
    """
    Validate and attach up to MAX_IMAGES_PER_COMPLAINT images to an open complaint.
    Only the owning citizen ('user') may call this, and only while status is not Resolved/Closed.
    """
    require(actor, "add_images")

    if not files:
        return []

    file_list = list(files)

    with closing(_db.get_connection()) as conn, conn:
        comp = conn.execute(
            "SELECT id, user_id, status, is_deleted FROM complaints WHERE id = ?",
            (complaint_id,),
        ).fetchone()
        if comp is None or comp["is_deleted"] or comp["user_id"] != actor.get("id"):
            raise PermissionError("You can only add photos to your own open complaints.")
        if comp["status"] in ("Resolved", "Closed"):
            raise ValueError("Cannot attach photos after a complaint is Resolved or Closed.")

        existing_count = conn.execute(
            "SELECT COUNT(*) FROM complaint_images WHERE complaint_id = ? AND is_removed = 0",
            (complaint_id,),
        ).fetchone()[0]
        if existing_count + len(file_list) > MAX_IMAGES_PER_COMPLAINT:
            raise ValueError(
                f"Maximum {MAX_IMAGES_PER_COMPLAINT} photos allowed per complaint "
                f"(currently {existing_count})."
            )

        prepared = prepare_images(file_list)
        created = save_prepared_images_in_conn(conn, actor, complaint_id, comp["status"], prepared)

    return created


def add_after_images(actor: dict | None, complaint_id: int, files: list | tuple) -> list[dict]:
    """Allow an assigned employee (or admin/super_admin) to attach 'after' verification photos."""
    require(actor, "update_task_status")
    file_list = list(files) if files else []
    if not file_list:
        raise ValueError("Please select at least one photo.")
    if len(file_list) > MAX_IMAGES_PER_COMPLAINT:
        raise ValueError(f"Maximum {MAX_IMAGES_PER_COMPLAINT} after-photos allowed per upload.")

    with closing(_db.get_connection()) as conn, conn:
        comp = conn.execute(
            "SELECT id, department_id, district_id, mandal_id, assigned_to, status, is_deleted FROM complaints WHERE id = ?",
            (complaint_id,),
        ).fetchone()
        if comp is None or comp["is_deleted"]:
            raise ValueError(f"Complaint with id {complaint_id} not found.")
        if actor.get("role") == "employee":
            if comp["assigned_to"] != actor.get("id"):
                raise PermissionError("Employees can only add after-photos to tasks assigned to them.")
            if comp["department_id"] != actor.get("department_id"):
                raise PermissionError("Employees can only add after-photos in their own department.")
        elif actor.get("role") in ("admin", "super_admin"):
            from core.complaints.helpers import _assert_admin_jurisdiction

            _assert_admin_jurisdiction(
                conn, actor, comp["district_id"], comp["department_id"], mandal_id=comp["mandal_id"]
            )
        existing_after = conn.execute(
            "SELECT COUNT(*) FROM complaint_images WHERE complaint_id = ? AND is_removed = 0 AND photo_stage = 'after'",
            (complaint_id,),
        ).fetchone()[0]
        if existing_after + len(file_list) > MAX_IMAGES_PER_COMPLAINT:
            raise ValueError(
                f"Maximum {MAX_IMAGES_PER_COMPLAINT} after-photos allowed per complaint (currently {existing_after})."
            )
        prepared = prepare_images(file_list)
        return save_prepared_images_in_conn(
            conn, actor, complaint_id, comp["status"], prepared, photo_stage="after"
        )


def get_images(actor: dict | None, complaint_id: int) -> list[dict]:
    """
    Retrieve active images (with raw bytes) for complaint_id.
    Enforces: user=own only, employee=own department/assigned only, admin=own jurisdiction, super_admin=all.
    """
    with closing(_db.get_connection()) as conn:
        _assert_can_view_complaint(conn, actor, complaint_id)
        rows = conn.execute(
            """
            SELECT id, complaint_id, uploaded_by, stored_filename, original_filename,
                   mime_type, file_size, COALESCE(photo_stage, 'initial') AS photo_stage,
                   COALESCE(storage_backend, 'local') AS storage_backend,
                   COALESCE(storage_key, '') AS storage_key,
                   image_bytes, created_at
            FROM complaint_images
            WHERE complaint_id = ? AND is_removed = 0
            ORDER BY id ASC
            """,
            (complaint_id,),
        ).fetchall()

    uploads_dir = get_uploads_dir() / str(complaint_id)
    results: list[dict] = []
    for row in rows:
        sb = row["storage_backend"]
        data = b""
        if sb == "db" and row["image_bytes"] is not None:
            data = bytes(row["image_bytes"])
        elif sb == "gcs":
            gcs_bytes = _download_gcs_bytes(row["storage_key"])
            if gcs_bytes is not None:
                data = gcs_bytes
            elif row["image_bytes"] is not None:
                data = bytes(row["image_bytes"])
        else:
            file_path = uploads_dir / Path(row["stored_filename"]).name
            data = file_path.read_bytes() if file_path.is_file() else (
                bytes(row["image_bytes"]) if row["image_bytes"] is not None else b""
            )
        results.append({
            "id":                row["id"],
            "complaint_id":      row["complaint_id"],
            "uploaded_by":       row["uploaded_by"],
            "stored_filename":   row["stored_filename"],
            "original_filename": row["original_filename"],
            "mime_type":         row["mime_type"],
            "file_size":         row["file_size"],
            "photo_stage":       row["photo_stage"],
            "storage_backend":   sb,
            "created_at":        row["created_at"],
            "data":              data,
        })
    return results


def remove_image(actor: dict | None, image_id: int, reason: str = "") -> None:
    """
    Soft-delete an image attachment (admin / super_admin only) and write an audit row.
    """
    require(actor, "remove_image")

    clean_reason = reason.strip()[:300] if isinstance(reason, str) else ""
    now = _utc_now()

    with closing(_db.get_connection()) as conn, conn:
        row = conn.execute(
            """
            SELECT ci.id, ci.complaint_id, ci.original_filename, ci.is_removed,
                   c.status, c.department_id, c.district_id, c.mandal_id, c.is_deleted
            FROM complaint_images ci
            JOIN complaints c ON c.id = ci.complaint_id
            WHERE ci.id = ?
            """,
            (image_id,),
        ).fetchone()
        if row is None or row["is_deleted"] or row["is_removed"]:
            raise ValueError(f"Image with id {image_id} not found.")
        from core.complaints.helpers import _assert_admin_jurisdiction

        _assert_admin_jurisdiction(
            conn, actor, row["district_id"], row["department_id"], mandal_id=row["mandal_id"]
        )

        conn.execute(
            "UPDATE complaint_images SET is_removed = 1, removed_by = ?, removed_at = ? WHERE id = ?",
            (actor["id"], now, image_id),
        )
        conn.execute(
            """
            INSERT INTO complaint_updates
                (complaint_id, employee_id, actor_label, field_name,
                 old_status, new_status, old_value, new_value, source, remark, created_at)
            VALUES (?, ?, ?, 'image_removed', ?, ?, ?, 'Removed', 'staff_update', ?, ?)
            """,
            (
                row["complaint_id"],
                actor["id"],
                actor.get("username", ""),
                row["status"],
                row["status"],
                row["original_filename"],
                clean_reason or f"Attachment removed: {row['original_filename']}",
                now,
            ),
        )
