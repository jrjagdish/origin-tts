import base64
import json
import threading
import time
import unittest
import wave
from io import BytesIO
from pathlib import Path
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
    audio_jobs,
    audio_jobs_lock,
    generate_voiceover,
    merge_pcm_to_mp3,
    run_audio_job,
    wav_to_pcm,
    VOICE_TEMP_ROOT,
)


class FakeModels:
    def __init__(self, plan: dict[str, object] | None = None) -> None:
        self.plan = plan or {
            "cast": [
                {
                    "name": "Narrator",
                    "role": "Narrator",
                    "description": "Steady and warm",
                    "voice": "Kore",
                },
                {
                    "name": "Mira",
                    "role": "Explorer",
                    "description": "Curious and bright",
                    "voice": "Aoede",
                },
            ],
            "turns": [
                {"speaker": "Narrator", "text": "The door opens.", "style": "Calm"},
                {"speaker": "Mira", "text": "We made it!", "style": "Excited"},
            ],
        }

    def generate_content(self, **_: object) -> SimpleNamespace:
        return SimpleNamespace(text=json.dumps(self.plan))


class FakeInteractions:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.active_requests = 0
        self.max_concurrent_requests = 0

    def create(self, **kwargs: Any) -> SimpleNamespace:
        with self.lock:
            self.requests.append(kwargs)
            self.active_requests += 1
            self.max_concurrent_requests = max(self.max_concurrent_requests, self.active_requests)
        try:
            time.sleep(0.02)
            generation_config = kwargs["generation_config"]
            speech_config = generation_config["speech_config"]
            voices = speech_config if isinstance(speech_config, list) else speech_config["speakers"]
            sample = ord(voices[0]["voice"][0]) & 0xFF
            wav_data = make_wav(bytes([sample]) * 2400, 24_000)
            encoded = base64.b64encode(wav_data).decode("ascii")
            return SimpleNamespace(output_audio=SimpleNamespace(data=encoded))
        finally:
            with self.lock:
                self.active_requests -= 1


class FakeClient:
    def __init__(self, plan: dict[str, object] | None = None) -> None:
        self.models = FakeModels(plan)
        self.interactions = FakeInteractions()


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
            AudioRequest(script="   ")

    def test_wav_round_trip_preserves_pcm(self) -> None:
        pcm = bytes(2400)
        self.assertEqual(wav_to_pcm(make_wav(pcm, 24_000)), pcm)

    def test_wav_rejects_unsupported_sample_rate(self) -> None:
        with self.assertRaises(HTTPException):
            wav_to_pcm(make_wav(bytes(2200), 22_050))

    def test_multiple_pcm_turns_produce_one_mp3(self) -> None:
        mp3 = merge_pcm_to_mp3([bytes(4800), bytes(4800)])
        self.assertGreater(len(mp3), 100)
        self.assertEqual(mp3[0], 0xFF)
        self.assertEqual(mp3[1] & 0xE0, 0xE0)

    def test_empty_audio_turn_is_rejected(self) -> None:
        with self.assertRaises(HTTPException):
            merge_pcm_to_mp3([])

    def test_voiceover_uses_cast_voices_and_merges_turns(self) -> None:
        client = FakeClient()
        with patch("app.main.get_client", return_value=client):
            mp3_data, cast = generate_voiceover("Narrator: The door opens. Mira: We made it!")

        self.assertEqual([speaker["voice"] for speaker in cast], ["Kore", "Aoede"])
        self.assertEqual(len(client.interactions.requests), 1)
        request = client.interactions.requests[0]
        self.assertEqual(
            request["generation_config"]["speech_config"]["speakers"],
            [
                {"speaker": "Narrator", "voice": "Kore"},
                {"speaker": "Mira", "voice": "Aoede"},
            ],
        )
        self.assertEqual(len(mp3_data), len(merge_pcm_to_mp3([bytes([ord("K")]) * 2400])))
        self.assertTrue(mp3_data.startswith(b"\xff"))

    def test_large_cast_is_rendered_in_parallel_and_kept_in_script_order(self) -> None:
        plan = {
            "cast": [
                {"name": name, "role": "Character", "description": "Clear voice", "voice": voice}
                for name, voice in [("Narrator", "Kore"), ("Mira", "Aoede"), ("Pilot", "Puck")]
            ],
            "turns": [
                {"speaker": name, "text": f"{name} speaks.", "style": "Natural"}
                for name in ("Narrator", "Mira", "Pilot")
            ],
        }
        client = FakeClient(plan)
        rendered_chunks: list[list[bytes]] = []
        temp_dirs: list[Path] = []

        def capture_tracks(paths: list[Path]) -> bytes:
            rendered_chunks.append([path.read_bytes() for path in paths])
            temp_dirs.append(paths[0].parent)
            return b"mp3"

        with patch("app.main.get_client", return_value=client), patch(
            "app.main.merge_pcm_files_to_mp3", side_effect=capture_tracks
        ):
            mp3_data, cast = generate_voiceover("Narrator. Mira. Pilot.")

        self.assertEqual(mp3_data, b"mp3")
        self.assertEqual(len(cast), 3)
        self.assertEqual(len(client.interactions.requests), 3)
        self.assertFalse(temp_dirs[0].exists())
        self.assertEqual(temp_dirs[0].parent, VOICE_TEMP_ROOT)
        self.assertGreater(client.interactions.max_concurrent_requests, 1)
        self.assertEqual(
            rendered_chunks[0],
            [bytes([ord(voice[0])]) * 2400 for voice in ("Kore", "Aoede", "Puck")],
        )

    def test_temporary_voice_folder_is_removed_if_mp3_encoding_fails(self) -> None:
        client = FakeClient()
        temp_dirs: list[Path] = []

        def fail_encoding(paths: list[Path]) -> bytes:
            temp_dirs.append(paths[0].parent)
            raise RuntimeError("MP3 encoding failed")

        with patch("app.main.get_client", return_value=client), patch(
            "app.main.merge_pcm_files_to_mp3", side_effect=fail_encoding
        ):
            with self.assertRaisesRegex(RuntimeError, "MP3 encoding failed"):
                generate_voiceover("Narrator: The door opens.")

        self.assertEqual(temp_dirs[0].parent, VOICE_TEMP_ROOT)
        self.assertFalse(temp_dirs[0].exists())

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
                run_audio_job(job_id, "Narrator: The door opens.")

            with audio_jobs_lock:
                job = audio_jobs[job_id]
                self.assertEqual(job.status, "completed")
                self.assertEqual(job.progress, 100)
                self.assertEqual(job.message, "Voiceover ready.")
                self.assertIsNotNone(job.audio_data)
                self.assertIsNotNone(job.cast)
        finally:
            with audio_jobs_lock:
                audio_jobs.pop(job_id, None)

    def test_audio_job_routes_return_progress_then_mp3(self) -> None:
        client = FakeClient()
        script = "Narrator: The door opens."

        with TestClient(app) as http_client:
            with patch("app.main.get_client", return_value=client):
                accepted = http_client.post("/api/generate-audio", json={"script": script})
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
                result = http_client.get(f"/api/generate-audio/{job_id}/result")
                self.assertEqual(result.headers["content-type"], "audio/mpeg")
                self.assertEqual(
                    result.headers["content-disposition"],
                    'attachment; filename="voiceover.mp3"',
                )
                self.assertGreater(len(result.content), 100)
                self.assertEqual(http_client.get(f"/api/generate-audio/{job_id}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
