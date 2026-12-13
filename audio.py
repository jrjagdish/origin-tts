import base64
from google import genai
import os
from dotenv import load_dotenv

load_dotenv()

client = genai.Client(
    http_options={"api_version": "v1beta"}, api_key=os.getenv("GEMINI_API_KEY")
)
text = """रात के ठीक दो बज रहे थे। ऑफिस की पूरी इमारत सुनसान पड़ी थी। मैं बारहवीं मंज़िल पर अपनी फाइलें समेट रहा था, तभी अचानक बाहर तेज़ बिजली कड़की और कॉरिडोर की लाइटें टिमटिमाने लगीं।
मैंने जल्दी से बैग उठाया और लिफ्ट की तरफ़ बढ़ा। बटन दबाते ही लिफ्ट बिना किसी आवाज़ के मेरे सामने आकर खुल गई। अंदर सन्नाटा था, बस एक हल्की-सी सीलन भरी गंध आ रही थी।
मैंने ग्राउंड फ्लोर का बटन दबाया। लिफ्ट नीचे जाने लगी।"""
interaction = client.interactions.create(
    model="gemini-3.8-flash-tts",
    input=[
        {
            "type": "user_input",
            "content": [
                {
                    "type": "text",
                    "text": text,
                    "annotations": [
                        {
                            "type": "speech_metadata",
                            "style": "deep and horror narration",
                        }
                    ],
                }
            ],
        }
    ],
    response_format={"type": "audio"},
    generation_config={
        "speech_config": [
            {"voice": "Charon"},
        ]
    },
)

with open("out1.wav", "wb") as f:
    f.write(base64.b64decode(interaction.output_audio.data))
