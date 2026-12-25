import base64
import io
import json
import logging
import os
import re
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Literal
from uuid import uuid4

import lameenc
from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, Field, ValidationError, field_validator
from starlette.concurrency import run_in_threadpool

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
IDENTIFY_MODEL = "gemini-3.5-flash-lite"
STORY_MODEL = os.getenv("GEMINI_STORY_MODEL", "gemini-3.5-flash-lite")
VOICE_MODEL = "gemini-3.8-flash-lite-tts"
MAX_SCRIPT_CHARS = 12_000
JOB_TTL_SECONDS = 30 * 60
VOICE_CATALOG_TTL_SECONDS = 5 * 60
SAMPLE_RATE = 24_000
SUPPORTED_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mpeg": "video/mpeg",
}

app = FastAPI(title="Media & Voice Studio")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
logger = logging.getLogger("uvicorn.error")


@dataclass
class AudioJob:
    status: Literal["queued", "running", "completed", "failed"]
    progress: int
    message: str
    created_at: float
    audio_data: bytes | None = None


audio_jobs: dict[str, AudioJob] = {}
audio_jobs_lock = Lock()
voice_catalog: list["VoiceOption"] | None = None
voice_catalog_expires_at = 0.0
voice_catalog_lock = Lock()
audio_job_executor = ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="voiceover-job"
)


class IdentificationResult(BaseModel):
    title: str
    identified_items: list[str] = Field(default_factory=list)
    summary: str
    voiceover_script: str


class AudioRequest(BaseModel):
    script: str = Field(min_length=1, max_length=MAX_SCRIPT_CHARS)
    voice: str = Field(default="Kore", min_length=1, max_length=256)

    @field_validator("script")
    @classmethod
    def script_must_contain_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Script cannot be empty.")
        return value

    @field_validator("voice")
    @classmethod
    def voice_must_contain_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Choose a narrator voice.")
        return value


class StoryRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    language: Literal["English", "Hindi"]
    duration_minutes: int = Field(ge=3, le=6)

    @field_validator("prompt")
    @classmethod
    def prompt_must_contain_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Story prompt cannot be empty.")
        return value


class StoryContent(BaseModel):
    title: str
    summary: str
    voiceover_script: str = Field(min_length=1, max_length=MAX_SCRIPT_CHARS)


class StoryResult(StoryContent):
    estimated_duration_minutes: float


class VoiceOption(BaseModel):
    id: str
    display_name: str
    description: str | None = None
    language_code: str | None = None
    accent: str | None = None
    type: str | None = None


class AudioJobAccepted(BaseModel):
    job_id: str


class AudioJobStatus(BaseModel):
    status: Literal["queued", "running", "completed", "failed"]
    progress: int
    message: str


def get_client() -> genai.Client:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        raise HTTPException(
            status_code=503,
            detail="GEMINI_API_KEY is not configured. Add it to your .env file and restart the server.",
        )
    return genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})


def api_error(error: errors.APIError) -> HTTPException:
    message = str(getattr(error, "message", error))
    if getattr(error, "code", None) in (401, 403) or (
        getattr(error, "code", None) == 400
        and ("api key" in message.lower() or "api_key_invalid" in message.lower())
    ):
        return HTTPException(
            status_code=401,
            detail="Gemini rejected the API key. Check that GEMINI_API_KEY is valid and enabled.",
        )
    return HTTPException(
        status_code=502,
        detail=f"Gemini API request failed: {message}",
    )


def parse_model_json(text: str) -> dict[str, Any]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
    try:
        result = json.loads(cleaned)
    except json.JSONDecodeError as error:
        raise HTTPException(
            status_code=502,
            detail="Gemini returned an unreadable identification result. Please try again.",
        ) from error
    if not isinstance(result, dict):
        raise HTTPException(
            status_code=502,
            detail="Gemini returned a result in an unexpected format. Please try again.",
        )
    return result


def identify_media(data: bytes, mime_type: str) -> IdentificationResult:
    prompt = (
        "Analyze the attached media. Identify its main subjects, objects, or sounds; "
        "include useful context without claiming details that are not evident. "
        "Write a concise, engaging voiceover script based on the media. "
        "Return only JSON with exactly these fields: title (string), "
        "identified_items (array of strings), summary (string), "
        "voiceover_script (string)."
    )
    try:
        client = get_client()
        # Send prompt and media together; change IDENTIFY_MODEL to swap the analysis model.
        response = client.models.generate_content(
            model=IDENTIFY_MODEL,
            contents=[
                prompt,
                types.Part.from_bytes(data=data, mime_type=mime_type),
            ],
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
    except errors.APIError as error:
        raise api_error(error) from error

    text = response.text
    if not text:
        raise HTTPException(
            status_code=502, detail="Gemini returned an empty identification result."
        )
    result = parse_model_json(text)
    try:
        return IdentificationResult.model_validate(result)
    except ValidationError as error:
        raise HTTPException(
            status_code=502,
            detail="Gemini's identification result did not match the expected format.",
        ) from error


def generate_story(request: StoryRequest) -> StoryResult:
    words_per_minute = 135 if request.language == "English" else 115
    target_words = request.duration_minutes * words_per_minute

    prompt = (
        "Write an immersive, engaging story in a third-person storytelling style, "
        "like a professional YouTube horror story, suspense story, fantasy story, "
        "or moral story narrator telling an audience a compelling tale. "
        "The narrator must tell the story from an outside perspective, describing "
        "the characters, their actions, emotions, surroundings, and experiences. "
        "Use natural third-person narration such as he, she, they, and the character's "
        "names. Never address the listener directly or make the listener a character "
        "in the story. Avoid interactive choices or phrases such as 'what would you do?' "
        "Make the storytelling feel like someone is narrating a fascinating story "
        "to an audience on YouTube. Begin with a powerful hook that immediately "
        "creates curiosity. Build the story gradually with engaging events, emotional "
        "moments, suspense, twists, and meaningful developments. Maintain a natural "
        "flow between scenes and paragraphs so the story never feels disconnected "
        "or repetitive. "
        "For horror and suspense stories, build tension gradually and use mystery, "
        "unexpected revelations, and a satisfying or haunting ending. "
        "For moral stories, naturally develop the characters and events so the "
        "moral lesson emerges through the story rather than being forced. "
        "For fantasy and adventure stories, create an immersive world with memorable "
        "characters and a compelling storyline. "
        "Do not add speaker labels, dialogue character names as prefixes, markdown, "
        "chapter headings, production notes, or sound-effect directions. "
        "Natural character dialogue inside the narration is allowed. "
        "Keep the voiceover_script as a clean spoken transcript, but add a few "
        "purposeful inline vocal tags in angle brackets to make emotional moments "
        "more expressive. Use supported vocal tags such as <gasp>, <sigh>, "
        "<laugh>, <breath>, and <short pause> only where a human narrator would "
        "naturally use them. Do not overuse tags, replace spoken words with them, "
        "or add non-vocal sound-effect tags. "
        f"Write the entire story in {request.language}. "
        f"Aim for approximately {target_words} spoken words, suitable for "
        f"{request.duration_minutes} minutes of natural narration. "
        "Keep the story between 3 and 6 minutes in spoken length. "
        "Make the story coherent, vivid, age-appropriate, emotionally engaging, "
        "and faithful to the user's idea. Avoid unnecessary filler and rushed endings. "
        "Return only valid JSON with exactly these fields: "
        "title (string), summary (string), voiceover_script (string)."
    )

    try:
        client = get_client()
        response = client.models.generate_content(
            model=STORY_MODEL,
            contents=[prompt, f"Story idea:\n{request.prompt}"],
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
    except errors.APIError as error:
        raise api_error(error) from error

    if not response.text:
        raise HTTPException(status_code=502, detail="Gemini returned an empty story.")
    try:
        story = StoryContent.model_validate(parse_model_json(response.text))
    except (ValidationError, HTTPException) as error:
        raise HTTPException(
            status_code=502,
            detail="Gemini returned an invalid story. Please try generating it again.",
        ) from error

    word_count = len(story.voiceover_script.split())
    return StoryResult(
        **story.model_dump(),
        estimated_duration_minutes=round(word_count / words_per_minute, 1),
    )


def wav_to_pcm(wav_data: bytes) -> bytes:
    try:
        with wave.open(io.BytesIO(wav_data), "rb") as wav_file:
            if (
                wav_file.getnchannels() != 1
                or wav_file.getsampwidth() != 2
                or wav_file.getframerate() != SAMPLE_RATE
                or wav_file.getcomptype() != "NONE"
            ):
                raise HTTPException(
                    status_code=502,
                    detail="Gemini returned audio in an unsupported format.",
                )
            return wav_file.readframes(wav_file.getnframes())
    except (wave.Error, EOFError) as error:
        raise HTTPException(
            status_code=502, detail="Gemini returned invalid WAV audio."
        ) from error


def pcm_to_mp3(pcm: bytes) -> bytes:
    if not pcm:
        raise HTTPException(status_code=502, detail="Gemini returned empty audio.")
    encoder = lameenc.Encoder()
    encoder.set_bit_rate(192)
    encoder.set_in_sample_rate(SAMPLE_RATE)
    encoder.set_channels(1)
    encoder.set_quality(2)
    return bytes(encoder.encode(pcm) + encoder.flush())


def response_audio_to_pcm(response: Any) -> bytes:
    audio = getattr(response, "output_audio", None)
    encoded_audio = getattr(audio, "data", None)
    if not encoded_audio:
        raise HTTPException(
            status_code=502, detail="Gemini did not return narration audio."
        )
    try:
        return wav_to_pcm(base64.b64decode(encoded_audio, validate=True))
    except ValueError as error:
        raise HTTPException(
            status_code=502, detail="Gemini returned invalid encoded audio."
        ) from error


def add_voice_tags(script: str) -> str:
    return re.sub(
        r"(?<!<short pause>)\r?\n[ \t]*\r?\n+",
        "\n<short pause>\n",
        script.strip(),
    )


def list_available_voices(force_refresh: bool = False) -> list[VoiceOption]:
    global voice_catalog, voice_catalog_expires_at
    now = time.monotonic()
    with voice_catalog_lock:
        if (
            not force_refresh
            and voice_catalog is not None
            and now < voice_catalog_expires_at
        ):
            return list(voice_catalog)

    client = get_client()
    voices: list[VoiceOption] = []
    page_token: str | None = None
    try:
        while True:
            page_options: dict[str, Any] = {"page_size": 1000}
            if page_token:
                page_options["page_token"] = page_token
            response = client.voices.list(**page_options)
            for voice in getattr(response, "voices", None) or []:
                voice_id = getattr(voice, "id", None) or getattr(voice, "name", None)
                if not isinstance(voice_id, str) or not voice_id.strip():
                    continue
                voice_id = voice_id.strip()
                display_name = getattr(voice, "display_name", None) or voice_id
                voices.append(
                    VoiceOption(
                        id=voice_id,
                        display_name=str(display_name),
                        description=getattr(voice, "description", None),
                        language_code=getattr(voice, "language_code", None),
                        accent=getattr(voice, "accent", None),
                        type=getattr(voice, "type", None),
                    )
                )
            page_token = getattr(response, "next_page_token", None)
            if not page_token:
                break
    except errors.APIError as error:
        raise api_error(error) from error
    with voice_catalog_lock:
        voice_catalog = voices
        voice_catalog_expires_at = time.monotonic() + VOICE_CATALOG_TTL_SECONDS
    return voices


def synthesize_script(client: genai.Client, script: str, voice: str) -> bytes:
    try:
        response = client.interactions.create(
            model=VOICE_MODEL,
            input=[
                {
                    "type": "user_input",
                    "content": [
                        {
                            "type": "text",
                            "text": add_voice_tags(script),
                            "annotations": [
                                {
                                    "type": "speech_metadata",
                                    "style": (
                                        "Expressive audiobook narration with clear "
                                        "articulation, natural pacing, and emotionally "
                                        "responsive delivery that follows the story."
                                    ),
                                }
                            ],
                        }
                    ],
                }
            ],
            response_format={"type": "audio"},
            generation_config={"speech_config": [{"voice": voice}]},
        )
    except errors.APIError as error:
        raise api_error(error) from error
    return response_audio_to_pcm(response)


def generate_voiceover(
    script: str,
    voice: str,
    progress_callback: Callable[[int, str], None] | None = None,
) -> bytes:
    client = get_client()
    if progress_callback:
        progress_callback(15, "Sending the full script for single-voice narration...")
    pcm_data = synthesize_script(client, script, voice)
    if progress_callback:
        progress_callback(85, "Narration ready. Encoding the MP3...")
    return pcm_to_mp3(pcm_data)


def update_audio_job(job_id: str, **updates: Any) -> None:
    with audio_jobs_lock:
        job = audio_jobs.get(job_id)
        if job is not None:
            for name, value in updates.items():
                setattr(job, name, value)


def run_audio_job(job_id: str, script: str, voice: str) -> None:
    logger.info("Voiceover job %s started.", job_id)
    update_audio_job(
        job_id,
        status="running",
        progress=5,
        message=f"Preparing {voice} for single-narrator audio...",
    )

    def report_progress(progress: int, message: str) -> None:
        update_audio_job(job_id, progress=progress, message=message)
        logger.info("Voiceover job %s: %s (%d%%)", job_id, message, progress)

    try:
        audio_data = generate_voiceover(
            script, voice, progress_callback=report_progress
        )
    except HTTPException as error:
        message = str(error.detail)
        update_audio_job(job_id, status="failed", message=message)
        logger.error("Voiceover job %s failed: %s", job_id, message)
        return
    except Exception:
        update_audio_job(
            job_id,
            status="failed",
            message="An unexpected server error stopped audio generation. Check the server terminal.",
        )
        logger.exception("Voiceover job %s failed unexpectedly.", job_id)
        return

    update_audio_job(
        job_id,
        status="completed",
        progress=100,
        message="Voiceover ready.",
        audio_data=audio_data,
    )
    logger.info("Voiceover job %s completed.", job_id)


def remove_expired_audio_jobs() -> None:
    now = time.monotonic()
    with audio_jobs_lock:
        expired = [
            job_id
            for job_id, job in audio_jobs.items()
            if job.status in ("completed", "failed")
            and now - job.created_at > JOB_TTL_SECONDS
        ]
        for job_id in expired:
            del audio_jobs[job_id]


@app.get("/")
def home() -> FileResponse:
    return FileResponse(ROOT / "static" / "index.html")


@app.post("/api/identify", response_model=IdentificationResult)
async def identify(file: UploadFile = File(...)) -> IdentificationResult:
    extension = Path(file.filename or "").suffix.lower()
    mime_type = SUPPORTED_TYPES.get(extension)
    if not mime_type:
        raise HTTPException(
            status_code=415,
            detail="Unsupported file type. Upload an image, audio file, or short video.",
        )

    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="The uploaded file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413, detail="File is too large. Maximum upload size is 20 MB."
        )

    return await run_in_threadpool(identify_media, data, mime_type)


@app.post("/api/generate-story", response_model=StoryResult)
async def create_story(request: StoryRequest) -> StoryResult:
    return await run_in_threadpool(generate_story, request)


@app.get("/api/voices", response_model=list[VoiceOption])
async def get_voices() -> list[VoiceOption]:
    return await run_in_threadpool(list_available_voices, True)


@app.post("/api/generate-audio", response_model=AudioJobAccepted, status_code=202)
async def create_audio_job(
    request: AudioRequest,
) -> AudioJobAccepted:
    available_voices = await run_in_threadpool(list_available_voices)
    if not any(voice.id == request.voice for voice in available_voices):
        raise HTTPException(
            status_code=422,
            detail="Choose a narrator voice returned by GET /api/voices.",
        )
    remove_expired_audio_jobs()
    job_id = uuid4().hex
    with audio_jobs_lock:
        audio_jobs[job_id] = AudioJob(
            status="queued",
            progress=0,
            message="Waiting to start...",
            created_at=time.monotonic(),
        )
    logger.info("Voiceover job %s queued.", job_id)
    audio_job_executor.submit(
        run_audio_job, job_id, request.script, request.voice
    )
    return AudioJobAccepted(job_id=job_id)


@app.get("/api/generate-audio/{job_id}", response_model=AudioJobStatus)
async def audio_job_status(job_id: str) -> AudioJobStatus:
    with audio_jobs_lock:
        job = audio_jobs.get(job_id)
        if job is None:
            raise HTTPException(
                status_code=404, detail="Voiceover job not found or expired."
            )
        return AudioJobStatus(
            status=job.status, progress=job.progress, message=job.message
        )


@app.get("/api/generate-audio/{job_id}/result")
async def audio_job_result(job_id: str) -> Response:
    with audio_jobs_lock:
        job = audio_jobs.get(job_id)
        if job is None:
            raise HTTPException(
                status_code=404, detail="Voiceover job not found or expired."
            )
        if job.status != "completed" or job.audio_data is None:
            raise HTTPException(
                status_code=409, detail="Voiceover job is not complete yet."
            )
        audio_data = job.audio_data
        del audio_jobs[job_id]

    return Response(
        content=audio_data,
        media_type="audio/mpeg",
        headers={
            "Content-Disposition": 'attachment; filename="voiceover.mp3"',
        },
    )
