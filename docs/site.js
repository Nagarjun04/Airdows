// Without JavaScript the SHA-256 link downloads the published checksum list.
const verify = document.querySelector("#verify");
const dialog = document.querySelector("#checksum");
const copy = document.querySelector("#copy");
const notice = document.querySelector("#notice");
const command = document.querySelector("#hash-command");

// Start with working links for both builds, even if browser hints are unavailable.
const installer = document.querySelector("#installer");
const details = document.querySelector("#installer-details");
const processor = document.querySelector("#processor");
const mode = document.querySelector("#selection-mode");
const armLink = document.querySelector("#arm-fallback");
const arch = dialog.querySelector("#verify-arch");
const hash = dialog.querySelector(".hash");
const builds = {
  x64: { url: installer.href, details: details.textContent, digest: hash.textContent },
  arm64: {
    url: armLink.href,
    details: armLink.textContent,
    digest: arch.querySelector('[value="arm64"]').dataset.digest
  }
};
let automatic = true;

function showInstaller(cpu, source) {
  const build = builds[cpu];
  installer.href = build.url;
  details.textContent = build.details;
  processor.value = arch.value = cpu;
  mode.textContent = source;
  const file = installer.pathname.split("/").pop();
  command.textContent = "Get-FileHash .\\" + file + " -Algorithm SHA256";
  hash.textContent = build.digest;
  copy.textContent = "Copy";
  notice.textContent = "";
}

function chooseInstaller(event) {
  automatic = false;
  showInstaller(event.target.value, "Manual");
}

async function detectProcessor() {
  // An ARM phone or Mac tells us nothing about the target Windows PC.
  let hints;
  try {
    const data = navigator.userAgentData;
    if (data?.platform !== "Windows" || !data.getHighEntropyValues) return;
    hints = await data.getHighEntropyValues(["architecture", "bitness"]);
  } catch {
    // Browser privacy settings can block hints. Leave the manual selector active.
    return;
  }
  if (!automatic || hints?.bitness !== "64") return;
  if (hints.architecture === "arm") showInstaller("arm64", "Detected");
  if (hints.architecture === "x86") showInstaller("x64", "Detected");
}

processor.addEventListener("change", chooseInstaller);
arch.addEventListener("change", chooseInstaller);
// Don't change a download or a checksum after the user has started using it.
for (const control of [installer, processor, verify]) {
  control.addEventListener("pointerdown", () => { automatic = false; });
  control.addEventListener("click", () => { automatic = false; });
}
showInstaller("x64", "Default");
processor.parentElement.hidden = false;
armLink.remove();
detectProcessor();

// Plain image links remain usable without scripting or native dialog support.
const selector = document.querySelector(".shot-selector");
const choices = [...selector.querySelectorAll("button")];
const compact = window.matchMedia("(max-width: 51rem)");
const viewer = document.querySelector("#viewer");
const viewerImage = viewer.querySelector("img");

function closeOnBackdrop(event) {
  const modal = event.currentTarget;
  if (event.target !== modal) return;
  const rect = modal.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right ||
      event.clientY < rect.top || event.clientY > rect.bottom) modal.close();
}

function showScreenshots() {
  selector.hidden = !compact.matches;
  for (const button of choices) {
    const shot = document.getElementById(button.getAttribute("aria-controls"));
    shot.hidden = compact.matches && button.getAttribute("aria-pressed") === "false";
  }
}

for (const button of choices) {
  button.addEventListener("click", () => {
    for (const item of choices) item.setAttribute("aria-pressed", String(item === button));
    showScreenshots();
  });
}
compact.addEventListener("change", showScreenshots);
showScreenshots();

if (typeof viewer.showModal === "function") {
  for (const link of document.querySelectorAll(".shots a")) {
    link.setAttribute("aria-haspopup", "dialog");
    link.addEventListener("click", event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      const thumbnail = link.querySelector("img");
      viewerImage.width = thumbnail.naturalWidth || Number(thumbnail.getAttribute("width"));
      viewerImage.height = thumbnail.naturalHeight || Number(thumbnail.getAttribute("height"));
      viewerImage.src = thumbnail.src;
      viewerImage.alt = thumbnail.alt;
      document.querySelector("#viewer-title").textContent = link.dataset.title || link.closest("figure").querySelector("h3").textContent;
      viewer.showModal();
    });
  }
  viewer.addEventListener("click", closeOnBackdrop);
}

if (typeof dialog.showModal === "function") {
  verify.setAttribute("aria-haspopup", "dialog");
  verify.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    dialog.showModal();
  });
  dialog.addEventListener("click", closeOnBackdrop);
  dialog.addEventListener("close", () => {
    notice.textContent = "";
    copy.textContent = "Copy";
  });
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(command.textContent);
      copy.textContent = "Copied";
      notice.textContent = "Command copied to clipboard.";
    } catch {
      const range = document.createRange();
      range.selectNodeContents(command);
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
      notice.textContent = "The command is selected. Use your device’s copy action.";
    }
  });
}
