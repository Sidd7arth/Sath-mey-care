"use strict";

const byId = (id) => document.getElementById(id);
const catalogs = JSON.parse(document.body.dataset.catalogs);
const labels = () => catalogs[document.documentElement.lang];
const supported = Boolean(navigator.mediaDevices?.getUserMedia && window.MediaRecorder);
const consent = byId("consent");
const audio = byId("audio");
const notes = byId("notes");
const limitSeconds = Number(document.body.dataset.clipLimit);
let recording = null;
let clipUrl = "";
let statusLabel = supported ? "" : "mic_unavailable";

function elapsedSeconds() {
  return Math.min(limitSeconds, Math.floor((performance.now() - recording.started) / 1000));
}

function showTime() {
  byId("elapsed").textContent = labels().recording_elapsed.replace("{seconds}", elapsedSeconds());
}

function updateRecorder() {
  const active = recording?.recorder?.state === "recording";
  consent.disabled = !supported || Boolean(recording) || Boolean(clipUrl);
  byId("start").disabled = !supported || !consent.checked;
  byId("start").hidden = Boolean(recording) || Boolean(clipUrl);
  byId("cancel").hidden = !recording || Boolean(recording.recorder);
  byId("stop").hidden = !active;
  byId("elapsed").hidden = !active;
  if (active) showTime();
  byId("clip").hidden = !clipUrl;
  byId("record-status").textContent = statusLabel ? labels()[statusLabel] : "";
}

function closeInput(session) {
  clearInterval(session.timer);
  clearTimeout(session.limit);
  session.stream?.getTracks().forEach((track) => track.stop());
}

function discardInput(message = "") {
  const session = recording;
  recording = null;
  if (session) {
    if (session.recorder?.state === "recording") session.recorder.stop();
    closeInput(session);
  }
  consent.checked = false;
  statusLabel = message;
  updateRecorder();
}

function stopRecording() {
  if (recording?.recorder?.state !== "recording" || recording.finishing) return;
  recording.finishing = true;
  recording.recorder.stop();
  closeInput(recording);
  updateRecorder();
}

async function startRecording() {
  if (!supported || !consent.checked || recording || clipUrl || document.hidden) return;
  const session = {chunks: []};
  recording = session;
  statusLabel = "mic_wait";
  updateRecorder();
  try {
    session.stream = await navigator.mediaDevices.getUserMedia({audio: true});
    // Permission may arrive after Cancel, navigation, or another recording attempt.
    if (recording !== session || document.hidden) {
      closeInput(session);
      if (recording === session) discardInput("recording_interrupted");
      return;
    }
    const recorder = new MediaRecorder(session.stream);
    session.recorder = recorder;
    const fail = () => {
      if (recording === session) discardInput("recording_failed");
    };
    session.stream.getAudioTracks().forEach((track) => track.addEventListener("ended", () => {
      if (!session.finishing) fail();
    }));
    recorder.onerror = fail;
    recorder.ondataavailable = (event) => {
      if (recording === session && event.data.size) session.chunks.push(event.data);
    };
    recorder.onstop = () => {
      if (recording !== session) return;
      if (!session.finishing || !session.chunks.length) {
        fail();
        return;
      }
      closeInput(session);
      recording = null;
      clipUrl = URL.createObjectURL(new Blob(session.chunks, {type: recorder.mimeType}));
      audio.src = clipUrl;
      updateRecorder();
    };
    recorder.start();
    session.started = performance.now();
    session.timer = setInterval(showTime, 500);
    session.limit = setTimeout(stopRecording, limitSeconds * 1000);
    statusLabel = "";
    updateRecorder();
  } catch {
    if (recording === session) discardInput("recording_failed");
    else closeInput(session);
  }
}

function discardClip() {
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
  if (clipUrl) URL.revokeObjectURL(clipUrl);
  clipUrl = "";
  consent.checked = false;
  updateRecorder();
}

function editNotes() {
  byId("reviewed").hidden = true;
  byId("editor").hidden = false;
  byId("review").disabled = !notes.value.trim();
  notes.focus();
}

consent.addEventListener("change", updateRecorder);
byId("start").addEventListener("click", startRecording);
byId("stop").addEventListener("click", stopRecording);
byId("cancel").addEventListener("click", () => discardInput());
byId("discard").addEventListener("click", discardClip);
notes.addEventListener("input", () => { byId("review").disabled = !notes.value.trim(); });
byId("review").addEventListener("click", () => {
  if (!notes.value.trim()) return;
  byId("transcript").textContent = notes.value;
  byId("editor").hidden = true;
  byId("reviewed").hidden = false;
  byId("review-title").focus();
});
byId("edit").addEventListener("click", editNotes);
byId("clear").addEventListener("click", () => {
  notes.value = "";
  byId("transcript").textContent = "";
  editNotes();
});

byId("language").addEventListener("click", (event) => {
  event.preventDefault();
  const link = event.currentTarget;
  history.replaceState(null, "", link.href);
  const previous = document.documentElement.lang;
  document.documentElement.lang = link.lang;
  link.lang = previous;
  link.href = "/?lang=" + previous;
  link.textContent = previous === "hi" ? "हिन्दी" : "English";
  document.title = labels().app_title;
  document.querySelectorAll("[data-label]").forEach((element) => {
    element.textContent = labels()[element.dataset.label];
  });
  updateRecorder();
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden && recording && !recording.finishing) discardInput("recording_interrupted");
});
window.addEventListener("pagehide", () => {
  discardInput(supported ? "" : "mic_unavailable");
  discardClip();
  notes.value = "";
  byId("transcript").textContent = "";
  byId("editor").hidden = false;
  byId("reviewed").hidden = true;
  byId("review").disabled = true;
});
updateRecorder();
