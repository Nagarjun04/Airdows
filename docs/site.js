// Without JavaScript the SHA-256 link downloads the published checksum list.
const verify = document.querySelector("#verify");
const dialog = document.querySelector("#checksum");
const copy = document.querySelector("#copy");
const notice = document.querySelector("#notice");
const command = document.querySelector("#hash-command");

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
  const arch = dialog.querySelector("#verify-arch");
  const hash = dialog.querySelector(".hash");
  const x64Hash = hash.textContent;
  function showInstaller(cpu) {
    arch.value = cpu;
    const file = document.querySelector("#download-" + cpu).pathname.split("/").pop();
    command.textContent = "Get-FileHash .\\" + file + " -Algorithm SHA256";
    hash.textContent = arch.selectedOptions[0].dataset.digest || x64Hash;
    copy.textContent = "Copy";
    notice.textContent = "";
  }
  for (const option of arch.options) {
    const link = document.querySelector("#download-" + option.value);
    link.addEventListener("click", () => showInstaller(option.value));
  }
  arch.addEventListener("change", () => showInstaller(arch.value));
  showInstaller(arch.value);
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
