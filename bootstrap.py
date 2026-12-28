"""Cloud persistence bootstrap for the Render Free deployment.

The app processes media in the local temporary directory, but mirrors uploads,
outputs and job state to a private Supabase bucket/database.
"""
import json
import logging
from pathlib import Path

from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

import main
import external_storage as cloud

log = logging.getLogger("cloud-storage")

# Mirror every job state transition to Supabase. Local JSON remains a cache only.
_local_save_job = main._save_job
_local_load_job = main._load_job


def _save_job(job_id, data):
    _local_save_job(job_id, data)
    if cloud.configured():
        try:
            cloud.save_job(job_id, data)
        except Exception:
            log.exception("Could not mirror job %s to Supabase", job_id)


def _load_job(job_id):
    if cloud.configured():
        try:
            remote = cloud.load_job(job_id)
            if remote:
                _local_save_job(job_id, remote)
                return dict(remote)
        except Exception:
            log.exception("Could not read job %s from Supabase", job_id)
    return _local_load_job(job_id)


main.__dict__["_save_job"] = _save_job
main.__dict__["_load_job"] = _load_job

# Persist final MP4 before the job is marked completed.
_local_process_video = main.process_video


def _process_video(payload, progress_callback=None):
    result = _local_process_video(payload, progress_callback=progress_callback)
    if cloud.configured() and result.get("filename"):
        output_path = main.OUTPUT_DIR / Path(result["filename"]).name
        cloud.upload_object(output_path, "outputs/" + output_path.name, "video/mp4")
        result["storage"] = "cloud"
    return result


main.__dict__["process_video"] = _process_video


class CloudMediaMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        path = request.url.path

        # Retry may be requested before the original upload has been restored.
        if cloud.configured() and path.startswith("/api/jobs/") and path.endswith("/retry"):
            job_id = path.split("/")[-2]
            try:
                saved = cloud.load_job(job_id) or {}
                payload = saved.get("payload") or {}
                filename = Path(str(payload.get("filename", ""))).name
                if filename and not (main.UPLOAD_DIR / filename).is_file():
                    cloud.download_object("uploads/" + filename, main.UPLOAD_DIR / filename)
            except Exception:
                log.exception("Could not restore source video for retry job %s", job_id)

        # Restore media from the private bucket after an instance restart.
        if cloud.configured() and path.startswith("/api/video/"):
            filename = Path(path.rsplit("/", 1)[-1]).name
            if filename and (main.UPLOAD_DIR / filename).is_file() is False:
                try:
                    cloud.download_object("uploads/" + filename, main.UPLOAD_DIR / filename)
                except Exception:
                    log.exception("Could not restore uploaded video %s", filename)

        if cloud.configured() and path.startswith("/outputs/"):
            filename = Path(path.rsplit("/", 1)[-1]).name
            if filename and (main.OUTPUT_DIR / filename).is_file() is False:
                try:
                    cloud.download_object("outputs/" + filename, main.OUTPUT_DIR / filename)
                except Exception:
                    log.exception("Could not restore output video %s", filename)

        response = await call_next(request)

        # Upload endpoint returns a small JSON object containing the generated filename.
        if cloud.configured() and path == "/api/upload" and response.status_code == 200:
            body = b""
            async for chunk in response.body_iterator:
                body += chunk
            try:
                data = json.loads(body.decode("utf-8"))
                filename = Path(data.get("filename", "")).name
                local_path = main.UPLOAD_DIR / filename
                if filename and local_path.is_file():
                    cloud.upload_object(local_path, "uploads/" + filename)
                    data["storage"] = "cloud"
                return JSONResponse(data, status_code=response.status_code, headers={
                    k: v for k, v in response.headers.items()
                    if k.lower() not in ("content-length", "content-type")
                })
            except Exception as exc:
                log.exception("Could not persist uploaded video in Supabase")
                return JSONResponse(
                    {"success": False, "error": "Cloud Storage upload failed",
                     "detail": str(exc)[:300]},
                    status_code=502,
                )
        return response


main.app.add_middleware(CloudMediaMiddleware)


@main.app.get("/api/storage/status")
async def storage_status():
    if not cloud.configured():
        return {"configured": False, "provider": "Supabase", "status": "missing_credentials"}
    try:
        cloud.list_jobs(limit=1)
        return {"configured": True, "provider": "Supabase", "status": "connected",
                "bucket": cloud._bucket()}
    except Exception as exc:
        log.exception("Supabase health check failed")
        return {"configured": True, "provider": "Supabase", "status": "error",
                "message": str(exc)[:300]}


# Remove local-only recovery; the cloud recovery hook below resumes each job once.
try:
    main.app.router.on_startup.remove(main.resume_interrupted_jobs)
except (ValueError, AttributeError):
    pass


@main.app.on_event("startup")
async def restore_cloud_jobs():
    if not cloud.configured():
        log.warning("Supabase is not configured; media/job persistence is local and temporary.")
        return
    try:
        rows = cloud.list_jobs(limit=100)
        for row in rows:
            job_id = row.get("id")
            data = row.get("data") or {}
            if not job_id or not isinstance(data, dict):
                continue
            _local_save_job(job_id, data)
            if data.get("status") not in ("queued", "processing"):
                continue
            payload_data = data.get("payload")
            if not isinstance(payload_data, dict):
                continue
            filename = Path(str(payload_data.get("filename", ""))).name
            if not filename:
                continue
            source_path = main.UPLOAD_DIR / filename
            if not source_path.is_file():
                cloud.download_object("uploads/" + filename, source_path)
            if source_path.is_file():
                from main import ProcessRequest
                payload = ProcessRequest(**payload_data)
                import threading
                threading.Thread(target=main._run_job, args=(job_id, payload), daemon=True).start()
            else:
                _save_job(job_id, {
                    **data, "status": "failed", "progress": 0,
                    "message": "រកមិនឃើញវីដេអូដើមក្នុង Cloud Storage។ សូម Upload ម្ដងទៀត",
                })
    except Exception:
        log.exception("Could not restore jobs from Supabase")


app = main.app
