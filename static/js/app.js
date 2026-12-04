// SCT Sanity & Control Tool - Client JavaScript
// Minimal vanilla JS for dashboard interactivity

document.addEventListener("DOMContentLoaded", function() {
  // Mobile sidebar drawer
  const app = document.querySelector(".app");
  const toggle = document.getElementById("mobile-nav-toggle");
  const backdrop = document.getElementById("sidebar-backdrop");
  const nav = document.getElementById("main-nav");
  function setNav(open) {
    if (!app) return;
    app.classList.toggle("nav-open", open);
    if (toggle) toggle.setAttribute("aria-expanded", open ? "true" : "false");
  }
  if (toggle) toggle.addEventListener("click", function() {
    setNav(!app.classList.contains("nav-open"));
  });
  if (backdrop) backdrop.addEventListener("click", function() { setNav(false); });
  if (nav) nav.addEventListener("click", function(e) {
    if (e.target.closest("a")) setNav(false);
  });
  document.addEventListener("keydown", function(e) {
    if (e.key === "Escape") setNav(false);
  });

  // Ticket note buttons
  document.querySelectorAll("button[data-note-kind]").forEach(function(btn) {
    btn.addEventListener("click", function() {
      const kind = btn.getAttribute("data-note-kind");
      const tid = btn.getAttribute("data-ticket-id");
      const input = document.getElementById(kind === "internal" ? "internal-note" : "customer-note");
      const note = input ? input.value.trim() : "";
      if (!note) { alert("Enter a note first."); return; }
      btn.disabled = true;
      fetch("/tickets/" + tid + "/" + (kind === "internal" ? "internal-note" : "customer-note"), {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: "note=" + encodeURIComponent(note)
      }).then(function() { window.location.reload(); })
        .catch(function() { alert("Could not save note."); btn.disabled = false; });
    });
  });

  // Quick customer creation inside ticket/quote/invoice forms
  document.querySelectorAll("[data-quick-customer]").forEach(function(btn) {
    btn.addEventListener("click", function() {
      const box = document.getElementById(btn.getAttribute("data-quick-customer"));
      if (box) box.hidden = !box.hidden;
    });
  });
  document.querySelectorAll("[data-quick-customer-submit]").forEach(function(btn) {
    btn.addEventListener("click", function() {
      const box = btn.closest("[id]");
      const fields = box.querySelectorAll("input[name]");
      const body = new URLSearchParams();
      fields.forEach(function(f) { if (f.name) body.append(f.name, f.value); });
      btn.disabled = true;
      fetch("/customers/quick", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: body.toString()
      }).then(function(r) { return r.json(); }).then(function(data) {
        if (!data.success) { alert(data.error || "Could not create customer."); btn.disabled = false; return; }
        const sel = document.getElementById(btn.getAttribute("data-select"));
        if (sel) {
          const opt = document.createElement("option");
          opt.value = data.id; opt.textContent = data.name + " (" + data.customer_id + ")";
          opt.selected = true; sel.appendChild(opt);
          sel.dispatchEvent(new Event("change"));
        }
        box.hidden = true;
        fields.forEach(function(f) { f.value = ""; });
      }).catch(function() { alert("Could not create customer."); btn.disabled = false; });
    });
  });

  // Filter ticket device dropdown by selected customer and prefill details
  const customerSelect = document.getElementById("customer_id");
  const deviceSelect = document.getElementById("device_id");
  if (customerSelect && deviceSelect) {
    const filterDevices = function() {
      const cid = customerSelect.value;
      Array.from(deviceSelect.options).forEach(function(o) {
        if (!o.value) return;
        o.hidden = !!cid && o.getAttribute("data-customer-id") !== cid;
      });
      deviceSelect.value = "";
    };
    customerSelect.addEventListener("change", filterDevices);
    filterDevices();
    deviceSelect.addEventListener("change", function() {
      const o = deviceSelect.selectedOptions[0];
      if (!o || !o.value || !o.text) return;
      const text = o.text;
      const parts = text.split(" — ");
      if (parts.length < 2) return;
      const devicePart = parts[1].replace(/ \(.*\)$/, "").trim().split(" ");
      const make = document.getElementById("device_make");
      const model = document.getElementById("device_model");
      if (make) make.value = devicePart[0] || "";
      if (model) model.value = devicePart.slice(1).join(" ");
      const m = text.match(/\(([^)]+)\)\s*$/);
      const serial = document.getElementById("serial_imei");
      if (serial && m) serial.value = m[1];
    });
  }

  // Close any open modal
  const closeButtons = document.querySelectorAll(".modal .actions .btn-secondary");
  closeButtons.forEach(function(btn) {
    btn.addEventListener("click", function() {
      const modal = btn.closest(".modal");
      if (modal) modal.classList.add("hidden");
    });
  });

  // Confirm destructive actions
  document.querySelectorAll("a[data-confirm]").forEach(function(link) {
    link.addEventListener("click", function(e) {
      if (!confirm(link.getAttribute("data-confirm"))) {
        e.preventDefault();
      }
    });
  });

  // Auto-hide flash messages after 5 seconds
  const flashes = document.querySelectorAll(".flash");
  flashes.forEach(function(flash) {
    setTimeout(function() {
      flash.classList.add("hidden");
    }, 5000);
  });
});
