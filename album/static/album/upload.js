(function () {
  "use strict";

  const form = document.getElementById("upload-form");
  if (!form || typeof fetch !== "function" || typeof FormData === "undefined") {
    return;
  }

  const galleryInput = document.getElementById("photos");
  const cameraInput = document.getElementById("camera-photo");
  const galleryButton = document.getElementById("gallery-button");
  const cameraButton = document.getElementById("camera-button");
  const previews = document.getElementById("photo-previews");
  const button = document.getElementById("upload-button");
  const clearButton = document.getElementById("clear-button");
  const info = document.getElementById("selection-info");
  const results = document.getElementById("upload-results");
  const quotaMeter = document.getElementById("quota-meter-fill");

  let remainingPhotos = parseInt(form.dataset.remaining, 10) || 0;
  let maxPhotos = parseInt(form.dataset.max, 10) || 0;
  let uploading = false;
  let retryFailed = false;
  let uploadsEnabled = true;
  let selection = [];
  let source = null;
  const previewUrls = [];

  function replaceSelection(files, newSource) {
    selection = files;
    source = files.length ? newSource : null;

    previews.textContent = "";
    while (previewUrls.length) {
      URL.revokeObjectURL(previewUrls.pop());
    }
    previews.hidden = files.length === 0;
    files.forEach(function (file) {
      const item = document.createElement("li");
      const name = document.createElement("span");
      name.textContent = file.name;
      if (source === "camera") {
        item.className = "camera-preview";
      }
      if (typeof URL.createObjectURL === "function") {
        const image = document.createElement("img");
        image.alt = "";
        image.loading = source === "camera" ? "eager" : "lazy";
        image.addEventListener("error", function () {
          image.remove();
          name.textContent = file.name + " — Vista previa no disponible.";
        });
        const url = URL.createObjectURL(file);
        previewUrls.push(url);
        image.src = url;
        item.appendChild(image);
      }
      item.appendChild(name);
      previews.appendChild(item);
    });
  }

  function updateQuotaDisplay() {
    document.querySelectorAll(".js-remaining").forEach(function (element) {
      element.textContent = String(remainingPhotos);
    });
    document.querySelectorAll(".js-max").forEach(function (element) {
      element.textContent = String(maxPhotos);
    });
    form.dataset.remaining = String(remainingPhotos);
    form.dataset.max = String(maxPhotos);
    if (quotaMeter) {
      quotaMeter.style.width = (maxPhotos > 0 ? 100 * remainingPhotos / maxPhotos : 0) + "%";
    }
  }

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, function (character) {
      return {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      }[character];
    });
  }

  function plural(count, singular, pluralWord) {
    return count === 1 ? singular : pluralWord;
  }

  function updateButtonLabel() {
    if (uploading) {
      button.textContent = "Subiendo...";
    } else {
      button.textContent = source === "camera" ? "Subir foto" :
        (retryFailed ? "Reenviar fallidas" : "Subir fotos");
    }
  }

  function updateSelection() {
    const count = selection.length;
    const tooMany = count > remainingPhotos;
    if (!uploadsEnabled) {
      info.textContent = "Las subidas están cerradas. Volvé al inicio para ver la galería.";
    } else if (count === 0 && remainingPhotos <= 0) {
      info.textContent = "Ya usaste todo tu cupo. No podés subir más fotos.";
    } else if (count === 0) {
      info.textContent = "Sacá una foto o elegí de la galería. No se enviará nada hasta que confirmes.";
    } else if (tooMany) {
      if (remainingPhotos === 0) {
        info.textContent = "Ya usaste todo tu cupo. No podés subir más fotos.";
      } else {
        info.textContent =
          "Seleccionaste " + count + " fotos, pero te quedan " +
          remainingPhotos + ". Quitá algunas antes de enviar.";
      }
    } else if (retryFailed) {
      info.textContent =
        "Quedaron seleccionadas " + count + " foto" + plural(count, "", "s") +
        " fallida" + plural(count, "", "s") + " para reenviar.";
    } else {
      info.textContent =
        "Seleccionaste " + count + " foto" + plural(count, "", "s") +
        ". Te quedan " + remainingPhotos + " de tu cupo total de " +
        maxPhotos + ".";
    }
    info.classList.toggle("error-text", tooMany);
    button.disabled =
      uploading || count === 0 || tooMany || remainingPhotos <= 0 || !uploadsEnabled;
    cameraButton.disabled = uploading || remainingPhotos <= 0 || !uploadsEnabled;
    galleryButton.disabled = cameraButton.disabled;
    cameraButton.textContent = source === "camera" ? "Volver a sacar" : "Sacar foto";
    clearButton.hidden = count === 0;
    clearButton.disabled = uploading;
    updateButtonLabel();
  }

  function setUploading(value) {
    uploading = value;
    updateSelection();
  }

  function resultActions(canUploadMore, retainedFailed) {
    const homeUrl = form.dataset.homeUrl || "/";
    const actions = [];
    if (retainedFailed && canUploadMore) {
      actions.push(
        '<button type="button" class="button button-small" data-retry-failed>' +
        "Reenviar fallidas</button>"
      );
    }
    if (canUploadMore) {
      const moreClass = retainedFailed ? " button-secondary" : "";
      actions.push(
        '<a class="button button-small' + moreClass + '" href="#subir-fotos" ' +
        "data-upload-more>Subir más fotos</a>"
      );
    } else {
      actions.push(
        '<a class="button button-small" href="' + escapeHtml(homeUrl) +
        '">Volver al inicio</a>'
      );
    }
    return '<div class="result-actions">' + actions.join("") + "</div>";
  }

  function renderResults(data, options) {
    const settings = options || {};
    const canUploadMore = uploadsEnabled && remainingPhotos > 0;
    const retainedFailed = Boolean(settings.retainedFailed) && canUploadMore;
    const parts = [];

    parts.push('<section class="upload-result" aria-labelledby="upload-result-title">');
    parts.push('<div class="upload-result-heading">');
    parts.push('<h3 id="upload-result-title">Resultado del envío</h3>');
    parts.push(
      '<p class="quota-summary">Cupo restante: <strong class="js-remaining">' +
      remainingPhotos + '</strong> de <strong class="js-max">' + maxPhotos +
      "</strong>.</p>"
    );
    parts.push("</div>");

    if (data.error) {
      parts.push('<div class="alert alert-error">' + escapeHtml(data.error) + "</div>");
    }

    if (data.saved && data.saved.length) {
      const savedCount = data.saved.length;
      parts.push(
        '<div class="alert alert-success"><strong>' + savedCount + "</strong> foto" +
        plural(savedCount, "", "s") + " guardada" + plural(savedCount, "", "s") +
        " y pendiente" + plural(savedCount, "", "s") + " de revisión.</div>"
      );
      parts.push("<h4>Guardadas</h4>");
      parts.push(
        '<ul class="result-list">' + data.saved.map(function (item) {
          return '<li class="result-ok">✓ ' + escapeHtml(item.name) + "</li>";
        }).join("") + "</ul>"
      );
    }

    if (data.failed && data.failed.length) {
      const failedCount = data.failed.length;
      parts.push(
        '<div class="alert alert-error"><strong>' + failedCount + "</strong> foto" +
        plural(failedCount, "", "s") + " " +
        plural(failedCount, "no se pudo", "no se pudieron") + " guardar.</div>"
      );
      parts.push("<h4>Fallidas</h4>");
      parts.push(
        '<ul class="result-list">' + data.failed.map(function (item) {
          return '<li class="result-fail">✗ ' + escapeHtml(item.name) + ": " +
            escapeHtml(item.error) + "</li>";
        }).join("") + "</ul>"
      );
      if (retainedFailed) {
        parts.push(
          '<p class="retry-hint">Quedaron seleccionadas ' + failedCount + " foto" +
          plural(failedCount, "", "s") + " fallida" + plural(failedCount, "", "s") +
          " para reenviar.</p>"
        );
      } else if (canUploadMore) {
        parts.push(
          '<p class="retry-hint">Las fotos fallidas no consumen cupo. ' +
          "Elegilas de nuevo desde el selector si querés reintentarlas.</p>"
        );
      } else if (!uploadsEnabled) {
        parts.push(
          '<p class="retry-hint">Las fotos fallidas no consumen cupo. ' +
          "Las subidas están cerradas.</p>"
        );
      } else {
        parts.push(
          '<p class="retry-hint">Las fotos fallidas no consumen cupo, pero no ' +
          "queda cupo para reintentarlas.</p>"
        );
      }
    }

    parts.push(resultActions(canUploadMore, retainedFailed));
    parts.push("</section>");
    results.innerHTML = parts.join("");
    updateQuotaDisplay();

    if (typeof results.scrollIntoView === "function") {
      results.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  function clearSelection() {
    replaceSelection([], null);
    retryFailed = false;
    updateSelection();
  }

  function connectPicker(input, trigger, pickerSource) {
    trigger.addEventListener("click", function () {
      input.click();
    });
    input.addEventListener("change", function () {
      const files = Array.from(input.files || []);
      // The inputs are temporary pickers. Clearing one allows choosing the same
      // file again; cancelling (including an empty change) keeps the preview.
      input.value = "";
      if (uploading || files.length === 0) {
        return;
      }
      replaceSelection(pickerSource === "camera" ? files.slice(0, 1) : files, pickerSource);
      retryFailed = false;
      results.innerHTML = "";
      updateSelection();
    });
  }

  connectPicker(cameraInput, cameraButton, "camera");
  connectPicker(galleryInput, galleryButton, "gallery");

  clearButton.addEventListener("click", function () {
    clearSelection();
    results.innerHTML = "";
  });

  results.addEventListener("click", function (event) {
    const retryButton = event.target.closest("[data-retry-failed]");
    if (retryButton) {
      event.preventDefault();
      if (typeof form.requestSubmit === "function") {
        form.requestSubmit();
      } else {
        form.dispatchEvent(new Event("submit", { cancelable: true, bubbles: true }));
      }
      return;
    }

    const moreLink = event.target.closest("[data-upload-more]");
    if (moreLink) {
      event.preventDefault();
      clearSelection();
      results.innerHTML = "";
      const uploadSection = document.getElementById("subir-fotos");
      if (uploadSection && typeof uploadSection.scrollIntoView === "function") {
        uploadSection.scrollIntoView({ behavior: "smooth", block: "start" });
      }
      galleryButton.focus({ preventScroll: true });
    }
  });

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    if (uploading || !uploadsEnabled) {
      return;
    }
    const files = selection;
    if (!files.length) {
      info.textContent = "Seleccioná al menos una foto.";
      info.classList.add("error-text");
      return;
    }
    if (files.length > remainingPhotos) {
      updateSelection();
      return;
    }

    setUploading(true);
    const formData = new FormData();
    files.forEach(function (file) {
      formData.append("photos", file);
    });
    const csrfToken = form.querySelector('input[name="csrfmiddlewaretoken"]').value;

    try {
      const response = await fetch(form.dataset.uploadUrl, {
        method: "POST",
        body: formData,
        headers: {
          "X-CSRFToken": csrfToken,
          "Accept": "application/json",
          "X-Requested-With": "XMLHttpRequest",
        },
        credentials: "same-origin",
      });

      let data;
      try {
        data = await response.json();
      } catch (error) {
        throw new Error("El servidor devolvió una respuesta inesperada.");
      }

      if (typeof data.remaining === "number") {
        remainingPhotos = data.remaining;
      }
      if (typeof data.max_photos === "number") {
        maxPhotos = data.max_photos;
      }
      if (typeof data.uploads_enabled === "boolean") {
        uploadsEnabled = data.uploads_enabled;
      }
      updateQuotaDisplay();

      const failedIndices = new Set();
      (data.failed || []).forEach(function (item) {
        if (Number.isInteger(item.index)) {
          failedIndices.add(item.index);
        }
      });
      const failedFiles = files.filter(function (file, index) {
        return failedIndices.has(index);
      });
      const savedCount = data.saved ? data.saved.length : 0;
      const hasFailed = Boolean(data.failed && data.failed.length);
      const canUploadMore = uploadsEnabled && remainingPhotos > 0;
      const canRetainFailed =
        hasFailed &&
        canUploadMore &&
        failedFiles.length > 0 &&
        failedFiles.length <= remainingPhotos;
      if (canRetainFailed) {
        replaceSelection(failedFiles, source);
        retryFailed = true;
      } else if (savedCount > 0 || hasFailed) {
        // Never keep saved photos selected. If there are more failed photos
        // than remaining quota, ask the guest to choose which ones to retry.
        clearSelection();
      } else {
        // The request was rejected before processing (quota, closed uploads,
        // etc.). Keep the selection so the guest can adjust it.
        updateSelection();
      }

      renderResults(data, { retainedFailed: canRetainFailed });
    } catch (error) {
      renderResults(
        {
          error: error.message || "No se pudo enviar. Revisá la conexión e intentá de nuevo.",
        },
        { retainedFailed: retryFailed }
      );
    } finally {
      setUploading(false);
    }
  });

  replaceSelection(Array.from(galleryInput.files || []), "gallery");
  galleryInput.value = "";
  document.getElementById("gallery-fallback").hidden = true;
  cameraButton.hidden = false;
  galleryButton.hidden = false;
  updateQuotaDisplay();
  updateSelection();
})();
