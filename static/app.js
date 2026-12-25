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
const narratorVoice = document.querySelector("#narrator-voice");
const refreshVoicesButton = document.querySelector("#refresh-voices-button");
const audioResult = document.querySelector("#audio-result");
const audioPlayer = document.querySelector("#audio-player");
const downloadLink = document.querySelector("#download-link");
const audioProgress = document.querySelector("#audio-progress");
const progressTrack = document.querySelector("#progress-track");
const progressFill = document.querySelector("#progress-fill");
const progressMessage = document.querySelector("#progress-message");
const progressPercent = document.querySelector("#progress-percent");
const storyModeButton = document.querySelector("#story-mode");
const mediaModeButton = document.querySelector("#media-mode");
const scriptModeButton = document.querySelector("#script-mode");
const storyPromptInput = document.querySelector("#story-prompt");
const generateStoryButton = document.querySelector("#generate-story-button");
const storyError = document.querySelector("#story-error");
const pastedScriptInput = document.querySelector("#pasted-script");
const useScriptButton = document.querySelector("#use-script-button");
const scriptError = document.querySelector("#script-error");

let selectedFile = null;
let mediaUrl = null;
let audioUrl = null;
let voiceCatalogLoaded = false;
let voiceCatalogLoading = false;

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
  const modes = {
    story: [storyModeButton, document.querySelector("#story-source-panel")],
    media: [mediaModeButton, document.querySelector("#media-source-panel")],
    script: [scriptModeButton, document.querySelector("#script-source-panel")],
  };
  Object.entries(modes).forEach(([name, [button, panel]]) => {
    const active = name === mode;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", String(active));
    panel.classList.toggle("hidden", !active);
  });
}

identifyButton.dataset.label = "Identify media";
generateButton.dataset.label = "Generate voiceover";
generateStoryButton.dataset.label = "Generate story";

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
  document.querySelector("#result-summary").textContent = data.estimated_duration_minutes
    ? `${data.summary} Approximate narration: ${data.estimated_duration_minutes} minutes.`
    : data.summary;
  document.querySelector("#story-estimate").textContent = data.estimated_duration_minutes
    ? `~${data.estimated_duration_minutes} MIN  `
    : "";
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
  document.querySelector("#voice-selection").classList.remove("hidden");
  generateButton.disabled = !scriptInput.value.trim();
  clearAudio();
  loadVoices();
}

function updateScriptState() {
  document.querySelector("#character-count").textContent = `${scriptInput.value.length} / 12000`;
  generateButton.disabled = !scriptInput.value.trim() || !narratorVoice.value;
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

async function loadVoices(force = false) {
  if (voiceCatalogLoading || (voiceCatalogLoaded && !force)) return;
  voiceCatalogLoading = true;
  narratorVoice.disabled = true;
  refreshVoicesButton.disabled = true;
  refreshVoicesButton.querySelector(".button-label").textContent = "Loading voices...";
  try {
    const response = await fetch("/api/voices");
    if (!response.ok) {
      throw new Error(await responseError(response, "Could not load available voices."));
    }
    const voices = await response.json();
    if (!Array.isArray(voices) || voices.length === 0) {
      throw new Error("Google returned no voices for this API key.");
    }

    const previousVoice = narratorVoice.value;
    const options = voices.map((voice) => {
      const option = document.createElement("option");
      option.value = voice.id;
      const details = [voice.language_code, voice.accent].filter(Boolean).join(" · ");
      option.textContent = details
        ? `${voice.display_name} — ${details}`
        : voice.display_name;
      if (voice.description) option.title = voice.description;
      return option;
    });
    narratorVoice.replaceChildren(...options);
    narratorVoice.value = voices.some((voice) => voice.id === previousVoice)
      ? previousVoice
      : voices.find((voice) => voice.id === "Kore")?.id || voices[0].id;
    narratorVoice.disabled = false;
    voiceCatalogLoaded = true;
    clearNotice(audioError);
    updateScriptState();
  } catch (error) {
    if (!voiceCatalogLoaded) {
      narratorVoice.replaceChildren(new Option("Could not load voices", ""));
    } else {
      narratorVoice.disabled = false;
    }
    showNotice(audioError, error.message || "Unable to load voices from Google.");
    updateScriptState();
  } finally {
    voiceCatalogLoading = false;
    refreshVoicesButton.disabled = false;
    refreshVoicesButton.querySelector(".button-label").textContent = "Refresh voices";
  }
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

storyModeButton.addEventListener("click", () => setSourceMode("story"));
mediaModeButton.addEventListener("click", () => setSourceMode("media"));
scriptModeButton.addEventListener("click", () => setSourceMode("script"));

storyPromptInput.addEventListener("input", () => {
  generateStoryButton.disabled = !storyPromptInput.value.trim();
  clearNotice(storyError);
});

document.querySelectorAll(".story-starter").forEach((button) => {
  button.addEventListener("click", () => {
    storyPromptInput.value = button.dataset.prompt;
    generateStoryButton.disabled = false;
    clearNotice(storyError);
    storyPromptInput.focus();
  });
});

generateStoryButton.addEventListener("click", async () => {
  const prompt = storyPromptInput.value.trim();
  if (!prompt) {
    showNotice(storyError, "Enter a story idea or choose a sample story idea first.");
    return;
  }
  clearNotice(storyError);
  clearNotice(audioError);
  setBusy(generateStoryButton, true, "Writing your story...");
  try {
    const response = await fetch("/api/generate-story", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        prompt,
        language: document.querySelector("#story-language").value,
        duration_minutes: Number(document.querySelector("#story-duration").value),
      }),
    });
    if (!response.ok) {
      throw new Error(await responseError(response, "Could not generate the story."));
    }
    const data = await response.json();
    renderIdentification(data, "GEMINI STORY");
    document.querySelector("#result-title").scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (error) {
    showNotice(storyError, error.message || "Unable to reach the studio server. Check your connection and try again.");
  } finally {
    setBusy(generateStoryButton, false, "Writing your story...");
    generateStoryButton.disabled = !storyPromptInput.value.trim();
  }
});

pastedScriptInput.addEventListener("input", () => {
  document.querySelector("#paste-character-count").textContent = `${pastedScriptInput.value.length} / 12000`;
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
    summary: "Choose one narrator voice to read your complete script and generate a single MP3.",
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

scriptInput.addEventListener("input", () => {
  updateScriptState();
  clearAudio();
  audioProgress.classList.add("hidden");
});

narratorVoice.addEventListener("change", () => {
  clearAudio();
  audioProgress.classList.add("hidden");
  clearNotice(audioError);
  updateScriptState();
});
refreshVoicesButton.addEventListener("click", () => loadVoices(true));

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
        voice: narratorVoice.value,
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
    audioResult.classList.remove("hidden");
  } catch (error) {
    audioProgress.classList.add("hidden");
    showNotice(audioError, error.message || "Unable to reach the studio server. Check your connection and try again.");
  } finally {
    setBusy(generateButton, false, "Creating your voiceover...");
    generateButton.disabled = !scriptInput.value.trim() || !narratorVoice.value;
  }
});
