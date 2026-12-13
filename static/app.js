const fileInput = document.querySelector("#media-input");
const dropzone = document.querySelector("#dropzone");
const preview = document.querySelector("#media-preview");
const previewContent = document.querySelector("#preview-content");
const identifyButton = document.querySelector("#identify-button");
const identifyError = document.querySelector("#identify-error");
const emptyState = document.querySelector("#empty-state");
const result = document.querySelector("#result");
const scriptInput = document.querySelector("#script-input");
const generateButton = document.querySelector("#generate-button");
const audioError = document.querySelector("#audio-error");
const audioResult = document.querySelector("#audio-result");
const audioPlayer = document.querySelector("#audio-player");
const downloadLink = document.querySelector("#download-link");
const audioProgress = document.querySelector("#audio-progress");
const progressTrack = document.querySelector("#progress-track");
const progressFill = document.querySelector("#progress-fill");
const progressMessage = document.querySelector("#progress-message");
const progressPercent = document.querySelector("#progress-percent");
const mediaModeButton = document.querySelector("#media-mode");
const scriptModeButton = document.querySelector("#script-mode");
const pastedScriptInput = document.querySelector("#pasted-script");
const useScriptButton = document.querySelector("#use-script-button");
const scriptError = document.querySelector("#script-error");

let selectedFile = null;
let mediaUrl = null;
let audioUrl = null;

const sampleResult = {
  title: "A quiet moment by the coast",
  identified_items: ["Ocean waves", "Rocky shoreline", "Late-afternoon light"],
  summary: "Gentle waves meet a rugged shoreline as warm late-afternoon light settles over the water. The scene feels calm, open, and unhurried.",
  voiceover_script: "Where the land gives way to the sea, the world seems to slow down. Waves trace the edge of the shore, carrying the last warmth of the afternoon with them. A small reminder to pause, breathe, and let the moment be enough.",
};

function showNotice(element, message) {
  element.textContent = message;
  element.classList.remove("hidden");
}

function clearNotice(element) {
  element.textContent = "";
  element.classList.add("hidden");
}

function setBusy(button, busy, label) {
  button.disabled = busy;
  const text = button.querySelector(".button-label") || button.querySelector("span");
  if (text) text.textContent = busy ? label : button.dataset.label;
}

function setSourceMode(mode) {
  const isMedia = mode === "media";
  mediaModeButton.classList.toggle("active", isMedia);
  mediaModeButton.setAttribute("aria-selected", String(isMedia));
  scriptModeButton.classList.toggle("active", !isMedia);
  scriptModeButton.setAttribute("aria-selected", String(!isMedia));
  document.querySelector("#media-source-panel").classList.toggle("hidden", !isMedia);
  document.querySelector("#script-source-panel").classList.toggle("hidden", isMedia);
}

identifyButton.dataset.label = "Identify media";
generateButton.dataset.label = "Generate voiceover";

function selectFile(file) {
  if (!file) return;
  const allowed = /\.(png|jpe?g|webp|gif|mp3|wav|m4a|aac|ogg|flac|mp4|mov|webm|mpeg)$/i;
  if (!allowed.test(file.name)) {
    showNotice(identifyError, "Unsupported file type. Choose an image, audio file, or short video.");
    return;
  }
  if (file.size > 20 * 1024 * 1024) {
    showNotice(identifyError, "That file is over the 20 MB limit. Choose a smaller file.");
    return;
  }
  clearNotice(identifyError);
  selectedFile = file;
  if (mediaUrl) URL.revokeObjectURL(mediaUrl);
  mediaUrl = URL.createObjectURL(file);
  document.querySelector("#file-name").textContent = file.name;
  previewContent.replaceChildren();
  let media;
  if (file.type.startsWith("image/")) {
    media = document.createElement("img");
    media.alt = `Preview of ${file.name}`;
  } else if (file.type.startsWith("video/") || /\.(mp4|mov|webm|mpeg)$/i.test(file.name)) {
    media = document.createElement("video");
    media.controls = true;
  } else {
    media = document.createElement("audio");
    media.controls = true;
  }
  media.src = mediaUrl;
  previewContent.append(media);
  preview.classList.remove("hidden");
  dropzone.classList.add("hidden");
  identifyButton.disabled = false;
}

function renderIdentification(data, sourceLabel = "GEMINI IDENTIFICATION") {
  document.querySelector("#result-source-label").textContent = sourceLabel;
  document.querySelector("#result-title").textContent = data.title;
  document.querySelector("#result-summary").textContent = data.summary;
  document.querySelector("#result-time").textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const items = document.querySelector("#identified-items");
  items.replaceChildren();
  (data.identified_items || []).forEach((item) => {
    const chip = document.createElement("span");
    chip.className = "item-chip";
    chip.textContent = item;
    items.append(chip);
  });
  document.querySelector("#identified-list").classList.toggle("hidden", !items.childElementCount);
  scriptInput.value = data.voiceover_script;
  updateScriptState();
  emptyState.classList.add("hidden");
  result.classList.remove("hidden");
  generateButton.disabled = !scriptInput.value.trim();
  clearAudio();
  renderVoiceCast([]);
}

function renderVoiceCast(cast) {
  const container = document.querySelector("#voice-cast");
  container.replaceChildren();
  if (!cast.length) {
    const empty = document.createElement("span");
    empty.className = "cast-empty";
    empty.textContent = "Gemini will match a voice to each narrator and character.";
    container.append(empty);
    return;
  }
  cast.forEach((speaker) => {
    const card = document.createElement("div");
    card.className = "cast-card";
    const identity = document.createElement("div");
    identity.className = "cast-identity";
    const name = document.createElement("strong");
    name.textContent = speaker.name;
    const role = document.createElement("span");
    role.textContent = speaker.role;
    identity.append(name, role);
    const voice = document.createElement("span");
    voice.className = "cast-voice";
    voice.textContent = speaker.voice;
    const description = document.createElement("p");
    description.textContent = speaker.description;
    card.append(identity, voice, description);
    container.append(card);
  });
}

function updateScriptState() {
  document.querySelector("#character-count").textContent = `${scriptInput.value.length} / 5000`;
  generateButton.disabled = !scriptInput.value.trim();
}

function clearAudio() {
  audioPlayer.pause();
  audioPlayer.removeAttribute("src");
  audioPlayer.load();
  if (audioUrl) URL.revokeObjectURL(audioUrl);
  audioUrl = null;
  audioResult.classList.add("hidden");
}

function updateAudioProgress(progress, message) {
  const percent = Math.max(0, Math.min(100, progress));
  progressFill.style.width = `${percent}%`;
  progressTrack.setAttribute("aria-valuenow", String(percent));
  progressMessage.textContent = message;
  progressPercent.textContent = `${percent}%`;
}

async function responseError(response, fallback) {
  try {
    const data = await response.json();
    return data.detail || fallback;
  } catch {
    return fallback;
  }
}

function wait(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

fileInput.addEventListener("change", () => selectFile(fileInput.files[0]));
dropzone.addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    fileInput.click();
  }
});
["dragenter", "dragover"].forEach((eventName) => dropzone.addEventListener(eventName, (event) => {
  event.preventDefault();
  dropzone.classList.add("drag-over");
}));
["dragleave", "drop"].forEach((eventName) => dropzone.addEventListener(eventName, (event) => {
  event.preventDefault();
  dropzone.classList.remove("drag-over");
}));
dropzone.addEventListener("drop", (event) => selectFile(event.dataTransfer.files[0]));

document.querySelector("#remove-file").addEventListener("click", () => {
  selectedFile = null;
  fileInput.value = "";
  if (mediaUrl) URL.revokeObjectURL(mediaUrl);
  mediaUrl = null;
  preview.classList.add("hidden");
  dropzone.classList.remove("hidden");
  identifyButton.disabled = true;
  clearNotice(identifyError);
});

document.querySelector("#sample-button").addEventListener("click", () => {
  renderIdentification(sampleResult);
  clearNotice(identifyError);
  clearNotice(audioError);
  document.querySelector("#result-title").scrollIntoView({ behavior: "smooth", block: "nearest" });
});

mediaModeButton.addEventListener("click", () => setSourceMode("media"));
scriptModeButton.addEventListener("click", () => setSourceMode("script"));

pastedScriptInput.addEventListener("input", () => {
  document.querySelector("#paste-character-count").textContent = `${pastedScriptInput.value.length} / 5000`;
  useScriptButton.disabled = !pastedScriptInput.value.trim();
  clearNotice(scriptError);
});

useScriptButton.addEventListener("click", () => {
  const script = pastedScriptInput.value.trim();
  if (!script) {
    showNotice(scriptError, "Paste a script before continuing.");
    return;
  }
  renderIdentification({
    title: "Your pasted script",
    identified_items: [],
    summary: "Ready for voice casting. Gemini will identify narrator and character turns, match suitable voices, and generate one MP3.",
    voiceover_script: script,
  }, "PASTED SCRIPT");
  clearNotice(scriptError);
  clearNotice(audioError);
  document.querySelector("#result-title").scrollIntoView({ behavior: "smooth", block: "nearest" });
});

identifyButton.addEventListener("click", async () => {
  if (!selectedFile) return;
  clearNotice(identifyError);
  setBusy(identifyButton, true, "Identifying...");
  const formData = new FormData();
  formData.append("file", selectedFile);
  try {
    const response = await fetch("/api/identify", { method: "POST", body: formData });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not identify this media.");
    renderIdentification(data);
    clearNotice(audioError);
  } catch (error) {
    showNotice(identifyError, error.message || "Unable to reach the studio server. Check your connection and try again.");
  } finally {
    setBusy(identifyButton, false, "Identifying...");
    identifyButton.disabled = !selectedFile;
  }
});

scriptInput.addEventListener("input", updateScriptState);

generateButton.addEventListener("click", async () => {
  clearNotice(audioError);
  clearAudio();
  audioProgress.classList.remove("hidden");
  updateAudioProgress(2, "Submitting voiceover request...");
  setBusy(generateButton, true, "Creating your voiceover...");
  try {
    const startResponse = await fetch("/api/generate-audio", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        script: scriptInput.value,
      }),
    });
    if (!startResponse.ok) {
      throw new Error(await responseError(startResponse, "Could not start voiceover generation."));
    }
    const { job_id: jobId } = await startResponse.json();
    let jobStatus;
    do {
      const statusResponse = await fetch(`/api/generate-audio/${encodeURIComponent(jobId)}`);
      if (!statusResponse.ok) {
        throw new Error(await responseError(statusResponse, "Could not check generation progress."));
      }
      jobStatus = await statusResponse.json();
      updateAudioProgress(jobStatus.progress, jobStatus.message);
      if (jobStatus.status === "failed") {
        throw new Error(jobStatus.message || "Voiceover generation failed.");
      }
      if (jobStatus.status !== "completed") await wait(800);
    } while (jobStatus.status !== "completed");

    const response = await fetch(`/api/generate-audio/${encodeURIComponent(jobId)}/result`);
    if (!response.ok) {
      throw new Error(await responseError(response, "Could not retrieve the generated audio."));
    }
    const audioBlob = await response.blob();
    audioUrl = URL.createObjectURL(audioBlob);
    audioPlayer.src = audioUrl;
    downloadLink.href = audioUrl;
    downloadLink.download = "voiceover.mp3";
    const encodedCast = response.headers.get("X-Voice-Cast");
    if (encodedCast) {
      const base64 = encodedCast.replace(/-/g, "+").replace(/_/g, "/");
      const binary = atob(base64);
      const bytes = Uint8Array.from(binary, (character) => character.charCodeAt(0));
      renderVoiceCast(JSON.parse(new TextDecoder().decode(bytes)));
    }
    audioResult.classList.remove("hidden");
  } catch (error) {
    audioProgress.classList.add("hidden");
    showNotice(audioError, error.message || "Unable to reach the studio server. Check your connection and try again.");
  } finally {
    setBusy(generateButton, false, "Creating your voiceover...");
    generateButton.disabled = !scriptInput.value.trim();
  }
});
