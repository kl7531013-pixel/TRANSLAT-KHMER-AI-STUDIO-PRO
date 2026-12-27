
import os
import uuid
import shutil
from pathlib import Path

from fastapi import (
    FastAPI,
    UploadFile,
    File,
    HTTPException
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

BASE_DIR = Path(__file__).resolve().parent

UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"

UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

app = FastAPI(
    title="TRANSLAT-KHMER-AI-STUDIO-PRO",
    description="AI Video Translation Backend API",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"]
)

app.mount(
    "/outputs",
    StaticFiles(directory=str(OUTPUT_DIR)),
    name="outputs"
)

ALLOWED_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".avi",
    ".mkv",
    ".webm"
}

@app.get("/")
async def home():
    return {
        "success": True,
        "app": "TRANSLAT-KHMER-AI-STUDIO-PRO",
        "message": "Welcome to Khmer AI Studio",
        "version": "1.0.0",
        "status": "running",
        "docs": "/docs",
        "health": "/health"
    }


@app.get("/health")
async def health():
    return {
        "success": True,
        "status": "healthy",
        "message": "Backend is running"
    }


@app.get("/api/status")
async def api_status():
    return {
        "success": True,
        "app": "TRANSLAT-KHMER-AI-STUDIO-PRO",
        "backend": "online",
        "upload": "ready",
        "translation": "integration_pending",
        "text_to_speech": "integration_pending"
    }

@app.post("/api/upload")
def upload_video(file: UploadFile = File(...)):
    original_name = file.filename or "video.mp4"
    extension = Path(original_name).suffix.lower()

    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Unsupported video format"
        )

    new_filename = f"{uuid.uuid4().hex}{extension}"
    file_path = UPLOAD_DIR / new_filename

    try:
        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)

    except Exception as error:
        if file_path.exists():
            file_path.unlink()

        raise HTTPException(
            status_code=500,
            detail=f"Upload failed: {str(error)}"
        )

    finally:
        file.file.close()

    return {
        "success": True,
        "message": "Video uploaded successfully",
        "filename": new_filename,
        "original_filename": original_name,
        "video_url": f"/api/video/{new_filename}"
    }


@app.get("/api/video/{filename}")
def get_video(filename: str):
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

    return FileResponse(
        path=str(file_path),
        filename=safe_name
    )

@app.get("/api/ffmpeg")
async def check_ffmpeg():
    ffmpeg_path = shutil.which("ffmpeg")

    return {
        "success": True,
        "installed": ffmpeg_path is not None,
        "path": ffmpeg_path,
        "message": (
            "FFmpeg is available"
            if ffmpeg_path
            else "FFmpeg is not installed"
        )
    }


@app.get("/api/languages")
async def get_languages():
    return {
        "success": True,
        "languages": [
            {
                "code": "km",
                "name": "Khmer",
                "native_name": "ភាសាខ្មែរ"
            },
            {
                "code": "en",
                "name": "English",
                "native_name": "English"
            },
            {
                "code": "th",
                "name": "Thai",
                "native_name": "ภาษาไทย"
            },
            {
                "code": "vi",
                "name": "Vietnamese",
                "native_name": "Tiếng Việt"
            },
            {
                "code": "zh",
                "name": "Chinese",
                "native_name": "中文"
            },
            {
                "code": "ja",
                "name": "Japanese",
                "native_name": "日本語"
            },
            {
                "code": "ko",
                "name": "Korean",
                "native_name": "한국어"
            },
            {
                "code": "fr",
                "name": "French",
                "native_name": "Français"
            },
            {
                "code": "es",
                "name": "Spanish",
                "native_name": "Español"
            }
        ]
    }
