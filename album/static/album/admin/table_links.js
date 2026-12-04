"use strict";

document.addEventListener("click", async (event) => {
    const button = event.target.closest(".table-copy-link");
    if (!button) return;

    const group = button.closest(".table-guest-link");
    const url = group.querySelector(".table-guest-url");
    const status = group.querySelector("[role='status']");
    status.textContent = "";

    try {
        await navigator.clipboard.writeText(url.textContent);
        status.textContent = "Enlace copiado";
        return;
    } catch {
        // Select the visible link so it can also be copied manually if needed.
        const selection = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(url);
        selection.removeAllRanges();
        selection.addRange(range);
        try {
            if (document.execCommand("copy")) {
                selection.removeAllRanges();
                status.textContent = "Enlace copiado";
                return;
            }
        } catch {
            // Some browsers block this fallback too.
        }
        status.textContent = "Copiá el enlace seleccionado manualmente";
    }
});
