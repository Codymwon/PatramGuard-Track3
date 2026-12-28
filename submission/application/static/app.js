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

    const verdictCard = el("div", { className: "verdict-card" }, [topRow, headlineBlock]);
    body.append(verdictCard, actionCard);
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

    const verdictCard = el("div", { className: "verdict-card" }, [topRow, headlineBlock]);
    body.append(verdictCard, evSection, checksSection, actionCard, exportRow, provDetails);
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
      const parts = String(ex.label || "").split(" · ");
      const idTag = parts.length > 1 ? parts[0] : ex.id;
      const titleText = parts.length > 1 ? parts.slice(1).join(" · ") : ex.label;
      const btn = el(
        "button",
        {
          type: "button",
          className: "example-pill",
          "data-example-id": ex.id,
          "aria-pressed": String(ex.id === state.selectedExampleId),
        },
        [
          el("span", { className: "ex-top" }, [
            el("span", { className: "ex-id", text: idTag }),
            el("span", { className: "ex-arrow", "aria-hidden": "true", text: "→" }),
          ]),
          el("span", { className: "ex-title", text: titleText }),
        ]
      );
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

    // Hero Upload button jumps into Live mode at the workbench
    const heroUpload = $("hero-upload-btn");
    if (heroUpload) {
      heroUpload.addEventListener("click", () => {
        state.operationMode = "live";
        showIntakeError("");
        clearDecision();
        renderControls();
        renderPreview();
        const wb = $("workbench");
        if (wb && wb.scrollIntoView) {
          wb.scrollIntoView({ behavior: "smooth", block: "start" });
        }
        setTimeout(() => {
          const dz = $("dropzone");
          if (dz && dz.focus) dz.focus({ preventScroll: true });
        }, 250);
      });
    }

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

  // -------------------------------------------------------------------------
  // Bayer 4x4 Ordered-Dithering Canvases & 5x7 Pixel-Block Display Numerals
  // -------------------------------------------------------------------------
  const BAYER4 = [
    [0, 8, 2, 10],
    [12, 4, 14, 6],
    [3, 11, 1, 9],
    [15, 7, 13, 5],
  ];

  // Warm cosmic ramp (#060505 -> #201A19 -> #443833 -> #7A6960 -> #C4B3A7 -> #F3EBE2)
  const WARM_RAMP = [
    [6, 5, 5],
    [32, 26, 25],
    [68, 56, 51],
    [122, 105, 96],
    [196, 179, 167],
    [243, 235, 226],
  ];

  function hash2(x, y) {
    const n = Math.sin(x * 127.1 + y * 311.7) * 43758.5453123;
    return n - Math.floor(n);
  }

  function renderHeroCosmos(canvas, t) {
    const ctx = canvas.getContext && canvas.getContext("2d");
    if (!ctx) return;
    const scale = 3;
    const cw = Math.max(120, Math.floor(canvas.clientWidth / scale));
    const ch = Math.max(80, Math.floor(canvas.clientHeight / scale));
    if (canvas.width !== cw || canvas.height !== ch) {
      canvas.width = cw;
      canvas.height = ch;
    }
    const img = ctx.createImageData(cw, ch);
    const data = img.data;
    const cx1 = cw * 0.14;
    const cy1 = ch * 0.24;
    const cx2 = cw * 0.87;
    const cy2 = ch * 0.22;

    for (let y = 0; y < ch; y++) {
      const ny = y / ch;
      for (let x = 0; x < cw; x++) {
        const nx = x / cw;
        const b = BAYER4[y & 3][x & 3] / 16.0;

        // Soft warm nebula band sweeping behind headline
        const wave = Math.sin(nx * 5.2 + t * 0.18) * 0.08 + Math.cos(nx * 11.0 - t * 0.12) * 0.04;
        const band = Math.max(0, 1.0 - Math.abs(ny - (0.34 + wave)) * 3.1) * 0.42;

        // Two subtle warm corner galaxies
        const d1 = Math.hypot((x - cx1) / (cw * 0.22), (y - cy1) / (ch * 0.48));
        const g1 = Math.max(0, 1 - d1);
        const swirl1 = 0.5 + 0.5 * Math.sin(Math.atan2(y - cy1, x - cx1) * 2.0 + d1 * 9.0 - t * 0.22);
        const neb1 = g1 * g1 * (0.45 + 0.55 * swirl1) * 0.62;

        const d2 = Math.hypot((x - cx2) / (cw * 0.19), (y - cy2) / (ch * 0.42));
        const g2 = Math.max(0, 1 - d2);
        const swirl2 = 0.5 + 0.5 * Math.sin(Math.atan2(y - cy2, x - cx2) * 2.0 + d2 * 8.0 + t * 0.18);
        const neb2 = g2 * g2 * (0.4 + 0.6 * swirl2) * 0.58;

        // Crisp dithered starfield speckles
        const st = hash2(x, y);
        const star = st > 0.9965 ? 0.92 : st > 0.992 ? 0.48 : 0;

        const lum = Math.min(1.0, band * 0.58 + neb1 + neb2 + star);
        const idx = Math.min(WARM_RAMP.length - 1, Math.floor(lum * (WARM_RAMP.length - 1) + b * 0.92));
        const c = WARM_RAMP[idx];
        const p = (y * cw + x) * 4;
        data[p] = c[0];
        data[p + 1] = c[1];
        data[p + 2] = c[2];
        data[p + 3] = 255;
      }
    }
    ctx.putImageData(img, 0, 0);
  }

  function renderFrameGlow(canvas) {
    const ctx = canvas.getContext && canvas.getContext("2d");
    if (!ctx) return;
    const scale = 4;
    const cw = Math.max(100, Math.floor(canvas.clientWidth / scale));
    const ch = Math.max(24, Math.floor(canvas.clientHeight / scale));
    canvas.width = cw;
    canvas.height = ch;
    const img = ctx.createImageData(cw, ch);
    const data = img.data;
    for (let y = 0; y < ch; y++) {
      const ny = y / ch;
      for (let x = 0; x < cw; x++) {
        const nx = (x - cw * 0.5) / (cw * 0.48);
        const arch = Math.max(0, 1 - nx * nx);
        const lum = Math.max(0, arch * (1 - Math.abs(ny - 0.52) * 1.9)) * 0.54;
        const b = BAYER4[y & 3][x & 3] / 16.0;
        const on = lum > b * 0.85;
        const p = (y * cw + x) * 4;
        data[p] = on ? 168 : 5;
        data[p + 1] = on ? 148 : 4;
        data[p + 2] = on ? 136 : 6;
        data[p + 3] = on ? Math.floor(lum * 255) : 0;
      }
    }
    ctx.putImageData(img, 0, 0);
  }

  function renderHorizon(canvas, t) {
    const ctx = canvas.getContext && canvas.getContext("2d");
    if (!ctx) return;
    const scale = 3;
    const cw = Math.max(120, Math.floor(canvas.clientWidth / scale));
    const ch = Math.max(80, Math.floor(canvas.clientHeight / scale));
    if (canvas.width !== cw || canvas.height !== ch) {
      canvas.width = cw;
      canvas.height = ch;
    }
    const img = ctx.createImageData(cw, ch);
    const data = img.data;

    for (let y = 0; y < ch; y++) {
      const ny = y / ch;
      for (let x = 0; x < cw; x++) {
        const nx = x / cw;
        const b = BAYER4[y & 3][x & 3] / 16.0;
        // Curved planetary dark dome rising from bottom (Screenshot 1)
        const dx = nx - 0.5;
        const domeY = 0.56 + dx * dx * 1.95;

        let lum = 0;
        if (ny < domeY) {
          // Luminous aurora waves streaming above the arc
          const dist = domeY - ny;
          const stream =
            0.55 +
            0.25 * Math.sin(nx * 26.0 + t * 0.25) +
            0.20 * Math.cos(nx * 61.0 - t * 0.14);
          const halo = Math.exp(-dist * (3.6 + 2.2 * (1 - stream)));
          const st = hash2(x + 7, y + 3) > 0.996 ? 0.85 : 0;
          lum = Math.min(1, halo * (0.78 + 0.22 * stream) + st);
        } else {
          // Deep star-dusted dark interior below horizon arc
          const inside = ny - domeY;
          const rim = Math.exp(-inside * 18.0) * 0.32;
          const st = hash2(x * 1.3, y * 1.7) > 0.993 ? 0.65 : 0;
          lum = Math.min(1, rim + st);
        }

        const idx = Math.min(WARM_RAMP.length - 1, Math.floor(lum * (WARM_RAMP.length - 1) + b * 0.88));
        const c = WARM_RAMP[idx];
        const p = (y * cw + x) * 4;
        data[p] = c[0];
        data[p + 1] = c[1];
        data[p + 2] = c[2];
        data[p + 3] = 255;
      }
    }
    ctx.putImageData(img, 0, 0);
  }

  function renderPixelStatHero() {
    const host = $("pixel-stat-hero");
    if (!host) return;
    const glyphs = {
      "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
      "/": ["00001", "00010", "00100", "00100", "01000", "10000", "00000"],
      "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
      "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    };
    const text = "0/240";
    const cell = 10;
    const gap = 2;
    const charStep = 6 * (cell + gap);
    const totalW = text.length * charStep - (cell + gap);
    const totalH = 7 * (cell + gap) - gap;
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${totalW} ${totalH}`);
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "0/240");

    for (let ci = 0; ci < text.length; ci++) {
      const rows = glyphs[text[ci]];
      if (!rows) continue;
      for (let ry = 0; ry < rows.length; ry++) {
        for (let rx = 0; rx < rows[ry].length; rx++) {
          if (rows[ry][rx] !== "1") continue;
          const rect = document.createElementNS(ns, "rect");
          rect.setAttribute("x", String(ci * charStep + rx * (cell + gap)));
          rect.setAttribute("y", String(ry * (cell + gap)));
          rect.setAttribute("width", String(cell));
          rect.setAttribute("height", String(cell));
          rect.setAttribute("fill", "#F3EBE2");
          svg.appendChild(rect);
        }
      }
    }
    host.replaceChildren(svg);
  }

  function initDitherCanvases() {
    renderPixelStatHero();
    const heroCanvas = $("hero-cosmos-canvas");
    const glowCanvas = $("frame-glow-canvas");
    const horizonCanvas = $("horizon-dither-canvas");
    if (!heroCanvas && !horizonCanvas && !glowCanvas) return;

    const reduceMotion =
      window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    const drawStatic = () => {
      if (heroCanvas) renderHeroCosmos(heroCanvas, 0);
      if (glowCanvas) renderFrameGlow(glowCanvas);
      if (horizonCanvas) renderHorizon(horizonCanvas, 0);
    };
    drawStatic();

    let resizeTimer = null;
    window.addEventListener("resize", () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(drawStatic, 160);
    });

    if (reduceMotion) return;

    let lastFrame = 0;
    const step = (ts) => {
      if (ts - lastFrame > 90) {
        lastFrame = ts;
        const t = ts * 0.001;
        if (heroCanvas) renderHeroCosmos(heroCanvas, t);
        if (horizonCanvas) renderHorizon(horizonCanvas, t);
      }
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  async function init() {
    initDitherCanvases();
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
