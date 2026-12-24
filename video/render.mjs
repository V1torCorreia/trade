// Renders index.html to out/trade-explainer.mp4 on this machine. Extra arguments go to `hyperframes render`.
import { spawnSync } from "node:child_process";
import { copyFileSync } from "node:fs";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
copyFileSync("node_modules/gsap/dist/gsap.min.js", "assets/gsap.min.js");
// The voice comes out quiet: bring it to the usual level for online video.
const level = spawnSync(require("ffmpeg-static"), ["-y", "-v", "error", "-i", "assets/narration.wav",
  "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "48000", "assets/voice.wav"], { stdio: "inherit" });
if (level.status !== 0) process.exit(1);
const run = spawnSync(process.execPath, [
  "node_modules/hyperframes/bin/hyperframes.mjs", "render", "-o", "out/trade-explainer.mp4", ...process.argv.slice(2),
], {
  stdio: "inherit",
  env: {
    ...process.env,
    HYPERFRAMES_NO_TELEMETRY: "1",
    HYPERFRAMES_FFMPEG_PATH: require("ffmpeg-static"),
    HYPERFRAMES_FFPROBE_PATH: require("ffprobe-static").path,
  },
});
process.exit(run.status ?? 1);
