const el = (id) => document.getElementById(id);

function showBanner(msg, type = "ok") {
  const banner = el("banner");
  banner.textContent = msg;
  banner.className = `banner ${type}`;
  clearTimeout(showBanner._timer);
  showBanner._timer = setTimeout(() => {
    banner.className = "banner hidden";
  }, 5500);
}

async function apiFetch(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || `Permintaan gagal (HTTP ${resp.status})`);
  }
  return data;
}

function updateCountdown() {
  const now = new Date();
  const nextMidnight = new Date(now);
  nextMidnight.setHours(24, 0, 0, 0);
  const diffSec = Math.max(0, Math.floor((nextMidnight - now) / 1000));
  const h = String(Math.floor(diffSec / 3600)).padStart(2, "0");
  const m = String(Math.floor((diffSec % 3600) / 60)).padStart(2, "0");
  const s = String(diffSec % 60).padStart(2, "0");
  el("countdown").textContent = `${h}:${m}:${s}`;
}

function renderState(data) {
  el("today-label").textContent = data.today;
  el("stat-recipients").textContent = `${data.enabled_count} / ${data.recipients.length}`;
  el("stat-videos").textContent = `${data.videos.length} link`;
  el("stat-session").textContent = data.session.exists ? "Siap Ekspor" : "Belum Login";
  el("stat-cron").textContent = `${data.schedule.cron} (${data.schedule.timezone_label.split(" ")[0]})`;

  // Render penerima
  const tbody = el("recipients-body");
  tbody.innerHTML = "";
  if (data.recipients.length === 0) {
    tbody.innerHTML = '<tr><td colspan="4" class="muted">Belum ada teman streak. Tambahkan lewat form di bawah.</td></tr>';
  } else {
    data.recipients.forEach((rec) => {
      const tr = document.createElement("tr");
      if (!rec.enabled) tr.className = "row-disabled";

      const statusText =
        rec.today_status === "sent"
          ? "Terkirim"
          : rec.today_status === "failed"
          ? "Gagal"
          : "Belum";

      tr.innerHTML = `
        <td>
          <span class="recip-name">${escapeHtml(rec.display_name || rec.username)}</span>
          <span class="recip-user">@${escapeHtml(rec.username || "-")}</span>
        </td>
        <td class="muted">${escapeHtml(rec.message_prefix || "(default)")}</td>
        <td><span class="badge ${rec.today_status}">${statusText}</span></td>
        <td class="align-right">
          <div class="row-actions">
            <button type="button" class="btn btn-outline btn-sm" data-toggle="${rec.index}" data-next="${!rec.enabled}">
              ${rec.enabled ? "Nonaktifkan" : "Aktifkan"}
            </button>
            <button type="button" class="btn-danger-sm" data-del-rec="${rec.index}">Hapus</button>
          </div>
        </td>
      `;
      tbody.appendChild(tr);
    });
  }

  // Render antrean video
  const list = el("videos-list");
  list.innerHTML = "";
  if (data.videos.length === 0) {
    list.innerHTML = `<li class="video-item muted">${escapeHtml(data.videos_error || "Antrean video kosong.")}</li>`;
  } else {
    data.videos.forEach((url, idx) => {
      const li = document.createElement("li");
      li.className = "video-item";
      const isNext = idx === data.rotation.next_index;
      li.innerHTML = `
        <div class="video-left">
          <span class="video-num">${String(idx + 1).padStart(2, "0")}</span>
          <a class="video-link" href="${escapeHtml(url)}" target="_blank" rel="noopener">${escapeHtml(url)}</a>
          ${isNext ? '<span class="badge next-up">BERIKUTNYA</span>' : ""}
        </div>
        <button type="button" class="btn-danger-sm" data-del-vid="${idx}">Hapus</button>
      `;
      list.appendChild(li);
    });
  }

  // Pengaturan rotasi & timezone
  el("sel-mode").value = data.rotation.mode;
  el("sel-scope").value = data.rotation.scope;
  el("inp-default-prefix").value = data.messaging.default_message_prefix || "";

  const tzSelect = el("sel-timezone");
  tzSelect.innerHTML = "";
  data.schedule.timezones.forEach((tz) => {
    const opt = document.createElement("option");
    opt.value = tz.id;
    opt.textContent = `${tz.label} — cron ${tz.cron}`;
    if (tz.id === data.schedule.timezone) opt.selected = true;
    tzSelect.appendChild(opt);
  });

  // Status sesi GitHub
  const badge = el("session-badge");
  const help = el("session-help");
  const btnCopy = el("btn-copy-secret");
  if (data.session.exists) {
    badge.textContent = "Tersedia";
    badge.className = "badge ok";
    help.textContent = `Terakhir diperbarui ${data.session.updated_at}. Klik tombol di bawah untuk menyalin Base64 ke GitHub Secret TIKTOK_STORAGE_STATE_B64.`;
    btnCopy.disabled = false;
  } else {
    badge.textContent = "Belum Ada";
    badge.className = "badge err";
    help.textContent = "Jalankan perintah login di PC sekali saja supaya file sesi (storage_state.json) terbuat otomatis.";
    btnCopy.disabled = true;
  }

  // Log
  if (data.logs && data.logs.length > 0) {
    el("log-output").textContent = data.logs.join("\n");
  }
}

function escapeHtml(text) {
  return String(text)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

async function loadState() {
  try {
    const data = await apiFetch("/api/state");
    renderState(data);
  } catch (err) {
    showBanner(err.message, "err");
  }
}

el("form-recipient").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const data = await apiFetch("/api/recipients", {
      method: "POST",
      body: JSON.stringify({
        username: el("inp-username").value,
        display_name: el("inp-display").value,
        message_prefix: el("inp-prefix").value,
      }),
    });
    el("inp-username").value = "";
    el("inp-display").value = "";
    el("inp-prefix").value = "";
    renderState(data);
    showBanner("Teman streak berhasil ditambahkan.");
  } catch (err) {
    showBanner(err.message, "err");
  }
});

el("recipients-body").addEventListener("click", async (e) => {
  const toggleBtn = e.target.closest("[data-toggle]");
  if (toggleBtn) {
    const idx = toggleBtn.dataset.toggle;
    const enabled = toggleBtn.dataset.next === "true";
    try {
      const data = await apiFetch(`/api/recipients/${idx}`, {
        method: "PATCH",
        body: JSON.stringify({ enabled }),
      });
      renderState(data);
      showBanner(enabled ? "Penerima diaktifkan." : "Penerima dinonaktifkan.");
    } catch (err) {
      showBanner(err.message, "err");
    }
    return;
  }

  const delBtn = e.target.closest("[data-del-rec]");
  if (delBtn) {
    try {
      const data = await apiFetch(`/api/recipients/${delBtn.dataset.delRec}`, {
        method: "DELETE",
      });
      renderState(data);
      showBanner("Penerima dihapus dari daftar.");
    } catch (err) {
      showBanner(err.message, "err");
    }
  }
});

el("form-video").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const data = await apiFetch("/api/videos", {
      method: "POST",
      body: JSON.stringify({ url: el("inp-video-url").value }),
    });
    el("inp-video-url").value = "";
    renderState(data);
    showBanner("Link video ditambahkan ke antrean.");
  } catch (err) {
    showBanner(err.message, "err");
  }
});

el("videos-list").addEventListener("click", async (e) => {
  const delBtn = e.target.closest("[data-del-vid]");
  if (!delBtn) return;
  try {
    const data = await apiFetch(`/api/videos/${delBtn.dataset.delVid}`, {
      method: "DELETE",
    });
    renderState(data);
    showBanner("Link video dihapus.");
  } catch (err) {
    showBanner(err.message, "err");
  }
});

el("form-rotation").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const data = await apiFetch("/api/settings", {
      method: "PATCH",
      body: JSON.stringify({
        rotation_mode: el("sel-mode").value,
        rotation_scope: el("sel-scope").value,
        default_message_prefix: el("inp-default-prefix").value,
      }),
    });
    renderState(data);
    showBanner("Pengaturan rotasi & pesan tersimpan.");
  } catch (err) {
    showBanner(err.message, "err");
  }
});

el("btn-save-tz").addEventListener("click", async () => {
  try {
    const data = await apiFetch("/api/settings", {
      method: "PATCH",
      body: JSON.stringify({ timezone: el("sel-timezone").value }),
    });
    renderState(data);
    showBanner(`Zona waktu diubah ke ${data.schedule.timezone_label} dan workflow GitHub diperbarui.`);
  } catch (err) {
    showBanner(err.message, "err");
  }
});

el("btn-copy-secret").addEventListener("click", async () => {
  try {
    const data = await apiFetch("/api/session-b64");
    await navigator.clipboard.writeText(data.value);
    showBanner(`Secret ${data.secret_name} berhasil disalin ke clipboard.`);
  } catch (err) {
    showBanner(err.message, "err");
  }
});

el("btn-dry-run").addEventListener("click", async () => {
  try {
    const result = await apiFetch("/api/dry-run", { method: "POST" });
    el("log-output").textContent =
      result.lines.length > 0
        ? result.lines.join("\n")
        : "Tidak ada penerima aktif untuk disimulasikan.";
    showBanner(
      `Simulasi selesai: ${result.sent.length} akan dikirim, ${result.skipped.length} dilewati.`
    );
  } catch (err) {
    showBanner(err.message, "err");
  }
});

el("btn-refresh").addEventListener("click", loadState);

updateCountdown();
setInterval(updateCountdown, 1000);
loadState();
