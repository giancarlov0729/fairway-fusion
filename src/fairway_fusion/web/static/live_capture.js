const livePanel = document.querySelector("#automatic-live");
const mode = livePanel.querySelector("[data-live-mode]");
const message = livePanel.querySelector("[data-live-message]");
const preview = livePanel.querySelector(".live-preview");

function updateStatus(label, detail) {
    if (mode.textContent !== label) {
        mode.textContent = label;
        mode.dataset.liveMode = label;
    }
    if (message.textContent !== detail) {
        message.textContent = detail;
    }
}

async function refreshLiveCapture() {
    try {
        const response = await fetch(livePanel.dataset.statusUrl, { signal: AbortSignal.timeout(2000) });
        if (!response.ok) throw new Error("Live capture unavailable");
        const status = await response.json();
        if (status.last_capture && status.last_capture !== livePanel.dataset.lastCapture) {
            window.location.reload();
            return;
        }
        updateStatus(status.mode, status.message);
        preview.hidden = !status.preview;
        if (status.preview && status.mode !== "RECORDING" && preview.complete) {
            preview.src = `${livePanel.dataset.previewUrl}?t=${Date.now()}`;
        }
    } catch {
        updateStatus("CONNECTING", "Waiting for the monitor to respond.");
    }
    window.setTimeout(refreshLiveCapture, 400);
}

refreshLiveCapture();
