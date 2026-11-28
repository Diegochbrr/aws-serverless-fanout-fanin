const state = {
  selectedFile: null,
  activeImageId: null,
  activeExecutionArn: null,
  pollTimer: null,
  lastReportJson: null,
};

const els = {
  bucketNameBadge: document.getElementById("bucketNameBadge"),
  dlqChip: document.getElementById("dlqChip"),
  dlqCountBadge: document.getElementById("dlqCountBadge"),
  alarmChip: document.getElementById("alarmChip"),
  alarmStateBadge: document.getElementById("alarmStateBadge"),

  uploadForm: document.getElementById("uploadForm"),
  dropZone: document.getElementById("dropZone"),
  fileInput: document.getElementById("fileInput"),
  dropPrompt: document.getElementById("dropPrompt"),
  previewBox: document.getElementById("previewBox"),
  localPreviewImg: document.getElementById("localPreviewImg"),
  previewFileName: document.getElementById("previewFileName"),
  previewFileSize: document.getElementById("previewFileSize"),
  imageIdInput: document.getElementById("imageIdInput"),
  uploadProgressWrap: document.getElementById("uploadProgressWrap"),
  uploadProgressBar: document.getElementById("uploadProgressBar"),
  uploadProgressText: document.getElementById("uploadProgressText"),
  btnUpload: document.getElementById("btnUpload"),

  btnCorruptTest: document.getElementById("btnCorruptTest"),
  btnReprocessDlq: document.getElementById("btnReprocessDlq"),
  dlqPreviewBox: document.getElementById("dlqPreviewBox"),
  btnRefreshExecutions: document.getElementById("btnRefreshExecutions"),
  executionsList: document.getElementById("executionsList"),

  activeImageBadge: document.getElementById("activeImageBadge"),
  overallStatusBadge: document.getElementById("overallStatusBadge"),
  totalDurationBadge: document.getElementById("totalDurationBadge"),
  nodeSource: document.getElementById("nodeSource"),
  nodeSourceSub: document.getElementById("nodeSourceSub"),
  nodeConsolidator: document.getElementById("nodeConsolidator"),
  nodeConsolidatorSub: document.getElementById("nodeConsolidatorSub"),
  nodeDlqCatch: document.getElementById("nodeDlqCatch"),
  nodeDlqSub: document.getElementById("nodeDlqSub"),
  timelineScaleLabel: document.getElementById("timelineScaleLabel"),
  timelineRows: document.getElementById("timelineRows"),
  errorBanner: document.getElementById("errorBanner"),

  resultsEmptyState: document.getElementById("resultsEmptyState"),
  resultsContent: document.getElementById("resultsContent"),
  galleryGrid: document.getElementById("galleryGrid"),
  metadataSpecs: document.getElementById("metadataSpecs"),
  jsonReportViewer: document.getElementById("jsonReportViewer"),
  btnCopyJson: document.getElementById("btnCopyJson"),
  btnDownloadJson: document.getElementById("btnDownloadJson"),

  chkFilterActiveImage: document.getElementById("chkFilterActiveImage"),
  serviceSelect: document.getElementById("serviceSelect"),
  btnRefreshLogs: document.getElementById("btnRefreshLogs"),
  logsTableBody: document.getElementById("logsTableBody"),
  toastContainer: document.getElementById("toastContainer"),
};

function notify(message) {
  const item = document.createElement("div");
  item.className = "toast";
  item.textContent = message;
  els.toastContainer.appendChild(item);
  setTimeout(() => item.remove(), 4200);
}

function formatBytes(bytes) {
  if (bytes == null || isNaN(bytes)) return "--";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text == null ? "" : String(text);
  return div.innerHTML;
}

async function apiFetch(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.error || `Error HTTP ${res.status}`);
  }
  return data;
}

function setSelectedFile(file) {
  if (!file) return;
  state.selectedFile = file;
  els.dropPrompt.classList.add("hidden");
  els.previewBox.classList.remove("hidden");
  els.localPreviewImg.src = URL.createObjectURL(file);
  els.previewFileName.textContent = file.name;
  els.previewFileSize.textContent = formatBytes(file.size);

  const cleanStem = file.name.replace(/\.[^/.]+$/, "").replace(/[^a-zA-Z0-9_-]+/g, "-");
  els.imageIdInput.value = `${cleanStem}-${Math.floor(Date.now() / 1000).toString().slice(-4)}`;
}

function uploadWithProgress(url, file, contentType) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", url, true);
    xhr.setRequestHeader("Content-Type", contentType);
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable) {
        const pct = Math.round((ev.loaded / ev.total) * 100);
        els.uploadProgressBar.style.width = `${pct}%`;
        els.uploadProgressText.textContent = `Subiendo directamente a Amazon S3 (${pct}%)...`;
      }
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve();
      else reject(new Error(`Error subiendo a S3 (${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error("Error de red al subir la imagen hacia Amazon S3."));
    xhr.send(file);
  });
}

async function refreshDlqStatus() {
  try {
    const data = await apiFetch("/api/dlq");
    els.dlqCountBadge.textContent = String(data.visibleMessages);
    els.alarmStateBadge.textContent = data.alarmState;

    els.dlqChip.classList.toggle("alert-active", data.visibleMessages > 0);
    els.alarmChip.classList.toggle("alert-active", data.alarmState === "ALARM");

    if (data.visibleMessages > 0 && data.sampleMessages.length > 0) {
      const sample = data.sampleMessages[0].payload || {};
      const failedKey = sample.key || ((sample.detail || {}).object || {}).key || "desconocido";
      els.dlqPreviewBox.classList.remove("hidden");
      els.dlqPreviewBox.innerHTML = `<strong>${data.visibleMessages} mensaje(s) en DLQ:</strong> último objeto capturado <code>${escapeHtml(failedKey)}</code>`;
    } else {
      els.dlqPreviewBox.classList.add("hidden");
    }
  } catch (err) {
    console.error("Error consultando DLQ:", err);
  }
}

async function refreshExecutionsList() {
  try {
    const data = await apiFetch("/api/executions");
    els.bucketNameBadge.textContent = data.bucket;

    if (!data.executions.length) {
      els.executionsList.innerHTML = `<div class="empty-hint">Aún no hay ejecuciones registradas.</div>`;
      return;
    }

    els.executionsList.innerHTML = data.executions
      .map((ex) => {
        const isActive = state.activeExecutionArn === ex.executionArn || (!state.activeExecutionArn && state.activeImageId === ex.imageId);
        const badgeCls =
          ex.status === "SUCCEEDED"
            ? "badge-succeeded"
            : ex.status === "FAILED"
            ? "badge-failed"
            : "badge-running";
        const durText = ex.durationMs != null ? `${Math.round(ex.durationMs)} ms` : "En curso";
        return `
          <div class="exec-item ${isActive ? "active" : ""}" data-image-id="${escapeHtml(ex.imageId)}" data-exec-arn="${escapeHtml(ex.executionArn)}">
            <div>
              <div class="exec-item-title">${escapeHtml(ex.imageId)}</div>
              <div class="exec-item-sub">${escapeHtml(ex.triggerSource)} · ${durText}</div>
            </div>
            <span class="badge ${badgeCls}">${escapeHtml(ex.status)}</span>
          </div>
        `;
      })
      .join("");

    els.executionsList.querySelectorAll(".exec-item").forEach((node) => {
      node.addEventListener("click", () => {
        selectExecution(node.dataset.imageId, node.dataset.execArn);
      });
    });

    if (!state.activeImageId && data.executions.length > 0) {
      selectExecution(data.executions[0].imageId, data.executions[0].executionArn);
    }
  } catch (err) {
    console.error("Error listando ejecuciones:", err);
  }
}

function resetNodeClasses(el) {
  el.classList.remove("state-PENDING", "state-RUNNING", "state-SUCCEEDED", "state-FAILED");
}

function renderWorkflowTelemetry(statusData) {
  els.activeImageBadge.textContent = `imageId: ${statusData.imageId}`;

  if (!statusData.found) {
    els.overallStatusBadge.className = "badge badge-running";
    els.overallStatusBadge.textContent = "ESPERANDO EVENTBRIDGE";
    els.totalDurationBadge.textContent = "...";
    return;
  }

  const st = statusData.status;
  els.overallStatusBadge.className =
    st === "SUCCEEDED"
      ? "badge badge-succeeded"
      : st === "FAILED"
      ? "badge badge-failed"
      : "badge badge-running";
  els.overallStatusBadge.textContent = st;
  els.totalDurationBadge.textContent = `${Math.round(statusData.totalDurationMs || 0)} ms`;

  resetNodeClasses(els.nodeSource);
  els.nodeSource.classList.add("state-SUCCEEDED");
  els.nodeSourceSub.textContent = statusData.sourceKey || `uploads/${statusData.imageId}`;

  const telemetry = statusData.telemetry || { branches: [], consolidator: {}, dlqStep: {}, failures: [] };

  telemetry.branches.forEach((b) => {
    const card = document.querySelector(`.branch-node[data-branch="${b.id}"]`);
    if (!card) return;
    resetNodeClasses(card);
    card.classList.add(`state-${b.status}`);
    const sub = card.querySelector(".branch-time");
    if (b.status === "SUCCEEDED") {
      sub.textContent = `Completado en ${Math.round(b.durationMs)} ms`;
    } else if (b.status === "RUNNING") {
      sub.textContent = `Ejecutando (${Math.round(b.durationMs)} ms)...`;
    } else if (b.status === "FAILED") {
      sub.textContent = "Fallo detectado";
    } else {
      sub.textContent = "Pendiente";
    }
  });

  const cons = telemetry.consolidator || { status: "PENDING" };
  resetNodeClasses(els.nodeConsolidator);
  els.nodeConsolidator.classList.add(`state-${cons.status}`);
  els.nodeConsolidatorSub.textContent =
    cons.status === "SUCCEEDED"
      ? `Reporte listo (${Math.round(cons.durationMs)} ms)`
      : cons.status === "RUNNING"
      ? "Consolidando salidas..."
      : "Barrera de sincronización";

  const dlqNode = telemetry.dlqStep || { status: "PENDING" };
  if (dlqNode.status === "SUCCEEDED" || dlqNode.status === "RUNNING" || st === "FAILED") {
    els.nodeDlqCatch.classList.remove("hidden");
    resetNodeClasses(els.nodeDlqCatch);
    els.nodeDlqCatch.classList.add(`state-${dlqNode.status === "PENDING" ? "FAILED" : dlqNode.status}`);
    els.nodeDlqSub.textContent = dlqNode.status === "SUCCEEDED" ? "Mensaje depositado en SQS" : "Procesando captura";
  } else {
    els.nodeDlqCatch.classList.add("hidden");
  }

  // Renderizar barras de concurrencia en milisegundos
  const maxSpan = Math.max(statusData.totalDurationMs || 1, 100);
  els.timelineScaleLabel.textContent = `0 ms — ${Math.round(maxSpan)} ms`;

  const timelineItems = [...telemetry.branches];
  if (cons.startOffsetMs != null) {
    timelineItems.push({ ...cons, isFanIn: true });
  }

  els.timelineRows.innerHTML = timelineItems
    .map((item) => {
      const leftPct = item.startOffsetMs != null ? Math.min((item.startOffsetMs / maxSpan) * 100, 96) : 0;
      const widthPct =
        item.durationMs != null
          ? Math.max(Math.min((item.durationMs / maxSpan) * 100, 100 - leftPct), 2.5)
          : item.status === "FAILED"
          ? 18
          : 0;
      const barCls = item.status === "FAILED" ? "bar-failed" : item.isFanIn ? "bar-fanin" : "";
      const labelRight =
        item.durationMs != null
          ? `${Math.round(item.durationMs)} ms`
          : item.status === "FAILED"
          ? "FALLÓ"
          : "--";
      return `
        <div class="timeline-row">
          <span>${escapeHtml(item.label)}</span>
          <div class="timeline-track">
            <div class="timeline-bar ${barCls}" style="left:${leftPct.toFixed(1)}%; width:${widthPct.toFixed(1)}%;"></div>
          </div>
          <span class="mono">${labelRight}</span>
        </div>
      `;
    })
    .join("");

  if (st === "FAILED" && telemetry.failures && telemetry.failures.length > 0) {
    const f = telemetry.failures[0];
    let cleanCause = f.cause || "";
    try {
      const parsedCause = JSON.parse(cleanCause);
      cleanCause = parsedCause.errorMessage || cleanCause;
    } catch (_) {}
    els.errorBanner.classList.remove("hidden");
    els.errorBanner.innerHTML = `<strong>Excepción capturada (${escapeHtml(f.error)}):</strong> ${escapeHtml(cleanCause)} — Evento enviado a Amazon SQS Dead Letter Queue.`;
  } else {
    els.errorBanner.classList.add("hidden");
  }
}

function renderConsolidatedResults(statusData) {
  if (statusData.status !== "SUCCEEDED" || !statusData.report) {
    els.resultsContent.classList.add("hidden");
    els.resultsEmptyState.classList.remove("hidden");
    els.btnCopyJson.disabled = true;
    els.btnDownloadJson.classList.add("disabled-link");
    return;
  }

  els.resultsEmptyState.classList.add("hidden");
  els.resultsContent.classList.remove("hidden");

  const report = statusData.report;
  const assets = statusData.assets || {};
  const origBytes = (assets.original || {}).sizeBytes || (report.metadata || {}).sizeBytes || 0;

  const cards = [
    { key: "original", title: "Imagen Original", desc: `${report.metadata.width}x${report.metadata.height} px` },
    { key: "thumbnail", title: "Thumbnail", desc: "Miniatura (máx. 200x200 px)" },
    { key: "web", title: "Versión Web", desc: "Optimizada Web (máx. 1280 px)" },
    { key: "mobile", title: "Versión Mobile", desc: "Optimizada Móvil (máx. 640 px)" },
  ];

  els.galleryGrid.innerHTML = cards
    .map((c) => {
      const info = assets[c.key];
      if (!info) return "";
      const savingPct =
        c.key !== "original" && origBytes > 0 && info.sizeBytes < origBytes
          ? ` (-${Math.round((1 - info.sizeBytes / origBytes) * 100)}%)`
          : "";
      return `
        <div class="asset-card">
          <div class="asset-thumb-wrap">
            <img src="${escapeHtml(info.url)}" alt="${escapeHtml(c.title)}" loading="lazy" />
          </div>
          <div class="asset-body">
            <strong>${escapeHtml(c.title)}</strong>
            <div class="asset-meta-line">
              <span>${escapeHtml(c.desc)}</span>
              <span class="mono">${formatBytes(info.sizeBytes)}${savingPct}</span>
            </div>
            <a class="asset-link" href="${escapeHtml(info.url)}" target="_blank" rel="noopener">Abrir archivo desde S3 ↗</a>
          </div>
        </div>
      `;
    })
    .join("");

  const meta = report.metadata || {};
  const specs = [
    ["Ancho", `${meta.width || "--"} px`],
    ["Alto", `${meta.height || "--"} px`],
    ["Formato", meta.format || "--"],
    ["Modo de Color", meta.mode || "--"],
    ["Peso Original", formatBytes(meta.sizeBytes)],
    ["Relación Aspecto", meta.aspectRatio != null ? String(meta.aspectRatio) : "--"],
  ];
  els.metadataSpecs.innerHTML = specs
    .map(([k, v]) => `<div class="spec-box"><span>${escapeHtml(k)}</span><strong>${escapeHtml(v)}</strong></div>`)
    .join("");

  state.lastReportJson = JSON.stringify(report, null, 2);
  els.jsonReportViewer.textContent = state.lastReportJson;
  els.btnCopyJson.disabled = false;

  if (assets.report && assets.report.url) {
    els.btnDownloadJson.href = assets.report.url;
    els.btnDownloadJson.classList.remove("disabled-link");
  }
}

async function refreshLogs() {
  try {
    const params = new URLSearchParams();
    if (els.chkFilterActiveImage.checked && state.activeImageId) {
      params.set("imageId", state.activeImageId);
    }
    if (els.serviceSelect.value) {
      params.set("service", els.serviceSelect.value);
    }

    const data = await apiFetch(`/api/logs?${params.toString()}`);
    if (!data.entries.length) {
      els.logsTableBody.innerHTML = `<tr><td colspan="5" class="empty-cell">No hay registros en CloudWatch para el filtro actual (los logs pueden tardar 2-4 segundos en indexarse).</td></tr>`;
      return;
    }

    els.logsTableBody.innerHTML = data.entries
      .map((entry) => {
        const timeShort = (entry.timestamp || "").replace("T", " ").slice(11, 23);
        const dur = entry.durationMs != null ? `${entry.durationMs} ms` : "--";
        const rawJson = escapeHtml(JSON.stringify(entry.raw, null, 2));
        return `
          <tr title="Haz clic para alternar detalle JSON">
            <td class="mono">${escapeHtml(timeShort)}</td>
            <td class="mono">${escapeHtml(entry.service)}</td>
            <td><span class="lvl-${escapeHtml(entry.level)}">${escapeHtml(entry.level)}</span></td>
            <td>
              <div>${escapeHtml(entry.message)}</div>
              <pre class="json-viewer hidden" style="margin-top:6px;">${rawJson}</pre>
            </td>
            <td class="mono">${escapeHtml(dur)}</td>
          </tr>
        `;
      })
      .join("");

    els.logsTableBody.querySelectorAll("tr").forEach((row) => {
      row.addEventListener("click", () => {
        const pre = row.querySelector("pre");
        if (pre) pre.classList.toggle("hidden");
      });
    });
  } catch (err) {
    console.error("Error cargando logs:", err);
  }
}

async function pollActiveExecution() {
  if (!state.activeImageId) return;
  if (state.pollTimer) {
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }

  try {
    const qs = state.activeExecutionArn ? `?executionArn=${encodeURIComponent(state.activeExecutionArn)}` : "";
    const statusData = await apiFetch(`/api/status/${encodeURIComponent(state.activeImageId)}${qs}`);

    if (statusData.found && statusData.executionArn) {
      state.activeExecutionArn = statusData.executionArn;
    }

    renderWorkflowTelemetry(statusData);
    renderConsolidatedResults(statusData);

    if (!statusData.found || statusData.status === "RUNNING") {
      state.pollTimer = setTimeout(pollActiveExecution, 1400);
    } else {
      await Promise.all([refreshExecutionsList(), refreshDlqStatus(), refreshLogs()]);
      // Segundo refresco corto para asegurar que CloudWatch termine de ingerir los ultimos eventos
      setTimeout(refreshLogs, 3000);
    }
  } catch (err) {
    console.error("Error consultando estado:", err);
  }
}

function selectExecution(imageId, executionArn = null) {
  state.activeImageId = imageId;
  state.activeExecutionArn = executionArn;
  pollActiveExecution();
  refreshLogs();
}

// Eventos de UI
els.dropZone.addEventListener("dragover", (ev) => {
  ev.preventDefault();
  els.dropZone.classList.add("drag-over");
});
els.dropZone.addEventListener("dragleave", () => els.dropZone.classList.remove("drag-over"));
els.dropZone.addEventListener("drop", (ev) => {
  ev.preventDefault();
  els.dropZone.classList.remove("drag-over");
  if (ev.dataTransfer.files && ev.dataTransfer.files[0]) {
    setSelectedFile(ev.dataTransfer.files[0]);
  }
});
els.fileInput.addEventListener("change", () => {
  if (els.fileInput.files && els.fileInput.files[0]) {
    setSelectedFile(els.fileInput.files[0]);
  }
});

els.uploadForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (!state.selectedFile) {
    notify("Selecciona primero una imagen desde tu computador.");
    return;
  }

  try {
    els.btnUpload.disabled = true;
    els.uploadProgressWrap.classList.remove("hidden");
    els.uploadProgressBar.style.width = "8%";

    const signed = await apiFetch("/api/upload-url", {
      method: "POST",
      body: JSON.stringify({
        filename: state.selectedFile.name,
        imageId: els.imageIdInput.value.trim(),
        contentType: state.selectedFile.type || "image/jpeg",
      }),
    });

    await uploadWithProgress(signed.uploadUrl, state.selectedFile, signed.contentType);
    els.uploadProgressText.textContent = "Imagen almacenada en S3. Iniciando ejecución paralela...";
    notify(`Imagen '${signed.imageId}' cargada en S3. Monitoreando Fan-Out y Fan-In...`);

    selectExecution(signed.imageId, null);
    setTimeout(() => els.uploadProgressWrap.classList.add("hidden"), 1800);
  } catch (err) {
    notify(`Error en la carga: ${err.message}`);
    els.uploadProgressWrap.classList.add("hidden");
  } finally {
    els.btnUpload.disabled = false;
  }
});

els.btnCorruptTest.addEventListener("click", async () => {
  try {
    els.btnCorruptTest.disabled = true;
    const customId = `fallo-${Math.floor(Date.now() / 1000).toString().slice(-4)}`;
    const res = await apiFetch("/api/upload-url", {
      method: "POST",
      body: JSON.stringify({ mode: "corrupt", imageId: customId }),
    });
    notify(`Archivo corrupto '${res.imageId}' subido a S3 para probar captura hacia SQS DLQ.`);
    selectExecution(res.imageId, null);
  } catch (err) {
    notify(`Error al simular fallo: ${err.message}`);
  } finally {
    els.btnCorruptTest.disabled = false;
  }
});

els.btnReprocessDlq.addEventListener("click", async () => {
  try {
    els.btnReprocessDlq.disabled = true;
    notify("Reparando objeto corrupto y ejecutando Lambda de reprocesamiento desde SQS DLQ...");
    const res = await apiFetch("/api/reprocess", {
      method: "POST",
      body: JSON.stringify({ repairCorruptImages: true, maxMessages: 10 }),
    });

    if (res.reprocessedCount > 0 && res.executions && res.executions[0]) {
      const first = res.executions[0];
      const imgId = first.key.replace(/^uploads\//, "").replace(/\.[^/.]+$/, "");
      notify(`Reprocesamiento iniciado (${res.reprocessedCount} mensaje(s) drenados de la DLQ).`);
      selectExecution(imgId, first.executionArn);
    } else {
      notify("La cola SQS DLQ no tiene mensajes pendientes por reprocesar.");
      await refreshDlqStatus();
    }
  } catch (err) {
    notify(`Error al reprocesar DLQ: ${err.message}`);
  } finally {
    els.btnReprocessDlq.disabled = false;
  }
});

els.btnCopyJson.addEventListener("click", async () => {
  if (!state.lastReportJson) return;
  await navigator.clipboard.writeText(state.lastReportJson);
  notify("JSON consolidado copiado al portapapeles.");
});

els.btnRefreshExecutions.addEventListener("click", refreshExecutionsList);
els.btnRefreshLogs.addEventListener("click", refreshLogs);
els.chkFilterActiveImage.addEventListener("change", refreshLogs);
els.serviceSelect.addEventListener("change", refreshLogs);

// Carga inicial
Promise.all([refreshExecutionsList(), refreshDlqStatus()]);
setInterval(refreshDlqStatus, 15000);
