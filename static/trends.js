// Tendencia de cuotas: % disponible de cada límite a lo largo del tiempo.
// Lee /api/history (una entrada por captura correcta) y dibuja dos gráficos
// SVG con el mismo eje 0–100 %: límites de 5 horas y límites semanales.
(() => {
  "use strict";

  const RANGES = { "24h": 24, "7d": 24 * 7 };
  const RANGE_KEY = "dashboard-trend-range";
  // Un hueco mayor que esto entre dos capturas corta la línea: unir puntos tan
  // separados inventaría la evolución (en medio pudo haber reinicios).
  const GAP_HOURS = { "24h": 2, "7d": 12 };

  // Identidad fija por serie (el color sigue a la entidad, nunca al orden).
  // Ranuras categóricas 1–3 validadas en claro y oscuro (ver styles.css).
  const KNOWN_SERIES = [
    { match: "antigravity:gemini-models:", slot: 1, name: "Gemini · Antigravity", shape: "circle" },
    { match: "claude:claude-code:", slot: 2, name: "Claude Code", shape: "square" },
    { match: "antigravity:claude-and-gpt-models:", slot: 3, name: "Claude y GPT · Antigravity", shape: "diamond" },
  ];
  const EXTRA_SHAPES = ["triangle", "circle", "square", "diamond"];

  const CHARTS = [
    { id: "five_hour", title: "Límites de 5 horas", kinds: (k) => k === "five_hour" },
    { id: "weekly", title: "Límites semanales", kinds: (k) => k === "weekly" || k.startsWith("weekly_") },
  ];

  const W = 560;
  const H = 220;
  const PAD = { top: 12, right: 14, bottom: 26, left: 40 };

  const trend = {
    range: "24h",
    points: [],
    loadedAt: 0,
    loading: false,
    requestId: 0,
    error: null,
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function prettyGroup(group) {
    const raw = String(group || "").trim();
    const up = raw.toUpperCase();
    if (up === "GEMINI MODELS") return "Gemini";
    if (up === "CLAUDE AND GPT MODELS") return "Claude y GPT";
    if (up === "CLAUDE CODE") return "Claude Code";
    return raw
      .replace(/\s+MODELS$/i, "")
      .toLowerCase()
      .replace(/\b\w/g, (c) => c.toUpperCase());
  }

  function kindSuffix(kind) {
    const m = /^weekly_(\w+)$/.exec(kind || "");
    if (!m) return "";
    const name = m[1].replace(/_/g, " ");
    return ` (${name.charAt(0).toUpperCase()}${name.slice(1)})`;
  }

  // Serie = clave estable "proveedor:grupo:tipo". Las desconocidas toman las
  // ranuras siguientes (4–8) por orden alfabético de clave: así un grupo nuevo
  // no repinta a los ya conocidos.
  function describeSeries(key, group, kind, extraIndex) {
    const known = KNOWN_SERIES.find((s) => key.startsWith(s.match));
    const suffix = kindSuffix(kind);
    if (known) {
      return { slot: known.slot, name: known.name + suffix, shape: known.shape };
    }
    const provider = key.split(":")[0] === "claude" ? "Claude Code" : "Antigravity";
    return {
      slot: Math.min(8, 4 + extraIndex),
      name: `${prettyGroup(group)} · ${provider}${suffix}`,
      shape: EXTRA_SHAPES[extraIndex % EXTRA_SHAPES.length],
    };
  }

  function isSecondarySeries(s) {
    return Boolean(
      s && typeof s.key === "string" && s.key.startsWith("antigravity:claude-and-gpt-models:")
    );
  }

  // Agrupa las capturas en series {key, name, slot, shape, kind, pts:[{t, v}]}
  function buildSeries(points) {
    const map = new Map();
    for (const rec of points || []) {
      const t = Date.parse(rec.t);
      if (!Number.isFinite(t)) continue;
      for (const s of rec.series || []) {
        if (typeof s.remaining_pct !== "number" || !s.key) continue;
        if (!map.has(s.key)) map.set(s.key, { key: s.key, group: s.group, kind: s.kind, pts: [] });
        map.get(s.key).pts.push({ t, v: Math.max(0, Math.min(100, s.remaining_pct)) });
      }
    }
    const unknownKeys = [...map.keys()]
      .filter((k) => !KNOWN_SERIES.some((s) => k.startsWith(s.match)))
      .map((k) => k.replace(/:(five_hour|weekly\w*)$/, ""))
      .filter((k, i, arr) => arr.indexOf(k) === i)
      .sort();
    const list = [...map.values()].map((s) => {
      const base = s.key.replace(/:(five_hour|weekly\w*)$/, "");
      const meta = describeSeries(s.key, s.group, s.kind, Math.max(0, unknownKeys.indexOf(base)));
      s.pts.sort((a, b) => a.t - b.t);
      return { ...s, ...meta };
    });
    // Orden estable de la leyenda: por ranura y luego por nombre
    return list.sort((a, b) => a.slot - b.slot || a.name.localeCompare(b.name));
  }

  // Divide una serie en tramos cuando hay huecos largos entre capturas
  function splitSegments(pts, gapMs) {
    const segs = [];
    let cur = [];
    for (const p of pts) {
      if (cur.length && p.t - cur[cur.length - 1].t > gapMs) {
        segs.push(cur);
        cur = [];
      }
      cur.push(p);
    }
    if (cur.length) segs.push(cur);
    return segs;
  }

  function formatHour(ms) {
    const d = new Date(ms);
    let h = d.getHours();
    const ampm = h >= 12 ? "pm" : "am";
    h = h % 12 || 12;
    const m = d.getMinutes();
    return m ? `${h}:${String(m).padStart(2, "0")} ${ampm}` : `${h} ${ampm}`;
  }

  const DAYS = ["dom", "lun", "mar", "mié", "jue", "vie", "sáb"];
  const MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];

  function formatDay(ms) {
    const d = new Date(ms);
    return `${DAYS[d.getDay()]} ${d.getDate()}`;
  }

  function formatStamp(ms) {
    const d = new Date(ms);
    return `${d.getDate()} ${MONTHS[d.getMonth()]}, ${formatHour(ms)}`;
  }

  function formatPct(v) {
    if (typeof v !== "number" || !Number.isFinite(v)) return "—";
    return `${Math.round(v * 10) / 10}%`.replace(".", ",");
  }

  // Marcas del eje X alineadas a horas/días redondos
  function timeTicks(t0, t1, range) {
    const ticks = [];
    if (range === "24h") {
      const step = 4 * 3600 * 1000;
      const start = new Date(t0);
      start.setMinutes(0, 0, 0);
      start.setHours(Math.ceil(start.getHours() / 4) * 4);
      for (let t = start.getTime(); t <= t1; t += step) {
        if (t >= t0) ticks.push({ t, label: formatHour(t) });
      }
    } else {
      const start = new Date(t0);
      start.setHours(0, 0, 0, 0);
      start.setDate(start.getDate() + 1);
      for (let t = start.getTime(); t <= t1; ) {
        ticks.push({ t, label: formatDay(t) });
        const n = new Date(t);
        n.setDate(n.getDate() + 1);
        t = n.getTime();
      }
    }
    return ticks;
  }

  function markerPath(shape, x, y, r) {
    switch (shape) {
      case "square":
        return `M${x - r},${y - r}h${2 * r}v${2 * r}h${-2 * r}Z`;
      case "diamond": {
        const d = r * 1.3;
        return `M${x},${y - d}L${x + d},${y}L${x},${y + d}L${x - d},${y}Z`;
      }
      case "triangle": {
        const d = r * 1.3;
        return `M${x},${y - d}L${x + d},${y + d * 0.8}L${x - d},${y + d * 0.8}Z`;
      }
      default:
        return `M${x - r},${y}a${r},${r} 0 1,0 ${2 * r},0a${r},${r} 0 1,0 ${-2 * r},0`;
    }
  }

  function legendSwatch(s) {
    return `<svg class="trend-swatch" viewBox="0 0 22 12" aria-hidden="true">
      <line x1="1" y1="6" x2="21" y2="6" class="trend-line s${s.slot}" />
      <path d="${markerPath(s.shape, 11, 6, 3.4)}" class="trend-marker s${s.slot}" />
    </svg>`;
  }

  function lastValue(s) {
    return s.pts.length ? s.pts[s.pts.length - 1].v : null;
  }

  function renderChart(chart, series, t0, t1) {
    const plotW = W - PAD.left - PAD.right;
    const plotH = H - PAD.top - PAD.bottom;
    const x = (t) => PAD.left + ((t - t0) / (t1 - t0)) * plotW;
    const y = (v) => PAD.top + (1 - v / 100) * plotH;
    const gapMs = GAP_HOURS[trend.range] * 3600 * 1000;

    const grid = [0, 25, 50, 75, 100]
      .map(
        (v) => `
          <line class="trend-grid" x1="${PAD.left}" x2="${W - PAD.right}" y1="${y(v)}" y2="${y(v)}" />
          <text class="trend-axis" x="${PAD.left - 8}" y="${y(v) + 4}" text-anchor="end">${v}%</text>`
      )
      .join("");

    const ticks = timeTicks(t0, t1, trend.range)
      .map((tk) => {
        const tx = x(tk.t);
        if (tx < PAD.left + 14 || tx > W - PAD.right - 14) return "";
        return `<text class="trend-axis" x="${tx}" y="${H - 6}" text-anchor="middle">${escapeHtml(tk.label)}</text>`;
      })
      .join("");

    const lines = series
      .map((s) => {
        const visible = s.pts.filter((p) => p.t >= t0 && p.t <= t1);
        const segs = splitSegments(visible, gapMs);
        const paths = segs
          .filter((seg) => seg.length > 1)
          .map(
            (seg) =>
              `<path class="trend-line s${s.slot}" d="${seg
                .map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`)
                .join("")}" />`
          )
          .join("");
        // Marcadores: siempre en puntos aislados; en todos si hay pocas capturas
        const showAll = visible.length <= 36;
        const markers = segs
          .flatMap((seg) => (showAll || seg.length === 1 ? seg : [seg[seg.length - 1]]))
          .map(
            (p) =>
              `<path class="trend-marker s${s.slot}" d="${markerPath(s.shape, x(p.t), y(p.v), 4)}" />`
          )
          .join("");
        return `<g class="trend-series" data-key="${escapeHtml(s.key)}">${paths}${markers}</g>`;
      })
      .join("");

    const legend = series
      .map(
        (s) => `
          <li class="trend-legend-item">
            ${legendSwatch(s)}
            <span class="trend-legend-name">${escapeHtml(s.name)}</span>
            <span class="trend-legend-val">${formatPct(lastValue(s))}</span>
          </li>`
      )
      .join("");

    const summary = series.map((s) => `${s.name}: ${formatPct(lastValue(s))}`).join("; ");

    return `
      <figure class="trend-chart" data-chart="${chart.id}">
        <figcaption class="trend-chart-title">${escapeHtml(chart.title)}</figcaption>
        <ul class="trend-legend">${legend}</ul>
        <div class="trend-plot">
          <svg viewBox="0 0 ${W} ${H}" role="img"
               aria-label="${escapeHtml(`${chart.title}, % disponible. Último valor: ${summary}`)}">
            ${grid}${ticks}${lines}
            <line class="trend-crosshair hidden" x1="0" x2="0" y1="${PAD.top}" y2="${H - PAD.bottom}" />
            <rect class="trend-hit" x="${PAD.left}" y="${PAD.top}" width="${plotW}" height="${plotH}" />
          </svg>
          <div class="trend-tooltip hidden" role="presentation"></div>
        </div>
      </figure>`;
  }

  // Agrupa capturas casi simultáneas (Antigravity y Claude terminan con
  // segundos de diferencia en una misma actualización) en una sola fila.
  function tableRows(series, mergeMs = 90 * 1000) {
    const all = series
      .flatMap((s, col) => s.pts.map((p) => ({ t: p.t, v: p.v, col })))
      .sort((a, b) => b.t - a.t);
    const rows = [];
    for (const p of all) {
      let row = rows[rows.length - 1];
      if (!row || row.t - p.t > mergeMs || row.vals.has(p.col)) {
        row = { t: p.t, vals: new Map() };
        rows.push(row);
      }
      row.vals.set(p.col, p.v);
    }
    return rows;
  }

  function renderTable(series) {
    // Columnas: primero los límites de 5 h, luego los semanales
    const cols = [...series].sort(
      (a, b) => (a.kind === "five_hour" ? 0 : 1) - (b.kind === "five_hour" ? 0 : 1) || a.slot - b.slot
    );
    const all = tableRows(cols);
    if (!all.length) return "";
    const head = cols
      .map((s) => `<th scope="col">${escapeHtml(s.name)}${escapeHtml(s.kind === "five_hour" ? " · 5 h" : " · semanal")}</th>`)
      .join("");
    const rows = all
      .slice(0, 200)
      .map(
        (r) =>
          `<tr><th scope="row">${escapeHtml(formatStamp(r.t))}</th>${cols
            .map((_, i) => `<td class="mono">${r.vals.has(i) ? formatPct(r.vals.get(i)) : ""}</td>`)
            .join("")}</tr>`
      )
      .join("");
    const times = all;
    return `
      <details class="disclosure" data-key="trend-table">
        <summary><span>Ver tabla de datos</span></summary>
        <div class="disclosure-body">
          <div class="table-wrap trend-table-wrap">
            <table class="usage-table trend-table">
              <thead><tr><th scope="col">Captura</th>${head}</tr></thead>
              <tbody>${rows}</tbody>
            </table>
          </div>
          <a class="trend-download" href="/api/history.csv" download>Descargar historial en CSV (30 días)</a>
          ${times.length > 200 ? `<p class="trend-note">Se muestran las 200 capturas más recientes.</p>` : ""}
        </div>
      </details>`;
  }

  function render() {
    const body = $("trend-body");
    if (!body) return;
    document.querySelectorAll("#trend-range button").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.range === trend.range));
    });

    const series = buildSeries(trend.points);
    const captures = trend.points.length;
    const meta = $("trend-meta");
    if (meta) {
      meta.textContent = trend.error
        ? "No se pudo leer el historial"
        : captures
          ? `${captures} ${captures === 1 ? "captura" : "capturas"} en ${trend.range === "24h" ? "las últimas 24 h" : "los últimos 7 días"}`
          : "";
    }

    if (trend.error) {
      body.innerHTML = `<div class="empty-state">${escapeHtml(trend.error)}</div>`;
      return;
    }
    if (!series.length) {
      body.innerHTML = `<div class="empty-state">Aún no hay historial en este periodo. Se irá llenando con cada actualización (manual o automática).</div>`;
      return;
    }

    const chartSeries = series.filter((s) => !isSecondarySeries(s));
    const plotted = chartSeries.length ? chartSeries : series;

    // El eje llega hasta la última captura aunque el reloj vaya algo atrasado:
    // si no, la leyenda mostraría un valor que no aparece en el gráfico.
    const latest = Math.max(...plotted.map((s) => s.pts[s.pts.length - 1]?.t || 0));
    const t1 = Math.max(Date.now(), latest);
    const t0 = t1 - RANGES[trend.range] * 3600 * 1000;
    const charts = CHARTS.map((c) => ({ chart: c, series: plotted.filter((s) => c.kinds(s.kind)) }))
      .filter((c) => c.series.length)
      .map((c) => renderChart(c.chart, c.series, t0, t1))
      .join("");
    const openTable = body.querySelector('details[data-key="trend-table"]')?.open;
    body.innerHTML = `<div class="trend-charts">${charts}</div>${renderTable(series)}`;
    if (openTable) body.querySelector('details[data-key="trend-table"]').open = true;

    body.querySelectorAll(".trend-chart").forEach((fig) => {
      const chart = CHARTS.find((c) => c.id === fig.dataset.chart);
      bindHover(fig, plotted.filter((s) => chart.kinds(s.kind)), t0, t1);
    });
  }

  // Cruz vertical + tooltip con el valor de cada serie en la captura más cercana
  function bindHover(fig, series, t0, t1) {
    const svg = fig.querySelector(".trend-plot > svg");
    const hit = fig.querySelector(".trend-hit");
    const cross = fig.querySelector(".trend-crosshair");
    const tip = fig.querySelector(".trend-tooltip");
    const plotW = W - PAD.left - PAD.right;
    const tolerance = (t1 - t0) / 24; // no "inventar" valores lejos de una captura

    function hide() {
      cross.classList.add("hidden");
      tip.classList.add("hidden");
    }

    function show(evt) {
      const rect = svg.getBoundingClientRect();
      const sx = ((evt.clientX - rect.left) / rect.width) * W;
      const t = t0 + ((sx - PAD.left) / plotW) * (t1 - t0);
      let nearestT = null;
      const rows = series
        .map((s) => {
          let best = null;
          for (const p of s.pts) {
            if (best === null || Math.abs(p.t - t) < Math.abs(best.t - t)) best = p;
          }
          if (!best || Math.abs(best.t - t) > tolerance) return null;
          if (nearestT === null || Math.abs(best.t - t) < Math.abs(nearestT - t)) nearestT = best.t;
          return { s, p: best };
        })
        .filter(Boolean);
      if (!rows.length) return hide();
      const cx = PAD.left + ((nearestT - t0) / (t1 - t0)) * plotW;
      cross.setAttribute("x1", cx);
      cross.setAttribute("x2", cx);
      cross.classList.remove("hidden");
      tip.innerHTML = `
        <div class="trend-tip-time">${escapeHtml(formatStamp(nearestT))}</div>
        ${rows
          .map(
            ({ s, p }) => `
              <div class="trend-tip-row">
                ${legendSwatch(s)}
                <span>${escapeHtml(s.name)}</span>
                <strong>${formatPct(p.v)}</strong>
              </div>`
          )
          .join("")}`;
      tip.classList.remove("hidden");
      const px = (cx / W) * rect.width;
      const tipW = tip.offsetWidth;
      const left = px + 14 + tipW > rect.width ? px - 14 - tipW : px + 14;
      tip.style.left = `${Math.max(0, left)}px`;
      tip.style.top = `8px`;
    }

    hit.addEventListener("pointermove", show);
    hit.addEventListener("pointerdown", show);
    hit.addEventListener("pointerleave", hide);
  }

  async function load(force = false) {
    if (!force && (trend.loading || Date.now() - trend.loadedAt < 30 * 1000)) return;
    // Una carga forzada (cambio de rango, captura nueva) sustituye a la que esté
    // en curso: la respuesta vieja se descarta para no pintar datos de otro rango.
    const requestId = ++trend.requestId;
    trend.loading = true;
    try {
      const res = await fetch(`/api/history?hours=${RANGES[trend.range]}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (requestId !== trend.requestId) return;
      trend.points = Array.isArray(data.points) ? data.points : [];
      trend.error = null;
      trend.loadedAt = Date.now();
      document.dispatchEvent(
        new CustomEvent("dashboard:trends-updated", { detail: { points: trend.points } })
      );
    } catch (err) {
      if (requestId !== trend.requestId) return;
      trend.error = `No se pudo leer el historial (${err.message}).`;
    } finally {
      if (requestId === trend.requestId) {
        trend.loading = false;
        render();
      }
    }
  }

  function init() {
    if (!$("trend-section")) return;
    try {
      const saved = localStorage.getItem(RANGE_KEY);
      if (saved && RANGES[saved]) trend.range = saved;
    } catch (_) {
      /* localStorage bloqueado: se usa el rango por defecto */
    }
    document.querySelectorAll("#trend-range button").forEach((b) => {
      b.addEventListener("click", () => {
        if (b.dataset.range === trend.range) return;
        trend.range = b.dataset.range;
        try {
          localStorage.setItem(RANGE_KEY, trend.range);
        } catch (_) {
          /* sin persistencia */
        }
        load(true);
      });
    });
    // app.js avisa al terminar cada actualización (manual o automática)
    document.addEventListener("dashboard:refreshed", () => load(true));
    // Recalcular el eje de tiempo de vez en cuando aunque no haya capturas nuevas
    setInterval(() => load(false), 5 * 60 * 1000);
    load(true);
  }

  if (typeof document !== "undefined") {
    document.addEventListener("DOMContentLoaded", init);
  } else if (typeof globalThis !== "undefined") {
    globalThis.__dashboardTrends = { buildSeries, splitSegments, tableRows, timeTicks, describeSeries, formatPct, isSecondarySeries };
  }
})();
