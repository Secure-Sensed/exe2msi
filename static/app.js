(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const dropzone = $("dropzone");
  const dropzoneEmpty = $("dropzone-empty");
  const dropzoneFilled = $("dropzone-filled");
  const fileInput = $("file-input");
  const fileName = $("file-name");
  const fileSize = $("file-size");
  const fileRemove = $("file-remove");
  const nameInput = $("name");
  const manufacturerInput = $("manufacturer");
  const versionInput = $("version");
  const typeSelect = $("type");
  const typeHint = $("type-hint");
  const silentInput = $("silent-args");
  const buildBtn = $("build-btn");
  const buildBtnLabel = $("build-btn-label");
  const resetBtn = $("reset-btn");
  const errorBox = $("error-box");
  const errorText = $("error-text");
  const progressCard = $("progress-card");
  const progressTitle = $("progress-title");
  const progressSub = $("progress-sub");
  const progressPct = $("progress-pct");
  const progressFill = $("progress-fill");
  const stepUpload = $("step-upload");
  const stepType = $("step-type");
  const stepBuild = $("step-build");
  const stepVerify = $("step-verify");
  const stepReady = $("step-ready");
  const resultCard = $("result-card");
  const resultTitle = $("result-title");
  const resultMeta = $("result-meta");
  const resultDownload = $("result-download");
  const installCmd = $("install-cmd");
  const copyBtn = $("copy-cmd");
  const jobsList = $("jobs-list");
  const jobsEmpty = $("jobs-empty");
  const jobsCount = $("jobs-count");
  const refreshJobsBtn = $("refresh-jobs-btn");
  const engineStatus = $("engine-status");
  const engineStatusText = $("engine-status-text");
  const statFrameworks = $("stat-frameworks");
  const userName = $("user-name");
  const userAvatar = $("user-avatar");
  const logoutBtn = $("logout-btn");
  const toasts = $("toasts");

  const MAX_UPLOAD_BYTES = 500 * 1024 * 1024;
  let selectedFile = null;
  let polling = null;
  let busy = false;
  let frameworks = [];

  // ---------- helpers ----------

  function formatSize(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KiB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
  }

  function timeAgo(ts) {
    if (!ts) return "";
    const seconds = Math.max(0, Math.floor(Date.now() / 1000 - ts));
    if (seconds < 60) return "just now";
    if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
    return new Date(ts * 1000).toLocaleDateString();
  }

  function toast(message, type = "success") {
    const node = document.createElement("div");
    node.className = `toast ${type}`;
    node.textContent = message;
    toasts.appendChild(node);
    setTimeout(() => {
      node.classList.add("leaving");
      setTimeout(() => node.remove(), 260);
    }, 3800);
  }

  function showError(message) {
    errorText.textContent = message;
    errorBox.hidden = false;
    errorBox.classList.remove("shake");
    void errorBox.offsetWidth;
    errorBox.classList.add("shake");
  }

  function clearError() {
    errorBox.hidden = true;
    errorText.textContent = "";
  }

  async function apiFetch(url, options = {}) {
    const res = await fetch(url, { credentials: "same-origin", cache: "no-store", ...options });
    if (res.status === 401) {
      window.location.replace("/login");
      throw new Error("session expired");
    }
    return res;
  }

  // ---------- steps ----------

  function setStep(node, state) {
    node.classList.remove("active", "done");
    if (state) node.classList.add(state);
  }

  function resetSteps() {
    [stepUpload, stepType, stepBuild, stepVerify, stepReady].forEach((node) => setStep(node, ""));
  }

  function setProgress(pct, title, sub) {
    const clamped = Math.max(0, Math.min(100, pct));
    progressFill.style.width = `${clamped}%`;
    progressPct.textContent = `${Math.round(clamped)}%`;
    if (title) progressTitle.textContent = title;
    if (sub) progressSub.textContent = sub;
  }

  // ---------- boot / health / session / options ----------

  async function loadHealth() {
    try {
      const res = await fetch("/api/health", { cache: "no-store" });
      const data = await res.json();
      frameworks = Array.isArray(data.frameworks) ? data.frameworks : [];
      const detected = frameworks.filter((f) => f.key !== "generic");
      statFrameworks.textContent = String(detected.length);
      engineStatus.classList.remove("offline");
      if (data.ok && data.wixl) {
        engineStatus.classList.add("online");
        engineStatusText.textContent = "Engine online";
      } else {
        engineStatus.classList.add("offline");
        engineStatusText.textContent = "Engine unavailable";
      }
      populateFrameworks();
    } catch (_) {
      engineStatus.classList.add("offline");
      engineStatusText.textContent = "Engine offline";
    }
  }

  function populateFrameworks() {
    const current = typeSelect.value || "auto";
    typeSelect.innerHTML = "";
    const auto = document.createElement("option");
    auto.value = "auto";
    auto.textContent = "Auto-detect";
    typeSelect.appendChild(auto);
    frameworks.forEach((fw) => {
      const opt = document.createElement("option");
      opt.value = fw.key;
      opt.textContent = fw.label;
      typeSelect.appendChild(opt);
    });
    if ([...typeSelect.options].some((o) => o.value === current)) {
      typeSelect.value = current;
    }
    updateTypeHint();
  }

  function updateTypeHint() {
    const key = typeSelect.value;
    if (key === "auto") {
      typeHint.textContent = "The framework is detected automatically from the EXE.";
      silentInput.placeholder = "Use the framework default";
      return;
    }
    const fw = frameworks.find((f) => f.key === key);
    if (!fw) return;
    typeHint.textContent = `Default switches: ${fw.silent_args}`;
    silentInput.placeholder = fw.silent_args;
  }

  async function loadSession() {
    try {
      const res = await fetch("/api/session", { cache: "no-store" });
      const data = await res.json();
      if (!data.authenticated) {
        window.location.replace("/login");
        return false;
      }
      const name = data.username || "user";
      userName.textContent = name;
      userAvatar.textContent = name.slice(0, 1).toUpperCase();
      return true;
    } catch (_) {
      return false;
    }
  }

  // ---------- file selection ----------

  function selectFile(file) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".exe")) {
      showError("Please choose a Windows .exe installer file.");
      return;
    }
    if (file.size === 0) {
      showError("That file is empty. Choose a valid installer.");
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      showError(`That file is larger than the ${MAX_UPLOAD_BYTES / (1024 * 1024)} MiB upload limit.`);
      return;
    }
    clearError();
    selectedFile = file;
    fileName.textContent = file.name;
    fileSize.textContent = `${formatSize(file.size)} · ready to convert`;
    dropzoneEmpty.hidden = true;
    dropzoneFilled.hidden = false;
    dropzone.classList.add("has-file");
    if (!nameInput.value.trim()) {
      nameInput.value = file.name.replace(/\.exe$/i, "").replace(/[_-]+/g, " ").trim();
    }
    buildBtn.disabled = false;
    resultCard.hidden = true;
    progressCard.hidden = true;
  }

  function clearFile() {
    selectedFile = null;
    fileInput.value = "";
    dropzoneEmpty.hidden = false;
    dropzoneFilled.hidden = true;
    dropzone.classList.remove("has-file", "drag");
    buildBtn.disabled = true;
    clearError();
  }

  function resetWorkspace() {
    if (busy) return;
    if (polling) {
      clearInterval(polling);
      polling = null;
    }
    clearFile();
    nameInput.value = "";
    manufacturerInput.value = "";
    versionInput.value = "";
    typeSelect.value = "auto";
    silentInput.value = "";
    updateTypeHint();
    progressCard.hidden = true;
    resultCard.hidden = true;
    resetSteps();
    setProgress(0, "Uploading installer…", "Preparing secure upload");
    buildBtnLabel.textContent = "Build silent MSI";
  }

  dropzone.addEventListener("click", (event) => {
    if (busy || event.target.closest("#file-remove")) return;
    if (!dropzone.classList.contains("has-file")) fileInput.click();
  });
  dropzone.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && !busy && !selectedFile) {
      event.preventDefault();
      fileInput.click();
    }
  });
  fileInput.addEventListener("change", () => selectFile(fileInput.files[0]));

  ["dragenter", "dragover"].forEach((evt) => {
    dropzone.addEventListener(evt, (event) => {
      event.preventDefault();
      if (!busy) dropzone.classList.add("drag");
    });
  });
  ["dragleave", "drop"].forEach((evt) => {
    dropzone.addEventListener(evt, (event) => {
      event.preventDefault();
      dropzone.classList.remove("drag");
    });
  });
  dropzone.addEventListener("drop", (event) => {
    if (busy) return;
    const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
    selectFile(file);
  });
  fileRemove.addEventListener("click", (event) => {
    event.stopPropagation();
    if (busy) return;
    clearFile();
  });
  resetBtn.addEventListener("click", resetWorkspace);
  typeSelect.addEventListener("change", updateTypeHint);

  // ---------- build ----------

  buildBtn.addEventListener("click", () => {
    if (!selectedFile || busy) return;
    clearError();
    resultCard.hidden = true;
    busy = true;
    buildBtn.disabled = true;
    buildBtnLabel.textContent = "Building…";
    resetBtn.disabled = true;
    resetSteps();
    setProgress(0, "Uploading installer…", "Streaming to the conversion engine");
    setStep(stepUpload, "active");
    progressCard.hidden = false;
    progressCard.scrollIntoView({ behavior: "smooth", block: "nearest" });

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
    xhr.withCredentials = true;

    xhr.upload.addEventListener("progress", (event) => {
      if (!event.lengthComputable) return;
      const pct = Math.min(90, Math.round((event.loaded / event.total) * 90));
      setProgress(pct, "Uploading installer…", `${formatSize(event.loaded)} of ${formatSize(event.total)}`);
    });

    xhr.addEventListener("load", () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch (_) { /* ignore */ }
      if (xhr.status === 401) {
        window.location.replace("/login");
        return;
      }
      if (xhr.status !== 202 || !data.id) {
        failBuild(data.error || `Server returned ${xhr.status}`);
        return;
      }
      setProgress(92, "Building MSI package…", "Running wixl and verifying the output database");
      setStep(stepUpload, "done");
      setStep(stepType, "done");
      setStep(stepBuild, "active");
      pollJob(data.id);
    });
    xhr.addEventListener("error", () => failBuild("Upload failed. Check your connection and try again."));
    xhr.addEventListener("abort", () => failBuild("Upload was cancelled."));
    xhr.send(selectedFile);
  });

  function failBuild(message) {
    busy = false;
    if (polling) {
      clearInterval(polling);
      polling = null;
    }
    buildBtn.disabled = !selectedFile;
    buildBtnLabel.textContent = "Build silent MSI";
    resetBtn.disabled = false;
    progressCard.hidden = true;
    showError(message);
    toast(message, "error");
  }

  function pollJob(jobId) {
    if (polling) clearInterval(polling);
    refreshJob(jobId);
    polling = setInterval(() => refreshJob(jobId), 850);
  }

  async function refreshJob(jobId) {
    let res;
    try {
      res = await apiFetch(`/api/jobs/${jobId}`);
    } catch (_) {
      return;
    }
    if (!res.ok) {
      let data = {};
      try { data = await res.json(); } catch (_) { /* ignore */ }
      failBuild(data.error || `Request failed (${res.status})`);
      return;
    }
    const job = await res.json();
    if (job.status === "error") {
      failBuild(job.error || "Build failed");
      return;
    }
    if (job.status === "done") {
      if (polling) {
        clearInterval(polling);
        polling = null;
      }
      finishBuild(job);
      return;
    }
    if (job.status === "queued") {
      progressTitle.textContent = "Waiting for a build slot…";
      progressSub.textContent = "Your installer is safely queued";
      setProgress(93, progressTitle.textContent, progressSub.textContent);
    } else {
      setProgress(95, "Building MSI package…", "Running wixl and verifying the output database");
      setStep(stepBuild, "active");
    }
  }

  function finishBuild(job) {
    busy = false;
    setStep(stepBuild, "done");
    setStep(stepVerify, "done");
    setStep(stepReady, "done");
    setProgress(100, "Package verified", "Ready for download");
    buildBtn.disabled = !selectedFile;
    buildBtnLabel.textContent = "Build silent MSI";
    resetBtn.disabled = false;

    const downloadName = job.download_name || "installer.msi";
    resultTitle.textContent = `${downloadName} is ready`;
    const details = [];
    if (job.detected_label) details.push(job.detected_label);
    if (job.signed) details.push(`signed: ${job.signer || "Authenticode"}`);
    else details.push("unsigned");
    if (job.silent_args) details.push(`switches: ${job.silent_args}`);
    if (job.size_bytes) details.push(formatSize(job.size_bytes));
    if (job.filename) details.push(`from ${job.filename}`);
    resultMeta.textContent = details.join(" · ");
    resultDownload.href = `/api/jobs/${job.id}/download`;
    resultDownload.setAttribute("download", downloadName);
    installCmd.textContent = `msiexec /i "${downloadName}" /qn /norestart`;
    resultCard.hidden = false;
    resultCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
    toast("MSI package built and verified.", "success");
    loadJobs();
  }

  copyBtn.addEventListener("click", async () => {
    const text = installCmd.textContent;
    try {
      await navigator.clipboard.writeText(text);
      copyBtn.textContent = "Copied";
    } catch (_) {
      const range = document.createRange();
      range.selectNodeContents(installCmd);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      copyBtn.textContent = "Selected";
    }
    setTimeout(() => { copyBtn.textContent = "Copy"; }, 1500);
  });

  // ---------- jobs ----------

  async function loadJobs() {
    refreshJobsBtn.disabled = true;
    try {
      const res = await apiFetch("/api/jobs");
      if (!res.ok) return;
      const data = await res.json();
      renderJobs(Array.isArray(data.jobs) ? data.jobs : []);
    } catch (_) {
      /* silent; session redirect handles auth */
    } finally {
      refreshJobsBtn.disabled = false;
    }
  }

  function renderJobs(jobs) {
    jobsList.innerHTML = "";
    jobsCount.textContent = `${jobs.length} package${jobs.length === 1 ? "" : "s"}`;
    if (!jobs.length) {
      jobsEmpty.hidden = false;
      return;
    }
    jobsEmpty.hidden = true;
    jobs.forEach((job, index) => {
      const row = document.createElement("div");
      row.className = "job-row";
      row.style.animationDelay = `${Math.min(index * 40, 240)}ms`;

      const nameWrap = document.createElement("div");
      nameWrap.className = "job-name";
      const strong = document.createElement("strong");
      strong.textContent = (job.status === "done" && job.download_name) ? job.download_name : job.filename;
      const sub = document.createElement("span");
      sub.textContent = `${timeAgo(job.created_at)}${job.size_bytes ? ` · ${formatSize(job.size_bytes)}` : ""}`;
      nameWrap.append(strong, sub);

      const fw = document.createElement("div");
      fw.className = "job-framework";
      fw.textContent = job.detected_label || (job.detected ? job.detected : "Pending");
      if (job.status === "error" && job.error) fw.title = job.error;

      const badge = document.createElement("span");
      badge.className = `badge ${job.status || ""}`;
      const label = job.status === "done" ? "Ready" : job.status === "error" ? "Failed" : job.status === "building" ? "Building" : "Queued";
      badge.textContent = label;

      const actions = document.createElement("div");
      actions.className = "job-actions";
      if (job.status === "done") {
        const dl = document.createElement("a");
        dl.className = "btn small ghost";
        dl.href = `/api/jobs/${job.id}/download`;
        dl.setAttribute("download", job.download_name || "installer.msi");
        dl.textContent = "Download";
        actions.appendChild(dl);
      }
      const del = document.createElement("button");
      del.type = "button";
      del.className = "icon-btn";
      del.title = "Remove from recent builds";
      del.setAttribute("aria-label", "Remove job");
      del.innerHTML = "&times;";
      const finished = job.status === "done" || job.status === "error";
      del.disabled = !finished;
      if (!finished) del.style.opacity = "0.35";
      del.addEventListener("click", async () => {
        if (!finished) return;
        try {
          const res = await apiFetch(`/api/jobs/${job.id}`, { method: "DELETE" });
          if (res.ok) {
            toast("Job removed.", "success");
            loadJobs();
          } else {
            toast("Could not remove that job.", "error");
          }
        } catch (_) {
          toast("Network error while removing the job.", "error");
        }
      });
      actions.appendChild(del);

      row.append(nameWrap, fw, badge, actions);
      jobsList.appendChild(row);
    });
  }

  refreshJobsBtn.addEventListener("click", loadJobs);

  logoutBtn.addEventListener("click", async () => {
    try {
      await fetch("/api/logout", { method: "POST", credentials: "same-origin" });
    } catch (_) { /* ignore */ }
    window.location.replace("/login");
  });

  // ---------- start ----------

  (async () => {
    const authed = await loadSession();
    if (!authed) return;
    await loadHealth();
    await loadJobs();
    // Refresh job status periodically so long-running builds appear in history.
    setInterval(() => {
      if (!busy && document.visibilityState === "visible") loadJobs();
    }, 15000);
  })();
})();
