import base64
import json
import time
import unittest
import wave
from io import BytesIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import (
    app,
    AudioJob,
    AudioRequest,
    StoryRequest,
    audio_jobs,
    audio_jobs_lock,
    identify_media,
    generate_voiceover,
    pcm_to_mp3,
    run_audio_job,
    wav_to_pcm,
)


class FakeInteractions:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> SimpleNamespace:
        self.requests.append(kwargs)
        voice = kwargs["generation_config"]["speech_config"][0]["voice"]
        sample = ord(voice[0]) & 0xFF
        wav_data = make_wav(bytes([sample]) * 2400, 24_000)
        encoded = base64.b64encode(wav_data).decode("ascii")
        return SimpleNamespace(output_audio=SimpleNamespace(data=encoded))


class FakeClient:
    def __init__(self) -> None:
        self.interactions = FakeInteractions()
        self.voices = FakeVoices()


class FakeStoryModels:
    def __init__(self) -> None:
        self.request: dict[str, Any] | None = None
        self.client_closed = False

    def generate_content(self, **kwargs: Any) -> SimpleNamespace:
        if self.client_closed:
            raise RuntimeError("The fake Gemini client closed before the request.")
        self.request = kwargs
        story = " ".join(["story"] * 405)
        return SimpleNamespace(
            text=json.dumps({
                "title": "The Hidden Garden",
                "summary": "A narrator-led story about a secret garden.",
                "voiceover_script": story,
            })
        )


class FakeVoices:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def list(self, **kwargs: Any) -> SimpleNamespace:
        self.requests.append(kwargs)
        if kwargs.get("page_token") == "next":
            return SimpleNamespace(
                voices=[
                    SimpleNamespace(
                        id="voice_custom",
                        display_name="My Custom Voice",
                        description="A warm custom narrator.",
                        language_code="en-US",
                        accent="American",
                        type="prompted",
                    )
                ],
                next_page_token=None,
            )
        return SimpleNamespace(
            voices=[
                SimpleNamespace(
                    id="Kore",
                    display_name="Kore",
                    description="Firm",
                    language_code="en-US",
                    accent="American",
                    type="prebuilt",
                ),
                SimpleNamespace(
                    id="Puck",
                    display_name="Puck",
                    description="Upbeat",
                    language_code="en-US",
                    accent="American",
                    type="prebuilt",
                ),
            ],
            next_page_token="next",
        )


class FakeVoiceClient:
    def __init__(self) -> None:
        self.voices = FakeVoices()


class FakeClosingClient:
    def __init__(self, models: Any) -> None:
        self.models = models

    def __del__(self) -> None:
        self.models.client_closed = True


def make_wav(pcm: bytes, sample_rate: int) -> bytes:
    output = BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm)
    return output.getvalue()


class AudioOutputTests(unittest.TestCase):
    def test_whitespace_only_script_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            AudioRequest(script="   ", voice="Kore")

    def test_audio_request_accepts_dynamic_voice_ids_and_rejects_blank(self) -> None:
        self.assertEqual(AudioRequest(script="A short script.").voice, "Kore")
        self.assertEqual(
            AudioRequest(script="A short script.", voice="voice_custom").voice,
            "voice_custom",
        )
        with self.assertRaises(ValidationError):
            AudioRequest(script="A short script.", voice="   ")

    def test_story_request_validates_language_and_duration(self) -> None:
        request = StoryRequest(
            prompt="A secret garden",
            language="English",
            duration_minutes=4,
        )
        self.assertEqual(request.prompt, "A secret garden")
        with self.assertRaises(ValidationError):
            StoryRequest(prompt="A secret garden", language="French", duration_minutes=4)
        with self.assertRaises(ValidationError):
            StoryRequest(prompt="A secret garden", language="Hindi", duration_minutes=7)

    def test_story_generation_uses_selected_language_and_duration(self) -> None:
        models = FakeStoryModels()
        request = StoryRequest(
            prompt="A secret garden",
            language="English",
            duration_minutes=3,
        )

        with TestClient(app) as http_client, patch(
            "app.main.get_client",
            side_effect=lambda: FakeClosingClient(models),
        ):
            response = http_client.post(
                "/api/generate-story",
                json={
                    "prompt": request.prompt,
                    "language": request.language,
                    "duration_minutes": request.duration_minutes,
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["title"], "The Hidden Garden")
        self.assertEqual(response.json()["estimated_duration_minutes"], 3.0)
        self.assertEqual(models.request["model"], "gemini-3.5-flash-lite")
        self.assertIn("English", models.request["contents"][0])
        self.assertIn("405 spoken words", models.request["contents"][0])
        self.assertIn("<gasp>", models.request["contents"][0])
        self.assertIn("non-vocal sound-effect tags", models.request["contents"][0])

    def test_voices_route_returns_google_voice_catalog_across_pages(self) -> None:
        client = FakeVoiceClient()
        with TestClient(app) as http_client, patch(
            "app.main.get_client",
            return_value=client,
        ):
            response = http_client.get("/api/voices")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [voice["id"] for voice in response.json()],
            ["Kore", "Puck", "voice_custom"],
        )
        self.assertEqual(response.json()[2]["display_name"], "My Custom Voice")
        self.assertEqual(client.voices.requests, [
            {"page_size": 1000},
            {"page_size": 1000, "page_token": "next"},
        ])

    def test_media_identification_keeps_gemini_client_open_for_request(self) -> None:
        class FakeIdentifyModels:
            client_closed = False

            def generate_content(self, **_: Any) -> SimpleNamespace:
                if self.client_closed:
                    raise RuntimeError("The fake Gemini client closed before the request.")
                return SimpleNamespace(text=json.dumps({
                    "title": "A test image",
                    "identified_items": ["A tree"],
                    "summary": "A tree in a garden.",
                    "voiceover_script": "A tree stands in a garden.",
                }))

        models = FakeIdentifyModels()
        with patch(
            "app.main.get_client",
            side_effect=lambda: FakeClosingClient(models),
        ):
            result = identify_media(b"image bytes", "image/png")

        self.assertEqual(result.title, "A test image")

    def test_wav_round_trip_preserves_pcm(self) -> None:
        pcm = bytes(2400)
        self.assertEqual(wav_to_pcm(make_wav(pcm, 24_000)), pcm)

    def test_wav_rejects_unsupported_sample_rate(self) -> None:
        with self.assertRaises(HTTPException):
            wav_to_pcm(make_wav(bytes(2200), 22_050))

    def test_pcm_to_mp3_encodes_single_narration(self) -> None:
        mp3 = pcm_to_mp3(bytes(4800))
        self.assertGreater(len(mp3), 100)
        self.assertEqual(mp3[0], 0xFF)
        self.assertEqual(mp3[1] & 0xE0, 0xE0)

    def test_empty_pcm_is_rejected(self) -> None:
        with self.assertRaises(HTTPException):
            pcm_to_mp3(b"")

    def test_voiceover_uses_selected_voice_and_sends_one_tagged_script(self) -> None:
        client = FakeClient()
        script = "The door opens.\n\n<cough> A voice answers."
        with patch("app.main.get_client", return_value=client):
            mp3_data = generate_voiceover(script, "Aoede")

        self.assertEqual(len(client.interactions.requests), 1)
        request = client.interactions.requests[0]
        self.assertEqual(
            request["generation_config"]["speech_config"],
            [{"voice": "Aoede"}],
        )
        content = request["input"][0]["content"]
        self.assertEqual(len(content), 1)
        self.assertEqual(
            content[0]["text"],
            "The door opens.\n<short pause>\n<cough> A voice answers.",
        )
        self.assertEqual(content[0]["annotations"][0]["type"], "speech_metadata")
        self.assertTrue(mp3_data.startswith(b"\xff"))

    def test_audio_job_records_progress_and_completed_mp3(self) -> None:
        job_id = "audio-job-test"
        with audio_jobs_lock:
            audio_jobs[job_id] = AudioJob(
                status="queued",
                progress=0,
                message="Waiting to start...",
                created_at=0,
            )
        try:
            with patch("app.main.get_client", return_value=FakeClient()):
                run_audio_job(job_id, "The door opens.", "Charon")

            with audio_jobs_lock:
                job = audio_jobs[job_id]
                self.assertEqual(job.status, "completed")
                self.assertEqual(job.progress, 100)
                self.assertEqual(job.message, "Voiceover ready.")
                self.assertIsNotNone(job.audio_data)
        finally:
            with audio_jobs_lock:
                audio_jobs.pop(job_id, None)

    def test_audio_job_routes_return_progress_then_mp3(self) -> None:
        client = FakeClient()
        script = "Narrator: The door opens."

        with TestClient(app) as http_client:
            with patch("app.main.get_client", return_value=client):
                rejected = http_client.post(
                    "/api/generate-audio",
                    json={"script": script, "voice": "Unknown"},
                )
                self.assertEqual(rejected.status_code, 422)

                accepted = http_client.post(
                    "/api/generate-audio",
                    json={"script": script, "voice": "Puck"},
                )
                self.assertEqual(accepted.status_code, 202)
                job_id = accepted.json()["job_id"]
                deadline = time.monotonic() + 5
                while True:
                    status = http_client.get(f"/api/generate-audio/{job_id}")
                    status_data = status.json()
                    if status_data["status"] in ("completed", "failed"):
                        break
                    if time.monotonic() >= deadline:
                        self.fail("Voiceover job did not finish in time.")
                    time.sleep(0.01)

                self.assertEqual(status_data["status"], "completed")
                self.assertEqual(status_data["progress"], 100)
                self.assertEqual(
                    client.interactions.requests[0]["generation_config"]["speech_config"],
                    [{"voice": "Puck"}],
                )
                result = http_client.get(f"/api/generate-audio/{job_id}/result")
                self.assertEqual(result.headers["content-type"], "audio/mpeg")
                self.assertEqual(
                    result.headers["content-disposition"],
                    'attachment; filename="voiceover.mp3"',
                )
                self.assertGreater(len(result.content), 100)
                self.assertNotIn("x-voice-cast", result.headers)
                self.assertEqual(http_client.get(f"/api/generate-audio/{job_id}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
