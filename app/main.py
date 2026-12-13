import base64
import io
import json
import logging
import os
import re
import tempfile
import time
import wave
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections.abc import Sequence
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
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
IDENTIFY_MODEL = "gemini-3.5-flash-lite"
SCRIPT_MODEL = "gemini-3.5-flash-lite"
VOICE_MODEL = "gemini-3.8-flash-lite-tts"
MAX_SCRIPT_TURNS = 32
MAX_SPEAKERS = 8
JOB_TTL_SECONDS = 30 * 60
SAMPLE_RATE = 24_000
VOICE_TEMP_ROOT = ROOT / "vertu voice"
TTS_VOICES = (
    "Zephyr", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Aoede",
    "Callirrhoe", "Autonoe", "Enceladus", "Iapetus", "Umbriel", "Algieba",
    "Despina", "Erinome", "Algenib", "Rasalgethi", "Laomedeia", "Achernar",
    "Alnilam", "Schedar", "Gacrux", "Pulcherrima", "Achird", "Zubenelgenubi",
    "Vindemiatrix", "Sadachbia", "Sadaltager", "Sulafat",
)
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

load_dotenv(ROOT / ".env")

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
    cast: list[dict[str, str]] | None = None


audio_jobs: dict[str, AudioJob] = {}
audio_jobs_lock = Lock()
audio_job_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="voiceover-job")


class IdentificationResult(BaseModel):
    title: str
    identified_items: list[str] = Field(default_factory=list)
    summary: str
    voiceover_script: str


class AudioRequest(BaseModel):
    script: str = Field(min_length=1, max_length=5000)

    @field_validator("script")
    @classmethod
    def script_must_contain_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Script cannot be empty.")
        return value


class AudioJobAccepted(BaseModel):
    job_id: str


class AudioJobStatus(BaseModel):
    status: Literal["queued", "running", "completed", "failed"]
    progress: int
    message: str


class Speaker(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    role: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=180)
    voice: str


class ScriptTurn(BaseModel):
    speaker: str
    text: str = Field(min_length=1, max_length=5000)
    style: str = Field(min_length=1, max_length=120)


class ScriptVoicePlan(BaseModel):
    cast: list[Speaker]
    turns: list[ScriptTurn]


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
        # Send prompt and media together; change IDENTIFY_MODEL to swap the analysis model.
        response = get_client().models.generate_content(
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
        raise HTTPException(status_code=502, detail="Gemini returned an empty identification result.")
    result = parse_model_json(text)
    try:
        return IdentificationResult.model_validate(result)
    except ValidationError as error:
        raise HTTPException(
            status_code=502,
            detail="Gemini's identification result did not match the expected format.",
        ) from error


def plan_script(client: genai.Client, script: str) -> ScriptVoicePlan:
    prompt = (
        "Prepare this script for a narrated audio performance. Identify the narrator and any "
        "speaking characters, split it into ordered spoken turns, and assign each speaker one "
        "consistent Gemini voice. If the script is plain narration, create one Narrator speaker "
        "and keep all words in its turns. Infer dialogue speakers from labels and context; do not "
        "invent dialogue or omit script content. Keep each turn's spoken text verbatim, without "
        "speaker labels or stage directions. Give each speaker a concise role and vocal description. "
        "Choose the best fitting voice for each speaker from this exact list: "
        f"{', '.join(TTS_VOICES)}. Write a brief delivery style for every turn. "
        "Return only JSON matching {cast:[{name,role,description,voice}],"
        "turns:[{speaker,text,style}]}."
    )
    try:
        # Analyze the script first so every turn gets a consistent role, voice, and delivery.
        response = client.models.generate_content(
            model=SCRIPT_MODEL,
            contents=[prompt, f"Script:\n{script}"],
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
    except errors.APIError as error:
        raise api_error(error) from error

    if not response.text:
        raise HTTPException(status_code=502, detail="Gemini returned an empty voice plan.")
    try:
        plan = ScriptVoicePlan.model_validate(parse_model_json(response.text))
    except (ValidationError, HTTPException) as error:
        raise HTTPException(
            status_code=502,
            detail="Gemini returned an invalid voice plan. Please try generating the audio again.",
        ) from error

    if not plan.cast or len(plan.cast) > MAX_SPEAKERS:
        raise HTTPException(
            status_code=422,
            detail=f"The script must have between 1 and {MAX_SPEAKERS} speakers.",
        )
    if not plan.turns or len(plan.turns) > MAX_SCRIPT_TURNS:
        raise HTTPException(
            status_code=422,
            detail=f"The script must produce between 1 and {MAX_SCRIPT_TURNS} spoken turns.",
        )
    names = [speaker.name for speaker in plan.cast]
    if len(set(names)) != len(names):
        raise HTTPException(status_code=502, detail="Gemini assigned duplicate speaker names in its voice plan.")
    if any(speaker.voice not in TTS_VOICES for speaker in plan.cast):
        raise HTTPException(status_code=502, detail="Gemini selected an unsupported voice. Please try again.")
    if any(turn.speaker not in names for turn in plan.turns):
        raise HTTPException(status_code=502, detail="Gemini's voice plan references an unknown speaker.")
    return plan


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
        raise HTTPException(status_code=502, detail="Gemini returned invalid WAV audio.") from error


def merge_pcm_to_mp3(chunks: Sequence[bytes]) -> bytes:
    if not chunks or any(not chunk for chunk in chunks):
        raise HTTPException(status_code=502, detail="Gemini did not return audio for every script turn.")

    pcm = bytearray()
    silence = bytes(int(SAMPLE_RATE * 0.18) * 2)
    for index, chunk in enumerate(chunks):
        if index:
            pcm.extend(silence)
        pcm.extend(chunk)

    encoder = lameenc.Encoder()
    encoder.set_bit_rate(192)
    encoder.set_in_sample_rate(SAMPLE_RATE)
    encoder.set_channels(1)
    encoder.set_quality(2)
    return bytes(encoder.encode(bytes(pcm)) + encoder.flush())


def merge_pcm_files_to_mp3(paths: Sequence[Path]) -> bytes:
    if not paths:
        raise HTTPException(status_code=502, detail="Gemini did not return any voice tracks.")

    encoder = lameenc.Encoder()
    encoder.set_bit_rate(192)
    encoder.set_in_sample_rate(SAMPLE_RATE)
    encoder.set_channels(1)
    encoder.set_quality(2)
    output = bytearray()
    silence = bytes(int(SAMPLE_RATE * 0.18) * 2)

    for index, path in enumerate(paths):
        if not path.is_file() or path.stat().st_size == 0:
            raise HTTPException(status_code=502, detail="A generated voice track is missing or empty.")
        if index:
            output.extend(encoder.encode(silence))
        with path.open("rb") as audio_file:
            while chunk := audio_file.read(64 * 1024):
                output.extend(encoder.encode(chunk))

    output.extend(encoder.flush())
    return bytes(output)


def response_audio_to_pcm(response: Any, speaker_name: str) -> bytes:
    audio = getattr(response, "output_audio", None)
    encoded_audio = getattr(audio, "data", None)
    if not encoded_audio:
        raise HTTPException(
            status_code=502,
            detail=f"Gemini did not return audio for {speaker_name}'s voice track.",
        )
    try:
        return wav_to_pcm(base64.b64decode(encoded_audio, validate=True))
    except ValueError as error:
        raise HTTPException(status_code=502, detail="Gemini returned invalid encoded audio.") from error


def synthesize_turn(client: genai.Client, turn: ScriptTurn, speaker: Speaker) -> bytes:
    try:
        response = client.interactions.create(
            model=VOICE_MODEL,
            input=[{
                "type": "user_input",
                "content": [{
                    "type": "text",
                    "text": turn.text,
                    "annotations": [{
                        "type": "speech_metadata",
                        "style": turn.style,
                    }],
                }],
            }],
            response_format={"type": "audio"},
            generation_config={"speech_config": [{"voice": speaker.voice}]},
        )
    except errors.APIError as error:
        raise api_error(error) from error
    return response_audio_to_pcm(response, speaker.name)


def synthesize_cast_together(client: genai.Client, plan: ScriptVoicePlan) -> bytes:
    has_multiple_speakers = len(plan.cast) > 1
    content = []
    for turn in plan.turns:
        speech_metadata = {
            "type": "speech_metadata",
            "style": turn.style,
        }
        if has_multiple_speakers:
            speech_metadata["speaker"] = turn.speaker
        content.append({
            "type": "text",
            "text": turn.text,
            "annotations": [speech_metadata],
        })

    if has_multiple_speakers:
        speech_config: dict[str, Any] = {
            "speakers": [
                {"speaker": speaker.name, "voice": speaker.voice}
                for speaker in plan.cast
            ],
        }
    else:
        speech_config = [{"voice": plan.cast[0].voice}]

    try:
        # Send the complete ordered script in one Gemini TTS request for synchronized multi-speaker audio.
        response = client.interactions.create(
            model=VOICE_MODEL,
            input=[{"type": "user_input", "content": content}],
            response_format={"type": "audio"},
            generation_config={"speech_config": speech_config},
        )
    except errors.APIError as error:
        raise api_error(error) from error
    return response_audio_to_pcm(response, "combined cast")


def generate_voiceover(
    script: str,
    progress_callback: Callable[[int, str], None] | None = None,
) -> tuple[bytes, list[dict[str, str]]]:
    client = get_client()
    plan = plan_script(client, script)
    speakers = {speaker.name: speaker for speaker in plan.cast}
    total_turns = len(plan.turns)

    if progress_callback:
        progress_callback(12, f"Voice cast ready. Preparing {total_turns} spoken part(s).")

    VOICE_TEMP_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="voice-job-", dir=VOICE_TEMP_ROOT) as temp_dir:
        temp_path = Path(temp_dir)
        track_paths = [temp_path / f"turn-{index:03}.pcm" for index in range(total_turns)]

        if len(plan.cast) <= 2:
            if progress_callback:
                progress_callback(
                    20,
                    "Rendering the complete script as synchronized voice tracks...",
                )
            pcm_data = synthesize_cast_together(client, plan)
            track_paths[0].write_bytes(pcm_data)
            del pcm_data
            if progress_callback:
                progress_callback(
                    84,
                    "All narrator and character tracks are ready.",
                )
        else:
            if progress_callback:
                progress_callback(
                    15,
                    f"Rendering {total_turns} turns in parallel (up to 4 at once)...",
                )
            completed_turns = 0
            ordered_turns = sorted(
                enumerate(plan.turns),
                key=lambda indexed_turn: len(indexed_turn[1].text),
                reverse=True,
            )
            with ThreadPoolExecutor(max_workers=min(4, total_turns)) as executor:
                future_turns = {
                    executor.submit(synthesize_turn, client, turn, speakers[turn.speaker]): (index, turn)
                    for index, turn in ordered_turns
                }
                for completed_future in as_completed(future_turns):
                    index, turn = future_turns.pop(completed_future)
                    track_paths[index].write_bytes(completed_future.result())
                    completed_turns += 1
                    if progress_callback:
                        progress_callback(
                            15 + int(completed_turns / total_turns * 68),
                            f"Rendered {turn.speaker}'s turn ({completed_turns} of {total_turns}).",
                        )

        if progress_callback:
            progress_callback(88, "Arranging the voice tracks and encoding the MP3...")
        mp3_data = merge_pcm_files_to_mp3(track_paths[:1] if len(plan.cast) <= 2 else track_paths)

    cast = [
        {
            "name": speaker.name,
            "role": speaker.role,
            "description": speaker.description,
            "voice": speaker.voice,
        }
        for speaker in plan.cast
    ]
    return mp3_data, cast


def update_audio_job(job_id: str, **updates: Any) -> None:
    with audio_jobs_lock:
        job = audio_jobs.get(job_id)
        if job is not None:
            for name, value in updates.items():
                setattr(job, name, value)


def run_audio_job(job_id: str, script: str) -> None:
    logger.info("Voiceover job %s started.", job_id)
    update_audio_job(job_id, status="running", progress=5, message="Analyzing the script and selecting voices...")

    def report_progress(progress: int, message: str) -> None:
        update_audio_job(job_id, progress=progress, message=message)
        logger.info("Voiceover job %s: %s (%d%%)", job_id, message, progress)

    try:
        audio_data, cast = generate_voiceover(script, progress_callback=report_progress)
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
        cast=cast,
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
        raise HTTPException(status_code=413, detail="File is too large. Maximum upload size is 20 MB.")

    return await run_in_threadpool(identify_media, data, mime_type)


@app.post("/api/generate-audio", response_model=AudioJobAccepted, status_code=202)
async def create_audio_job(
    request: AudioRequest,
) -> AudioJobAccepted:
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
    audio_job_executor.submit(run_audio_job, job_id, request.script)
    return AudioJobAccepted(job_id=job_id)


@app.get("/api/generate-audio/{job_id}", response_model=AudioJobStatus)
async def audio_job_status(job_id: str) -> AudioJobStatus:
    with audio_jobs_lock:
        job = audio_jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Voiceover job not found or expired.")
        return AudioJobStatus(status=job.status, progress=job.progress, message=job.message)


@app.get("/api/generate-audio/{job_id}/result")
async def audio_job_result(job_id: str) -> Response:
    with audio_jobs_lock:
        job = audio_jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Voiceover job not found or expired.")
        if job.status != "completed" or job.audio_data is None or job.cast is None:
            raise HTTPException(status_code=409, detail="Voiceover job is not complete yet.")
        audio_data = job.audio_data
        cast = job.cast
        del audio_jobs[job_id]

    cast_header = base64.urlsafe_b64encode(
        json.dumps(cast, ensure_ascii=True).encode("utf-8")
    ).decode("ascii")
    return Response(
        content=audio_data,
        media_type="audio/mpeg",
        headers={
            "Content-Disposition": 'attachment; filename="voiceover.mp3"',
            "X-Voice-Cast": cast_header,
        },
    )
