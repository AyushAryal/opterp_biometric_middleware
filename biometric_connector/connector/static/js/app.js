/* Shared UI helpers: theme, toasts, fetch, formatting. */
(function () {
  // ── theme ────────────────────────────────────────────────
  const root = document.documentElement;
  const saved = localStorage.getItem("bc-theme");
  if (saved) root.setAttribute("data-theme", saved);
  const toggle = document.getElementById("theme-toggle");
  if (toggle) {
    toggle.addEventListener("click", () => {
      const cur = root.getAttribute("data-theme");
      const isDark = cur === "dark" || (cur === "auto" &&
        window.matchMedia("(prefers-color-scheme: dark)").matches);
      const next = isDark ? "light" : "dark";
      root.setAttribute("data-theme", next);
      localStorage.setItem("bc-theme", next);
    });
  }
})();

function toast(msg, type = "info", ms = 3800) {
  const box = document.getElementById("toasts");
  if (!box) return alert(msg);
  const t = document.createElement("div");
  t.className = "toast " + type;
  t.textContent = msg;
  box.appendChild(t);
  setTimeout(() => { t.style.opacity = "0"; setTimeout(() => t.remove(), 250); }, ms);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body && typeof opts.body !== "string" ? JSON.stringify(opts.body) : opts.body,
  });
  let data = null;
  try { data = await res.json(); } catch (_) {}
  if (!res.ok) throw new Error((data && (data.error || data.message)) || res.statusText);
  return data;
}

function fmtTime(s) {
  if (!s) return "—";
  const d = new Date(s.endsWith && s.endsWith("Z") ? s : s + "Z");
  if (isNaN(d)) return s;
  return d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function relTime(s) {
  if (!s) return "never";
  const d = new Date(s.endsWith && s.endsWith("Z") ? s : s + "Z");
  if (isNaN(d)) return s;
  let secs = Math.round((Date.now() - d.getTime()) / 1000);
  const future = secs < 0;              // ZK devices with bad clocks emit future dates
  secs = Math.abs(secs);
  let out;
  if (secs < 60) out = secs + "s";
  else if (secs < 3600) out = Math.round(secs / 60) + "m";
  else if (secs < 86400) out = Math.round(secs / 3600) + "h";
  else out = Math.round(secs / 86400) + "d";
  return future ? "in " + out : out + " ago";
}

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// skeleton table rows while loading
function skeletonRows(tbody, cols, rows = 6) {
  tbody.innerHTML = Array.from({ length: rows }, () =>
    "<tr>" + Array.from({ length: cols }, () =>
      '<td><span class="skeleton sk-line" style="width:' + (55 + Math.round((cols * 7) % 40)) + '%"></span></td>'
    ).join("") + "</tr>").join("");
}

// animate a number from 0 → value
function countUp(el, to, ms = 600) {
  to = Number(to) || 0;
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches || to === 0) { el.textContent = to; return; }
  const t0 = performance.now();
  (function step(now) {
    const p = Math.min(1, (now - t0) / ms);
    el.textContent = Math.round(to * (1 - Math.pow(1 - p, 3)));
    if (p < 1) requestAnimationFrame(step);
  })(t0);
}

function debounce(fn, ms = 250) {
  let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

// render a stacked (synced/pending) day activity chart
function renderChart(barsEl, labelsEl, data) {
  if (!data || !data.length) { barsEl.innerHTML = '<div class="sub" style="margin:auto">No activity yet.</div>'; if (labelsEl) labelsEl.innerHTML = ""; return; }
  const max = Math.max(1, ...data.map(d => d.total));
  const H = 116;
  barsEl.innerHTML = data.map(d => {
    const totalH = Math.round(d.total / max * H);
    const syncedH = Math.round((d.synced || 0) / max * H);
    const pendH = Math.max(0, totalH - syncedH);
    const title = `${d.d}: ${d.total} punches, ${d.synced || 0} synced`;
    return `<div class="bar" title="${esc(title)}">
      ${pendH ? `<div class="seg pending" style="height:${pendH}px"></div>` : ""}
      ${syncedH ? `<div class="seg synced" style="height:${syncedH}px"></div>` : ""}
    </div>`;
  }).join("");
  if (labelsEl) labelsEl.innerHTML = data.map(d => {
    const p = d.d.split("-"); return `<span>${p[1]}/${p[2]}</span>`;
  }).join("");
}

/**
 * Client-side paginator / lazy renderer for large tables.
 * Keeps the DOM light by only rendering the current page (pages mode) or a
 * growing window that auto-extends on scroll (infinite mode).
 *
 *   opts = { tbody, controls, render(item)->rowHTML, cols, empty,
 *            pageSize=25, mode:'pages'|'infinite', sentinel, onCount(shown,total) }
 */
function Pager(opts) {
  const size = opts.pageSize || 25;
  const infinite = opts.mode === "infinite";
  const st = { data: [], page: 1 };
  let io = null;

  const pages = () => Math.max(1, Math.ceil(st.data.length / size));

  function draw() {
    if (!st.data.length) {
      opts.tbody.innerHTML = `<tr><td colspan="${opts.cols}" class="empty">${opts.empty || "Nothing to show."}</td></tr>`;
    } else {
      const start = infinite ? 0 : (st.page - 1) * size;
      const end = st.page * size;
      opts.tbody.innerHTML = st.data.slice(start, end).map(opts.render).join("");
    }
    controls();
    const shown = Math.min(st.page * size, st.data.length);
    if (opts.onCount) opts.onCount(infinite ? shown : Math.min(size, st.data.length - (st.page - 1) * size), st.data.length);
  }

  function controls() {
    if (!opts.controls) return;
    if (infinite) {
      const remaining = st.data.length - st.page * size;
      opts.controls.innerHTML =
        `<span class="sub">Showing ${Math.min(st.page * size, st.data.length)} of ${st.data.length}</span>` +
        (remaining > 0 ? `<button class="btn btn-ghost btn-sm" data-more>Load ${Math.min(size, remaining)} more</button>` : "");
      const b = opts.controls.querySelector("[data-more]");
      if (b) b.onclick = () => { st.page++; draw(); };
    } else {
      opts.controls.innerHTML =
        `<button class="btn btn-ghost btn-sm" data-prev ${st.page <= 1 ? "disabled" : ""}>← Prev</button>` +
        `<span class="sub">Page ${st.page} of ${pages()} · ${st.data.length} rows</span>` +
        `<button class="btn btn-ghost btn-sm" data-next ${st.page >= pages() ? "disabled" : ""}>Next →</button>`;
      opts.controls.querySelector("[data-prev]").onclick = () => { if (st.page > 1) { st.page--; draw(); } };
      opts.controls.querySelector("[data-next]").onclick = () => { if (st.page < pages()) { st.page++; draw(); } };
    }
  }

  // infinite: auto-extend when the sentinel scrolls into view
  if (infinite && opts.sentinel && "IntersectionObserver" in window) {
    io = new IntersectionObserver((entries) => {
      if (entries[0].isIntersecting && st.page * size < st.data.length) { st.page++; draw(); }
    }, { rootMargin: "120px" });
    io.observe(opts.sentinel);
  }

  return {
    set(d) { st.data = d || []; st.page = 1; draw(); },
    redraw: draw,
    data: () => st.data,
  };
}
