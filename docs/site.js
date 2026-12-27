// Without JavaScript the SHA-256 link downloads the published checksum list.
const verify = document.querySelector("#verify");
const dialog = document.querySelector("#checksum");
const copy = document.querySelector("#copy");
const notice = document.querySelector("#notice");
const command = document.querySelector("#hash-command");

if (typeof dialog.showModal === "function") {
  verify.setAttribute("aria-haspopup", "dialog");
  verify.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    dialog.showModal();
  });
  dialog.addEventListener("click", event => {
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
  });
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
