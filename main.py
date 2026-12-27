import os
import uuid
import shutil
from pathlib import Path

from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

BASE_DIR = Path(file).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"

UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

app = FastAPI(
title="TRANSLAT KHMER AI STUDIO PRO",
version="1.0.0"
)

app.add_middleware(
CORSMiddleware,
allow_origins=[""],
allow_credentials=False,
allow_methods=[""],
allow_headers=["*"],
)

app.mount(
"/outputs",
StaticFiles(directory=str(OUTPUT_DIR)),
name="outputs"
)

@app.get("/")
async def home():
return {
"status": "online",
"app": "TRANSLAT KHMER AI STUDIO PRO",
"version": "1.0.0"
}

@app.get("/health")
async def health():
return {"status": "healthy"}
@app.post("/api/upload")
async def upload_video(file: UploadFile = File(...)):
allowed = {".mp4", ".mov", ".mkv", ".webm"}
ext = Path(file.filename or "").suffix.lower()

if ext not in allowed:
    raise HTTPException(
        status_code=400,
        detail="Unsupported video format"
    )

video_id = str(uuid.uuid4())
filename = f"{video_id}{ext}"
filepath = UPLOAD_DIR / filename

try:
    with filepath.open("wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
finally:
    await file.close()

return {
    "success": True,
    "video_id": video_id,
    "filename": filename,
    "message": "Video uploaded successfully"
}

@app.get("/api/video/{filename}")
async def get_video(filename: str):
safe_name = Path(filename).name

if safe_name != filename:
    raise HTTPException(
        status_code=400,
        detail="Invalid filename"
    )

filepath = OUTPUT_DIR / safe_name

if not filepath.is_file():
    raise HTTPException(
        status_code=404,
        detail="Video not found"
    )

return {
    "filename": safe_name,
    "url": f"/outputs/{safe_name}"
}
@app.get("/api/ffmpeg")
async def check_ffmpeg():
return {
"installed": bool(shutil.which("ffmpeg"))
}

@app.get("/api/languages")
async def languages():
return {
"source": ["Chinese", "English"],
"target": ["Khmer"],
"voices": ["Khmer Male", "Khmer Female"]
}

@app.get("/api/status")
async def status():
return {
"backend": "running",
"upload": "ready",
"video_processing": "ready",
"ai_translation": "integration_pending",
"khmer_tts": "integration_pending"
}
