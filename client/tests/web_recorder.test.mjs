import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const recorderScript = readFileSync(new URL(
  "../caresaar/feature/home/web_assets/consultation.js",
  import.meta.url,
), "utf8");

function browser() {
  const elements = new Map();
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, new EventTarget());
    return elements.get(id);
  };
  const catalog = {
    recording_elapsed: "{seconds}",
    recording_failed: "failed",
    recording_interrupted: "interrupted",
  };
  const document = Object.assign(new EventTarget(), {
    getElementById: get,
    body: { dataset: { catalogs: JSON.stringify({ en: catalog }), clipLimit: "55" } },
    documentElement: { lang: "en" },
    hidden: false,
  });
  const track = Object.assign(new EventTarget(), { stop() {} });
  let recorder;
  class MediaRecorder {
    constructor() { recorder = this; this.mimeType = "audio/webm"; }
    start() { this.state = "recording"; }
    stop() { this.state = "inactive"; }
    finish(data) {
      this.state = "inactive";
      if (data) this.ondataavailable({ data: new Blob(["audio"]) });
      this.onstop();
    }
  }
  runInNewContext(recorderScript, {
    document, window: Object.assign(new EventTarget(), { MediaRecorder }),
    MediaRecorder, Blob, URL, performance,
    setInterval: () => 1, setTimeout: () => 2, clearInterval() {}, clearTimeout() {},
    navigator: { mediaDevices: { getUserMedia: async () => ({
      getTracks: () => [track], getAudioTracks: () => [track],
    }) } },
  });
  return {
    get, track,
    async start() {
      get("consent").checked = true;
      get("start").dispatchEvent(new Event("click"));
      await new Promise(setImmediate);
      return recorder;
    },
    hide() {
      document.hidden = true;
      document.dispatchEvent(new Event("visibilitychange"));
    },
    stop() { get("stop").dispatchEvent(new Event("click")); },
  };
}

test("an explicitly stopped clip survives a visibility change while finalizing", async () => {
  const ui = browser();
  const recorder = await ui.start();
  ui.stop();
  ui.track.dispatchEvent(new Event("ended"));
  ui.hide();
  recorder.finish(true);
  assert.match(ui.get("audio").src, /^blob:/);
  URL.revokeObjectURL(ui.get("audio").src);
});

test("leaving during active capture discards the draft", async () => {
  const ui = browser();
  const recorder = await ui.start();
  ui.hide();
  recorder.finish(true);
  assert.equal(ui.get("audio").src, undefined);
  assert.equal(ui.get("record-status").textContent, "interrupted");
  assert.equal(ui.get("consent").checked, false);
});

test("an empty or unsolicited recording stop requires fresh consent", async () => {
  for (const explicit of [true, false]) {
    const ui = browser();
    const recorder = await ui.start();
    if (explicit) ui.stop();
    recorder.finish(!explicit);
    assert.equal(ui.get("audio").src, undefined);
    assert.equal(ui.get("record-status").textContent, "failed");
    assert.equal(ui.get("consent").checked, false);
  }
});
