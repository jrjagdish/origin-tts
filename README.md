# Media & Voice Studio

A lightweight media-to-voiceover workspace. FastAPI keeps the Gemini API key on the server; the browser sends media to the local backend and never receives the key.

## Requirements

- Python 3.10+
- A Gemini API key with access to the configured Gemini models

## Setup

1. Create and activate a virtual environment:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

2. Install dependencies (includes the Gemini SDK and an MP3 encoder):

   ```powershell
   pip install -r requirements.txt
   ```

3. Copy `.env.example` to `.env` and set `GEMINI_API_KEY` to your key. Keep `.env` private; it is excluded by `.gitignore`.

4. Start the server from the project directory (the access log and voiceover job progress appear in this terminal):

   ```powershell
   uvicorn app.main:app --reload --access-log --log-level info
   ```

5. Open <http://127.0.0.1:8000>.

## Using the studio

- Choose an image, audio recording, or short video (up to 20 MB), then select **Identify media**. Gemini returns a title, identified items, summary, and editable voiceover draft.
- Or choose **Paste a script**, paste narration or dialogue, and select **Use this script** to load it directly into the voice studio without uploading media.
- Edit the draft and select **Generate voiceover**. Gemini automatically identifies narrator and character turns, matches each speaker with a prebuilt Gemini voice, and renders the turns into one downloadable MP3.
- Narration and scripts with up to two speakers are sent as one multi-speaker TTS request. Larger casts render up to four turns concurrently and are arranged back into script order.
- Intermediate PCM tracks are written under the project folder `vertu voice` in a unique temporary job directory, then streamed into the MP3 encoder in script order. The job directory is automatically removed after encoding or if generation fails; the parent folder is git-ignored.
- Voiceover jobs run independently from the request that starts them, so the studio can keep polling and showing progress while Gemini renders. The terminal logs each job stage.
- **Try a sample** loads a built-in example so you can explore the script studio without uploading media. Generating audio still requires a valid Gemini API key.

Supported uploads: PNG, JPEG, WebP, GIF, MP3, WAV, M4A, AAC, OGG, FLAC, MP4, MOV, WebM, and MPEG.

## API

- `POST /api/identify` — multipart upload field `file`
- `POST /api/generate-audio` — JSON body with `script`; returns `202` and a `job_id`.
- `GET /api/generate-audio/{job_id}` — returns the job status, percentage, and current stage.
- `GET /api/generate-audio/{job_id}/result` — retrieves the completed MP3. The `X-Voice-Cast` response header contains the automatically selected cast and voice assignments.

The backend uses `gemini-3.5-flash-lite` for media identification and script/cast analysis, then the faster `gemini-3.8-flash-lite-tts` model for speech. Each detected speaker keeps one voice across their turns. Generation supports up to 8 speakers and 32 turns per script. LAME encodes the combined audio to MP3; no system FFmpeg installation is required. Generation time depends on Gemini response time, script length, and API capacity, so a 40–60 second target cannot be guaranteed. Update `IDENTIFY_MODEL`, `SCRIPT_MODEL`, or `VOICE_MODEL` in `app/main.py` to swap models. Missing/invalid keys, unsupported media, oversized uploads, and Gemini API errors return actionable HTTP errors.
