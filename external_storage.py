"""Supabase-backed durable job metadata and private media storage.

Required environment:
  SUPABASE_URL
  SUPABASE_SERVICE_ROLE_KEY
  SUPABASE_BUCKET (optional; defaults to translat-media)
"""
import os
from pathlib import Path
from urllib.parse import quote

import requests


def _secret():
    # Prefer the current Supabase secret key; accept the legacy service_role
    # key for existing projects during the transition.
    return (os.getenv("SUPABASE_SECRET_KEY", "").strip() or
            os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip())


def configured():
    return bool(os.getenv("SUPABASE_URL", "").strip() and _secret())


def _base():
    return os.getenv("SUPABASE_URL", "").rstrip("/")


def _bucket():
    return os.getenv("SUPABASE_BUCKET", "translat-media").strip()


def _headers(content_type="application/json"):
    key = _secret()
    headers = {
        "apikey": key,
        "Content-Type": content_type,
    }
    # New sb_secret_* keys are API keys, not JWTs. Sending them as Bearer
    # makes Supabase try to parse them as a JWT and return "Invalid Compact JWS".
    # Legacy service_role keys are JWTs and still need the Authorization header.
    if not key.startswith("sb_secret_"):
        headers["Authorization"] = "Bearer " + key
    return headers


def save_job(job_id, data):
    if not configured():
        return False
    response = requests.post(
        _base() + "/rest/v1/jobs?on_conflict=id",
        headers={**_headers(), "Prefer": "resolution=merge-duplicates,return=minimal"},
        json={"id": job_id, "data": data},
        timeout=20,
    )
    response.raise_for_status()
    return True


def load_job(job_id):
    if not configured():
        return None
    response = requests.get(
        _base() + "/rest/v1/jobs",
        headers=_headers(),
        params={"id": "eq." + job_id, "select": "data", "limit": "1"},
        timeout=20,
    )
    response.raise_for_status()
    rows = response.json()
    return rows[0].get("data") if rows else None


def list_jobs(limit=100):
    if not configured():
        return []
    response = requests.get(
        _base() + "/rest/v1/jobs",
        headers=_headers(),
        params={"select": "id,data,updated_at", "order": "updated_at.desc", "limit": str(limit)},
        timeout=20,
    )
    response.raise_for_status()
    return response.json()


def upload_object(local_path, object_path, content_type="application/octet-stream"):
    if not configured():
        return False
    path = quote(object_path.lstrip("/"), safe="/")
    url = _base() + "/storage/v1/object/" + quote(_bucket(), safe="") + "/" + path
    headers = _headers(content_type)
    headers["x-upsert"] = "true"
    with Path(local_path).open("rb") as source:
        response = requests.post(url, headers=headers, data=source, timeout=(20, 900))
    if not response.ok:
        # Include Supabase's response body in Render logs without exposing keys.
        detail = (response.text or "").strip()[:2000]
        raise requests.HTTPError(
            f"Supabase Storage upload failed ({response.status_code}): {detail}",
            response=response,
        )
    return True


def download_object(object_path, destination):
    if not configured():
        return False
    path = quote(object_path.lstrip("/"), safe="/")
    url = _base() + "/storage/v1/object/" + quote(_bucket(), safe="") + "/" + path
    response = requests.get(url, headers=_headers("application/octet-stream"), stream=True, timeout=(20, 900))
    if response.status_code == 404:
        return False
    response.raise_for_status()
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".download")
    try:
        with temp.open("wb") as out:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    out.write(chunk)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
        response.close()
    return target.is_file()


def create_signed_url(object_path, expires_in=3600):
    if not configured():
        return None
    path = quote(object_path.lstrip("/"), safe="/")
    url = _base() + "/storage/v1/object/sign/" + quote(_bucket(), safe="") + "/" + path
    response = requests.post(
        url,
        headers=_headers(),
        json={"expiresIn": int(expires_in)},
        timeout=20,
    )
    response.raise_for_status()
    signed = response.json().get("signedURL") or response.json().get("signedUrl")
    if not signed:
        return None
    if signed.startswith("http"):
        return signed
    return _base() + "/storage/v1" + signed
