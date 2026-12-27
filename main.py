
import uuid
import shutil
import mimetypes
import os
import requests
from pathlib import Path

from pydantic import BaseModel, Field

from fastapi import (
    FastAPI,
    UploadFile,
    File,
    HTTPException
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

# ==================================
# PROJECT CONFIGURATION
# ==================================

BASE_DIR = Path(__file__).resolve().parent

UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

MAX_FILE_SIZE = 500 * 1024 * 1024  # 500 MB
CHUNK_SIZE = 1024 * 1024  # 1 MB

ALLOWED_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".mkv",
    ".webm"
}

# ==================================
# FASTAPI APPLICATION
# ==================================

app = FastAPI(
    title="TRANSLAT KHMER AI STUDIO PRO",
    description="AI Video Translation and Khmer Voice Dubbing API",
    version="1.0.0"
)

# ==================================
# CORS CONFIGURATION
# ==================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"]
)

# ==================================
# STATIC OUTPUT FILES
# ==================================

app.mount(
    "/outputs",
    StaticFiles(directory=str(OUTPUT_DIR)),
    name="outputs"
)

# ==================================
# HOME ENDPOINT
# ==================================

@app.get("/", include_in_schema=False)
async def home():
    index_file = BASE_DIR / "index.html"
    if index_file.is_file():
        return FileResponse(index_file, media_type="text/html")
    return {
        "success": True,
        "app": "TRANSLAT KHMER AI STUDIO PRO",
        "version": "1.0.0",
        "status": "online",
        "message": "Frontend file is not installed yet",
        "documentation": "/docs"
    }


@app.get("/manifest.json", include_in_schema=False)
async def web_manifest():
    path = BASE_DIR / "manifest.json"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Manifest not found")
    return FileResponse(path, media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
async def service_worker():
    path = BASE_DIR / "sw.js"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Service worker not found")
    return FileResponse(path, media_type="application/javascript")


# ==================================
# HEALTH CHECK
# ==================================

@app.get("/health")
async def health():
    return {
        "success": True,
        "status": "healthy",
        "message": "Backend is running"
    }


# ==================================
# API STATUS
# ==================================

@app.get("/api/status")
async def api_status():
    return {
        "success": True,
        "backend": "running",
        "upload": "ready",
        "video_processing": "basic",
        "ffmpeg": (
            "installed"
            if shutil.which("ffmpeg")
            else "not_installed"
        ),
        "ai_translation": "integration_pending",
        "khmer_tts": "integration_pending"
    }


# ==================================
# SERVER INFORMATION
# ==================================

@app.get("/api/info")
async def api_info():
    return {
        "application": "TRANSLAT KHMER AI STUDIO PRO",
        "version": "1.0.0",
        "max_upload_size_mb": 500,
        "supported_formats": sorted(ALLOWED_EXTENSIONS)
    }

# ==================================
# VIDEO UPLOAD
# ==================================

@app.post("/api/upload")
async def upload_video(file: UploadFile = File(...)):

    original_name = Path(
        file.filename or "video.mp4"
    ).name

    extension = Path(original_name).suffix.lower()

    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Unsupported video format"
        )

    video_id = uuid.uuid4().hex
    filename = f"{video_id}{extension}"
    file_path = UPLOAD_DIR / filename

    total_size = 0

    try:
        with file_path.open("wb") as buffer:

            while True:
                chunk = await file.read(CHUNK_SIZE)

                if not chunk:
                    break

                total_size += len(chunk)

                if total_size > MAX_FILE_SIZE:
                    raise HTTPException(
                        status_code=413,
                        detail="Video exceeds 500 MB limit"
                    )

                buffer.write(chunk)

        if total_size == 0:
            raise HTTPException(
                status_code=400,
                detail="Empty video file"
            )

    except Exception:
        if file_path.exists():
            file_path.unlink()
        raise

    finally:
        await file.close()

    return {
        "success": True,
        "message": "Video uploaded successfully",
        "video_id": video_id,
        "filename": filename,
        "size_bytes": total_size,
        "video_url": f"/api/video/{filename}"
    }


# ==================================
# VIEW UPLOADED VIDEO
# ==================================

@app.get("/api/video/{filename}")
async def get_video(filename: str):

    safe_name = Path(filename).name

    if safe_name != filename:
        raise HTTPException(
            status_code=400,
            detail="Invalid filename"
        )

    file_path = UPLOAD_DIR / safe_name

    if not file_path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Video not found"
        )

    media_type = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
    return FileResponse(
        path=str(file_path),
        media_type=media_type,
        content_disposition_type="inline"
    )


# ==================================
# LIST UPLOADED VIDEOS
# ==================================

@app.get("/api/videos")
async def list_videos():

    videos = []

    for item in UPLOAD_DIR.iterdir():

        if item.is_file():
            videos.append({
                "filename": item.name,
                "size_bytes": item.stat().st_size,
                "url": f"/api/video/{item.name}"
            })

    return {
        "success": True,
        "total": len(videos),
        "videos": videos
    }

# ==================================
# FFMPEG CHECK
# ==================================

@app.get("/api/ffmpeg")
async def check_ffmpeg():

    ffmpeg_path = shutil.which("ffmpeg")

    return {
        "success": True,
        "installed": ffmpeg_path is not None,
        "path": ffmpeg_path
    }


# ==================================
# SUPPORTED LANGUAGES
# ==================================

@app.get("/api/languages")
async def get_languages():

    return {
        "success": True,
        "source_languages": [
            "Chinese",
            "English",
            "Thai",
            "Vietnamese",
            "Japanese",
            "Korean",
            "French",
            "Spanish"
        ],
        "target_languages": [
            "Khmer"
        ],
        "voices": [
            "Khmer Male",
            "Khmer Female"
        ]
    }


# ==================================
# OUTPUT VIDEO LIST
# ==================================

@app.get("/api/outputs")
async def list_outputs():

    files = []

    for item in OUTPUT_DIR.iterdir():

        if item.is_file():
            files.append({
                "filename": item.name,
                "url": f"/outputs/{item.name}",
                "size_bytes": item.stat().st_size
            })

    return {
        "success": True,
        "total": len(files),
        "outputs": files
    }


# ==================================
# ROOT STATUS
# ==================================

@app.get("/api")
async def api_root():

    return {
        "success": True,
        "message": "TRANSLAT KHMER AI STUDIO PRO API",
        "documentation": "/docs",
        "health": "/health",
        "status": "/api/status"
    }


# ==================================
# GEMINI TEXT TRANSLATION
# ==================================

class TranslationRequest(BaseModel):
    text: str = Field(min_length=1, max_length=20000)
    source_language: str = "auto"
    target_language: str = "Khmer"


def get_gemini_keys():
    names = ["GEMINI_API_KEY"] + [f"GEMINI_API_KEY_{i}" for i in range(1, 7)]
    return [os.getenv(name, "").strip() for name in names if os.getenv(name, "").strip()]


@app.get("/api/ai/status")
async def ai_status():
    keys = get_gemini_keys()
    return {
        "provider": "Google Gemini",
        "configured": bool(keys),
        "available_key_slots": len(keys),
        "model": os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
        "translation": "ready" if keys else "missing_environment_keys"
    }


@app.post("/api/translate")
async def translate_text(payload: TranslationRequest):
    keys = get_gemini_keys()
    if not keys:
        raise HTTPException(
            status_code=503,
            detail="Gemini API keys are not configured on the server. Add GEMINI_API_KEY in Render Environment."
        )

    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    prompt = (
        "You are a professional audiovisual translator. Translate the supplied spoken dialogue "
        f"from {payload.source_language} into natural, concise, conversational {payload.target_language}. "
        "Preserve meaning, names, numbers, tone, and speaker intent. Do not add explanations, "
        "labels, quotation marks, or commentary. Return only the translated text.\n\n"
        f"TEXT:\n{payload.text}"
    )

    last_error = "Gemini request failed"
    for api_key in keys:
        try:
            response = requests.post(
                endpoint,
                params={"key": api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.2}
                },
                timeout=45
            )
            if response.status_code in (401, 403, 429, 500, 502, 503, 504):
                last_error = f"Gemini returned HTTP {response.status_code}"
                continue
            if not response.ok:
                raise HTTPException(
                    status_code=502,
                    detail=f"Gemini request error: HTTP {response.status_code}"
                )
            data = response.json()
            candidates = data.get("candidates", [])
            translated = "".join(
                part.get("text", "")
                for part in candidates[0].get("content", {}).get("parts", [])
                if part.get("text")
            ).strip() if candidates else ""
            if not translated:
                raise HTTPException(status_code=502, detail="Gemini returned an empty translation")
            return {
                "success": True,
                "provider": "Google Gemini",
                "model": model,
                "source_language": payload.source_language,
                "target_language": payload.target_language,
                "translated_text": translated
            }
        except requests.RequestException:
            last_error = "Could not connect to Gemini API"
            continue

    raise HTTPException(
        status_code=502,
        detail=f"All configured Gemini keys failed. Last result: {last_error}"
    )
