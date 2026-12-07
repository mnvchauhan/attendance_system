(function () {
  // Toast notification helper
  window.showToast = function (message, type = "info") {
    const container = document.getElementById("toast-container");
    if (!container) return;

    const palette = {
      success: "bg-emerald-600 text-white border-emerald-500",
      error: "bg-rose-600 text-white border-rose-500",
      warning: "bg-amber-500 text-slate-950 border-amber-400",
      info: "bg-slate-800 text-white border-slate-700",
    };

    const el = document.createElement("div");
    el.className = `pointer-events-auto flex items-center gap-2.5 rounded-xl border px-4 py-3 text-sm font-medium shadow-lg transition-all duration-200 ${palette[type] || palette.info}`;
    el.setAttribute("role", "status");
    el.textContent = message;
    container.appendChild(el);

    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transform = "translateY(6px)";
      setTimeout(() => el.remove(), 220);
    }, 3600);
  };

  document.addEventListener("DOMContentLoaded", () => {
    // Native <dialog> modal openers & close triggers
    document.querySelectorAll("[data-open-dialog]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = btn.getAttribute("data-open-dialog");
        const dlg = document.getElementById(id);
        if (dlg && typeof dlg.showModal === "function") {
          dlg.showModal();
        }
      });
    });

    document.querySelectorAll("[data-close-dialog]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const dlg = btn.closest("dialog");
        if (dlg) dlg.close("cancel");
      });
    });

    if (!("closedBy" in HTMLDialogElement.prototype)) {
      const outside = (e, dialog) => {
        const r = dialog.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      document.querySelectorAll('dialog[closedby="any"]').forEach((dialog) => {
        let pressedOutside = false;
        dialog.addEventListener("pointerdown", (e) => {
          pressedOutside = outside(e, dialog);
        });
        dialog.addEventListener("pointerup", (e) => {
          if (pressedOutside && outside(e, dialog)) dialog.close();
        });
      });
    }

    // Sync aria-invalid with :user-invalid for accessibility
    const syncAria = (el) => {
      if (!el.matches?.("input, select, textarea")) return;
      const invalid = el.matches(":user-invalid");
      el.setAttribute("aria-invalid", invalid ? "true" : "false");
    };
    document.querySelectorAll("input, select, textarea").forEach(syncAria);
    document.addEventListener("blur", (e) => syncAria(e.target), true);
    document.addEventListener("input", (e) => {
      if (e.target.hasAttribute("aria-invalid")) syncAria(e.target);
    });
    document.addEventListener("invalid", (e) => syncAria(e.target), true);

    // Safe confirmation handler for delete forms
    document.addEventListener("submit", (e) => {
      const form = e.target;
      const msg = form?.getAttribute?.("data-confirm");
      if (msg && !window.confirm(msg)) {
        e.preventDefault();
      }
    });
  });
})();
