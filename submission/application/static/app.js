/* PatramGuard Production Document Reviewer Frontend
   Strict DOM construction (no unsafe innerHTML on untrusted data), stale-request
   protection, immediate decision clearing on input change, and server-authoritative
   image sanitization & draft-export gating. */

(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const state = {
    config: null,
    operationMode: "fixture", // "live" | "fixture" | "recorded"
    operatingMode: "high_assurance", // "high_assurance" | "balanced"
    task: "invoice_payable", // "invoice_payable" | "receipt_total"
    selectedExampleId: null,
    upload: null, // { token, filename, image_sha256, width, height, preview_data_url }
    zoom: 1,
    busy: false,
    requestSeq: 0,
    activeController: null,
    lastResult: null,
  };

  // Safe DOM builder helpers
  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null) continue;
      if (k === "className") {
        node.className = v;
      } else if (k === "text") {
        node.textContent = String(v);
      } else if (k.startsWith("data-")) {
        node.setAttribute(k, String(v));
      } else {
        node.setAttribute(k, String(v));
      }
    }
    for (const child of children) {
      if (child === null || child === undefined) continue;
      if (typeof child === "string") {
        node.appendChild(document.createTextNode(child));
      } else {
        node.appendChild(child);
      }
    }
    return node;
  }

  function svgIcon(kind) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 20 20");
    svg.setAttribute("fill", "none");
    svg.setAttribute("aria-hidden", "true");

    const add = (tag, attrs) => {
      const n = document.createElementNS(ns, tag);
      for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
      svg.appendChild(n);
    };

    if (kind === "accept") {
      add("circle", { cx: "10", cy: "10", r: "8", stroke: "currentColor", "stroke-width": "1.8" });
      add("path", { d: "M6.6 10.2l2.2 2.3 4.6-4.8", stroke: "currentColor", "stroke-width": "1.9", "stroke-linecap": "round", "stroke-linejoin": "round" });
    } else if (kind === "review") {
      add("path", { d: "M10 2.6L18 16.6H2L10 2.6Z", stroke: "currentColor", "stroke-width": "1.8", "stroke-linejoin": "round" });
      add("path", { d: "M10 8v4", stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round" });
      add("circle", { cx: "10", cy: "14.3", r: "0.95", fill: "currentColor" });
    } else if (kind === "abstain") {
      add("circle", { cx: "10", cy: "10", r: "8", stroke: "currentColor", "stroke-width": "1.8" });
      add("path", { d: "M6.5 10h7", stroke: "currentColor", "stroke-width": "2", "stroke-linecap": "round" });
    } else if (kind === "download") {
      add("path", { d: "M10 3.5v9M10 12.5l-3.2-3.2M10 12.5l3.2-3.2", stroke: "currentColor", "stroke-width": "1.7", "stroke-linecap": "round", "stroke-linejoin": "round" });
      add("path", { d: "M4 14.5v1.5a1.5 1.5 0 0 0 1.5 1.5h9a1.5 1.5 0 0 0 1.5-1.5v-1.5", stroke: "currentColor", "stroke-width": "1.7", "stroke-linecap": "round" });
    } else {
      add("circle", { cx: "10", cy: "10", r: "8", stroke: "currentColor", "stroke-width": "1.8" });
      add("path", { d: "M10 6.5v4.2", stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round" });
      add("circle", { cx: "10", cy: "13.7", r: "0.95", fill: "currentColor" });
    }
    return svg;
  }

  function getModeSpec(modeId) {
    if (!state.config) return null;
    return state.config.operating_modes.find((m) => m.id === modeId) || null;
  }

  function getTaskSpec(taskId) {
    if (!state.config) return null;
    return state.config.tasks.find((t) => t.id === taskId) || null;
  }

  function getSelectedExample() {
    if (!state.config || !state.selectedExampleId) return null;
    return state.config.fictional_examples.find((ex) => ex.id === state.selectedExampleId) || null;
  }

  function hasActiveDocument() {
    if (state.operationMode === "fixture" || state.operationMode === "recorded") {
      return Boolean(getSelectedExample());
    }
    return Boolean(state.upload);
  }

  function showIntakeError(message) {
    const box = $("intake-error");
    const txt = $("intake-error-text");
    if (!message) {
      box.hidden = true;
      txt.textContent = "";
      return;
    }
    txt.textContent = message;
    box.hidden = false;
  }

  function cancelInFlight() {
    state.requestSeq += 1;
    if (state.activeController) {
      state.activeController.abort();
      state.activeController = null;
    }
    state.busy = false;
  }

  function clearDecision() {
    cancelInFlight();
    state.lastResult = null;
    renderDecisionIdle();
    updateVerifyButton();
  }

  function setZoom(nextZoom) {
    const clamped = Math.min(2.75, Math.max(0.6, Math.round(nextZoom * 100) / 100));
    state.zoom = clamped;
    const img = $("page-image");
    img.style.width = `${Math.round(clamped * 100)}%`;
    const active = hasActiveDocument();
    $("zoom-out").disabled = !active || clamped <= 0.6;
    $("zoom-in").disabled = !active || clamped >= 2.75;
    $("zoom-fit").disabled = !active;
    $("zoom-fit").textContent = clamped === 1 ? "Fit width" : `${Math.round(clamped * 100)}% · Reset`;
  }

  function renderHeaderAndBanner() {
    if (!state.config) return;
    const opPill = $("header-op-pill");
    const opText = $("header-op-text");
    const polText = $("header-policy-text");
    const banner = $("mode-banner");
    const bannerText = $("mode-banner-text");
    const modeSpec = getModeSpec(state.operatingMode);

    if (modeSpec) {
      polText.textContent = `${modeSpec.label} · ${modeSpec.policy_key}`;
    }

    if (state.operationMode === "fixture") {
      opPill.dataset.tone = "fixture";
      opText.textContent = "Simulated · Fixture mode";
      banner.hidden = false;
      banner.dataset.tone = "fixture";
      bannerText.textContent =
        "Simulated readings (reader: fixture) · Demonstration on registered fictional invoices only. No Patram model inference is run and draft export is disabled.";
    } else if (state.operationMode === "recorded") {
      opPill.dataset.tone = "recorded";
      opText.textContent = "Recorded Patram results";
      banner.hidden = false;
      banner.dataset.tone = "recorded";
      bannerText.textContent =
        "Recorded demonstration · Displays authentic archived Patram decisions for cleared fictional examples. Draft export is disabled outside live verification.";
    } else if (state.config.live.available) {
      opPill.dataset.tone = "live";
      opText.textContent = `Live Patram 1.5 · ${state.config.live.gpu_name || "GPU"}`;
      banner.hidden = true;
    } else {
      opPill.dataset.tone = "unavailable";
      opText.textContent = "Live Patram 1.5 · GPU/token required";
      banner.hidden = false;
      banner.dataset.tone = "error";
      bannerText.textContent =
        "Live Patram 1.5-7B is unavailable on this host (requires BF16 CUDA GPU and HF_TOKEN). You can still validate and preview uploads here, or switch to Demo (Fixture) mode — PatramGuard will never silently substitute simulated results.";
    }
  }

  function renderControls() {
    if (!state.config) return;

    // Operation mode buttons
    document.querySelectorAll("[data-op-mode]").forEach((btn) => {
      const m = btn.getAttribute("data-op-mode");
      btn.setAttribute("aria-pressed", String(m === state.operationMode));
    });
    const liveMeta = $("live-status-meta");
    if (state.config.live.available) {
      liveMeta.textContent = state.config.live.gpu_name ? `Ready · ${state.config.live.gpu_name}` : "Ready";
    } else {
      liveMeta.textContent = "Requires GPU + HF_TOKEN";
    }
    $("recorded-mode-btn").hidden = !state.config.recorded_available;
    $("operation-mode-hint").textContent =
      state.operationMode === "live"
        ? "Runs frozen BF16 Patram 1.5-7B on sanitized pixels. Never falls back to fixtures."
        : state.operationMode === "fixture"
        ? "Offline software test on registered fictional examples (T01–T05)."
        : "Replays authentic archived Patram decisions with provenance.";

    // Task buttons
    document.querySelectorAll("[data-task]").forEach((btn) => {
      const t = btn.getAttribute("data-task");
      btn.setAttribute("aria-pressed", String(t === state.task));
    });
    const taskSpec = getTaskSpec(state.task);
    if (taskSpec) {
      $("task-hint").textContent = taskSpec.description;
      $("active-task-subtitle").textContent = `${taskSpec.label} · ${taskSpec.description}`;
    }

    // Operating mode buttons
    document.querySelectorAll("[data-operating-mode]").forEach((btn) => {
      const m = btn.getAttribute("data-operating-mode");
      btn.setAttribute("aria-pressed", String(m === state.operatingMode));
    });
    const modeSpec = getModeSpec(state.operatingMode);
    if (modeSpec) {
      $("policy-mode-hint").textContent = `${modeSpec.short_description} (${modeSpec.clearance_note}).`;
    }

    // Intake visibility
    const isLive = state.operationMode === "live";
    $("live-intake").hidden = !isLive;
    $("fixture-intake").hidden = isLive;

    // Example pill states
    document.querySelectorAll("[data-example-id]").forEach((btn) => {
      const id = btn.getAttribute("data-example-id");
      btn.setAttribute("aria-pressed", String(id === state.selectedExampleId));
    });

    renderHeaderAndBanner();
    updateVerifyButton();
  }

  function renderPreview() {
    const img = $("page-image");
    const empty = $("preview-empty");
    const title = $("source-title");
    const meta = $("source-meta");
    const cap = $("preview-caption");
    const clearBtn = $("clear-doc-btn");
    const viewport = $("viewport");

    viewport.scrollTop = 0;
    viewport.scrollLeft = 0;

    if (state.operationMode === "live") {
      if (state.upload) {
        title.textContent = state.upload.filename;
        meta.textContent = `${state.upload.width} × ${state.upload.height} px · Sanitized RGB · SHA-256 ${state.upload.image_sha256.slice(0, 12)}`;
        img.src = state.upload.preview_data_url;
        img.alt = `Uploaded document preview: ${state.upload.filename}`;
        img.hidden = false;
        empty.hidden = true;
        cap.textContent = "Server-sanitized single-page preview · EXIF and metadata stripped · No invented boxes";
        clearBtn.hidden = false;
        setZoom(1);
        return;
      }
      title.textContent = "No uploaded document";
      meta.textContent = "Upload one PNG, JPEG, WebP, TIFF, or BMP page above.";
      img.hidden = true;
      img.removeAttribute("src");
      img.alt = "";
      empty.hidden = false;
      cap.textContent = "Original sanitized page preview · No synthetic overlays or invented boxes";
      clearBtn.hidden = true;
      setZoom(1);
      return;
    }

    const ex = getSelectedExample();
    if (ex) {
      title.textContent = ex.label;
      meta.textContent = `Fictional invoice · ${ex.width} × ${ex.height} px · SHA-256 ${ex.image_sha256.slice(0, 12)}`;
      img.src = `/api/examples/${encodeURIComponent(ex.id)}/image`;
      img.alt = `${ex.label} — ${ex.subtitle}`;
      img.hidden = false;
      empty.hidden = true;
      cap.textContent = `Fictional demonstration invoice (${ex.id}) · Scroll or zoom to inspect printed rows`;
      clearBtn.hidden = false;
      setZoom(1);
    } else {
      title.textContent = "No fictional example selected";
      meta.textContent = "Choose one of the registered fictional invoices above.";
      img.hidden = true;
      img.removeAttribute("src");
      img.alt = "";
      empty.hidden = false;
      cap.textContent = "Original sanitized page preview · No synthetic overlays or invented boxes";
      clearBtn.hidden = true;
      setZoom(1);
    }
  }

  function updateVerifyButton() {
    const btn = $("verify-btn");
    const label = $("verify-btn-label");
    const spinner = $("verify-spinner");
    const icon = $("verify-icon");
    const caption = $("verify-caption");
    const modeSpec = getModeSpec(state.operatingMode);
    const hasDoc = hasActiveDocument();

    if (state.busy) {
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
      spinner.hidden = false;
      icon.hidden = true;
      label.textContent = "Reading this page…";
      caption.textContent = "Running isolated dual-pass verification on sanitized pixels. Please wait.";
      return;
    }

    btn.setAttribute("aria-busy", "false");
    spinner.hidden = true;
    icon.hidden = false;
    btn.disabled = !hasDoc;

    if (!hasDoc) {
      label.textContent = "Verify document";
      caption.textContent =
        state.operationMode === "live"
          ? "Upload a single-page invoice or receipt to enable verification."
          : "Select a registered fictional invoice above to run a fixture walkthrough.";
      return;
    }

    const policyTag = modeSpec ? `${modeSpec.label} (${modeSpec.policy_key})` : state.operatingMode;
    if (state.operationMode === "fixture") {
      label.textContent = `Run fixture check · ${policyTag}`;
      caption.textContent = "Executes the real verifier on simulated fixture readings. No Patram model call.";
    } else if (state.operationMode === "recorded") {
      label.textContent = `Inspect archived result · ${policyTag}`;
      caption.textContent = "Loads authentic archived Patram output for this fictional document.";
    } else {
      label.textContent = `Verify document · ${policyTag}`;
      caption.textContent = "Runs live Patram 1.5-7B inference and verification on sanitized pixels.";
    }
  }

  function renderDecisionIdle() {
    const body = $("decision-body");
    body.dataset.status = "idle";
    body.replaceChildren();

    const modeSpec = getModeSpec(state.operatingMode);
    const taskSpec = getTaskSpec(state.task);
    const hasDoc = hasActiveDocument();

    const card = el("div", { className: "idle-card" }, [
      el("h3", {
        text: hasDoc ? "Ready to verify" : "Waiting for a document",
      }),
      el("p", {
        text: hasDoc
          ? `Active configuration: ${taskSpec ? taskSpec.label : state.task} under ${
              modeSpec ? `${modeSpec.label} (${modeSpec.policy_key})` : state.operatingMode
            }. Click the button above to run verification.`
          : "Load a single-page invoice or receipt on the left. Prior decisions are always cleared whenever you change the document, task, or verification mode.",
      }),
    ]);

    if (state.operationMode === "fixture" && state.task === "receipt_total") {
      card.appendChild(
        el("p", {
          className: "currency-note",
          text: "Note: Registered fictional demonstration examples are invoices (Invoice payable). Switch to Invoice payable for fixture examples, or switch to Live Patram 1.5 to verify uploaded receipts.",
        })
      );
    }

    body.appendChild(card);
  }

  function renderDecisionLoading() {
    const body = $("decision-body");
    body.dataset.status = "loading";
    body.replaceChildren();

    const card = el("div", { className: "loading-card" }, [
      el("div", { className: "loading-head" }, [
        el("span", { className: "dark-spinner", "aria-hidden": "true" }),
        el("span", { text: "Reading this page…" }),
      ]),
      el("p", {
        text:
          state.operationMode === "live"
            ? "Patram 1.5 is extracting the target field and independently transcribing financial rows. Repeat submissions are disabled until this request finishes."
            : "Running the verifier on the registered fictional fixture readings.",
      }),
    ]);
    body.appendChild(card);
  }

  function renderDecisionError(code, message) {
    const body = $("decision-body");
    body.dataset.status = "error";
    body.replaceChildren();

    const topRow = el("div", { className: "decision-top-row" }, [
      el("span", { className: "status-badge" }, [
        svgIcon("error"),
        el("span", { text: "VERIFICATION BLOCKED" }),
      ]),
      el("span", {
        className: `origin-tag ${state.operationMode === "live" ? "live" : "simulated"}`,
        text: state.operationMode === "live" ? "Live Patram" : "Simulated fixture",
      }),
    ]);

    const headlineBlock = el("div", { className: "headline-block" }, [
      el("h2", { className: "decision-headline withheld", text: "No approved amount" }),
      el("p", { className: "decision-subheadline", text: "Verification could not run" }),
      el("p", { className: "explanation-text", text: message }),
      el("div", { className: "reason-code-row" }, [
        el("span", { text: "Code:" }),
        el("code", { className: "reason-code", text: code || "REQUEST_ERROR" }),
      ]),
    ]);

    const actionCard = el("div", { className: "action-card" }, [
      el("strong", { text: "Next step" }),
      el("p", {
        text:
          code === "LIVE_READER_UNAVAILABLE"
            ? "Run on a BF16 CUDA GPU with HF_TOKEN for live Patram inference, or switch explicitly to Demo (Fixture) mode for an offline software walkthrough."
            : "Review the configuration or inspect the original source page manually. Draft export remains disabled.",
      }),
    ]);

    body.append(topRow, headlineBlock, actionCard);
  }

  function triggerDraftDownload(payload) {
    const jsonText = JSON.stringify(payload, null, 2) + "\n";
    const blob = new Blob([jsonText], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    const reqShort = (payload.request_id || "draft").slice(0, 8);
    a.href = url;
    a.download = `patramguard_draft_${payload.policy}_${reqShort}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function renderDecisionResult(data) {
    const body = $("decision-body");
    const status = data.status || "error";
    body.dataset.status = status;
    body.replaceChildren();

    const binding = data.binding || {};
    const isSimulated = Boolean(binding.is_simulated);
    const originText =
      binding.operation_mode === "live" && binding.reader === "patram"
        ? `Live Patram · ${binding.policy_key}`
        : binding.operation_mode === "recorded"
        ? `Recorded Patram · ${binding.policy_key}`
        : `Simulated fixture · ${binding.policy_key}`;

    // 1. Top status badge + provenance tag
    const topRow = el("div", { className: "decision-top-row" }, [
      el("span", { className: "status-badge" }, [
        svgIcon(status),
        el("span", { text: data.status_label || status.toUpperCase() }),
      ]),
      el("span", {
        className: `origin-tag ${isSimulated ? "simulated" : "live"}`,
        text: originText,
      }),
    ]);

    // 2. Headline (approved amount ONLY on accept; "No approved amount" otherwise)
    const isAccept = status === "accept" && data.answer !== null && data.answer !== undefined;
    const headlineChildren = [
      el("h2", {
        className: isAccept ? "decision-headline" : "decision-headline withheld",
        text: data.headline || "No approved amount",
      }),
      el("p", {
        className: "decision-subheadline",
        text: data.subheadline || "",
      }),
    ];

    if (isAccept && data.answer) {
      const labelPieces = [el("span", { text: "Canonical role:" }), el("span", { className: "label-chip", text: data.answer.canonical_role_label })];
      if (data.answer.printed_label) {
        labelPieces.push(el("span", { text: "Printed label:" }));
        labelPieces.push(el("span", { className: "label-chip", text: data.answer.printed_label }));
      }
      headlineChildren.push(el("div", { className: "printed-label-line" }, labelPieces));

      if (data.answer.currency_missing) {
        headlineChildren.push(
          el("p", {
            className: "currency-note",
            text: "No currency symbol was printed on the target value. Confirm currency directly on the document.",
          })
        );
      }
    }

    headlineChildren.push(el("p", { className: "explanation-text", text: data.explanation || "" }));
    headlineChildren.push(
      el("div", { className: "reason-code-row" }, [
        el("span", { text: "Reason code:" }),
        el("code", { className: "reason-code", text: data.reason_code || "UNKNOWN" }),
      ])
    );

    const headlineBlock = el("div", { className: "headline-block" }, headlineChildren);

    // 3. Supporting financial evidence
    const evSection = el("div", { className: "decision-section" }, [
      el("h3", { text: "Supporting financial evidence" }),
    ]);
    if (isAccept && Array.isArray(data.evidence) && data.evidence.length > 0) {
      const list = el("ul", { className: "evidence-list" });
      for (const row of data.evidence) {
        const cls = [
          "evidence-row",
          row.is_target ? "is-target" : "",
          !row.legible ? "is-unreadable" : "",
        ]
          .filter(Boolean)
          .join(" ");
        const labelText = row.label || (row.legible ? "Unlabelled row" : "Unreadable label");
        const valText = !row.legible
          ? "Unreadable"
          : row.value_text !== null && row.value_text !== undefined
          ? row.value_text
          : "Unavailable";

        list.appendChild(
          el("li", { className: cls }, [
            el("div", { className: "ev-left" }, [
              el("span", { className: "ev-index", text: `#${row.row}` }),
              el("span", { className: "ev-label", text: labelText }),
            ]),
            el("span", { className: "ev-value", text: valText }),
          ])
        );
      }
      evSection.appendChild(list);
    } else {
      evSection.appendChild(
        el("p", {
          className: "muted-note",
          text:
            data.evidence_note ||
            (isAccept
              ? "Supporting row breakdown is unavailable for this decision."
              : "Values withheld. Inspect the financial rows directly on the source page."),
        })
      );
    }

    // 4. Verification checks
    const checks = data.checks || {};
    const makeCheckRow = (term, checkObj) => {
      const obj = checkObj || { state: "unavailable", label: "Unavailable" };
      const symbol =
        obj.state === "pass"
          ? "✓"
          : obj.state === "fail"
          ? "!"
          : obj.state === "incomplete"
          ? "…"
          : "—";
      return el("div", { className: "check-row" }, [
        el("dt", { text: term }),
        el("dd", {}, [
          el("span", { className: "check-pill", "data-state": obj.state }, [
            el("span", { "aria-hidden": "true", text: symbol }),
            el("span", { text: obj.label }),
          ]),
        ]),
      ]);
    };

    const checksSection = el("div", { className: "decision-section" }, [
      el("h3", { text: "Verification checks" }),
      el("dl", { className: "checks-list" }, [
        makeCheckRow("Amount agreement", checks.amount_match),
        makeCheckRow("Financial role match", checks.role_match),
        makeCheckRow("Arithmetic reconciliation", checks.arithmetic),
      ]),
    ]);

    if (isAccept && checks.equation) {
      checksSection.appendChild(
        el("div", {
          className: "equation-box",
          text: `Checked equation: ${checks.equation}`,
        })
      );
    }

    // 5. Recommended human action
    const action = data.action || {};
    const actionCard = el("div", { className: "action-card" }, [
      el("strong", { text: action.title || "Human review" }),
      el("p", { text: action.detail || "" }),
    ]);

    // 6. Safe Draft JSON Export
    const exportInfo = data.draft_export || { allowed: false, reason: "Draft export disabled.", payload: null };
    const exportBtn = el(
      "button",
      {
        type: "button",
        className: exportInfo.allowed ? "btn btn-primary btn-export" : "btn btn-export",
        id: "export-draft-btn",
      },
      [
        svgIcon("download"),
        el("span", {
          text: exportInfo.allowed ? "Export approved draft JSON" : "Draft JSON export unavailable",
        }),
      ]
    );
    exportBtn.disabled = !exportInfo.allowed;
    if (exportInfo.allowed && exportInfo.payload) {
      exportBtn.addEventListener("click", () => triggerDraftDownload(exportInfo.payload));
    }

    const exportRow = el("div", { className: "export-row" }, [
      exportBtn,
      el("p", { className: "export-hint", text: exportInfo.reason || "" }),
    ]);

    // 7. Bound provenance details
    const provDl = el("dl", { className: "provenance-dl" });
    const addProv = (k, v) => {
      if (v === undefined || v === null || v === "") return;
      provDl.appendChild(el("dt", { text: k }));
      provDl.appendChild(el("dd", { text: String(v) }));
    };
    addProv("Request ID", binding.request_id);
    addProv("Archive Run ID", binding.run_id);
    addProv("Policy", `${binding.operating_mode_label || binding.operating_mode} (${binding.policy_key})`);
    addProv("Policy digest", binding.policy_digest ? binding.policy_digest.slice(0, 16) + "…" : null);
    addProv("Reader / Mode", `${binding.reader} (${binding.operation_mode})`);
    addProv("Task", binding.task);
    addProv("Document SHA-256", binding.document_sha256 ? binding.document_sha256.slice(0, 16) + "…" : null);
    addProv("Release", binding.release_id);
    addProv("Model revision", binding.model_revision ? binding.model_revision.slice(0, 12) : null);
    if (typeof binding.elapsed_sec === "number") {
      addProv("Elapsed", `${binding.elapsed_sec.toFixed(2)} s`);
    }
    if (binding.extra_recovery_calls > 0) {
      addProv("Recovery calls", binding.extra_recovery_calls);
    }
    if (binding.recorded_source_run_id) {
      addProv("Archived source run", binding.recorded_source_run_id);
    }

    const provDetails = el("details", { className: "provenance-details" }, [
      el("summary", { text: "Decision binding & audit metadata" }),
      provDl,
    ]);

    body.append(topRow, headlineBlock, evSection, checksSection, actionCard, exportRow, provDetails);
  }

  async function handleFileUpload(file) {
    if (!file) return;
    showIntakeError("");
    clearDecision();

    // Release prior upload token on server best-effort.
    if (state.upload && state.upload.token) {
      const oldToken = state.upload.token;
      state.upload = null;
      fetch(`/api/upload/${encodeURIComponent(oldToken)}`, { method: "DELETE" }).catch(() => {});
    }

    const mySeq = ++state.requestSeq;
    const formData = new FormData();
    formData.append("file", file);

    try {
      const res = await fetch("/api/upload/preview", {
        method: "POST",
        body: formData,
      });
      const data = await res.json();
      if (mySeq !== state.requestSeq) return; // Stale upload discarded

      if (!res.ok || !data.ok) {
        state.upload = null;
        renderPreview();
        renderDecisionIdle();
        updateVerifyButton();
        showIntakeError(
          (data.error && data.error.message) ||
            "Choose one supported still image up to 25 MiB and 64 megapixels."
        );
        return;
      }

      state.upload = {
        token: data.upload_token,
        filename: data.filename,
        image_sha256: data.image_sha256,
        width: data.width,
        height: data.height,
        preview_data_url: data.preview_data_url,
      };
      renderPreview();
      renderDecisionIdle();
      updateVerifyButton();
    } catch (_err) {
      if (mySeq !== state.requestSeq) return;
      state.upload = null;
      renderPreview();
      updateVerifyButton();
      showIntakeError("Upload failed due to a network or server error. Please try again.");
    }
  }

  async function handleVerify() {
    if (state.busy || !hasActiveDocument()) return;
    showIntakeError("");

    const mySeq = ++state.requestSeq;
    const controller = new AbortController();
    state.activeController = controller;
    state.busy = true;
    state.lastResult = null;
    updateVerifyButton();
    renderDecisionLoading();

    const payload = {
      operation_mode: state.operationMode,
      operating_mode: state.operatingMode,
      task: state.task,
    };

    if (state.operationMode === "live") {
      payload.upload_token = state.upload.token;
      payload.document_sha256 = state.upload.image_sha256;
    } else {
      payload.example_id = state.selectedExampleId;
    }

    try {
      const res = await fetch("/api/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: controller.signal,
      });
      const data = await res.json();
      if (mySeq !== state.requestSeq) return; // Stale response ignored

      state.busy = false;
      state.activeController = null;
      updateVerifyButton();

      if (!res.ok && data.error) {
        renderDecisionError(data.error.code, data.error.message);
        return;
      }

      state.lastResult = data;
      renderDecisionResult(data);
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (mySeq !== state.requestSeq) return;
      state.busy = false;
      state.activeController = null;
      updateVerifyButton();
      renderDecisionError(
        "NETWORK_ERROR",
        "Could not reach the verification backend. Check that the local server is running and try again."
      );
    }
  }

  function clearCurrentDocument() {
    showIntakeError("");
    if (state.upload && state.upload.token) {
      const oldToken = state.upload.token;
      fetch(`/api/upload/${encodeURIComponent(oldToken)}`, { method: "DELETE" }).catch(() => {});
    }
    state.upload = null;
    state.selectedExampleId = null;
    $("file-input").value = "";
    clearDecision();
    renderControls();
    renderPreview();
  }

  function resetWorkspace() {
    showIntakeError("");
    if (state.upload && state.upload.token) {
      const oldToken = state.upload.token;
      fetch(`/api/upload/${encodeURIComponent(oldToken)}`, { method: "DELETE" }).catch(() => {});
    }
    state.upload = null;
    $("file-input").value = "";
    if (state.config) {
      state.operatingMode = state.config.default_operating_mode;
      state.task = "invoice_payable";
      state.selectedExampleId =
        state.operationMode === "fixture" && state.config.fictional_examples.length > 0
          ? state.config.fictional_examples[0].id
          : null;
    }
    clearDecision();
    renderControls();
    renderPreview();
  }

  function buildExamplePills() {
    const container = $("example-pills");
    container.replaceChildren();
    if (!state.config) return;
    for (const ex of state.config.fictional_examples) {
      const btn = el("button", {
        type: "button",
        className: "example-pill",
        "data-example-id": ex.id,
        "aria-pressed": String(ex.id === state.selectedExampleId),
        text: ex.label,
      });
      btn.addEventListener("click", () => {
        if (state.selectedExampleId === ex.id) return;
        state.selectedExampleId = ex.id;
        showIntakeError("");
        clearDecision();
        renderControls();
        renderPreview();
      });
      container.appendChild(btn);
    }
  }

  function bindEvents() {
    // Operation mode toggles
    document.querySelectorAll("[data-op-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = btn.getAttribute("data-op-mode");
        if (!next || next === state.operationMode) return;
        state.operationMode = next;
        showIntakeError("");
        if (next === "fixture" && !state.selectedExampleId && state.config?.fictional_examples?.length) {
          state.selectedExampleId = state.config.fictional_examples[0].id;
        }
        clearDecision();
        renderControls();
        renderPreview();
      });
    });

    // Task toggles
    document.querySelectorAll("[data-task]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = btn.getAttribute("data-task");
        if (!next || next === state.task) return;
        state.task = next;
        showIntakeError("");
        clearDecision();
        renderControls();
      });
    });

    // Operating mode (policy) toggles
    document.querySelectorAll("[data-operating-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = btn.getAttribute("data-operating-mode");
        if (!next || next === state.operatingMode) return;
        state.operatingMode = next;
        showIntakeError("");
        clearDecision();
        renderControls();
      });
    });

    // Switch from fixture bar to live upload
    $("switch-to-live-upload-btn").addEventListener("click", () => {
      state.operationMode = "live";
      showIntakeError("");
      clearDecision();
      renderControls();
      renderPreview();
    });

    // File upload click / keyboard / drag-and-drop
    const dropzone = $("dropzone");
    const fileInput = $("file-input");

    dropzone.addEventListener("click", () => fileInput.click());
    dropzone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        fileInput.click();
      }
    });
    fileInput.addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      if (f) handleFileUpload(f);
      fileInput.value = "";
    });
    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("drag-over");
    });
    dropzone.addEventListener("dragleave", () => dropzone.classList.remove("drag-over"));
    dropzone.addEventListener("drop", (e) => {
      e.preventDefault();
      dropzone.classList.remove("drag-over");
      const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (f) handleFileUpload(f);
    });

    // Zoom controls & keyboard shortcuts on viewport
    $("zoom-out").addEventListener("click", () => setZoom(state.zoom - 0.25));
    $("zoom-in").addEventListener("click", () => setZoom(state.zoom + 0.25));
    $("zoom-fit").addEventListener("click", () => setZoom(1));
    $("viewport").addEventListener("keydown", (e) => {
      if (!hasActiveDocument()) return;
      if (e.key === "+" || e.key === "=") {
        e.preventDefault();
        setZoom(state.zoom + 0.25);
      } else if (e.key === "-" || e.key === "_") {
        e.preventDefault();
        setZoom(state.zoom - 0.25);
      } else if (e.key === "0") {
        e.preventDefault();
        setZoom(1);
      }
    });

    // Actions
    $("verify-btn").addEventListener("click", handleVerify);
    $("clear-doc-btn").addEventListener("click", clearCurrentDocument);
    $("reset-btn").addEventListener("click", resetWorkspace);
  }

  async function init() {
    bindEvents();
    try {
      const res = await fetch("/api/config");
      const cfg = await res.json();
      state.config = cfg;
      state.operatingMode = cfg.default_operating_mode || "high_assurance";
      state.operationMode = cfg.initial_operation_mode || "fixture";
      if (state.operationMode === "fixture" && cfg.fictional_examples && cfg.fictional_examples.length > 0) {
        state.selectedExampleId = cfg.fictional_examples[0].id;
      }

      const integrityEl = $("footer-integrity");
      integrityEl.textContent = cfg.integrity && cfg.integrity.ok
        ? `Runtime integrity verified · ${cfg.release_id}`
        : "Runtime integrity warning — check server configuration";

      buildExamplePills();
      renderControls();
      renderPreview();
      renderDecisionIdle();
    } catch (_err) {
      showIntakeError("Failed to initialize application configuration from the local server.");
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
