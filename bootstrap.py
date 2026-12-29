"""Cloud persistence and conservative recovery for Render deployments.

Supabase is optional. When configured, uploads, outputs and job records are
mirrored to Supabase. Queued jobs may be resumed after a restart. Jobs that
were actively processing are marked failed instead of being replayed
automatically, avoiding an OOM/restart loop on small instances.
"""
import logging
import threading
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

import main
import external_storage as cloud

log = logging.getLogger("cloud-storage")


class CloudMediaMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if cloud.configured():
            path = request.url.path
            object_name = None
            object_prefix = None

            if path.startswith("/api/video/"):
                object_name = Path(path.rsplit("/", 1)[-1]).name
                object_prefix = "uploads/"
                local_path = main.UPLOAD_DIR / object_name
            elif path.startswith("/outputs/"):
                object_name = Path(path.rsplit("/", 1)[-1]).name
                object_prefix = "outputs/"
                local_path = main.OUTPUT_DIR / object_name
            elif path.startswith("/api/jobs/") and path.endswith("/retry"):
                job_id = path.split("/")[-2]
                try:
                    saved = cloud.load_job(job_id) or {}
                    payload = saved.get("payload") or {}
                    object_name = Path(str(payload.get("filename", ""))).name
                    object_prefix = "uploads/"
                    local_path = main.UPLOAD_DIR / object_name
                except Exception:
                    log.exception("Could not inspect retry job %s", job_id)
                    object_name = None
                    local_path = None
            else:
                local_path = None

            if object_name and object_prefix and object_name == Path(object_name).name:
                if not local_path.is_file():
                    try:
                        cloud.download_object(object_prefix + object_name, local_path)
                    except Exception:
                        log.exception("Could not restore cloud media %s", object_name)

        return await call_next(request)


main.app.add_middleware(CloudMediaMiddleware)


@main.app.get("/api/storage/status")
async def storage_status():
    if not cloud.configured():
        return {
            "configured": False,
            "provider": "Supabase",
            "status": "missing_credentials",
            "message": "Set SUPABASE_URL and SUPABASE_SECRET_KEY (or SUPABASE_SERVICE_ROLE_KEY) in Render.",
        }
    try:
        cloud.list_jobs(limit=1)
        return {
            "configured": True,
            "provider": "Supabase",
            "status": "connected",
            "bucket": cloud._bucket(),
        }
    except Exception as exc:
        log.exception("Supabase health check failed")
        return {
            "configured": True,
            "provider": "Supabase",
            "status": "error",
            "message": str(exc)[:300],
        }


# Replace the local-only startup handler with one recovery path that works
# both with Supabase and with temporary local storage.
try:
    main.app.router.on_startup.remove(main.resume_interrupted_jobs)
except (ValueError, AttributeError):
    pass


@main.app.on_event("startup")
async def restore_interrupted_jobs():
    if cloud.configured():
        try:
            rows = cloud.list_jobs(limit=100)
            for row in rows:
                job_id = row.get("id")
                data = row.get("data") or {}
                if job_id and isinstance(data, dict):
                    main._local_save_job(job_id, data) if hasattr(main, "_local_save_job") else main._save_job(job_id, data)
        except Exception:
            log.exception("Could not load jobs from Supabase; trying local recovery")

    recovered = 0
    failed = 0
    for state_file in sorted(main.JOB_DIR.glob("*.json")):
        try:
            job_id = state_file.stem
            data = main._load_job(job_id) or {}
            status = data.get("status")

            # A processing job was interrupted mid-FFmpeg/Gemini operation.
            # Replaying it automatically can repeatedly exceed Render Free's
            # 512 MB limit and cause the instance to restart in a loop. Keep
            # the job in history and let the user explicitly press Retry.
            if status == "processing":
                main._save_job(job_id, {
                    **data,
                    "status": "failed",
                    "progress": 0,
                    "message": (
                        "Server បាន Restart ខណៈកំពុងដំណើរការ។ "
                        "ការងារមិនត្រូវបានដំណើរការឡើងវិញស្វ័យប្រវត្តិទេ "
                        "ដើម្បីការពារ RAM លើសកម្រិត។ សូមចុច Retry ដោយដៃ។"
                    ),
                })
                failed += 1
                continue

            # Only jobs that had not started processing are safe to resume.
            if status != "queued":
                continue
            payload_data = data.get("payload")
            if not isinstance(payload_data, dict):
                continue
            filename = Path(str(payload_data.get("filename", ""))).name
            if not filename:
                main._save_job(job_id, {
                    **data, "status": "failed", "progress": 0,
                    "message": "ព័ត៌មានវីដេអូមិនត្រឹមត្រូវក្រោយ Server Restart។ សូម Upload វីដេអូម្ដងទៀត។",
                })
                failed += 1
                continue
            source_path = main.UPLOAD_DIR / filename
            if not source_path.is_file() and cloud.configured():
                cloud.download_object("uploads/" + filename, source_path)
            if not source_path.is_file():
                main._save_job(job_id, {
                    **data,
                    "status": "failed",
                    "progress": 0,
                    "message": "រកមិនឃើញវីដេអូដើមក្រោយ Server Restart។ សូម Upload វីដេអូម្ដងទៀត។",
                })
                failed += 1
                continue
            payload = main.ProcessRequest(**payload_data)
            main.enqueue_job(job_id, payload)
            recovered += 1
        except Exception:
            log.exception("Could not recover interrupted job file %s", state_file.name)

    log.info(
        "Startup recovery finished: %s queued jobs resumed, %s interrupted jobs marked failed",
        recovered, failed,
    )


app = main.app
