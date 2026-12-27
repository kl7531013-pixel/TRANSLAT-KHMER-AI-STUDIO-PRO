import threading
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

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
MAX_FILE_SIZE = int(os.getenv("MAX_UPLOAD_MB", "500")) * 1024 * 1024
CHUNK_SIZE = 1024 * 1024
ALLOWED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm"}

app = FastAPI(title="TRANSLAT KHMER AI STUDIO PRO", version="2.1.0")
# Same-origin is the default. Add trusted external frontends through CORS_ALLOW_ORIGINS.
_ALLOWED_ORIGINS = [x.strip() for x in os.getenv(
    "CORS_ALLOW_ORIGINS",
    "https://translat-khmer-ai-studio-pro.onrender.com"
).split(",") if x.strip()]
app.add_middleware(CORSMiddleware, allow_origins=_ALLOWED_ORIGINS, allow_credentials=False,
                   allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Content-Type", "Authorization"])

@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
        "font-src 'self' data:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
    )
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response
app.mount("/outputs", StaticFiles(directory=str(OUTPUT_DIR)), name="outputs")

@app.get("/", include_in_schema=False)
async def home():
    p = BASE_DIR / "index.html"
    return FileResponse(p, media_type="text/html") if p.is_file() else {"app": "TRANSLAT KHMER AI STUDIO PRO", "status": "online"}

@app.get("/health")
async def health():
    return {"success": True, "status": "healthy"}

@app.get("/api/security/status")
async def security_status():
    return {
        "success": True,
        "security_headers": "enabled",
        "cors_mode": "allowlist",
        "intrusion_detection": "application_events_only",
        "device_wide_detection": False,
        "note": "This service can log and protect its own API; it cannot inspect the whole Android device."
    }

@app.get("/api/network-check")
async def network_check():
    return {"success": True, "server": "online", "timestamp": __import__("time").time()}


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
    return [gemini_translate(t, source) for t in texts]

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
    # Normalized blur rectangle (0..1). Defaults cover the common lower subtitle band.
    blur_x: float = Field(default=0.0, ge=0.0, le=1.0)
    blur_y: float = Field(default=0.68, ge=0.0, le=1.0)
    blur_w: float = Field(default=1.0, ge=0.05, le=1.0)
    blur_h: float = Field(default=0.24, ge=0.05, le=1.0)
    auto_cover: bool = True
    ocr_interval: float = Field(default=1.5, ge=1.0, le=8.0)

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

def gemini_transcribe_audio(audio_path: Path, source="auto"):
    audio_data = base64.b64encode(audio_path.read_bytes()).decode("ascii")
    prompt = (
        "Transcribe spoken dialogue and return ONLY JSON: "
        '{"language":"English","segments":[{"start":0.0,"end":3.0,"text":"spoken words"}]}. '
        "Timestamps are seconds relative to this audio clip. Keep each utterance separate. "
        "Do not summarize or translate. Source language: " + source
    )
    models = list(dict.fromkeys([os.getenv("GEMINI_TRANSCRIBE_MODEL", "gemini-3.8-flash").strip(),
                                 "gemini-3.5-flash-lite"]))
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
                        result.append({"start": start, "end": end, "text": text})
                return result, data.get("language", source)
            except Exception as exc:
                last = str(exc)
    raise RuntimeError("Gemini audio transcription failed: " + last)


def media_duration(path: Path) -> float:
    value = run_cmd(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                     "-of", "default=noprint_wrappers=1:nokey=1", str(path)]).strip()
    return float(value)



def detect_text_regions(video_path: Path, duration: float, interval: float, job_id=None):
    """Find visible Latin/CJK text and return time-bounded boxes in 720x1280 output coordinates."""
    import cv2
    import pytesseract
    from pytesseract import Output

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError("មិនអាចបើកវីដេអូសម្រាប់ស្កេន OCR បាន")
    interval = max(1.0, min(8.0, float(interval)))
    regions = []
    sample_times = []
    t = 0.15
    while t < duration:
        sample_times.append(t)
        t += interval
    try:
        for index, stamp in enumerate(sample_times):
            cap.set(cv2.CAP_PROP_POS_MSEC, stamp * 1000)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            h, w = frame.shape[:2]
            scale = max(540.0 / w, 960.0 / h)
            nw, nh = int(round(w * scale)), int(round(h * scale))
            frame = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA)
            x0, y0 = max(0, (nw - 540) // 2), max(0, (nh - 960) // 2)
            frame = frame[y0:y0 + 960, x0:x0 + 540]
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            data = pytesseract.image_to_data(
                rgb,
                lang=os.getenv("OCR_LANGS", "eng+chi_sim+chi_tra"),
                config="--psm 11",
                output_type=Output.DICT
            )
            start = max(0.0, stamp - interval * 0.55)
            end = min(duration, stamp + interval * 0.55)
            for j, raw_text in enumerate(data.get("text", [])):
                text_value = str(raw_text).strip()
                try:
                    confidence = float(data["conf"][j])
                except (ValueError, TypeError, KeyError):
                    confidence = -1
                if not text_value or confidence < 35:
                    continue
                if not any(ch.isalnum() or ord(ch) > 127 for ch in text_value):
                    continue
                rx = int(data["left"][j] * (720 / 540))
                ry = int(data["top"][j] * (1280 / 960))
                rw = max(1, int(data["width"][j] * (720 / 540)))
                rh = max(1, int(data["height"][j] * (1280 / 960)))
                pad_x, pad_y = 9, 7
                x = max(0, rx - pad_x)
                y = max(0, ry - pad_y)
                right = min(720, rx + rw + pad_x)
                bottom = min(1280, ry + rh + pad_y)
                if right - x >= 12 and bottom - y >= 10:
                    regions.append({
                        "x": x, "y": y, "w": right - x, "h": bottom - y,
                        "start": start, "end": end
                    })
            if job_id:
                update_job(job_id, 49 + 8 * (index + 1) / max(1, len(sample_times)),
                           f"កំពុងស្កេនអក្សរដើមដោយ OCR {index + 1}/{len(sample_times)}")
    finally:
        cap.release()

    # Merge boxes that recur in approximately the same position across adjacent samples.
    merged = []
    for item in sorted(regions, key=lambda r: (r["start"], r["y"], r["x"])):
        match = None
        for old in reversed(merged[-100:]):
            ix1, iy1 = max(item["x"], old["x"]), max(item["y"], old["y"])
            ix2 = min(item["x"] + item["w"], old["x"] + old["w"])
            iy2 = min(item["y"] + item["h"], old["y"] + old["h"])
            inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
            union = item["w"] * item["h"] + old["w"] * old["h"] - inter
            overlap = inter / max(1, union)
            if overlap >= 0.25 and item["start"] <= old["end"] + interval * 1.2:
                match = old
                break
        if match is None:
            merged.append(dict(item))
        else:
            left = min(match["x"], item["x"])
            top = min(match["y"], item["y"])
            right = max(match["x"] + match["w"], item["x"] + item["w"])
            bottom = max(match["y"] + match["h"], item["y"] + item["h"])
            match.update({
                "x": left, "y": top, "w": right - left, "h": bottom - top,
                "start": min(match["start"], item["start"]),
                "end": max(match["end"], item["end"])
            })
    return merged[:24]


def build_video_filter(payload, srt_path, title, regions):
    """Build a low-memory FFmpeg graph that blurs only OCR text boxes, then draws Khmer captions."""
    filters = ["[0:v]scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280[v0]"]
    last = "v0"
    for index, region in enumerate(regions):
        x = max(0, min(719, int(region["x"])))
        y = max(0, min(1279, int(region["y"])))
        w = max(1, min(720 - x, int(region["w"])))
        h = max(1, min(1280 - y, int(region["h"])))
        start = max(0.0, float(region["start"]))
        end = max(start + 0.05, float(region["end"]))
        base, source, blurred, output = (
            f"base{index}", f"src{index}", f"blur{index}", f"v{index + 1}"
        )
        filters.append(f"[{last}]split=2[{base}][{source}]")
        filters.append(
            f"[{source}]crop={w}:{h}:{x}:{y},boxblur=20:2[{blurred}]"
        )
        filters.append(
            f"[{base}][{blurred}]overlay={x}:{y}:"
            f"enable='between(t,{start:.3f},{end:.3f})'[{output}]"
        )
        last = output

    escaped_srt = srt_path.replace("\\", "/").replace(":", r"\:").replace("'", r"\'")
    subtitle = (
        f"[{last}]subtitles='{escaped_srt}':charenc=UTF-8:"
        "force_style='FontName=Noto Sans Khmer,FontSize=25,Outline=2,"
        "Shadow=1,Alignment=2,MarginV=55'[vsub]"
    )
    filters.append(subtitle)
    last = "vsub"

    font = "/usr/share/fonts/truetype/noto/NotoSansKhmer-Regular.ttf"
    if title:
        safe_title = title.replace("\\", r"\\").replace(":", r"\:").replace("'", r"\'").replace("%", r"\%")
        filters.append(
            f"[{last}]drawtext=text='{safe_title}':fontfile={font}:fontcolor=white:"
            "fontsize=30:borderw=3:x=(w-text_w)/2:y=h*0.05[vtitle]"
        )
        last = "vtitle"
    if payload.ticker.strip():
        ticker = payload.ticker.replace("\\", r"\\").replace(":", r"\:").replace("'", r"\'").replace("%", r"\%")
        filters.append(
            f"[{last}]drawtext=text='{ticker}':fontfile={font}:fontcolor=white:"
            r"fontsize=22:borderw=2:x=w-mod(t*100\,w+text_w):y=h*0.90[vout]"
        )
        last = "vout"
    if last != "vout":
        filters.append(f"[{last}]null[vout]")
    return ";".join(filters)


def process_video(payload: ProcessRequest, job_id=None):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("FFmpeg/FFprobe មិនទាន់ដំឡើងនៅ Server")
    source = Path(payload.filename).name
    src = UPLOAD_DIR / source
    if source != payload.filename or not src.is_file():
        raise RuntimeError("រកមិនឃើញវីដេអូដើម")
    if not gemini_keys():
        raise RuntimeError("សូមកំណត់ GEMINI_API_KEY នៅ Render Environment")
    import edge_tts
    with tempfile.TemporaryDirectory(dir=str(BASE_DIR)) as td:
        work = Path(td)
        duration = media_duration(src)
        update_job(job_id, 3, "កំពុងវិភាគវីដេអូ...")
        chunk_seconds = max(60, min(600, int(payload.segment_minutes) * 60))
        segments = []
        language = payload.source_language
        chunk_count = max(1, (int(duration) + chunk_seconds) // chunk_seconds)
        for chunk_index, offset in enumerate(range(0, int(duration) + 1, chunk_seconds)):
            update_job(job_id, 5 + 25 * chunk_index / chunk_count, f"កំពុងស្ដាប់សំឡេងផ្នែក {chunk_index+1}/{chunk_count}")
            length = min(chunk_seconds, duration - offset)
            if length <= 0:
                break
            audio = work / ("audio_" + str(offset) + ".mp3")
            run_cmd(["ffmpeg", "-y", "-ss", str(offset), "-i", str(src), "-t", str(length),
                     "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", str(audio)])
            if audio.exists() and audio.stat().st_size > 256:
                found, detected = gemini_transcribe_audio(audio, payload.source_language)
                if language == "auto" and detected:
                    language = detected
                for row in found:
                    row["start"] += offset
                    row["end"] += offset
                    segments.append(row)
            audio.unlink(missing_ok=True)
        segments.sort(key=lambda x: x["start"])
        if not segments:
            raise RuntimeError("មិនបានរកឃើញសំឡេងនិយាយក្នុងវីដេអូ")
        update_job(job_id, 35, "កំពុងបកប្រែអត្ថបទជាភាសាខ្មែរ...")
        translated = gemini_translate_many([x["text"] for x in segments], language)
        auto_title = payload.title.strip() or generate_khmer_title(translated)
        update_job(job_id, 48, "កំពុងរៀបចំអក្សរខ្មែរ...")
        subtitle_file = work / "khmer.ass"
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
        update_job(job_id, 62, "កំពុងបង្កើតសំឡេងខ្មែរ...")
        for i, text in enumerate(translated):
            raw = work / ("raw_" + str(i) + ".mp3")
            clean = " ".join(text.split())
            made = False
            for voice in list(dict.fromkeys(voices)):
                try:
                    asyncio.run(edge_tts.Communicate(clean, voice, rate="+0%", volume="+0%").save(str(raw)))
                    if raw.exists() and raw.stat().st_size > 512:
                        used_voice = voice
                        made = True
                        break
                except Exception:
                    pass
            if not made:
                from gtts import gTTS
                asyncio.run(asyncio.to_thread(gTTS(text=clean, lang="km").save, str(raw)))
                if not raw.exists() or raw.stat().st_size < 256:
                    raise RuntimeError("បង្កើតសំឡេងខ្មែរមិនបាន")
                used_voice = "Google Translate TTS (km)"
            next_start = segments[i + 1]["start"] if i + 1 < len(segments) else duration
            slot = max(0.25, next_start - segments[i]["start"])
            raw_duration = media_duration(raw)
            tempo = max(1.0, min(2.5, raw_duration / slot))
            slot_file = work / ("slot_" + str(i) + ".mp3")
            run_cmd(["ffmpeg", "-y", "-i", str(raw), "-af",
                     "atempo=" + str(tempo) + ",apad,atrim=duration=" + str(slot),
                     "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "48k", str(slot_file)])
            playlist.append(slot_file)
            raw.unlink(missing_ok=True)
            update_job(job_id, 62 + 23 * (i+1) / max(1,len(translated)), f"កំពុងបង្កើតសំឡេងខ្មែរ {i+1}/{len(translated)}")
        concat = work / "audio_list.txt"
        with concat.open("w", encoding="utf-8") as cf:
            for item in playlist:
                cf.write("file '" + str(item).replace("'", "'\\''") + "'\n")
        dubbed = work / "dubbed.mp3"
        run_cmd(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", str(dubbed)])
        regions = []
        if payload.auto_cover:
            update_job(job_id, 48, "កំពុងស្កេនរកអក្សរដើមដោយ OCR...")
            regions = detect_text_regions(src, duration, payload.ocr_interval, job_id)
            if not regions:
                # Fallback to the configured manual rectangle only if OCR found no readable text.
                bx = max(0.0, min(0.95, payload.blur_x))
                by = max(0.0, min(0.95, payload.blur_y))
                bw = max(0.05, min(1.0 - bx, payload.blur_w))
                bh = max(0.05, min(1.0 - by, payload.blur_h))
                regions = [{
                    "x": int(bx * 720), "y": int(by * 1280),
                    "w": int(bw * 720), "h": int(bh * 1280),
                    "start": 0.0, "end": duration
                }]
        def ass_time(value):
            value = max(0.0, float(value))
            hours = int(value // 3600)
            minutes = int((value % 3600) // 60)
            seconds = value % 60
            return f"{hours}:{minutes:02}:{seconds:05.2f}"

        with subtitle_file.open("w", encoding="utf-8") as af:
            af.write(
                "[Script Info]\nScriptType: v4.00+\nPlayResX: 720\nPlayResY: 1280\n"
                "WrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
                "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
                "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
                "Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Khmer,Noto Sans Khmer,25,&H00FFFFFF,&H000000FF,&H00101010,"
                "&H80000000,0,0,0,0,100,100,0,0,1,2,1,5,18,18,18,1\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            )
            for seg, caption in zip(segments, translated):
                mid = (float(seg["start"]) + float(seg["end"])) / 2
                candidates = [region for region in regions if region["start"] <= mid <= region["end"]]
                if candidates:
                    region = min(candidates, key=lambda x: abs((x["x"] + x["w"] / 2) - 360))
                    px = max(40, min(680, int(region["x"] + region["w"] / 2)))
                    py = max(40, min(1240, int(region["y"] + region["h"] / 2)))
                else:
                    px, py = 360, 1190
                clean_caption = str(caption).replace("\\\\", r"\\\\").replace("{", r"\\{").replace("}", r"\\}")
                af.write(
                    f"Dialogue: 0,{ass_time(seg['start'])},{ass_time(seg['end'])},"
                    f"Khmer,,0,0,0,,{{\\\\an5\\\\pos({px},{py})}}{clean_caption}\n"
                )

        output_name = "khmer_" + uuid.uuid4().hex + ".mp4"
        output = OUTPUT_DIR / output_name
        srt_path = str(subtitle_file).replace("\\", "/")
        filter_graph = build_video_filter(payload, srt_path, auto_title, regions)
        update_job(job_id, 90, "កំពុងព្រិលបិទអក្សរដើម ដាក់ Subtitle ខ្មែរ និង Export...")
        cmd = [
            "ffmpeg", "-y", "-filter_complex_threads", "1", "-i", str(src), "-i", str(dubbed),
            "-filter_complex", filter_graph,
            "-map", "[vout]", "-map", "1:a:0",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-threads", "1", "-crf", "27", "-c:a", "aac", "-b:a", "96k",
            "-shortest", "-movflags", "+faststart", str(output)
        ]
        run_cmd(cmd)
        return {"success": True, "filename": output_name, "url": "/outputs/" + output_name,
                "segments": len(segments), "detected_language": language, "voice": used_voice,
                "auto_title": auto_title, "audio_track": "Khmer narration only",
                "message": "វីដេអូបកប្រែរួចរាល់"}

# Long-running work is kept in a lightweight in-process job registry.
# For production scale, move this registry to Redis/Celery and use a persistent worker.
JOBS = {}
PROCESS_LOCK = threading.Lock()

def update_job(job_id, progress, message):
    if job_id and job_id in JOBS:
        import time
        started = JOBS[job_id].get("started_at", time.time())
        JOBS[job_id].update({"progress": max(0, min(99, int(progress))),
                             "message": message,
                             "elapsed_seconds": int(time.time() - started)})

def generate_khmer_title(translated_segments):
    prompt = ("បង្កើតចំណងជើងរឿងខ្លីជាភាសាខ្មែរ មិនលើស ៨ ពាក្យ។ ត្រឡប់តែចំណងជើងប៉ុណ្ណោះ។\\n" + " ".join(translated_segments)[:5000])
    for key in gemini_keys():
        try:
            response = requests.post("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
                headers={"x-goog-api-key": key}, json={"contents":[{"parts":[{"text":prompt}]}]}, timeout=45)
            response.raise_for_status()
            title = "".join(x.get("text","") for x in response.json()["candidates"][0]["content"]["parts"]).strip()
            if title: return title.strip("\\n \"")
        except Exception: pass
    return "រឿងភាគបកប្រែជាភាសាខ្មែរ"

def _run_job(job_id, payload):
    import time
    started = time.monotonic()
    JOBS[job_id] = {"status": "processing", "progress": 1, "message": "ចាប់ផ្ដើមដំណើរការ", "started_at": time.time(), "elapsed_seconds": 0}
    try:
        with PROCESS_LOCK:
            result = process_video(payload, job_id=job_id)
        JOBS[job_id].update({"status": "completed", "progress": 100, "message": "រួចរាល់", "result": result, "elapsed_seconds": int(time.monotonic()-started)})
    except Exception as exc:
        JOBS[job_id].update({"status": "failed", "progress": 0, "message": str(exc), "elapsed_seconds": int(time.monotonic()-started)})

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
