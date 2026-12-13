
import os
import json
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()

client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

MODEL = os.getenv("GEMINI_ANALYSIS_MODEL", "gemini-3.5-flash-lite")

SCRIPT_FILE = Path("script.txt")
OUTPUT_DIR = Path("output")
OUTPUT_FILE = OUTPUT_DIR / "analysis.json"


def analyze_script(script: str):
    prompt = f"""
You are an expert screenplay analyst and audio drama director.

Your task is to analyze the provided script and prepare it
for multi-character AI voice generation.

IMPORTANT RULES:

1. NEVER rewrite, summarize, translate, or correct the script.
2. Preserve every spoken word exactly as provided.
3. Identify all characters and the narrator.
4. Divide the script into scenes based on changes in
   location, time, or narrative context.
5. Within each scene, divide the script into individual
   speech segments.
6. Each segment must have exactly ONE speaker.
7. Maintain the original order of all dialogue and narration.
8. Identify the emotion and speaking style for every segment.
9. Do not create additional dialogue or narration.
10. If the speaker cannot be identified, use "unknown".

CHARACTER ANALYSIS:

For every character identify:
- Unique ID
- Character name
- Short description
- Suggested voice gender
- Suggested voice style

SCENE ANALYSIS:

For every scene identify:
- Scene ID
- Scene description
- Scene mood
- Speech segments in their original order

SEGMENT ANALYSIS:

For every segment identify:
- Speaker ID
- Exact original text
- Emotion
- Speaking style

Return ONLY valid JSON using this structure:

{{
    "language": "Hindi",
    "characters": [
        {{
            "id": "narrator",
            "name": "Narrator",
            "description": "Story narrator",
            "voice_gender": "male",
            "suggested_voice_style": "Deep cinematic voice"
        }}
    ],
    "scenes": [
        {{
            "scene_id": 1,
            "description": "A description of the scene",
            "mood": "Suspenseful",
            "segments": [
                {{
                    "speaker": "narrator",
                    "text": "Exact original script text",
                    "emotion": "Suspenseful",
                    "style": "Slow cinematic narration"
                }}
            ]
        }}
    ]
}}

SCRIPT TO ANALYZE:

{script}
"""

    print("Analyzing script with Gemini...")

    response = client.models.generate_content(
        model=MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.2
        )
    )

    return json.loads(response.text)


def main():
    if not os.getenv("GEMINI_API_KEY"):
        raise ValueError("GEMINI_API_KEY missing from .env")

    if not SCRIPT_FILE.exists():
        raise FileNotFoundError("script.txt not found")

    script = SCRIPT_FILE.read_text(encoding="utf-8")

    if not script.strip():
        raise ValueError("Script is empty")

    analysis = analyze_script(script)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    with open(OUTPUT_FILE, "w", encoding="utf-8") as file:
        json.dump(
            analysis,
            file,
            ensure_ascii=False,
            indent=4
        )

    print("\nAnalysis completed!")
    print(f"Characters detected: {len(analysis['characters'])}")
    print(f"Scenes detected: {len(analysis['scenes'])}")

    total_segments = sum(
        len(scene["segments"]) for scene in analysis["scenes"]
    )

    print(f"Speech segments detected: {total_segments}")
    print(f"\nJSON saved to: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
