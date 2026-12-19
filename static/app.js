(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const dropzone = $("dropzone");
  const fileInput = $("file-input");
  const fileInfo = $("file-info");
  const nameInput = $("name");
  const manufacturerInput = $("manufacturer");
  const versionInput = $("version");
  const typeSelect = $("type");
  const silentInput = $("silent-args");
  const buildBtn = $("build-btn");
  const resetBtn = $("reset-btn");
  const progress = $("progress");
  const barFill = $("bar-fill");
  const statusText = $("status-text");
  const errorBox = $("error");
  const resultBox = $("result");
  const resultMeta = $("result-meta");
  const downloadBtn = $("download-btn");
  const installCmd = $("install-cmd");
  const copyBtn = $("copy-cmd");

  let selectedFile = null;
  let polling = null;
  let busy = false;

  function formatSize(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KiB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
  }

  function showError(message) {
    errorBox.textContent = message;
    errorBox.classList.remove("hidden");
  }

  function clearError() {
    errorBox.textContent = "";
    errorBox.classList.add("hidden");
  }

  function selectFile(file) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".exe")) {
      showError("Please choose an .exe installer file.");
      return;
    }
    clearError();
    selectedFile = file;
    fileInfo.textContent = `${file.name} · ${formatSize(file.size)}`;
    fileInfo.classList.remove("hidden");
    if (!nameInput.value.trim()) {
      nameInput.value = file.name.replace(/\.exe$/i, "").replace(/[_-]+/g, " ").trim();
    }
    resetBtn.classList.remove("hidden");
    buildBtn.disabled = false;
    resultBox.classList.add("hidden");
    progress.classList.add("hidden");
  }

  function reset() {
    if (polling) {
      clearInterval(polling);
      polling = null;
    }
    busy = false;
    selectedFile = null;
    fileInput.value = "";
    fileInfo.classList.add("hidden");
    fileInfo.textContent = "";
    resultBox.classList.add("hidden");
    progress.classList.add("hidden");
    errorBox.classList.add("hidden");
    resetBtn.classList.add("hidden");
    buildBtn.disabled = true;
    buildBtn.textContent = "Build MSI";
    nameInput.value = "";
    manufacturerInput.value = "";
    versionInput.value = "";
    typeSelect.value = "auto";
    silentInput.value = "";
    nameInput.placeholder = "Defaults to the file name";
  }

  // --- file picker / drag & drop ---

  dropzone.addEventListener("click", () => { if (!busy) fileInput.click(); });
  dropzone.addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && !busy) {
      e.preventDefault();
      fileInput.click();
    }
  });
  fileInput.addEventListener("change", () => selectFile(fileInput.files[0]));

  ["dragenter", "dragover"].forEach((evt) =>
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      if (!busy) dropzone.classList.add("drag");
    })
  );
  ["dragleave", "drop"].forEach((evt) =>
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      dropzone.classList.remove("drag");
    })
  );
  dropzone.addEventListener("drop", (e) => {
    if (busy) return;
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    selectFile(file);
  });

  // --- build ---

  buildBtn.addEventListener("click", () => {
    if (!selectedFile || busy) return;
    clearError();
    resultBox.classList.add("hidden");
    busy = true;
    buildBtn.disabled = true;
    buildBtn.textContent = "Building…";
    progress.classList.remove("hidden");
    barFill.style.width = "0%";
    statusText.textContent = "Uploading…";

    const params = new URLSearchParams({ filename: selectedFile.name });
    const name = nameInput.value.trim();
    const manufacturer = manufacturerInput.value.trim();
    const version = versionInput.value.trim();
    const type = typeSelect.value;
    const silentArgs = silentInput.value.trim();
    if (name) params.set("name", name);
    if (manufacturer) params.set("manufacturer", manufacturer);
    if (version) params.set("version", version);
    if (type && type !== "auto") params.set("type", type);
    if (silentArgs) params.set("silent_args", silentArgs);

    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/jobs?${params.toString()}`);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");

    xhr.upload.addEventListener("progress", (e) => {
      if (!e.lengthComputable) return;
      const pct = Math.min(100, Math.round((e.loaded / e.total) * 100));
      barFill.style.width = `${pct}%`;
      statusText.textContent = pct >= 100 ? "Processing…" : `Uploading… ${pct}%`;
    });

    xhr.addEventListener("load", () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch (_) { /* ignore */ }
      if (xhr.status !== 202 || !data.id) {
        fail(data.error || `Server returned ${xhr.status}`);
        return;
      }
      barFill.style.width = "100%";
      statusText.textContent = "Building MSI…";
      poll(data.id);
    });
    xhr.addEventListener("error", () => fail("Upload failed — check your connection and try again."));
    xhr.send(selectedFile);
  });

  function fail(message) {
    busy = false;
    if (polling) {
      clearInterval(polling);
      polling = null;
    }
    progress.classList.add("hidden");
    buildBtn.disabled = !selectedFile;
    buildBtn.textContent = "Build MSI";
    resetBtn.classList.remove("hidden");
    showError(message);
  }

  async function refresh(jobId) {
    let res;
    try {
      res = await fetch(`/api/jobs/${jobId}`, { cache: "no-store" });
    } catch (_) {
      return;
    }
    if (!res.ok) {
      let data = {};
      try { data = await res.json(); } catch (_) { /* ignore */ }
      fail(data.error || `Request failed (${res.status})`);
      return;
    }
    const job = await res.json();
    if (job.status === "error") {
      fail(job.error || "Build failed");
      return;
    }
    if (job.status === "done") {
      if (polling) {
        clearInterval(polling);
        polling = null;
      }
      finish(job);
      return;
    }
    statusText.textContent =
      job.status === "queued" ? "Queued…" :
      job.phase === "Building MSI" ? "Building MSI…" : (job.phase || "Working…");
  }

  function poll(jobId) {
    if (polling) clearInterval(polling);
    refresh(jobId);
    polling = setInterval(() => refresh(jobId), 900);
  }

  function finish(job) {
    busy = false;
    progress.classList.add("hidden");
    buildBtn.disabled = false;
    buildBtn.textContent = "Build MSI";
    resetBtn.classList.remove("hidden");

    const downloadName = job.download_name || "installer.msi";
    downloadBtn.href = `/api/jobs/${job.id}/download`;
    downloadBtn.setAttribute("download", downloadName);
    const details = [];
    if (job.detected_label) details.push(job.detected_label);
    if (job.silent_args) details.push(`switches: ${job.silent_args}`);
    if (job.size_bytes) details.push(formatSize(job.size_bytes));
    if (job.filename) details.push(`from ${job.filename}`);
    resultMeta.textContent = details.join(" · ");
    installCmd.textContent = `msiexec /i "${downloadName}" /qn /norestart`;
    resultBox.classList.remove("hidden");
    resultBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  copyBtn.addEventListener("click", async () => {
    const text = installCmd.textContent;
    try {
      await navigator.clipboard.writeText(text);
      copyBtn.textContent = "Copied";
    } catch (_) {
      const range = document.createRange();
      range.selectNodeContents(installCmd);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      copyBtn.textContent = "Selected";
    }
    setTimeout(() => { copyBtn.textContent = "Copy"; }, 1400);
  });

  resetBtn.addEventListener("click", () => {
    if (!busy) reset();
  });
})();
