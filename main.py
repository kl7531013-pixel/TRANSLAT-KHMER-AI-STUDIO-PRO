import threading
import time
import asyncio
import base64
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

import external_storage

BASE_DIR = Path(__file__).resolve().parent
# Render persistent disk is mounted at /var/data. Locally, use ./data.
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data"))).resolve()
UPLOAD_DIR = DATA_DIR / "uploads"
OUTPUT_DIR = DATA_DIR / "outputs"
JOB_DIR = DATA_DIR / "jobs"
for folder in (DATA_DIR, UPLOAD_DIR, OUTPUT_DIR, JOB_DIR):
    folder.mkdir(parents=True, exist_ok=True)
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

def gemini_translate_many(texts, source="auto", visual_context=""):
    """Translate indexed batches concurrently while preserving original order and scene context."""
    from concurrent.futures import ThreadPoolExecutor
    if not texts:
        return []
    keys = gemini_keys()
    if not keys:
        raise RuntimeError("មិនទាន់កំណត់ GEMINI_API_KEY នៅ Render Environment ទេ")
    batch_size = 15
    batches = [texts[i:i + batch_size] for i in range(0, len(texts), batch_size)]
    models = list(dict.fromkeys([os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip(),
                                 "gemini-3.5-flash-lite"]))
    def translate_batch(item):
        batch_index, batch = item
        numbered = [{"id": i, "text": str(value)} for i, value in enumerate(batch)]
        prompt = (
            "Translate every dialogue item into natural conversational Khmer. "
            "Preserve meaning, names, tone and order. Do not merge or omit items. "
            'Return ONLY valid JSON: {"translations":[{"id":0,"text":"Khmer translation"}]}. '
            "Use every input id exactly once. Source language: " + source +
            "\\nVIDEO SCENE / CHARACTER CONTEXT (use only when relevant; never invent facts): " +
            (visual_context or "Not available") +
            "\\nINPUT JSON:\\n" + json.dumps(numbered, ensure_ascii=False)
        )
        last_error = "Gemini batch translation failed"
        for model in models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            for key in keys:
                try:
                    response = requests.post(
                        url, headers={"x-goog-api-key": key},
                        json={"contents": [{"parts": [{"text": prompt}]}],
                              "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"}},
                        timeout=90)
                    if response.status_code in (401, 403, 429, 500, 502, 503, 504):
                        last_error = "Gemini HTTP " + str(response.status_code)
                        continue
                    response.raise_for_status()
                    candidates = response.json().get("candidates", [])
                    raw = "".join(p.get("text", "") for p in candidates[0].get("content", {}).get("parts", [])) if candidates else ""
                    data = json.loads(raw.strip())
                    rows = data.get("translations", [])
                    mapped = {int(row["id"]): str(row["text"]).strip() for row in rows
                              if isinstance(row, dict) and "id" in row and row.get("text")}
                    if len(mapped) == len(batch) and all(i in mapped for i in range(len(batch))):
                        return batch_index, [mapped[i] for i in range(len(batch))]
                    last_error = "Gemini returned incomplete batch"
                except Exception as exc:
                    last_error = str(exc)
        # Fallback for a failed batch, preserving all segment positions.
        with ThreadPoolExecutor(max_workers=3) as pool:
            translated = list(pool.map(lambda value: gemini_translate(value, source), batch))
        return batch_index, translated
    # Small bounded concurrency improves throughput without flooding Gemini quota.
    results = [None] * len(batches)
    with ThreadPoolExecutor(max_workers=min(3, len(batches))) as pool:
        for batch_index, translated in pool.map(translate_batch, enumerate(batches)):
            results[batch_index] = translated
    return [value for batch in results for value in batch]

@app.get("/api/status")
async def api_status():
    keys = gemini_keys()
    return {"success": True, "backend": "running", "upload": "ready",
            "ffmpeg": "installed" if shutil.which("ffmpeg") else "not_installed",
            "ai_translation": "ready" if keys else "missing_api_key",
            "speech_to_text": "gemini_audio",
            "khmer_tts": "edge_tts"}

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
        if external_storage.configured():
            external_storage.upload_object(dest, "uploads/" + dest.name,
                mimetypes.guess_type(dest.name)[0] or "application/octet-stream")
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
    if safe != filename:
        raise HTTPException(404, "Video not found")
    if not p.is_file() and external_storage.configured():
        try:
            external_storage.download_object("uploads/" + safe, p)
        except requests.RequestException:
            pass
    if not p.is_file():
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
    remove_original_text: bool = False

def run_cmd(args):
    # Keep every FFmpeg subprocess within the Render Free memory budget.
    # Limit filter and codec threads for audio extraction, TTS conversion and export.
    command = list(args)
    if command and Path(command[0]).name == "ffmpeg":
        if "-filter_threads" not in command:
            command[1:1] = ["-filter_threads", "1", "-filter_complex_threads", "1"]
        if "-threads" not in command:
            # The final argument is the output path for all FFmpeg calls in this app.
            command.insert(max(1, len(command) - 1), "-threads")
            command.insert(max(1, len(command) - 1), "1")
    env = os.environ.copy()
    env.update({"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"})
    p = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    if p.returncode:
        raise RuntimeError((p.stderr or "Processing command failed")[-2500:])
    return p.stdout

def srt_time(seconds):
    ms = max(0, int(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"

def gemini_transcribe_audio(audio_path: Path, source="auto", visual_context=""):
    audio_data = base64.b64encode(audio_path.read_bytes()).decode("ascii")
    prompt = (
        "Transcribe every spoken line and return ONLY JSON: "
        '{"language":"English","segments":[{"start":0.0,"end":3.0,"speaker":"SPEAKER_1","role":"unknown","voice_description":"clear mid-pitched voice","emotion":"neutral","text":"spoken words"}]}. '
        "Timestamps are seconds relative to this audio clip. Keep each utterance separate. "
        "Assign stable speaker IDs (SPEAKER_1, SPEAKER_2...) by voice identity across this clip; "
        "do not create a new speaker for the same voice. Note emotion briefly. "
        "For each speaker, add a concise role field only when supported by the visual context; "
        "otherwise use 'unknown'. Add a short voice_description based on the audio only. "
        "Do not infer a person's identity, gender, or relationship from appearance. "
        "Do not summarize or translate. Source language: " + source +
        "\\nVIDEO SCENE AND CHARACTER CONTEXT (use cautiously; never invent): " +
        (visual_context or "Not available")
    )
    # Prefer the configured audio-capable Gemini model, then try a distinct fallback.
    models = list(dict.fromkeys([
        os.getenv("GEMINI_TRANSCRIBE_MODEL", "gemini-2.5-flash").strip(),
        "gemini-2.5-flash-lite"
    ]))
    last = "Gemini transcription failed"
    for model in models:
        url = "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":generateContent"
        for key in gemini_keys():
            try:
                response = requests.post(url, headers={"x-goog-api-key": key},
                    json={"contents": [{"parts": [{"text": prompt},
                        {"inlineData": {"mimeType": "audio/mpeg", "data": audio_data}}]}],
                        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 8192}},
                    timeout=240)
                if response.status_code == 404:
                    last = "Model unavailable: " + model
                    break
                if response.status_code in (401, 403, 429, 500, 502, 503, 504):
                    last = "Gemini HTTP " + str(response.status_code)
                    continue
                response.raise_for_status()
                candidates = response.json().get("candidates", [])
                raw = "".join(x.get("text", "") for x in candidates[0].get("content", {}).get("parts", []))
                data = json.loads(raw.strip())
                rows = data.get("segments", [])
                result = []
                for row in rows:
                    text = str(row.get("text", "")).strip()
                    start = max(0.0, float(row.get("start", 0)))
                    end = max(start + 0.1, float(row.get("end", start + 2)))
                    if text:
                        result.append({"start": start, "end": end, "text": text,
                                       "speaker": str(row.get("speaker", "SPEAKER_1")),
                                       "speaker_role": str(row.get("role", "unknown")),
                                       "voice_description": str(row.get("voice_description", "")),
                                       "emotion": str(row.get("emotion", "neutral"))})
                return result, data.get("language", source)
            except Exception as exc:
                last = str(exc)
    raise RuntimeError("Gemini audio transcription failed: " + last)


def media_duration(path: Path) -> float:
    value = run_cmd(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                     "-of", "default=noprint_wrappers=1:nokey=1", str(path)]).strip()
    return float(value)


def remove_original_text_video(source: Path, destination: Path, progress_callback=None) -> int:
    """Detect visible Khmer/English text with Tesseract and inpaint its regions."""
    import cv2
    import pytesseract
    if not shutil.which("tesseract"):
        raise RuntimeError("មិនមាន Tesseract OCR នៅ Server")
    capture = cv2.VideoCapture(str(source))
    if not capture.isOpened():
        raise RuntimeError("មិនអាចបើកវីដេអូសម្រាប់ OCR បាន")
    fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    if width <= 0 or height <= 0:
        capture.release()
        raise RuntimeError("ទំហំវីដេអូមិនត្រឹមត្រូវ")
    writer = cv2.VideoWriter(str(destination), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    if not writer.isOpened():
        capture.release()
        raise RuntimeError("មិនអាចបង្កើតវីដេអូសម្រាប់ Inpainting បាន")
    sample_every = max(1, int(fps * 0.5))
    boxes, frame_index, detected_regions = [], 0, 0
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if frame_index % sample_every == 0:
                data = pytesseract.image_to_data(frame, lang="khm+eng", config="--psm 11",
                                                  output_type=pytesseract.Output.DICT)
                boxes = []
                for i, raw_text in enumerate(data.get("text", [])):
                    if not str(raw_text).strip():
                        continue
                    try:
                        confidence = float(data["conf"][i])
                    except (TypeError, ValueError, KeyError):
                        confidence = -1
                    if confidence < 45:
                        continue
                    x, y = int(data["left"][i]), int(data["top"][i])
                    w, h = int(data["width"][i]), int(data["height"][i])
                    if w < 8 or h < 8:
                        continue
                    pad = max(3, int(h * 0.22))
                    boxes.append((max(0,x-pad), max(0,y-pad), min(width-1,x+w+pad), min(height-1,y+h+pad)))
                detected_regions += len(boxes)
            if boxes:
                mask = cv2.UMat(height, width, cv2.CV_8UC1).get()
                for x1,y1,x2,y2 in boxes:
                    cv2.rectangle(mask, (x1,y1), (x2,y2), 255, -1)
                frame = cv2.inpaint(frame, mask, 3, cv2.INPAINT_TELEA)
            writer.write(frame)
            frame_index += 1
            if progress_callback and frame_index % max(1, int(fps*5)) == 0:
                progress_callback(min(8, int(8*frame_index/total)), "កំពុងស្គេនអក្សរដើម និងលុបដោយ OCR/Inpainting")
    finally:
        capture.release()
        writer.release()
    if detected_regions == 0:
        destination.unlink(missing_ok=True)
    return detected_regions


def gemini_analyze_video_frames(video_path: Path, duration: float, work: Path, progress_callback=None) -> str:
    """Sample keyframes and ask Gemini Vision for scene, visible-character and role context."""
    frames = []
    # Keep requests small for Render Free: up to 8 keyframes, JPEG thumbnails.
    sample_count = min(8, max(2, int(duration // 12) + 1))
    for index in range(sample_count):
        timestamp = min(max(0.0, duration - 0.2), index * duration / max(1, sample_count - 1))
        frame_path = work / ("scene_" + str(index) + ".jpg")
        try:
            run_cmd(["ffmpeg", "-y", "-ss", str(timestamp), "-i", str(video_path),
                     "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "6", str(frame_path)])
            if frame_path.is_file() and frame_path.stat().st_size > 500:
                frames.append((timestamp, frame_path))
        except Exception as exc:
            print("Scene frame extraction failed:", str(exc))
    if not frames:
        return ""
    prompt = (
        "Analyze these video keyframes in chronological order. Return concise plain text in English. "
        "Identify scene/location changes with approximate timestamps, visible characters, their apparent "
        "story roles only when visually supported (for example host, customer, narrator, police officer), "
        "and notable actions/objects. Do not guess real identities, relationships, or unseen facts. "
        "This is visual context to improve dialogue translation, not a replacement for audio transcription."
    )
    parts = [{"text": prompt}]
    for timestamp, frame_path in frames:
        parts.append({"text": "Frame at " + str(round(timestamp, 1)) + " seconds"})
        parts.append({"inlineData": {"mimeType": "image/jpeg",
                                    "data": base64.b64encode(frame_path.read_bytes()).decode("ascii")}})
    for model in list(dict.fromkeys([os.getenv("GEMINI_VISION_MODEL", "gemini-3.5-flash-lite").strip(),
                                     "gemini-3.5-flash-lite"])):
        for key in gemini_keys():
            try:
                response = requests.post(
                    "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":generateContent",
                    headers={"x-goog-api-key": key},
                    json={"contents": [{"parts": parts}],
                          "generationConfig": {"temperature": 0.1, "maxOutputTokens": 1200}},
                    timeout=90)
                if response.status_code in (401, 403, 404, 429, 500, 502, 503, 504):
                    continue
                response.raise_for_status()
                candidates = response.json().get("candidates", [])
                answer = "".join(p.get("text", "") for p in candidates[0].get("content", {}).get("parts", [])) if candidates else ""
                if answer.strip():
                    return answer.strip()[:6000]
            except Exception as exc:
                print("Gemini scene analysis failed:", str(exc))
    return ""


def process_video(payload: ProcessRequest, progress_callback=None):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("FFmpeg/FFprobe មិនទាន់ដំឡើងនៅ Server")
    source = Path(payload.filename).name
    src = UPLOAD_DIR / source
    if source != payload.filename or not src.is_file():
        raise RuntimeError("រកមិនឃើញវីដេអូដើម")
    if not gemini_keys():
        raise RuntimeError("សូមកំណត់ GEMINI_API_KEY នៅ Render Environment")
    import edge_tts
    with tempfile.TemporaryDirectory(dir=str(DATA_DIR)) as td:
        work = Path(td)
        working_src = src
        ocr_regions = 0
        if payload.remove_original_text:
            if progress_callback:
                progress_callback(2, "កំពុងចាប់ផ្ដើម OCR និង Inpainting")
            cleaned_video = work / "ocr_cleaned.mp4"
            ocr_regions = remove_original_text_video(src, cleaned_video, progress_callback)
            if ocr_regions:
                working_src = cleaned_video
            elif progress_callback:
                progress_callback(8, "មិនរកឃើញអក្សរដើមដែលអាចស្គេនបាន — បន្តដោយវីដេអូដើម")
        duration = media_duration(working_src)
        if progress_callback:
            progress_callback(9, "AI កំពុងវិភាគឈុតឆាក ទីតាំង និងតួអង្គក្នុងវីដេអូ")
        visual_context = gemini_analyze_video_frames(working_src, duration, work, progress_callback)
        # Shorter audio chunks reduce peak RAM while encoding audio as base64 for Gemini.
        chunk_seconds = max(60, min(180, int(payload.segment_minutes) * 60))
        segments = []
        language = payload.source_language
        audio_chunks = max(1, (int(duration) + chunk_seconds - 1) // chunk_seconds)
        for chunk_index, offset in enumerate(range(0, int(duration) + 1, chunk_seconds)):
            length = min(chunk_seconds, duration - offset)
            if length <= 0:
                break
            audio = work / ("audio_" + str(offset) + ".mp3")
            run_cmd(["ffmpeg", "-y", "-ss", str(offset), "-i", str(working_src), "-t", str(length),
                     "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", str(audio)])
            if audio.exists() and audio.stat().st_size > 256:
                found, detected = gemini_transcribe_audio(audio, payload.source_language, visual_context)
                if language == "auto" and detected:
                    language = detected
                for row in found:
                    row["start"] += offset
                    row["end"] += offset
                    segments.append(row)
            audio.unlink(missing_ok=True)
            if progress_callback:
                progress_callback(10 + int(35 * (chunk_index + 1) / audio_chunks),
                                  f"កំពុងស្ដាប់សំឡេង៖ ផ្នែក {chunk_index + 1}/{audio_chunks}")
        segments.sort(key=lambda x: x["start"])
        if not segments:
            raise RuntimeError("មិនបានរកឃើញសំឡេងនិយាយក្នុងវីដេអូ")
        if progress_callback:
            progress_callback(48, "កំពុងបកប្រែអត្ថបទជាភាសាខ្មែរ")
        translated = gemini_translate_many([x["text"] for x in segments], language, visual_context)
        if progress_callback:
            progress_callback(62, "បកប្រែរួចរាល់ កំពុងរៀបចំ Subtitle")
        srt = work / "khmer.srt"
        with srt.open("w", encoding="utf-8") as sf:
            for i, (seg, text) in enumerate(zip(segments, translated), 1):
                sf.write(str(i) + "\n" + srt_time(seg["start"]) + " --> " + srt_time(seg["end"]) + "\n" + text + "\n\n")
        try:
            available = asyncio.run(edge_tts.list_voices())
        except Exception:
            available = []
        voice_name = "km-KH-PisethNeural" if payload.voice == "male" else "km-KH-SreymomNeural"
        gender = "Male" if payload.voice == "male" else "Female"
        voices = [voice_name] + [v["Name"] for v in available if v.get("Locale") == "km-KH" and v.get("Gender") == gender]
        playlist = []
        used_voice = voice_name
        if segments[0]["start"] > 0.05:
            silence = work / "silence.mp3"
            run_cmd(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
                     "-t", str(segments[0]["start"]), "-c:a", "libmp3lame", "-b:a", "48k", str(silence)])
            playlist.append(silence)
        # Generate short Khmer voice clips concurrently (bounded to 3 workers for 512MB RAM).
        from concurrent.futures import ThreadPoolExecutor
        unique_voices = list(dict.fromkeys(voices))
        tts_progress_lock = threading.Lock()
        tts_progress = {"done": 0}
        def make_voice_clip(item):
            i, text = item
            raw = work / ("raw_" + str(i) + ".mp3")
            clean = " ".join(text.split())
            chosen = None
            last_error = None
            for voice in unique_voices:
                try:
                    asyncio.run(edge_tts.Communicate(clean, voice, rate="+0%", volume="+0%").save(str(raw)))
                    if raw.exists() and raw.stat().st_size > 512:
                        chosen = voice
                        break
                except Exception as exc:
                    last_error = exc
                    raw.unlink(missing_ok=True)
            if chosen is None:
                try:
                    from gtts import gTTS
                    asyncio.run(asyncio.to_thread(gTTS(text=clean, lang="km").save, str(raw)))
                except Exception as exc:
                    raise RuntimeError("បង្កើតសំឡេងខ្មែរមិនបាន: " + str(exc)) from last_error
                if not raw.exists() or raw.stat().st_size < 256:
                    raise RuntimeError("បង្កើតសំឡេងខ្មែរមិនបាន")
                chosen = "Google Translate TTS (km)"
            with tts_progress_lock:
                tts_progress["done"] += 1
                done = tts_progress["done"]
            if progress_callback:
                progress_callback(68 + int(14 * done / max(1, len(translated))),
                                  f"កំពុងបង្កើតសំឡេងខ្មែរ៖ {done}/{len(translated)} ឃ្លា")
            return i, raw, chosen
        if progress_callback:
            progress_callback(68, "កំពុងបង្កើតសំឡេងនិយាយខ្មែរ")
        # TTS requests are network-bound. A small bounded pool speeds up short videos
        # without running multiple FFmpeg encoders or exceeding the server RAM budget.
        with ThreadPoolExecutor(max_workers=min(3, max(1, len(translated)))) as pool:
            voice_files = list(pool.map(make_voice_clip, enumerate(translated)))
        if progress_callback:
            progress_callback(84, "សំឡេងខ្មែររួចរាល់ កំពុងបញ្ចូលក្នុងវីដេអូ")
        if any(item[2] == "Google Translate TTS (km)" for item in voice_files):
            used_voice = "Google Translate TTS (km)"
        else:
            used_voice = voice_files[0][2] if voice_files else voice_name
        for i, raw, _voice in voice_files:
            next_start = segments[i + 1]["start"] if i + 1 < len(segments) else duration
            slot = max(0.25, next_start - segments[i]["start"])
            raw_duration = media_duration(raw)
            tempo = max(1.0, min(1.6, raw_duration / slot))
            slot_file = work / ("slot_" + str(i) + ".mp3")
            run_cmd(["ffmpeg", "-y", "-i", str(raw), "-af",
                     "atempo=" + str(tempo) + ",apad,atrim=duration=" + str(slot),
                     "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "48k", str(slot_file)])
            playlist.append(slot_file)
            raw.unlink(missing_ok=True)
        concat = work / "audio_list.txt"
        with concat.open("w", encoding="utf-8") as cf:
            for item in playlist:
                cf.write("file '" + str(item).replace("'", "'\\''") + "'\n")
        dubbed = work / "dubbed.mp3"
        run_cmd(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", str(dubbed)])
        output_name = "khmer_" + uuid.uuid4().hex + ".mp4"
        output = OUTPUT_DIR / output_name
        srt_path = str(srt).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        # Force libass to load the installed Khmer font explicitly. A missing font
        # silently falls back to tofu/square glyphs on some Linux containers.
        khmer_fonts = "/usr/share/fonts/truetype/noto"
        subtitle_style = "FontName=Noto Sans Khmer,FontSize=24,Outline=2,Shadow=1,Alignment=2,MarginV=82,WrapStyle=2"
        # Apply the user-positioned blur box to the exported video, not only the browser preview.
        # Coordinates are normalized (0..1) against the same 9:16 cover-cropped frame.
        video_chain = "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280"
        blur_values = (payload.blur_x, payload.blur_y, payload.blur_w, payload.blur_h)
        if all(value is not None for value in blur_values):
            bx, by, bw, bh = [max(0.0, min(1.0, float(value))) for value in blur_values]
            x = max(0, min(718, int(bx * 720))) // 2 * 2
            y = max(0, min(1278, int(by * 1280))) // 2 * 2
            w = max(2, min(720 - x, int(bw * 720))) // 2 * 2
            h = max(2, min(1280 - y, int(bh * 1280))) // 2 * 2
            if w >= 4 and h >= 4:
                video_chain += (
                    ",split=2[base][blur_src];"
                    f"[blur_src]crop={w}:{h}:{x}:{y},boxblur=18:2[blurred];"
                    f"[base][blurred]overlay={x}:{y}"
                )
        video_chain += (
            ",subtitles='" + srt_path + "':charenc=UTF-8:fontsdir=" + khmer_fonts +
            ":force_style='" + subtitle_style + "'"
        )
        if payload.title.strip():
            title = payload.title.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace("%", "\\%")
            video_chain += ",drawtext=text='" + title + "':fontfile=/usr/share/fonts/truetype/noto/NotoSansKhmer-Regular.ttf:fontcolor=white:fontsize=30:borderw=3:x=(w-text_w)/2:y=h*0.05"
        if payload.ticker.strip():
            ticker = payload.ticker.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace("%", "\\%")
            video_chain += ",drawtext=text='" + ticker + "':fontfile=/usr/share/fonts/truetype/noto/NotoSansKhmer-Regular.ttf:fontcolor=white:fontsize=22:borderw=2:x=w-mod(t*100\\,w+text_w):y=h*0.90"
        video_graph = "[0:v]" + video_chain + "[vout]"
        # Keep a quiet amount of the original track (music/ambience) under the
        # Khmer dub instead of discarding the source audio completely.
        audio_probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=index", "-of", "csv=p=0", str(working_src)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        if audio_probe.returncode == 0 and audio_probe.stdout.strip():
            run_cmd(["ffmpeg", "-y", "-filter_threads", "1", "-filter_complex_threads", "1", "-i", str(working_src), "-i", str(dubbed),
                     "-filter_complex", video_graph + ";[0:a:0]volume=0.18[original];[1:a:0]volume=1.0[dub];"
                                        "[original][dub]amix=inputs=2:duration=first:dropout_transition=2[aout]",
                     "-map", "[vout]", "-map", "[aout]",
                     "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-crf", "27",
                     "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(output)])
        else:
            run_cmd(["ffmpeg", "-y", "-filter_threads", "1", "-filter_complex_threads", "1", "-i", str(working_src), "-i", str(dubbed),
                     "-filter_complex", video_graph,
                     "-map", "[vout]", "-map", "1:a:0",
                     "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-crf", "27",
                     "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(output)])
        if progress_callback:
            progress_callback(97, "កំពុងបញ្ចប់ និងរក្សាទុក MP4")
        output_url = "/outputs/" + output_name
        if external_storage.configured():
            external_storage.upload_object(output, "outputs/" + output_name, "video/mp4")
            output_url = external_storage.create_signed_url("outputs/" + output_name, 7 * 24 * 3600) or output_url
        return {"success": True, "filename": output_name, "url": output_url,
                "storage": "supabase" if external_storage.configured() else "local",
                "segments": len(segments), "detected_language": language, "voice": used_voice,
                "speakers": sorted(set(x.get("speaker", "SPEAKER_1") for x in segments)),
                "speaker_details": [
                    {"id": speaker,
                     "role": next((x.get("speaker_role", "unknown") for x in segments
                                   if x.get("speaker") == speaker and x.get("speaker_role", "unknown") != "unknown"), "unknown"),
                     "voice_description": next((x.get("voice_description", "") for x in segments
                                                if x.get("speaker") == speaker and x.get("voice_description")), "")}
                    for speaker in sorted(set(x.get("speaker", "SPEAKER_1") for x in segments))
                ],
                "transcript_segments": [
                    {"start": round(x["start"], 2), "end": round(x["end"], 2),
                     "speaker": x.get("speaker", "SPEAKER_1"), "role": x.get("speaker_role", "unknown"),
                     "emotion": x.get("emotion", "neutral"), "source_text": x["text"],
                     "khmer_text": translated[i]}
                    for i, x in enumerate(segments)
                ],
                "scene_analysis": bool(visual_context), "ocr_regions_removed": ocr_regions,
                "message": "វីដេអូបកប្រែរួចរាល់"}

# Job state is mirrored to small JSON files so status polling works across
# application workers and survives a process restart (active work itself cannot survive a restart).
JOBS = {}
JOB_LOCK = threading.Lock()
PROCESS_LOCK = threading.Lock()

def _job_file(job_id):
    if not job_id or not all(ch in "0123456789abcdef" for ch in job_id.lower()):
        raise HTTPException(400, "Job ID មិនត្រឹមត្រូវ")
    return JOB_DIR / (job_id + ".json")

def _save_job(job_id, data):
    safe_data = dict(data)
    with JOB_LOCK:
        JOBS[job_id] = safe_data
        path = _job_file(job_id)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(safe_data, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
    if external_storage.configured():
        try:
            external_storage.save_job(job_id, safe_data)
        except requests.RequestException as exc:
            print("Supabase job save failed:", str(exc))

def _load_job(job_id):
    # Read the shared persistent file on every poll; an in-memory cache can be
    # stale when Render sends requests to different worker processes.
    with JOB_LOCK:
        path = _job_file(job_id)
        if path.is_file():
            try:
                job = json.loads(path.read_text(encoding="utf-8"))
                JOBS[job_id] = job
                return dict(job)
            except Exception:
                return None
        cached = dict(JOBS[job_id]) if job_id in JOBS else None
    if cached is not None:
        return cached
    if external_storage.configured():
        try:
            remote = external_storage.load_job(job_id)
            if isinstance(remote, dict):
                with JOB_LOCK:
                    JOBS[job_id] = dict(remote)
                return dict(remote)
        except requests.RequestException as exc:
            print("Supabase job load failed:", str(exc))
    return None

def _run_job(job_id, payload):
    payload_data = payload.dict()
    _save_job(job_id, {"status": "queued", "progress": 0, "message": "កំពុងរង់ចាំ Server",
                       "payload": payload_data})
    def update_progress(value, message):
        _save_job(job_id, {"status": "processing", "progress": max(1, min(99, int(value))),
                           "message": message, "payload": payload_data})
    try:
        source_name = Path(payload.filename).name
        source_path = UPLOAD_DIR / source_name
        # Report recovery before any potentially slow remote-storage request.
        update_progress(1, "កំពុងពិនិត្យ និងស្ដារឯកសារវីដេអូ...")
        if not source_path.is_file():
            if not external_storage.configured():
                raise RuntimeError("រកមិនឃើញវីដេអូក្នុង Server។ សូម Upload វីដេអូម្ដងទៀត")
            update_progress(2, "វីដេអូមិននៅក្នុង Server ទេ៖ កំពុងទាញយកពី Supabase Storage...")
            restored = external_storage.download_object("uploads/" + source_name, source_path)
            if not restored or not source_path.is_file():
                raise RuntimeError("មិនអាចស្ដារវីដេអូពី Supabase Storage បានទេ។ សូមពិនិត្យ Bucket និង Secret Key រួច Upload ម្ដងទៀត")
        # A single Render instance processes one video at a time to protect RAM.
        # Keep waiting jobs explicitly queued (not "processing") so the UI does not
        # imply that transcription has started while another video owns the lock.
        wait_started = time.monotonic()
        waited = 0
        _save_job(job_id, {"status": "queued", "progress": 3,
                           "message": "ឯកសាររួចរាល់៖ កំពុងរង់ចាំម៉ាស៊ីនដំណើរការ...",
                           "queue_wait_seconds": waited, "payload": payload_data})
        while not PROCESS_LOCK.acquire(timeout=5):
            waited = int(time.monotonic() - wait_started)
            if waited >= 900:
                raise RuntimeError("ការងារនៅក្នុងជួរលើស 15 នាទី ព្រោះមានវីដេអូមួយកំពុងដំណើរការ។ សូមពិនិត្យ Job មុន ឬសាកម្ដងទៀត។")
            _save_job(job_id, {"status": "queued", "progress": 3,
                               "message": "កំពុងរង់ចាំវីដេអូមុនបញ្ចប់ ដើម្បីចាប់ផ្ដើមការបកប្រែ...",
                               "queue_wait_seconds": waited, "payload": payload_data})
        try:
            update_progress(4, "ចាប់ផ្ដើមស្ដាប់សំឡេង និងដំណើរការវីដេអូ")
            result = process_video(payload, progress_callback=update_progress)
        finally:
            PROCESS_LOCK.release()
        _save_job(job_id, {"status": "completed", "progress": 100, "message": "រួចរាល់",
                           "result": result, "payload": payload_data})
    except Exception as exc:
        _save_job(job_id, {"status": "failed", "progress": 0, "message": str(exc),
                           "payload": payload_data})

@app.post("/api/process")
def process_endpoint(payload: ProcessRequest):
    job_id = uuid.uuid4().hex
    _save_job(job_id, {"status": "queued", "progress": 0, "message": "បានដាក់ក្នុងជួរ",
                       "payload": payload.dict()})
    thread = threading.Thread(target=_run_job, args=(job_id, payload), daemon=True)
    thread.start()
    return {"success": True, "job_id": job_id, "status": "queued"}

@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    job = _load_job(job_id)
    if not job:
        raise HTTPException(404, "មិនមានព័ត៌មាន Job នេះទេ។ សូមចាប់ផ្ដើមបង្កើតវីដេអូម្តងទៀត")
    # Return the last persisted state. Do not assume this web worker owns the
    # background task: Render may route polling to another worker/instance.
    return {"success": True, "job_id": job_id, **job}

@app.on_event("startup")
async def resume_interrupted_jobs():
    # Persistent disk keeps uploads and job metadata across deploys/restarts.
    # Re-queue any job that was active when the previous process stopped.
    for state_file in JOB_DIR.glob("*.json"):
        try:
            job_id = state_file.stem
            saved = json.loads(state_file.read_text(encoding="utf-8"))
            if saved.get("status") not in ("queued", "processing"):
                continue
            payload_data = saved.get("payload")
            if not isinstance(payload_data, dict):
                continue
            payload = ProcessRequest(**payload_data)
            thread = threading.Thread(target=_run_job, args=(job_id, payload), daemon=True)
            thread.start()
        except Exception:
            continue

@app.get("/api/history")
async def get_history():
    items = []
    if external_storage.configured():
        try:
            rows = external_storage.list_jobs(limit=50)
            for row in rows:
                data = row.get("data") or {}
                result = data.get("result") or {}
                payload = data.get("payload") or {}
                items.append({"job_id": row.get("id"), "status": data.get("status", "unknown"),
                              "progress": data.get("progress", 0), "message": data.get("message", ""),
                              "filename": result.get("filename", ""), "url": result.get("url", ""),
                              "source_filename": payload.get("filename", "")})
            if items:
                return {"success": True, "items": items}
        except requests.RequestException as exc:
            print("Supabase history load failed:", str(exc))
    for state_file in sorted(JOB_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            job_id = state_file.stem
            data = json.loads(state_file.read_text(encoding="utf-8"))
            result = data.get("result") or {}
            payload = data.get("payload") or {}
            items.append({"job_id": job_id, "status": data.get("status", "unknown"),
                          "progress": data.get("progress", 0), "message": data.get("message", ""),
                          "filename": result.get("filename", ""), "url": result.get("url", ""),
                          "source_filename": payload.get("filename", "")})
        except Exception:
            continue
        if len(items) >= 50:
            break
    return {"success": True, "items": items}

@app.post("/api/jobs/{job_id}/retry")
async def retry_job(job_id: str):
    previous = _load_job(job_id)
    if not previous:
        raise HTTPException(404, "រកមិនឃើញ Job")
    if previous.get("status") != "failed":
        raise HTTPException(400, "អាចចាប់ផ្ដើមម្ដងទៀតបានតែ Job ដែលបរាជ័យ")
    payload_data = previous.get("payload")
    if not isinstance(payload_data, dict) or not payload_data.get("filename"):
        raise HTTPException(400, "រកមិនឃើញវីដេអូដើម។ សូម Upload ម្ដងទៀត")
    source_name = Path(payload_data["filename"]).name
    source_path = UPLOAD_DIR / source_name
    if not source_path.is_file() and external_storage.configured():
        try:
            external_storage.download_object("uploads/" + source_name, source_path)
        except requests.RequestException:
            pass
    if not source_path.is_file():
        raise HTTPException(410, "ឯកសារវីដេអូដើមមិនមានទៀតទេ។ សូម Upload ម្ដងទៀត")
    new_id = uuid.uuid4().hex
    payload = ProcessRequest(**payload_data)
    _save_job(new_id, {"status": "queued", "progress": 0, "message": "បានដាក់ការងារឡើងវិញ",
                       "payload": payload_data, "retry_of": job_id})
    threading.Thread(target=_run_job, args=(new_id, payload), daemon=True).start()
    return {"success": True, "job_id": new_id, "status": "queued"}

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
