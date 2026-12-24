"""Speaks the storyboard with a local voice (Kokoro) and records when each sentence starts and ends.

    .venv/Scripts/python narrate.py

Reads the quoted narration of each scene in storyboard.md, writes assets/narration.wav, assets/timing.js
and assets/captions.srt.
The model files are the ones `npx hyperframes tts` downloads to ~/.cache/hyperframes/tts.
"""

import json
import re
from pathlib import Path

import numpy as np
import soundfile as sf
from kokoro_onnx import Kokoro

HERE = Path(__file__).resolve().parent
CACHE = Path.home() / ".cache" / "hyperframes" / "tts"
VOICE, SPEED = "af_heart", 1.0
LEAD, GAP, TAIL = 0.6, 0.28, 0.75    # seconds: before a scene's first word, between sentences, after its last
END_HOLD = 3.0                       # the closing card stays on screen
SAY = {"TradingAgents": "Trading Agents", "S&P 500": "S and P 500"}  # spoken form; subtitles keep the original


def scenes(text: str) -> list[tuple[str, list[str]]]:
    found = re.findall(r"^### \d+\. (.*?) \(.*?\)\n\n> (.*)$", text, flags=re.M)
    return [(name, re.split(r"(?<=[.?!]) ", line.strip())) for name, line in found]


def trim(audio: np.ndarray, rate: int) -> np.ndarray:
    loud = np.flatnonzero(np.abs(audio) > 0.01)
    pad = int(0.04 * rate)
    return audio[max(0, loud[0] - pad): loud[-1] + pad]


def stamp(seconds: float) -> str:
    ms = round(seconds * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def main() -> None:
    model = next((CACHE / "models").glob("*.onnx"))
    voices = next((CACHE / "voices").glob("*.bin"))
    tts = Kokoro(str(model), str(voices))
    chunks, timing, t, rate = [], [], 0.0, 24000

    def silence(seconds: float) -> None:
        nonlocal t
        n = round(seconds * rate)
        chunks.append(np.zeros(n, dtype=np.float32))
        t += n / rate

    for name, sentences in scenes((HERE / "storyboard.md").read_text(encoding="utf-8")):
        scene = {"name": name, "start": round(t, 3), "lines": []}
        silence(LEAD)
        for i, sentence in enumerate(sentences):
            spoken = sentence
            for written, said in SAY.items():
                spoken = spoken.replace(written, said)
            audio, got = tts.create(spoken, voice=VOICE, speed=SPEED, lang="en-us")
            assert got == rate
            audio = trim(audio.astype(np.float32), rate)
            start = t
            chunks.append(audio)
            t += len(audio) / rate
            scene["lines"].append({"text": sentence, "start": round(start, 3), "end": round(t, 3)})
            if i < len(sentences) - 1:
                silence(GAP)
        silence(TAIL)
        scene["end"] = round(t, 3)
        timing.append(scene)
    silence(END_HOLD)
    timing[-1]["end"] = round(t, 3)

    out = HERE / "assets"
    out.mkdir(exist_ok=True)
    sf.write(out / "narration.wav", np.concatenate(chunks), rate)
    (out / "timing.js").write_text(
        "// Written by narrate.py\nwindow.TIMING = " + json.dumps({"duration": round(t, 3), "scenes": timing}, indent=1)
        + ";\n", encoding="utf-8")
    lines = [line for s in timing for line in s["lines"]]
    (out / "captions.srt").write_text("\n".join(
        f"{i}\n{stamp(line['start'])} --> {stamp(line['end'] + 0.2)}\n{line['text']}\n"
        for i, line in enumerate(lines, 1)), encoding="utf-8")
    for s in timing:
        print(f"{s['start']:7.2f} - {s['end']:7.2f}  {s['name']}")
        for line in s["lines"]:
            print(f"   {line['start']:7.2f} {line['end']:7.2f}  {line['text']}")


if __name__ == "__main__":
    main()
