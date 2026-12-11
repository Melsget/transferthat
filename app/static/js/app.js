const createForm = document.querySelector("#create-form");
const shareText = document.querySelector("#share-text");
const characterCount = document.querySelector("#character-count");
const createButton = document.querySelector("#create-button");
const createStatus = document.querySelector("#create-status");
const shareResult = document.querySelector("#share-result");
const shareLink = document.querySelector("#share-link");
const shareCode = document.querySelector("#share-code");
const shareExpiry = document.querySelector("#share-expiry");

const retrieveForm = document.querySelector("#retrieve-form");
const retrieveCode = document.querySelector("#retrieve-code");
const retrieveButton = document.querySelector("#retrieve-button");
const retrieveStatus = document.querySelector("#retrieve-status");
const retrievedResult = document.querySelector("#retrieved-result");
const retrievedText = document.querySelector("#retrieved-text");
const retrievedExpiry = document.querySelector("#retrieved-expiry");
const copyRetrievedButton = document.querySelector("#copy-retrieved");
const toast = document.querySelector("#toast");

let maxTextLength = 20000;
let toastTimer;

function showStatus(element, message, success = false) {
  element.textContent = message;
  element.classList.toggle("success", success);
  element.hidden = false;
}

function clearStatus(element) {
  element.textContent = "";
  element.hidden = true;
  element.classList.remove("success");
}

function showToast(message) {
  toast.textContent = message;
  toast.classList.add("visible");
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => toast.classList.remove("visible"), 2200);
}

async function copyText(value) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value);
    } else {
      const temporaryInput = document.createElement("textarea");
      temporaryInput.value = value;
      temporaryInput.setAttribute("readonly", "");
      temporaryInput.style.position = "fixed";
      temporaryInput.style.opacity = "0";
      document.body.appendChild(temporaryInput);
      temporaryInput.select();
      const copied = document.execCommand("copy");
      temporaryInput.remove();
      if (!copied) throw new Error("Copy was not available in this browser.");
    }
    showToast("Copied to clipboard");
  } catch (error) {
    showToast("Could not copy automatically. Please select and copy the text.");
  }
}

async function requestJson(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });

  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.detail || "Something went wrong. Please try again.");
  }
  return payload;
}

function formatDuration(totalSeconds) {
  const seconds = Math.max(0, Number(totalSeconds) || 0);
  if (seconds < 60) return "less than a minute";
  const minutes = Math.ceil(seconds / 60);
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? "" : "s"}`;
  const hours = Math.floor(minutes / 60);
  const remainder = minutes % 60;
  if (!remainder) return `${hours} hour${hours === 1 ? "" : "s"}`;
  return `${hours}h ${remainder}m`;
}

function startExpiryCountdown(element, expiresAt, prefix = "Expires in ") {
  const update = () => {
    const remaining = Math.max(0, Number(expiresAt) - Math.floor(Date.now() / 1000));
    element.textContent = remaining > 0 ? `${prefix}${formatDuration(remaining)}.` : "This share has expired.";
  };
  update();
  const timer = window.setInterval(() => {
    update();
    if (Number(expiresAt) <= Math.floor(Date.now() / 1000)) {
      window.clearInterval(timer);
    }
  }, 15000);
  return timer;
}

shareText.addEventListener("input", () => {
  characterCount.textContent = `${shareText.value.length.toLocaleString()} / ${maxTextLength.toLocaleString()}`;
});

createForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  clearStatus(createStatus);
  shareResult.hidden = true;

  const text = shareText.value;
  if (!text.trim()) {
    showStatus(createStatus, "Write or paste some text before creating a share.");
    shareText.focus();
    return;
  }
  if (text.length > maxTextLength) {
    showStatus(createStatus, `The text limit is ${maxTextLength.toLocaleString()} characters.`);
    return;
  }

  createButton.disabled = true;
  createButton.querySelector("span:first-child").textContent = "Creating…";

  try {
    const result = await requestJson("/api/shares", {
      method: "POST",
      body: JSON.stringify({ text }),
    });

    shareLink.href = result.share_url;
    shareLink.textContent = result.share_url;
    shareCode.textContent = result.code;
    startExpiryCountdown(shareExpiry, result.expires_at, "Available for ");
    shareResult.hidden = false;
    showStatus(createStatus, "Your temporary share is ready.", true);
    shareResult.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (error) {
    showStatus(createStatus, error.message);
  } finally {
    createButton.disabled = false;
    createButton.querySelector("span:first-child").textContent = "Create share";
  }
});

retrieveCode.addEventListener("input", () => {
  retrieveCode.value = retrieveCode.value.replace(/[^0-9]/g, "").slice(0, 12);
});

retrieveForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  clearStatus(retrieveStatus);
  retrievedResult.hidden = true;

  const code = retrieveCode.value.trim();
  if (!/^\d{6,12}$/.test(code)) {
    showStatus(retrieveStatus, "Enter a numeric code between 6 and 12 digits.");
    retrieveCode.focus();
    return;
  }

  retrieveButton.disabled = true;
  retrieveButton.firstChild.textContent = "Opening… ";

  try {
    const result = await requestJson("/api/retrieve", {
      method: "POST",
      body: JSON.stringify({ code }),
    });
    retrievedText.textContent = result.text;
    startExpiryCountdown(retrievedExpiry, result.expires_at, "Expires in ");
    retrievedResult.hidden = false;
    showStatus(retrieveStatus, "Share opened successfully.", true);
    retrievedResult.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (error) {
    showStatus(retrieveStatus, error.message);
  } finally {
    retrieveButton.disabled = false;
    retrieveButton.firstChild.textContent = "Open share ";
  }
});

copyRetrievedButton.addEventListener("click", () => copyText(retrievedText.textContent));

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-copy-target]");
  if (!button) return;
  const target = document.getElementById(button.dataset.copyTarget);
  if (!target) return;
  const value = target instanceof HTMLAnchorElement ? target.href : target.textContent;
  copyText(value);
});

async function loadPublicConfig() {
  try {
    const config = await requestJson("/api/config");
    maxTextLength = config.max_text_length || maxTextLength;
    shareText.maxLength = maxTextLength;
    characterCount.textContent = `0 / ${maxTextLength.toLocaleString()}`;
    document.querySelector("#footer-expiry").textContent = formatDuration(config.share_ttl_seconds);
    retrieveCode.placeholder = `Enter ${config.code_length}-digit code`;
  } catch (error) {
    // The public page remains usable even while configuration is unavailable.
  }
}

loadPublicConfig();
