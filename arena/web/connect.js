const status = document.getElementById("setup-status");
let hideTimer;

for (const button of document.querySelectorAll("[data-copy]")) {
  const source = document.getElementById(button.dataset.copy);
  button.hidden = false;
  button.addEventListener("click", async () => {
    let message;
    try {
      await navigator.clipboard.writeText(source.textContent);
      message = "Скопировано.";
    } catch {
      const range = document.createRange();
      range.selectNodeContents(source);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      message = "Текст выделен для копирования.";
    }
    clearTimeout(hideTimer);
    status.textContent = message;
    status.hidden = false;
    hideTimer = setTimeout(() => { status.hidden = true; }, 2400);
  });
}
