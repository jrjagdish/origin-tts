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

- Start in **AI story** to enter a story idea or choose a sample idea. Select English or Hindi and a 3–6 minute target, then choose **Generate story**. Gemini writes a narrator-led story; review and edit its script before creating audio. The displayed duration is an estimate based on narration pace.
- Choose an image, audio recording, or short video (up to 20 MB), then select **Identify media**. Gemini returns a title, identified items, summary, and editable voiceover draft.
- Or choose **Paste a script**, paste narration or dialogue, and select **Use this script** to load it directly into the voice studio without uploading media.
- After a script is ready, load the voices available to your Google API key, choose one narrator voice, and select **Generate voiceover**. The script remains editable; Gemini only renders audio after this explicit action.
- Story drafts use a few inline Gemini vocal tags such as `<gasp>`, `<sigh>`, `<laugh>`, `<breath>`, and `<short pause>` at expressive moments. Paragraph breaks also receive a `<short pause>` tag, and manually added supported tags are passed through to TTS.
- Voiceover jobs run independently from the request that starts them, so the studio can keep polling and showing progress while Gemini renders. The terminal logs each job stage.
- **Try a sample** loads a built-in example so you can explore the script studio without uploading media. Generating audio still requires a valid Gemini API key.

Supported uploads: PNG, JPEG, WebP, GIF, MP3, WAV, M4A, AAC, OGG, FLAC, MP4, MOV, WebM, and MPEG.

## API

- `POST /api/identify` — multipart upload field `file`
- `POST /api/generate-story` — JSON body with `prompt`, `language` (`English` or `Hindi`), and `duration_minutes` (3–6); returns a title, summary, narrator script, and estimated duration.
- `GET /api/voices` — returns the Google voice catalog available to `GEMINI_API_KEY`, including prebuilt and stored custom voices.
- `POST /api/generate-audio` — JSON body with `script` and `voice` (a voice ID returned by `/api/voices`; defaults to `Kore`); returns `202` and a `job_id`.
- `GET /api/generate-audio/{job_id}` — returns the job status, percentage, and current stage.
- `GET /api/generate-audio/{job_id}/result` — retrieves the completed single-voice MP3.

The backend uses `GEMINI_STORY_MODEL` (defaults to `gemini-3.5-flash-lite`) to write stories, `gemini-3.5-flash-lite` for media identification, and `gemini-3.8-flash-lite-tts` for speech. Story length is estimated from word count and a typical narration pace, so actual playback time can vary. Scripts can contain up to 12,000 characters. The voice selector is populated from the Google voice catalog for the configured API key. LAME encodes the WAV audio to MP3; no system FFmpeg installation is required. Set `GEMINI_STORY_MODEL` in `.env` or update `IDENTIFY_MODEL` or `VOICE_MODEL` in `app/main.py` to swap models. Missing/invalid keys, unsupported media, oversized uploads, and Gemini API errors return actionable HTTP errors.
