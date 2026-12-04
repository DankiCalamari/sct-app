/* AI Branding admin — connectivity test wiring. */
(function () {
  "use strict";
  var btn = document.getElementById("ai-test-conn");
  var out = document.getElementById("ai-test-result");
  if (!btn || !out) return;

  function show(msg, isError) {
    out.hidden = false;
    out.textContent = msg;
    out.className = "ai-test-result" + (isError ? " is-error" : "");
  }

  btn.addEventListener("click", async function () {
    btn.disabled = true;
    var original = btn.textContent;
    btn.textContent = "Testing…";
    show("Checking Cloudflare Workers AI…", false);
    try {
      var res = await fetch("/api/ai/settings/test", { method: "POST" });
      var data = {};
      try { data = await res.json(); } catch (e) { /* ignore */ }
      if (!data.success) {
        show("Connection failed: " + (data.error || data.message || "Unknown error"), true);
        return;
      }
      var lines = [];
      lines.push("Cloudflare API reachable.");
      if (data.available && data.available.length) {
        lines.push("Configured model available: " + data.available.join(", "));
      } else {
        lines.push("Cloudflare reachable, but the configured model was not listed. Check plan/model availability.");
      }
      if (data.models && data.models.length) {
        lines.push("Visible models: " + data.models.length);
      }
      show(lines.join(" "), false);
    } catch (e) {
      show("Network error while testing connectivity.", true);
    } finally {
      btn.disabled = false;
      btn.textContent = original;
    }
  });
})();
