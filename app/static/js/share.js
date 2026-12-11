const loadingPanel = document.querySelector("#share-loading");
const shareView = document.querySelector("#share-view");
const errorPanel = document.querySelector("#share-error");
const errorTitle = document.querySelector("#share-error-title");
const errorCopy = document.querySelector("#share-error-copy");
const shareTextContent = document.querySelector("#share-text-content");
const sharePageExpiry = document.querySelector("#share-page-expiry");
const copyShareTextButton = document.querySelector("#copy-share-text");
const toast = document.querySelector("#toast");

let toastTimer;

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
      const input = document.createElement("textarea");
      input.value = value;
      input.setAttribute("readonly", "");
      input.style.position = "fixed";
      input.style.opacity = "0";
      document.body.appendChild(input);
      input.select();
      const copied = document.execCommand("copy");
      input.remove();
      if (!copied) throw new Error("Copy failed");
    }
    showToast("Copied to clipboard");
  } catch (error) {
    showToast("Could not copy automatically. Please select the text.");
  }
}

function formatDuration(seconds) {
  const remaining = Math.max(0, Number(seconds) || 0);
  if (remaining < 60) return "less than a minute";
  const minutes = Math.ceil(remaining / 60);
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? "" : "s"}`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours}h ${rest}m` : `${hours} hour${hours === 1 ? "" : "s"}`;
}

function showError(title, message) {
  loadingPanel.hidden = true;
  shareView.hidden = true;
  errorTitle.textContent = title;
  errorCopy.textContent = message;
  errorPanel.hidden = false;
}

async function loadShare() {
  const parts = window.location.pathname.split("/").filter(Boolean);
  const token = parts.length === 2 && parts[0] === "s" ? parts[1] : "";

  if (!token) {
    showError("This share is not available.", "The link may be incomplete or incorrect.");
    return;
  }

  try {
    const response = await fetch(`/api/shares/${encodeURIComponent(token)}`, {
      headers: { "Accept": "application/json" },
      cache: "no-store",
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(result.detail || "This share is no longer available.");
    }

    shareTextContent.textContent = result.text;
    const updateExpiry = () => {
      const remaining = Math.max(0, Number(result.expires_at) - Math.floor(Date.now() / 1000));
      sharePageExpiry.textContent = remaining > 0
        ? `Expires in ${formatDuration(remaining)}.`
        : "This share has expired.";
    };
    updateExpiry();
    const timer = window.setInterval(() => {
      updateExpiry();
      if (Number(result.expires_at) <= Math.floor(Date.now() / 1000)) {
        window.clearInterval(timer);
      }
    }, 15000);

    loadingPanel.hidden = true;
    shareView.hidden = false;
  } catch (error) {
    showError("This share is no longer available.", error.message);
  }
}

copyShareTextButton.addEventListener("click", () => copyText(shareTextContent.textContent));
loadShare();
