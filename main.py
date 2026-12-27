import threading
import asyncio
import json
import mimetypes
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import requests
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
MAX_FILE_SIZE = int(os.getenv("MAX_UPLOAD_MB", "500")) * 1024 * 1024
CHUNK_SIZE = 1024 * 1024
ALLOWED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm"}

app = FastAPI(title="TRANSLAT KHMER AI STUDIO PRO", version="2.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=False,
                   allow_methods=["*"], allow_headers=["*"])
app.mount("/outputs", StaticFiles(directory=str(OUTPUT_DIR)), name="outputs")

@app.get("/", include_in_schema=False)
async def home():
    p = BASE_DIR / "index.html"
    return FileResponse(p, media_type="text/html") if p.is_file() else {"app": "TRANSLAT KHMER AI STUDIO PRO", "status": "online"}

@app.get("/health")
async def health():
    return {"success": True, "status": "healthy"}

def gemini_keys():
    names = ["GEMINI_API_KEY"] + [f"GEMINI_API_KEY_{i}" for i in range(1, 7)]
    return [os.getenv(n, "").strip() for n in names if os.getenv(n, "").strip()]

def gemini_translate(text, source="auto"):
    keys = gemini_keys()
    if not keys:
        raise RuntimeError("មិនទាន់កំណត់ GEMINI_API_KEY នៅ Render Environment ទេ")

    # Gemini 2.5 Flash is no longer a safe default for new projects.
    # Try the configured model first, then the current cost-efficient model.
    configured_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    # Prefer the current low-cost/free-tier model even if Render still has an old model set.
    models = list(dict.fromkeys(["gemini-3.5-flash-lite", configured_model]))
    prompt = ("Translate this spoken dialogue into natural conversational Khmer. Preserve meaning, "
              "names and tone. Return only Khmer translation, no explanation.\n"
              f"Source language: {source}\nText: {text}")
    last = "Gemini request failed"

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for key in keys:
            try:
                r = requests.post(url, headers={"x-goog-api-key": key},
                    json={"contents": [{"parts": [{"text": prompt}]}],
                          "generationConfig": {"temperature": 0.2}}, timeout=60)
                if r.status_code == 404:
                    # A model may be listed but unavailable to this API key/project.
                    last = f"model {model} is unavailable (HTTP 404)"
                    break
                if r.status_code in (401, 403, 429, 500, 502, 503, 504):
                    last = f"Gemini HTTP {r.status_code}"
                    continue
                r.raise_for_status()
                candidates = r.json().get("candidates", [])
                answer = "".join(p.get("text", "") for p in candidates[0].get("content", {}).get("parts", [])) if candidates else ""
                if answer.strip():
                    return answer.strip()
                last = "Gemini returned empty text"
            except requests.RequestException as e:
                last = str(e)

    raise RuntimeError("Gemini keys/models failed: " + last)

def gemini_translate_many(texts, source="auto"):
    """Translate several short speech segments concurrently while preserving order."""
    from concurrent.futures import ThreadPoolExecutor
    if len(texts) <= 1:
        return [gemini_translate(t, source) for t in texts]
    workers = min(3, len(texts))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda item: gemini_translate(item, source), texts))

@app.get("/api/status")
async def api_status():
    keys = gemini_keys()
    return {"success": True, "backend": "running", "upload": "ready",
            "ffmpeg": "installed" if shutil.which("ffmpeg") else "not_installed",
            "ai_translation": "ready" if keys else "missing_api_key",
            "whisper": "available" if _whisper_available() else "not_loaded",
            "khmer_tts": "edge_tts"}

def _whisper_available():
    try:
        import faster_whisper
        return True
    except Exception:
        return False

@app.get("/api/ai/status")
async def ai_status():
    return {"provider": "Google Gemini", "configured": bool(gemini_keys()),
            "available_key_slots": len(gemini_keys()),
            "model": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()}

@app.get("/api/ffmpeg")
async def ffmpeg_status():
    return {"success": True, "installed": bool(shutil.which("ffmpeg")), "path": shutil.which("ffmpeg")}

@app.post("/api/upload")
async def upload_video(file: UploadFile = File(...)):
    name = Path(file.filename or "video.mp4").name
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, "Unsupported video format")
    video_id = uuid.uuid4().hex
    dest = UPLOAD_DIR / f"{video_id}{ext}"
    total = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_FILE_SIZE:
                    raise HTTPException(413, f"Video exceeds {MAX_FILE_SIZE // 1048576} MB")
                out.write(chunk)
        if total == 0:
            raise HTTPException(400, "Empty video file")
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    finally:
        await file.close()
    return {"success": True, "video_id": video_id, "filename": dest.name,
            "size_bytes": total, "video_url": f"/api/video/{dest.name}"}

@app.get("/api/video/{filename}")
async def get_video(filename: str):
    safe = Path(filename).name
    p = UPLOAD_DIR / safe
    if safe != filename or not p.is_file():
        raise HTTPException(404, "Video not found")
    return FileResponse(p, media_type=mimetypes.guess_type(safe)[0] or "application/octet-stream")

@app.get("/api/videos")
async def videos():
    items = [{"filename": p.name, "size_bytes": p.stat().st_size, "url": f"/api/video/{p.name}"}
             for p in UPLOAD_DIR.iterdir() if p.is_file()]
    return {"success": True, "total": len(items), "videos": items}

@app.get("/api/outputs")
async def outputs():
    items = [{"filename": p.name, "url": f"/outputs/{p.name}", "size_bytes": p.stat().st_size}
             for p in OUTPUT_DIR.iterdir() if p.is_file()]
    return {"success": True, "total": len(items), "outputs": items}

class TranslationRequest(BaseModel):
    text: str = Field(min_length=1, max_length=20000)
    source_language: str = "auto"
    target_language: str = "Khmer"

@app.post("/api/translate")
async def translate_text(payload: TranslationRequest):
    try:
        translated = gemini_translate(payload.text, payload.source_language)
        return {"success": True, "provider": "Google Gemini", "translated_text": translated}
    except RuntimeError as e:
        raise HTTPException(502, str(e))

class ProcessRequest(BaseModel):
    filename: str
    source_language: str = "auto"
    voice: str = "female"
    segment_minutes: int = Field(default=5, ge=1, le=20)
    title: str = ""
    ticker: str = ""
    blur_x: float | None = None
    blur_y: float | None = None
    blur_w: float | None = None
    blur_h: float | None = None

def run_cmd(args):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode:
        raise RuntimeError((p.stderr or "Processing command failed")[-2500:])
    return p.stdout

def srt_time(seconds):
    ms = max(0, int(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"

def process_video(payload: ProcessRequest):
    if not shutil.which("ffmpeg"):
        raise RuntimeError("FFmpeg មិនទាន់ដំឡើងនៅ Server")
    source = Path(payload.filename).name
    src = UPLOAD_DIR / source
    if source != payload.filename or not src.is_file():
        raise RuntimeError("រកមិនឃើញវីដេអូដើម")
    if not gemini_keys():
        raise RuntimeError("សូមកំណត់ GEMINI_API_KEY នៅ Render Environment")
    try:
        from faster_whisper import WhisperModel
    except Exception as e:
        raise RuntimeError("Whisper មិនអាចដំណើរការបាន៖ " + str(e))
    try:
        import edge_tts
    except Exception as e:
        raise RuntimeError("edge-tts មិនអាចដំណើរការបាន៖ " + str(e))

    global _WHISPER_MODEL
    model_size = os.getenv("WHISPER_MODEL", "tiny")
    compute = os.getenv("WHISPER_COMPUTE_TYPE", "int8")
    if _WHISPER_MODEL is None:
        with _WHISPER_LOCK:
            if _WHISPER_MODEL is None:
                _WHISPER_MODEL = WhisperModel(model_size, device="cpu", compute_type=compute,
                                              download_root=str(BASE_DIR / "models"))
    model = _WHISPER_MODEL
    with tempfile.TemporaryDirectory(dir=str(BASE_DIR)) as td:
        work = Path(td)
        wav = work / "source.wav"
        run_cmd(["ffmpeg", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000",
                 "-c:a", "pcm_s16le", str(wav)])
        segments, info = model.transcribe(str(wav), vad_filter=True, beam_size=1)
        segments = list(segments)
        if not segments:
            raise RuntimeError("មិនបានរកឃើញសំឡេងនិយាយក្នុងវីដេអូ")
        srt = work / "khmer.srt"
        voice_name = ("km-KH-PisethNeural" if payload.voice == "male" else "km-KH-SreymomNeural")
        valid_segments = [seg for seg in segments if seg.text.strip()]
        source_texts = [seg.text.strip() for seg in valid_segments]
        language = payload.source_language if payload.source_language != "auto" else (info.language or "auto")

        # Run a small number of translation requests in parallel; keep original segment order.
        translated_texts = gemini_translate_many(source_texts, language)
        audio_inputs = []
        audio_tasks = []
        with srt.open("w", encoding="utf-8") as sf:
            for i, (seg, translated) in enumerate(zip(valid_segments, translated_texts)):
                sf.write(f"{i+1}\n{srt_time(seg.start)} --> {srt_time(seg.end)}\n{translated}\n\n")
                mp3 = work / f"voice_{i:05}.mp3"
                audio_inputs.append((float(seg.start), mp3))
                audio_tasks.append((translated, mp3))

        async def make_tts_batch():
            # Discover voices at runtime: Edge-TTS voice availability can change.
            try:
                available = await edge_tts.list_voices()
            except Exception as exc:
                raise RuntimeError("មិនអាចភ្ជាប់ Edge-TTS ដើម្បីពិនិត្យសំឡេងបាន៖ " + str(exc))

            khmer_voices = [
                v for v in available
                if str(v.get("Locale", "")).lower() == "km-kh"
                and "Neural" in str(v.get("Name", ""))
            ]
            preferred = [voice_name]
            if payload.voice == "male":
                preferred += [v["Name"] for v in khmer_voices if v.get("Gender") == "Male"]
            else:
                preferred += [v["Name"] for v in khmer_voices if v.get("Gender") == "Female"]
            preferred += [v["Name"] for v in khmer_voices]
            # Preserve order and remove duplicate voice names.
            candidates = list(dict.fromkeys(preferred))
            if not khmer_voices:
                raise RuntimeError(
                    "Edge-TTS មិនបានផ្ដល់សំឡេង Khmer (km-KH) នៅពេលនេះទេ។ "
                    "សូមសាកល្បងម្ដងទៀតពេលសេវាសំឡេងដំណើរការ។"
                )

            semaphore = asyncio.Semaphore(1)
            used_voices = []
            async def one(text, path):
                clean = " ".join(str(text).replace("\\x00", " ").replace("\x00", " ").split()).strip()
                if not clean:
                    raise RuntimeError("អត្ថបទខ្មែរទទេ មិនអាចបង្កើតសំឡេងបាន")
                last_error = None
                async with semaphore:
                    for voice in candidates:
                        for attempt in range(2):
                            try:
                                path.unlink(missing_ok=True)
                                await edge_tts.Communicate(
                                    clean, voice, rate="+0%", volume="+0%"
                                ).save(str(path))
                                if path.is_file() and path.stat().st_size > 1024:
                                    used_voices.append(voice)
                                    return voice
                                last_error = "Edge-TTS បានបញ្ចប់ ប៉ុន្តែគ្មានទិន្នន័យសំឡេង"
                            except Exception as exc:
                                last_error = str(exc)
                            await asyncio.sleep(0.8 * (attempt + 1))
                # Free fallback: Google Translate TTS supports Khmer even when
                # Microsoft Edge neural voices return an empty audio stream.
                try:
                    from gtts import gTTS
                    path.unlink(missing_ok=True)
                    await asyncio.to_thread(gTTS(text=clean, lang="km", slow=False).save, str(path))
                    if path.is_file() and path.stat().st_size > 512:
                        used_voices.append("Google Translate TTS (km)")
                        return "Google Translate TTS (km)"
                except Exception as fallback_exc:
                    last_error = f"Edge-TTS: {last_error}; Google TTS: {fallback_exc}"
                raise RuntimeError(
                    "បង្កើតសំឡេងខ្មែរមិនបាន។ Edge-TTS និង Google TTS សុទ្ធតែបរាជ័យ។ "
                    + str(last_error)
                )

            # Sequential requests reduce throttling and empty-audio failures.
            for text, path in audio_tasks:
                await one(text, path)
            return used_voices

        used_voices = asyncio.run(make_tts_batch())
        if not audio_inputs:
            raise RuntimeError("មិនមានសំឡេងខ្មែរដែលអាចបង្កើតបាន")
        mix = work / "khmer_audio.m4a"
        cmd = ["ffmpeg", "-y"]
        for _, mp3 in audio_inputs:
            cmd += ["-i", str(mp3)]
        filters = []
        labels = []
        for i, (start, _) in enumerate(audio_inputs):
            delay = max(0, int(start * 1000))
            filters.append(f"[{i}:a]adelay={delay}|{delay},volume=1.0[a{i}]")
            labels.append(f"[a{i}]")
        filters.append("".join(labels) + f"amix=inputs={len(labels)}:duration=longest:dropout_transition=0,alimiter=limit=0.95[mix]")
        cmd += ["-filter_complex", ";".join(filters), "-map", "[mix]", "-c:a", "aac", "-b:a", "128k", str(mix)]
        run_cmd(cmd)
        output_name = f"khmer_{uuid.uuid4().hex}.mp4"
        output = OUTPUT_DIR / output_name
        vf = []
        if srt.is_file():
            srt_escaped = str(srt).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
            vf.append(f"subtitles='{srt_escaped}':charenc=UTF-8:force_style='FontName=Noto Sans Khmer,FontSize=22,Outline=2,Shadow=1,Alignment=2,MarginV=55'")
        if payload.title.strip():
            title = payload.title.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace("%", "\\%")
            vf.append(f"drawtext=text='{title}':fontfile=/usr/share/fonts/truetype/noto/NotoSansKhmer-Regular.ttf:fontcolor=white:fontsize=30:borderw=3:x=(w-text_w)/2:y=h*0.05")
        if payload.ticker.strip():
            ticker = payload.ticker.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace("%", "\\%")
            vf.append(f"drawtext=text='{ticker}':fontfile=/usr/share/fonts/truetype/noto/NotoSansKhmer-Regular.ttf:fontcolor=white:fontsize=22:borderw=2:x=w-mod(t*100\,w+text_w):y=h*0.90")
        filters_video = ",".join(["scale=1080:1920:force_original_aspect_ratio=increase", "crop=1080:1920"] + vf)
        run_cmd(["ffmpeg", "-y", "-i", str(src), "-i", str(mix), "-vf", filters_video,
                 "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-preset", "ultrafast",
                 "-crf", "25", "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(output)])
        return {"success": True, "filename": output_name, "url": f"/outputs/{output_name}",
                "segments": len(audio_inputs), "detected_language": info.language,
                "voice": (used_voices[0] if used_voices else voice_name),
                "message": "វីដេអូបកប្រែរួចរាល់"}

# Reuse the speech model between jobs to avoid repeated model loading.
_WHISPER_MODEL = None
_WHISPER_LOCK = threading.Lock()

# Long-running work is kept in a lightweight in-process job registry.
# For production scale, move this registry to Redis/Celery and use a persistent worker.
JOBS = {}

def _run_job(job_id, payload):
    JOBS[job_id] = {"status": "processing", "progress": 5, "message": "ចាប់ផ្ដើមដំណើរការ"}
    try:
        result = process_video(payload)
        JOBS[job_id] = {"status": "completed", "progress": 100, "message": "រួចរាល់", "result": result}
    except Exception as exc:
        JOBS[job_id] = {"status": "failed", "progress": 0, "message": str(exc)}

@app.post("/api/process")
def process_endpoint(payload: ProcessRequest):
    job_id = uuid.uuid4().hex
    JOBS[job_id] = {"status": "queued", "progress": 0, "message": "បានដាក់ក្នុងជួរ"}
    thread = threading.Thread(target=_run_job, args=(job_id, payload), daemon=True)
    thread.start()
    return {"success": True, "job_id": job_id, "status": "queued"}

@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "រកមិនឃើញ Job ឬ Server បាន Restart")
    return {"success": True, "job_id": job_id, **job}

@app.get("/manifest.json", include_in_schema=False)
async def manifest():
    p = BASE_DIR / "manifest.json"
    if not p.is_file():
        raise HTTPException(404, "Manifest not found")
    return FileResponse(p, media_type="application/manifest+json")

@app.get("/sw.js", include_in_schema=False)
async def service_worker():
    p = BASE_DIR / "sw.js"
    if not p.is_file():
        raise HTTPException(404, "Service worker not found")
    return FileResponse(p, media_type="application/javascript")
