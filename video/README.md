# Explainer video

Builds the video about this repo from HTML, on your own machine: a script, a synthetic voice and animations.

| File | What it is |
|---|---|
| `storyboard.md` | The script. The quoted lines are what the voice says |
| `narrate.py` | Speaks the script with [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M) and records the timing of each sentence |
| `capture.mjs` | Takes pictures of three dashboard cards, without the dollar amounts |
| `index.html` | The seven scenes, timed to the voice |
| `render.mjs` | Makes `out/trade-explainer.mp4` with [HyperFrames](https://github.com/heygen-com/hyperframes) |

`assets/` and `out/` are generated and stay out of git.

## Build

Needs Node 22.19+, Chrome or Edge, and uv.

```bash
cd video
npm install
uv venv .venv --python 3.13
uv pip install --python .venv kokoro-onnx soundfile

# once: downloads the voice model (about 350 MB) to ~/.cache/hyperframes/tts
HYPERFRAMES_PYTHON=.venv/Scripts/python.exe npx hyperframes tts "Hello" -o out/hello.wav

.venv/Scripts/python narrate.py
DASH_URL=http://127.0.0.1:8787 npm run capture   # with the dashboard open
npm run render -- --quality high
```

## Changing it

- **Words:** edit the quoted lines in `storyboard.md`, then run `narrate.py` and `npm run render`. The animations follow
  the sentences, so keep the same number of sentences in each scene or adjust `index.html`.
- **Length:** if `narrate.py` ends at a different second, change the two `data-duration="97"` in `index.html`.
- **Voice:** `VOICE` in `narrate.py`. `npx hyperframes tts --list` shows the options.

The stocks, ratings and quotes in scenes 3 to 5 come from the run of 23 December 2026 and are typed into `index.html`.
