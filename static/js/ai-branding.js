/* AI Branding Studio — frontend logic.
 * Talks to /api/ai/generate and /api/ai/* endpoints. No secrets here. */
(function () {
  "use strict";

  var root = document.querySelector("[data-ai-studio]");
  if (!root) return;

  var els = {
    prompt: document.getElementById("ai-prompt"),
    negative: document.getElementById("ai-negative"),
    aspect: document.getElementById("ai-aspect"),
    resolution: document.getElementById("ai-resolution"),
    model: document.getElementById("ai-model"),
    brand: document.getElementById("ai-brand"),
    generate: document.getElementById("ai-generate"),
    generateLabel: document.getElementById("ai-generate-label"),
    progress: document.getElementById("ai-progress"),
    progressLabel: document.getElementById("ai-progress-label"),
    progressFill: document.getElementById("ai-progress-fill"),
    error: document.getElementById("ai-error"),
    placeholder: document.getElementById("ai-placeholder"),
    previewImg: document.getElementById("ai-preview-img"),
    previewActions: document.getElementById("ai-preview-actions"),
    promptText: document.getElementById("ai-prompt-text"),
    promptMetaSub: document.getElementById("ai-prompt-meta-sub"),
    promptMeta: document.getElementById("ai-prompt-meta"),
    regenerate: document.getElementById("ai-regenerate"),
    download: document.getElementById("ai-download"),
    save: document.getElementById("ai-save"),
    recent: document.getElementById("ai-recent"),
    recentEmpty: document.getElementById("ai-recent-empty"),
    loadMore: document.getElementById("ai-load-more"),
    refresh: document.getElementById("ai-refresh"),
    usageToday: document.getElementById("usage-today"),
    usageLimit: document.getElementById("usage-limit"),
    globalUsed: document.getElementById("global-used"),
    globalLimit: document.getElementById("global-limit"),
    usageFill: document.getElementById("usage-fill"),
  };

  var state = {
    currentImage: null,      // metadata of the image shown in preview
    lastResult: null,        // last generation response
    style: "Modern Australian",
    offset: 0,
    generating: false,
    saveCooldown: false,
  };

  var $ = function (sel) { return root.querySelector(sel); };

  function showError(msg) {
    els.error.hidden = false;
    els.error.textContent = msg || "";
  }
  function clearError() {
    els.error.hidden = true;
    els.error.textContent = "";
  }

  function setProgress(on, label) {
    if (on) {
      els.progress.hidden = false;
      els.progressLabel.textContent = label || "Generating your image…";
      els.progressFill.style.width = "35%";
      els.generate.disabled = true;
      els.generateLabel.textContent = "Generating…";
    } else {
      els.progress.hidden = true;
      els.generate.disabled = false;
      els.generateLabel.textContent = "Generate image";
    }
  }

  function updateUsage(u) {
    if (!u) return;
    if (els.usageToday) els.usageToday.textContent = u.used_today;
    if (els.usageLimit) els.usageLimit.textContent = u.limit_today;
    if (els.globalUsed) els.globalUsed.textContent = u.global_used_today;
    if (els.globalLimit) els.globalLimit.textContent = u.global_limit_today;
    var total = (u.limit_today || 0);
    if (els.usageFill && total > 0) {
      var pct = Math.min(100, Math.round((u.used_today / total) * 100));
      els.usageFill.style.width = pct + "%";
    }
  }

  function showPreviewImage(url, meta) {
    els.previewImg.src = url;
    els.previewImg.hidden = false;
    if (els.placeholder) els.placeholder.hidden = true;
    els.previewActions.hidden = false;
    if (els.download) els.download.href = url;
    if (els.promptMeta) els.promptMeta.hidden = false;
    if (els.promptText) els.promptText.textContent = meta && meta.prompt ? meta.prompt : "";
    var sub = [];
    if (meta && meta.model) sub.push(meta.model);
    if (meta && meta.width && meta.height) sub.push(meta.width + "×" + meta.height);
    if (meta && meta.created_at) sub.push(meta.created_at.replace("T", " ").slice(0, 16));
    if (els.promptMetaSub) els.promptMetaSub.textContent = sub.join(" · ");
  }

  function clearPreview() {
    els.previewImg.hidden = true;
    els.previewImg.removeAttribute("src");
    if (els.placeholder) els.placeholder.hidden = false;
    els.previewActions.hidden = true;
    els.promptMeta.hidden = true;
    state.currentImage = null;
  }

  function resetGenerateUI() {
    setProgress(false);
    els.generate.disabled = false;
    els.generateLabel.textContent = "Generate image";
  }

  async function api(path, opts) {
    var res = await fetch(path, opts);
    var data = {};
    try { data = await res.json(); } catch (e) { /* non-json */ }
    if (!res.ok && data.success === undefined) {
      data.success = false;
      data.error = data.error || ("Request failed (" + res.status + ")");
    }
    return { ok: res.ok, data: data, status: res.status };
  }

  function currentPayload(includeSeed) {
    var w = parseInt((els.aspect.value || "1024x1024").split("x")[0], 10);
    var h = parseInt((els.aspect.value || "1024x1024").split("x")[1], 10);
    var payload = {
      prompt: els.prompt.value.trim(),
      negative_prompt: els.negative.value.trim(),
      style: state.style,
      width: w,
      height: h,
      model: els.model.value,
      use_brand: els.brand.checked,
    };
    if (includeSeed && state.lastResult && state.lastResult.image && state.lastResult.image.seed) {
      payload.seed = state.lastResult.image.seed;
    }
    return payload;
  }

  async function generate(withSeed) {
    if (state.generating) return;
    if (!els.prompt.value.trim()) {
      showError("Please describe the image you want to generate.");
      els.prompt.focus();
      return;
    }
    clearError();
    state.generating = true;
    setProgress(true, "Generating your image… this usually takes 10–40 seconds.");

    try {
      var res = await api("/api/ai/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(currentPayload(withSeed)),
      });
      if (!res.data.success) {
        throw new Error(res.data.error || "Image generation failed.");
      }
      state.lastResult = res.data;
      state.currentImage = res.data.image;
      showPreviewImage(res.data.image_url, res.data.image);
      updateUsage(res.data.usage);
      els.save.disabled = false;
      setProgress(false);
      els.generateLabel.textContent = "Generate image";
      state.generating = false;
      loadRecent(false);
      // Prompt meta under preview
    } catch (err) {
      setProgress(false);
      state.generating = false;
      showError(err.message || "Image generation failed. Please try again.");
    }
  }

  async function loadRecent(loadMore) {
    var offset = loadMore ? state.offset : 0;
    var res = await api("/api/ai/images?limit=24&offset=" + offset);
    if (!res.data.success) return;
    if (!loadMore) {
      els.recent.innerHTML = "";
      state.offset = 0;
    }
    (res.data.images || []).forEach(function (img) {
      if (!els.recent.querySelector('[data-id="' + img.id + "']")) {
        els.recent.appendChild(buildRecentItem(img));
      }
    });
    state.offset += (res.data.images || []).length;
    if (els.recentEmpty) els.recentEmpty.hidden = (res.data.images || []).length > 0 || els.recent.children.length > 0;
    if (els.loadMore) els.loadMore.style.display = res.data.total && state.offset >= res.data.total ? "none" : "inline-block";
  }

  function buildRecentItem(img) {
    var el = document.createElement("div");
    el.className = "ai-recent-item";
    el.dataset.id = img.id;
    el.innerHTML =
      '<a href="' + img.url + '" target="_blank" rel="noopener">' +
        '<img src="' + img.url + '" alt="Generated image" loading="lazy">' +
      "</a>" +
      '<div class="ai-recent-meta"><span>' + (img.style || "") + '</span><span class="ai-muted">' +
        (img.created_at ? img.created_at.slice(0, 10) : "") + "</span></div>" +
      '<div class="ai-recent-actions">' +
        '<button class="ai-btn ai-btn-xs ai-btn-secondary" data-action="use" data-id="' + img.id + '">Use</button>' +
        '<button class="ai-btn ai-btn-xs ai-btn-danger" data-action="delete" data-id="' + img.id + '">Delete</button>' +
      "</div>";
    return el;
  }

  async function deleteImage(id) {
    if (!window.confirm("Delete this image? This cannot be undone.")) return;
    var res = await api("/api/ai/images/" + id + "/delete", { method: "POST" });
    if (res.data.success) {
      if (state.currentImage && state.currentImage.id === id) clearPreview();
      loadRecent(false);
    } else {
      showError(res.data.error || "Could not delete the image.");
    }
  }

  function useImage(id) {
    // Load the image's prompt back into the form so the user can tweak/regenerate.
    api("/api/ai/images/" + id).then(function (res) {
      if (!res.data.success) return;
      var img = res.data.image;
      els.prompt.value = img.prompt;
      els.negative.value = img.negative_prompt || "";
      state.style = img.style;
      // highlight style chip
      document.querySelectorAll(".ai-chip").forEach(function (c) {
        c.classList.toggle("active", c.dataset.style === state.style);
      });
      var aspectSel = els.aspect;
      for (var i = 0; i < aspectSel.options.length; i++) {
        if (aspectSel.options[i].value === img.width + "x" + img.height) {
          aspectSel.selectedIndex = i;
          break;
        }
      }
      els.resolution.textContent = img.width + "×" + img.height;
      showPreviewImage(img.url, img);
      state.currentImage = img;
      state.lastResult = { image: img };
      els.save.disabled = false;
    });
  }

  // ---- event wiring ----
  els.generate.addEventListener("click", function () { generate(false); });
  els.regenerate.addEventListener("click", function () { generate(true); });
  els.save.addEventListener("click", function () {
    if (state.saveCooldown) return;
    state.saveCooldown = true;
    els.save.disabled = true;
    els.save.textContent = "Saved ✓";
    setTimeout(function () {
      state.saveCooldown = false;
      els.save.disabled = false;
      els.save.textContent = "Save to library";
    }, 1600);
  });
  if (els.aspect) {
    els.aspect.addEventListener("change", function () {
      var parts = els.aspect.value.split("x");
      els.resolution.textContent = parts[0] + "×" + parts[1];
    });
  }
  document.querySelectorAll(".ai-chip").forEach(function (chip) {
    chip.addEventListener("click", function () {
      state.style = chip.dataset.style;
      document.querySelectorAll(".ai-chip").forEach(function (c) { c.classList.toggle("active", c === chip); });
    });
  });
  els.recent.addEventListener("click", function (ev) {
    var btn = ev.target.closest("button[data-action]");
    if (!btn) return;
    var id = btn.dataset.id;
    if (btn.dataset.action === "delete") deleteImage(id);
    else if (btn.dataset.action === "use") useImage(id);
  });
  if (els.refresh) els.refresh.addEventListener("click", function () { loadRecent(false); });
  if (els.loadMore) els.loadMore.addEventListener("click", function () { loadRecent(true); });

  // Keyboard shortcut: Ctrl/⌘+Enter generates.
  document.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && !state.generating) {
      e.preventDefault();
      generate(false);
    }
  });

  updateUsage(null);
  loadRecent(false);
})();
