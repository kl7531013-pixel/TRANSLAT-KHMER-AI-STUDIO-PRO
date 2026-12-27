# TRANSLAT KHMER AI STUDIO PRO

Mobile-first Khmer video studio UI and FastAPI upload backend.

## Current implementation
- Responsive Khmer interface with editing, translation, design, API-key, and preview tabs.
- Local video preview and segment timeline planning.
- Video upload API (500 MB application-level limit) and uploaded-video playback.
- Title, logo, ticker overlays and draggable blur-region preview.
- Server-side sampled OCR for English/Chinese text with timed, localized blur overlays; detected subtitle regions are used to position Khmer captions.
- Docker runtime with FFmpeg and basic PWA setup for Android.

## Important: AI processing is not complete yet
The repository does **not** yet perform end-to-end AI translation or final video rendering. The translation button reports that the pipeline is not connected. Production implementation still needs:
1. Speech recognition / transcription (ASR) with timestamps.
2. Translation provider integration and secure server-side API-key management.
3. Khmer text-to-speech with audio timing and voice selection.
4. Tesseract OCR sampling for English/Chinese text and timed blur overlays (inpainting is not included).
5. FFmpeg rendering for OCR-timed blur regions, Khmer subtitles, dubbed audio, logo, title, ticker, and 9:16 output.
6. Background jobs, progress tracking, persistent storage, and authenticated downloads.

Never put provider secret keys in browser code or commit them to Git. Use deployment environment variables or a secure server-side key store.

## Run locally
```bash
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000
```
Open http://localhost:8000. API docs: http://localhost:8000/docs

## Deployment
A Dockerfile and Render blueprint are included. Configure persistent storage before relying on uploaded/output files: container-local files can be lost on restart or redeploy.

## API
- `GET /` - studio interface
- `GET /health` - health check
- `GET /api/status` - backend capability status
- `POST /api/upload` - upload a video
- `GET /api/video/{filename}` - play an uploaded video
- `GET /api/videos` - list uploaded videos
- `GET /api/outputs` - list rendered outputs

## Limits
Upload endpoint: 500 MB per file. The 80-minute duration is a UI target, not a verified processing guarantee. Actual limits depend on hosting, storage, memory, and processing time.
