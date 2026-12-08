(function () {
  let audioCtx = null;

  function ensureAudio() {
    if (!audioCtx) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (Ctx) audioCtx = new Ctx();
    }
    if (audioCtx && audioCtx.state === "suspended") {
      audioCtx.resume().catch(() => {});
    }
    return audioCtx;
  }

  function playTone(outcome) {
    const muteToggle = document.getElementById("mute-audio-toggle");
    if (muteToggle && muteToggle.checked) return;

    const ctx = ensureAudio();
    if (!ctx) return;

    const now = ctx.currentTime;
    if (outcome === "present") {
      [880, 1174.66].forEach((freq, idx) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(freq, now + idx * 0.06);
        gain.gain.setValueAtTime(0.001, now + idx * 0.06);
        gain.gain.exponentialRampToValueAtTime(0.2, now + idx * 0.06 + 0.012);
        gain.gain.exponentialRampToValueAtTime(0.001, now + idx * 0.06 + 0.13);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now + idx * 0.06);
        osc.stop(now + idx * 0.06 + 0.14);
      });
    } else if (outcome === "late") {
      [660, 523.25].forEach((freq, idx) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "triangle";
        osc.frequency.setValueAtTime(freq, now + idx * 0.09);
        gain.gain.setValueAtTime(0.001, now + idx * 0.09);
        gain.gain.exponentialRampToValueAtTime(0.22, now + idx * 0.09 + 0.015);
        gain.gain.exponentialRampToValueAtTime(0.001, now + idx * 0.09 + 0.18);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now + idx * 0.09);
        osc.stop(now + idx * 0.09 + 0.19);
      });
    } else {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sawtooth";
      osc.frequency.setValueAtTime(190, now);
      osc.frequency.linearRampToValueAtTime(145, now + 0.22);
      gain.gain.setValueAtTime(0.001, now);
      gain.gain.exponentialRampToValueAtTime(0.2, now + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.24);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + 0.25);
    }
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  document.addEventListener("DOMContentLoaded", () => {
    const scanForm = document.getElementById("usb-scan-form");
    const barcodeInput = document.getElementById("barcode-input");
    const feedbackCard = document.getElementById("scan-feedback-card");
    const feedList = document.getElementById("live-scan-feed");
    const sessionCounterEl = document.getElementById("session-scan-counter");

    // 1-Second Profile Popup Elements
    const popupEl = document.getElementById("scan-profile-popup");
    const popupBox = document.getElementById("scan-profile-box");
    const popupAvatar = document.getElementById("scan-profile-avatar");
    const popupBadge = document.getElementById("scan-profile-badge");
    const popupName = document.getElementById("scan-profile-name");
    const popupRole = document.getElementById("scan-profile-role");
    const popupNote = document.getElementById("scan-profile-note");

    // Camera controls
    const startCamBtn = document.getElementById("start-camera-btn");
    const stopCamBtn = document.getElementById("stop-camera-btn");
    const cameraSelect = document.getElementById("camera-device-select");
    const cameraStatus = document.getElementById("camera-status-text");

    let html5Qr = null;
    let cameraRunning = false;
    let lastCamCode = "";
    let lastCamTime = 0;

    // High-throughput FIFO scan queue (never drops back-to-back scans up to 500+)
    const scanQueue = [];
    let draining = false;
    let sessionCount = 0;
    let hideTimer = null;

    function resetToReadyState() {
      if (popupEl) popupEl.classList.add("hidden");
      if (feedbackCard) {
        feedbackCard.classList.remove(
          "scanner-flash-present",
          "scanner-flash-late",
          "scanner-flash-error"
        );
        feedbackCard.innerHTML =
          '<p class="text-sm text-gray-500 text-center">Ready to scan next student</p>';
      }
    }

    function showBriefProfile(data) {
      const outcome = data.ok ? data.outcome : "error";
      playTone(outcome);

      const stu = data.student;
      const rec = data.record;
      const nameText = stu ? stu.full_name : "Unregistered ID";
      const roleText = stu
        ? stu.job_role || stu.course_name || stu.batch_name || ""
        : "Check barcode";
      const noteText = stu
        ? `${stu.student_code}${rec?.check_in_time ? " · " + rec.check_in_time : ""}`
        : data.message;

      let avatarHtml = "";
      if (stu?.photo_filename) {
        avatarHtml = `<img src="/static/uploads/${escapeHtml(stu.photo_filename)}" alt="${escapeHtml(nameText)}" class="h-14 w-14 rounded-md object-cover border border-slate-200">`;
      } else {
        const bgClass = outcome === "error" ? "bg-amber-600" : "bg-blue-700";
        const label = stu ? stu.initials || "ST" : "?";
        avatarHtml = `<div class="flex h-14 w-14 shrink-0 items-center justify-center rounded-md ${bgClass} text-base font-bold text-white">${escapeHtml(label)}</div>`;
      }

      const badgeText = data.already_scanned
        ? "ALREADY IN"
        : outcome === "present"
        ? "CHECKED IN"
        : outcome === "late"
        ? "LATE"
        : "UNREGISTERED";
      const badgeClass =
        outcome === "present"
          ? "bg-emerald-600 text-white"
          : outcome === "late"
          ? "bg-amber-500 text-white"
          : "bg-slate-700 text-white";
      const borderClass =
        outcome === "present"
          ? "border-emerald-600"
          : outcome === "late"
          ? "border-amber-500"
          : "border-slate-400";

      // Update inline card
      if (feedbackCard) {
        feedbackCard.classList.remove(
          "scanner-flash-present",
          "scanner-flash-late",
          "scanner-flash-error"
        );
        void feedbackCard.offsetWidth;
        feedbackCard.classList.add(
          outcome === "present"
            ? "scanner-flash-present"
            : outcome === "late"
            ? "scanner-flash-late"
            : "scanner-flash-error"
        );
        feedbackCard.innerHTML = `
          <div class="flex items-center gap-3.5">
            ${avatarHtml}
            <div class="min-w-0 flex-1">
              <span class="inline-block rounded px-2 py-0.5 text-[11px] font-bold ${badgeClass}">${badgeText}</span>
              <p class="mt-0.5 text-base font-bold text-gray-900 truncate">${escapeHtml(nameText)}</p>
              <p class="text-xs font-medium text-gray-600 truncate">${escapeHtml(roleText)}</p>
              <p class="text-[11px] ${outcome === "error" ? "text-rose-700" : "text-gray-500"} truncate">${escapeHtml(outcome === "error" ? data.message : noteText)}</p>
            </div>
          </div>
        `;
      }

      // Update floating 1-second profile popup
      if (popupEl && popupBox) {
        popupBox.className = `rounded-lg border-2 bg-white p-3.5 shadow-lg flex items-center gap-3.5 ${borderClass}`;
        popupAvatar.innerHTML = avatarHtml;
        popupBadge.className = `inline-block rounded px-2 py-0.5 text-[11px] font-bold ${badgeClass}`;
        popupBadge.textContent = badgeText;
        popupName.textContent = nameText;
        popupRole.textContent = roleText;
        popupNote.textContent = outcome === "error" ? data.message : noteText;
        popupEl.classList.remove("hidden");
      }

      // Auto-dismiss after 1 second and return to normal ready scanner
      clearTimeout(hideTimer);
      hideTimer = setTimeout(resetToReadyState, 1000);

      // Update session counter & capped feed (max 30 DOM rows so 500 scans stay fast)
      if (data.ok && rec && !data.already_scanned) {
        sessionCount += 1;
        if (sessionCounterEl) {
          sessionCounterEl.textContent = `Scanned: ${sessionCount}`;
        }
        if (feedList) {
          const emptyRow = document.getElementById("feed-empty-state");
          if (emptyRow) emptyRow.remove();

          const statusBadge =
            rec.status === "Late"
              ? "bg-amber-50 text-amber-700"
              : "bg-emerald-50 text-emerald-700";

          const item = document.createElement("li");
          item.className =
            "flex items-center justify-between gap-3 rounded-lg border border-gray-200 bg-white px-3 py-2";
          item.innerHTML = `
            <div class="min-w-0">
              <p class="font-medium text-sm text-gray-900 truncate">${escapeHtml(rec.student_name)}</p>
              <p class="text-xs text-gray-500 truncate">${escapeHtml(rec.student_code)} · ${escapeHtml(roleText)}</p>
            </div>
            <div class="text-right shrink-0">
              <span class="inline-block rounded px-2 py-0.5 text-xs font-medium ${statusBadge}">${escapeHtml(rec.status)}</span>
              <p class="mt-0.5 text-[11px] text-gray-400">${escapeHtml(rec.check_in_time || "")}</p>
            </div>
          `;
          feedList.prepend(item);
          while (feedList.children.length > 30) {
            feedList.lastElementChild.remove();
          }
        }
      }
    }

    async function processQueue() {
      if (draining) return;
      draining = true;

      while (scanQueue.length > 0) {
        const { barcode, source } = scanQueue.shift();
        let lastErr = null;
        for (let attempt = 0; attempt < 2; attempt += 1) {
          try {
            const res = await fetch("/api/scan", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                barcode,
                source,
                strict_timing: false,
              }),
            });
            const data = await res.json();
            showBriefProfile(data);
            lastErr = null;
            break;
          } catch (err) {
            lastErr = err;
          }
        }
        if (lastErr) {
          showBriefProfile({
            ok: false,
            outcome: "error",
            message: "Retrying connection — please scan again.",
          });
        }
      }

      draining = false;
    }

    function enqueueScan(barcode, source) {
      const code = (barcode || "").trim();
      if (!code) return;
      scanQueue.push({ barcode: code, source });
      processQueue();
    }

    if (scanForm && barcodeInput) {
      scanForm.addEventListener("submit", (e) => {
        e.preventDefault();
        const code = barcodeInput.value;
        barcodeInput.value = "";
        barcodeInput.focus();
        enqueueScan(code, "barcode_usb");
      });
    }

    // Global keyboard-wedge USB barcode scanner listener (ready for 500+ rapid scans)
    let wedgeBuffer = "";
    let lastKeyTime = 0;

    document.addEventListener("keydown", (e) => {
      const activeTag = document.activeElement?.tagName;
      const isOtherInput =
        activeTag &&
        ["INPUT", "TEXTAREA", "SELECT"].includes(activeTag) &&
        document.activeElement !== barcodeInput;

      if (isOtherInput || e.ctrlKey || e.metaKey || e.altKey) return;

      const now = performance.now();
      if (now - lastKeyTime > 85) {
        wedgeBuffer = "";
      }
      lastKeyTime = now;

      if (e.key === "Enter") {
        if (document.activeElement !== barcodeInput && wedgeBuffer.length >= 4) {
          e.preventDefault();
          const captured = wedgeBuffer;
          wedgeBuffer = "";
          enqueueScan(captured, "barcode_usb");
        } else {
          wedgeBuffer = "";
        }
        return;
      }

      if (e.key.length === 1) {
        wedgeBuffer += e.key;
      }
    });

    // Phone / Webcam Camera Scanner
    async function populateCameras() {
      if (!window.Html5Qrcode || !cameraSelect) return;
      try {
        const devices = await Html5Qrcode.getCameras();
        cameraSelect.innerHTML = "";
        if (!devices || !devices.length) {
          cameraSelect.innerHTML = '<option value="">No camera</option>';
          return;
        }
        let backIdx = 0;
        devices.forEach((dev, idx) => {
          const opt = document.createElement("option");
          opt.value = dev.id;
          opt.textContent = dev.label || `Camera ${idx + 1}`;
          if (/back|rear|environment/i.test(dev.label || "")) {
            backIdx = idx;
          }
          cameraSelect.appendChild(opt);
        });
        cameraSelect.selectedIndex = backIdx;
      } catch {
        if (cameraSelect) {
          cameraSelect.innerHTML = '<option value="">Back Camera</option>';
        }
      }
    }

    if (startCamBtn && stopCamBtn) {
      populateCameras();

      startCamBtn.addEventListener("click", async () => {
        if (!window.Html5Qrcode) {
          window.showToast("Barcode camera library failed to load.", "error");
          return;
        }
        if (cameraRunning) return;
        ensureAudio();

        try {
          html5Qr = new Html5Qrcode("camera-reader");
          const camId = cameraSelect?.value || { facingMode: "environment" };
          const config = {
            fps: 15,
            qrbox: { width: 250, height: 110 },
            aspectRatio: 1.5,
          };

          await html5Qr.start(
            camId,
            config,
            (decodedText) => {
              const now = Date.now();
              // Only debounce the exact same barcode; different students scan instantly
              if (decodedText === lastCamCode && now - lastCamTime < 2000) return;
              lastCamCode = decodedText;
              lastCamTime = now;
              enqueueScan(decodedText, "barcode_webcam");
            },
            () => {}
          );

          cameraRunning = true;
          startCamBtn.classList.add("hidden");
          stopCamBtn.classList.remove("hidden");
          if (cameraStatus) cameraStatus.textContent = "Camera scanning — hold barcode in frame";
          await populateCameras();
        } catch {
          if (cameraStatus) {
            cameraStatus.textContent = "Unable to open camera. Check browser camera permission.";
          }
          window.showToast("Camera permission needed (HTTPS or localhost).", "error");
        }
      });

      stopCamBtn.addEventListener("click", async () => {
        if (html5Qr && cameraRunning) {
          try {
            await html5Qr.stop();
            html5Qr.clear();
          } catch {}
        }
        cameraRunning = false;
        stopCamBtn.classList.add("hidden");
        startCamBtn.classList.remove("hidden");
        if (cameraStatus) cameraStatus.textContent = "Camera stopped";
      });
    }

    // Manual Override Search
    const manualSearchInput = document.getElementById("manual-student-search");
    const manualResults = document.getElementById("manual-search-results");

    async function runManualSearch(q) {
      if (!manualResults) return;
      const params = new URLSearchParams();
      if (q) params.set("q", q);
      if (batchSelect?.value) params.set("batch_id", batchSelect.value);

      try {
        const res = await fetch(`/api/students/search?${params.toString()}`);
        const data = await res.json();
        manualResults.innerHTML = "";
        if (!data.students?.length) {
          manualResults.innerHTML = '<p class="text-xs text-gray-500 py-2">No matching students found.</p>';
          return;
        }

        data.students.forEach((s) => {
          const row = document.createElement("div");
          row.className = "flex flex-wrap items-center justify-between gap-2 rounded-lg border border-gray-200 bg-white px-3 py-2";
          row.innerHTML = `
            <div class="min-w-0">
              <p class="text-sm font-medium text-gray-900 truncate">${escapeHtml(s.full_name)}</p>
              <p class="text-xs text-gray-500">${escapeHtml(s.student_code)} · ${escapeHtml(s.job_role || s.batch_name)}</p>
            </div>
            <div class="flex items-center gap-1">
              <button type="button" data-manual-id="${s.id}" data-manual-status="Present" class="rounded bg-emerald-50 border border-emerald-200 px-2 py-1 text-xs font-medium text-emerald-700 hover:bg-emerald-100 cursor-pointer">Present</button>
              <button type="button" data-manual-id="${s.id}" data-manual-status="Late" class="rounded bg-amber-50 border border-amber-200 px-2 py-1 text-xs font-medium text-amber-700 hover:bg-amber-100 cursor-pointer">Late</button>
              <button type="button" data-manual-id="${s.id}" data-manual-status="Leave" class="rounded bg-blue-50 border border-blue-200 px-2 py-1 text-xs font-medium text-blue-700 hover:bg-blue-100 cursor-pointer">Leave</button>
              <button type="button" data-manual-id="${s.id}" data-manual-status="Absent" class="rounded bg-rose-50 border border-rose-200 px-2 py-1 text-xs font-medium text-rose-700 hover:bg-rose-100 cursor-pointer">Absent</button>
            </div>
          `;
          manualResults.appendChild(row);
        });
      } catch {}
    }

    if (manualSearchInput && manualResults) {
      let timer;
      manualSearchInput.addEventListener("input", () => {
        clearTimeout(timer);
        timer = setTimeout(() => runManualSearch(manualSearchInput.value.trim()), 200);
      });
      if (batchSelect) {
        batchSelect.addEventListener("change", () => runManualSearch(manualSearchInput.value.trim()));
      }

      manualResults.addEventListener("click", async (e) => {
        const btn = e.target.closest("[data-manual-id]");
        if (!btn) return;
        const studentId = btn.getAttribute("data-manual-id");
        const status = btn.getAttribute("data-manual-status");
        try {
          const res = await fetch("/api/attendance/manual", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ student_id: studentId, status }),
          });
          const data = await res.json();
          if (data.ok) {
            window.showToast(data.message, "success");
            showBriefProfile({
              ok: status === "Present" || status === "Late",
              outcome: status === "Late" ? "late" : status === "Present" ? "present" : "error",
              message: data.message,
              student: {
                full_name: data.record.student_name,
                student_code: data.record.student_code,
                job_role: data.record.job_role || data.record.course_name,
                course_name: data.record.course_name,
                batch_name: data.record.batch_name,
                photo_filename: data.record.photo_filename,
                initials: data.record.initials,
              },
              record: data.record,
            });
          } else {
            window.showToast(data.message || "Update failed", "error");
          }
        } catch {
          window.showToast("Failed to save manual override.", "error");
        }
      });

      runManualSearch("");
    }

    const confirmBulkBtn = document.getElementById("confirm-mark-absent-btn");
    if (confirmBulkBtn) {
      confirmBulkBtn.addEventListener("click", async () => {
        const dlg = document.getElementById("mark-absent-dialog");
        try {
          const res = await fetch("/api/attendance/mark-remaining-absent", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              batch_id: batchSelect ? batchSelect.value : null,
            }),
          });
          const data = await res.json();
          if (dlg) dlg.close();
          if (data.ok) {
            window.showToast(data.message, "success");
          } else {
            window.showToast(data.message || "Error marking remaining absent", "error");
          }
        } catch {
          window.showToast("Request failed.", "error");
        }
      });
    }
  });
})();
