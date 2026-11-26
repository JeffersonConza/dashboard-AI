(() => {
  "use strict";

  const THEME_KEY = "dashboard-theme";
  const EMPTY_RAW = "Sin captura todavía.";

  const state = {
    config: null,
    snapshots: { antigravity: null, claude: null },
    refreshing: { antigravity: false, claude: false },
    autoTimer: null,
    autoDurationMs: 0,
    nextAutoAt: null,
    allPending: 0, // actualizaciones generales en curso iniciadas por esta pestaña
    pollTimer: null,
    requestError: { antigravity: null, claude: null },
  };

  const el = (id) => document.getElementById(id);

  // ---- Utilidades de DOM: solo tocan el nodo si el contenido cambió ----
  // Así el sondeo cada 2 s no cierra los <details> abiertos, no reinicia el
  // scroll de la captura ni hace que el lector de pantalla repita los avisos.
  const lastHtml = new WeakMap();

  function setHTML(node, html) {
    if (lastHtml.get(node) === html) return;
    const openKeys = new Set(
      [...node.querySelectorAll("details[data-key][open]")].map((d) => d.dataset.key)
    );
    node.innerHTML = html;
    lastHtml.set(node, html);
    node.querySelectorAll("details[data-key]").forEach((d) => {
      if (openKeys.has(d.dataset.key)) d.open = true;
    });
  }

  function setText(node, text) {
    if (node.textContent !== text) node.textContent = text;
  }

  // Defensa en profundidad: el backend ya sanea, pero una caché antigua o un
  // servidor sin actualizar no debe mostrar la cuenta en la captura.
  function sanitizeRawPanel(text) {
    return String(text || "")
      .split("\n")
      .filter((l) => !/^\s*account:/i.test(l))
      .join("\n")
      .replace(/[\w.+-]+@[\w-]+(?:\.[\w-]+)+/g, "[correo oculto]")
      .trim();
  }

  function setRawOutput(node, text, emptyText) {
    if (text) {
      setText(node, text);
      delete node.dataset.empty;
    } else {
      setText(node, emptyText);
      node.dataset.empty = "1";
    }
  }

  function announce(message) {
    const live = el("sr-status");
    if (!live) return;
    live.textContent = "";
    // Reasignar en el siguiente frame para que se anuncie aunque se repita
    requestAnimationFrame(() => {
      live.textContent = message;
    });
  }

  // ---- Tema ----
  function readSavedTheme() {
    try {
      const saved = localStorage.getItem(THEME_KEY);
      return saved === "light" || saved === "dark" ? saved : null;
    } catch {
      return null;
    }
  }

  function getCurrentTheme() {
    return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
  }

  function applyTheme(theme, persist = false) {
    const normalized = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = normalized;
    if (persist) {
      try {
        localStorage.setItem(THEME_KEY, normalized);
      } catch {
        // Ignorar si localStorage no está disponible
      }
    }
    // Icono y texto visibles los resuelve el CSS; aquí solo el nombre accesible
    const btn = el("btn-theme-toggle");
    if (btn) {
      const action = normalized === "dark" ? "Cambiar a modo claro" : "Cambiar a modo oscuro";
      btn.setAttribute("aria-label", action);
      btn.title = action;
    }
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function errorMessage(data, status) {
    // FastAPI devuelve detail como texto (400) o como lista de errores (422)
    const detail = data && data.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail) && detail.length) {
      return detail
        .map((d) => `${(d.loc || []).slice(1).join(".") || "valor"}: ${d.msg || "no válido"}`)
        .join(" · ");
    }
    return `Error HTTP ${status}`;
  }

  function showErrorBox(box, snapError, requestError) {
    const msg = [requestError, snapError].filter(Boolean).join(" — ");
    setText(box, msg);
    box.classList.toggle("hidden", !msg);
  }

  function toneClass(remainingPct) {
    if (remainingPct === null || remainingPct === undefined || Number.isNaN(remainingPct)) {
      return "muted";
    }
    if (remainingPct >= 50) return "ok";
    if (remainingPct >= 20) return "warn";
    return "danger";
  }

  function formatPct(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    const num = Number(val);
    return Number.isInteger(num) ? `${num}%` : `${num.toFixed(2).replace(/\.?0+$/, "")}%`;
  }

  function formatTime12h(d) {
    const hours24 = d.getHours();
    const period = hours24 >= 12 ? "pm" : "am";
    const hours12 = hours24 % 12 || 12;
    const mins = String(d.getMinutes()).padStart(2, "0");
    return `${hours12}:${mins} ${period}`;
  }

  function formatDate(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    const datePart = d.toLocaleDateString("es-CO", {
      day: "numeric",
      month: "short",
    });
    return `${datePart}, ${formatTime12h(d)}`;
  }

  // Clasificación única de un límite, compartida por etiqueta, orden y ventana.
  // "five_hour" | "weekly" | "weekly_model" | "extra" | "other"
  function limitKind(lim) {
    const l = (typeof lim === "string" ? lim : lim?.label || "").toLowerCase();
    const d = (typeof lim === "string" ? "" : lim?.display_label || "").toLowerCase();
    if (l.includes("extra usage") || d.includes("uso extra")) return "extra";
    if (
      /\bfive\b|5[- ]?hours?\b|\b5h\b|session/.test(l) ||
      d.includes("5 horas") ||
      d.includes("sesión actual") ||
      d.includes("sesion actual")
    ) {
      return "five_hour";
    }
    if (l.includes("week") || d.includes("semana")) {
      const perModel =
        /sonnet|opus|haiku/.test(l) || /sonnet|opus|haiku/.test(d) ||
        (l.includes("(") && !l.includes("all models"));
      return perModel ? "weekly_model" : "weekly";
    }
    return "other";
  }

  function standardizeLimitLabel(lim) {
    const raw = typeof lim === "string" ? lim : lim?.label || "";
    const disp = typeof lim === "string" ? "" : lim?.display_label || "";
    const both = `${raw} ${disp}`.toLowerCase();
    switch (limitKind(lim)) {
      case "five_hour":
        return "Límite de 5 horas";
      case "extra":
        return "Uso extra";
      case "weekly":
        return "Límite semanal";
      case "weekly_model": {
        const model = ["Sonnet", "Opus", "Haiku"].find((m) => both.includes(m.toLowerCase()));
        return model ? `Límite semanal (${model})` : disp || raw;
      }
      default:
        return disp || raw || "Cuota";
    }
  }

  function standardizeGroupName(name) {
    const raw = String(name || "").trim();
    const upper = raw.toUpperCase();
    if (!raw) return "Modelos";
    if (upper === "GEMINI MODELS") return "Modelos Gemini";
    if (upper === "CLAUDE AND GPT MODELS") return "Modelos Claude y GPT";
    if (upper.endsWith(" MODELS")) {
      const base = raw
        .slice(0, -7)
        .trim()
        .split(/\s+/)
        .map((w) =>
          w.toUpperCase() === "AND"
            ? "y"
            : w.toUpperCase() === "GPT"
              ? "GPT"
              : w.charAt(0).toUpperCase() + w.slice(1).toLowerCase()
        )
        .join(" ");
      return `Modelos ${base}`;
    }
    return raw;
  }

  const KIND_RANK = { five_hour: 0, weekly: 1, weekly_model: 2, extra: 3, other: 4 };

  function sortLimits(limits) {
    // sort es estable: dentro del mismo tipo se conserva el orden del CLI
    return [...(limits || [])].sort((a, b) => KIND_RANK[limitKind(a)] - KIND_RANK[limitKind(b)]);
  }

  const MONTH_MAP = {
    jan: 0, ene: 0,
    feb: 1,
    mar: 2,
    apr: 3, abr: 3,
    may: 4,
    jun: 5,
    jul: 6,
    aug: 7, ago: 7,
    sep: 8, set: 8,
    oct: 9,
    nov: 10,
    dec: 11, dic: 11,
  };

  // Día de la semana -> getUTCDay(). En forma "Resets Thu 6pm" no hay número de
  // día, así que "mar" aquí es martes (con número, "Mar 3", sería marzo).
  const WEEKDAY_MAP = {
    sun: 0, dom: 0,
    mon: 1, lun: 1,
    tue: 2, mar: 2,
    wed: 3, mie: 3, "mié": 3,
    thu: 4, jue: 4,
    fri: 5, vie: 5,
    sat: 6, sab: 6, "sáb": 6,
  };

  // Una región no reconocida por Intl (p. ej. "(Hora de Ecuador)") lanzaba
  // RangeError y rompía el renderizado completo; se usa la zona local.
  function safeTimeZone(tz) {
    if (!tz) return null;
    try {
      new Intl.DateTimeFormat("en-US", { timeZone: tz });
      return tz;
    } catch {
      return null;
    }
  }

  // Minutos restantes redondeados hacia arriba: con 20 s pendientes debe decir
  // "1m", no "Ya se reinició".
  const minutesUntil = (targetMs, nowMs) => Math.ceil((targetMs - nowMs) / 60000);

  function formatDurationMinutes(totalMinutes) {
    const minsTotal = Math.max(0, Math.round(totalMinutes));
    if (minsTotal > 24 * 60) {
      const days = Math.floor(minsTotal / 1440);
      const hours = Math.floor((minsTotal % 1440) / 60);
      const dayLabel = days === 1 ? "día" : "días";
      return hours > 0 ? `${days} ${dayLabel} ${hours}h` : `${days} ${dayLabel}`;
    }
    const hours = Math.floor(minsTotal / 60);
    const mins = minsTotal % 60;
    if (hours > 0 && mins > 0) return `${hours}h ${mins}m`;
    if (hours > 0) return `${hours}h`;
    return `${mins}m`;
  }

  function getZonedParts(date, timeZone) {
    const opts = {
      year: "numeric",
      month: "numeric",
      day: "numeric",
      hour: "numeric",
      minute: "numeric",
      hourCycle: "h23",
    };
    if (timeZone) opts.timeZone = timeZone;
    const parts = new Intl.DateTimeFormat("en-US", opts).formatToParts(date);
    const map = {};
    for (const p of parts) {
      if (p.type !== "literal") map[p.type] = Number(p.value);
    }
    return {
      year: map.year,
      monthIndex: map.month - 1,
      day: map.day,
      hour: map.hour === 24 ? 0 : map.hour,
      minute: map.minute,
    };
  }

  function zonedTimeToUtc(year, monthIndex, day, hour, minute, timeZone) {
    if (!timeZone) {
      return new Date(year, monthIndex, day, hour, minute, 0, 0);
    }
    try {
      const utcGuess = Date.UTC(year, monthIndex, day, hour, minute, 0, 0);
      const actual = getZonedParts(new Date(utcGuess), timeZone);
      const actualAsUtc = Date.UTC(
        actual.year,
        actual.monthIndex,
        actual.day,
        actual.hour,
        actual.minute,
        0,
        0
      );
      let result = new Date(utcGuess - (actualAsUtc - utcGuess));
      // Segundo ajuste para transiciones de horario de verano (DST)
      const check = getZonedParts(result, timeZone);
      const checkAsUtc = Date.UTC(
        check.year,
        check.monthIndex,
        check.day,
        check.hour,
        check.minute,
        0,
        0
      );
      const diffMs =
        Date.UTC(year, monthIndex, day, hour, minute, 0, 0) - checkAsUtc;
      if (diffMs !== 0) {
        result = new Date(result.getTime() + diffMs);
      }
      return result;
    } catch {
      return new Date(year, monthIndex, day, hour, minute, 0, 0);
    }
  }

  function parseResetInfo(rawText, capturedAtIso, nowDate = new Date()) {
    const text = String(rawText || "").trim();
    if (!text) {
      return {
        kind: "raw",
        text: "",
        remMs: null,
        remMinutes: null,
        targetDate: null,
        targetLabel: null,
      };
    }
    if (/^quota\s+available$/i.test(text)) {
      return {
        kind: "available",
        text: "Cuota disponible",
        remMs: null,
        remMinutes: null,
        targetDate: null,
        targetLabel: null,
      };
    }

    const parsedCap = capturedAtIso ? new Date(capturedAtIso) : null;
    const capturedAt =
      parsedCap && !Number.isNaN(parsedCap.getTime()) ? parsedCap : null;

    const formatTargetLabel = (target, preferTimeOnly) => {
      const nowParts = getZonedParts(nowDate, null);
      const targetLocalParts = getZonedParts(target, null);
      const sameLocalDay =
        nowParts.year === targetLocalParts.year &&
        nowParts.monthIndex === targetLocalParts.monthIndex &&
        nowParts.day === targetLocalParts.day;
      return sameLocalDay && preferTimeOnly
        ? formatTime12h(target)
        : formatDate(target.toISOString());
    };

    // 1. Duración relativa: "Refreshes in 164h 3m" / "Refreshes in 1h 3m"
    const relMatch = text.match(
      /(?:refreshes|resets)\s+in\s+(?:(\d+)\s*d)?\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+)\s*s)?/i
    );
    if (relMatch && (relMatch[1] || relMatch[2] || relMatch[3] || relMatch[4])) {
      const days = Number(relMatch[1] || 0);
      const hours = Number(relMatch[2] || 0);
      const mins = Number(relMatch[3] || 0);
      const secs = Number(relMatch[4] || 0);
      const totalMs = (((days * 24 + hours) * 60 + mins) * 60 + secs) * 1000;
      const targetDate = capturedAt
        ? new Date(capturedAt.getTime() + totalMs)
        : null;
      const remMs = targetDate ? targetDate.getTime() - nowDate.getTime() : totalMs;
      const remMinutes = targetDate
        ? minutesUntil(targetDate.getTime(), nowDate.getTime())
        : Math.ceil(totalMs / 60000);
      const targetLabel = targetDate ? formatTargetLabel(targetDate, true) : null;

      if (remMinutes <= 0) {
        return {
          kind: "expired",
          text: targetLabel
            ? `Ya se reinició (actualiza) · ${targetLabel}`
            : "Ya se reinició (actualiza)",
          remMs: 0,
          remMinutes: 0,
          targetDate,
          targetLabel,
        };
      }
      return {
        kind: "countdown",
        text: targetLabel
          ? `Se reinicia en ${formatDurationMinutes(remMinutes)} · ${targetLabel}`
          : `Se reinicia en ${formatDurationMinutes(remMinutes)}`,
        remMs,
        remMinutes,
        targetDate,
        targetLabel,
      };
    }

    // 2. Fecha/hora absoluta: "Resets 3:50am (America/Guayaquil)" / "Resets Nov 26, 6pm (America/Guayaquil)"
    const tzMatch = text.match(/\(([^)]+)\)\s*$/);
    const timeZone = tzMatch ? safeTimeZone(tzMatch[1].trim()) : null;
    const withoutTz = tzMatch ? text.slice(0, tzMatch.index).trim() : text;

    const absMatch = withoutTz.match(
      /^(?:resets|refreshes)\s+(?:([a-záéíóúñ]{3,9})\.?\s+(\d{1,2})(?:\s*,\s*|\s+at\s+|\s+)|([a-záéíóúñ]{3,9})\.?,?\s+(?:at\s+)?)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)$/i
    );
    const monthName = absMatch && absMatch[1] ? absMatch[1].slice(0, 3).toLowerCase() : null;
    const weekdayName = absMatch && absMatch[3] ? absMatch[3].slice(0, 3).toLowerCase() : null;
    const knownWord =
      (!monthName || Object.prototype.hasOwnProperty.call(MONTH_MAP, monthName)) &&
      (!weekdayName || Object.prototype.hasOwnProperty.call(WEEKDAY_MAP, weekdayName));
    // Una palabra que no es mes ni día (p. ej. "Resets Someday 26, 6pm") se
    // trataba como "hoy/mañana a esa hora": cuenta regresiva falsa. Mejor el texto.
    if (absMatch && knownWord) {
      const dayNum = absMatch[2] ? Number(absMatch[2]) : null;
      let hour = Number(absMatch[4]);
      const minute = Number(absMatch[5] || 0);
      const ampm = absMatch[6].toLowerCase();
      if (ampm === "pm" && hour < 12) hour += 12;
      if (ampm === "am" && hour === 12) hour = 0;

      const anchor = capturedAt || nowDate;
      const anchorParts = getZonedParts(anchor, timeZone);

      let target;
      const hasExplicitDate = monthName !== null && dayNum !== null;
      const atZonedDate = (offsetDays) => {
        const d = new Date(
          Date.UTC(anchorParts.year, anchorParts.monthIndex, anchorParts.day + offsetDays)
        );
        return zonedTimeToUtc(
          d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate(), hour, minute, timeZone
        );
      };

      if (hasExplicitDate) {
        const monthIndex = MONTH_MAP[monthName];
        target = zonedTimeToUtc(
          anchorParts.year,
          monthIndex,
          dayNum,
          hour,
          minute,
          timeZone
        );
        if (target.getTime() < anchor.getTime() - 30 * 86400000) {
          target = zonedTimeToUtc(
            anchorParts.year + 1,
            monthIndex,
            dayNum,
            hour,
            minute,
            timeZone
          );
        }
      } else if (weekdayName) {
        const anchorWeekday = new Date(
          Date.UTC(anchorParts.year, anchorParts.monthIndex, anchorParts.day)
        ).getUTCDay();
        const offset = (WEEKDAY_MAP[weekdayName] - anchorWeekday + 7) % 7;
        target = atZonedDate(offset);
        if (target.getTime() <= anchor.getTime() - 60000) target = atZonedDate(offset + 7);
      } else {
        target = atZonedDate(0);
        if (target.getTime() <= anchor.getTime() - 60000) target = atZonedDate(1);
      }

      const remMs = target.getTime() - nowDate.getTime();
      const remMinutes = minutesUntil(target.getTime(), nowDate.getTime());
      const targetLabel = formatTargetLabel(target, !hasExplicitDate && !weekdayName);

      if (remMinutes <= 0) {
        return {
          kind: "expired",
          text: `Ya se reinició (actualiza) · ${targetLabel}`,
          remMs: 0,
          remMinutes: 0,
          targetDate: target,
          targetLabel,
        };
      }
      return {
        kind: "countdown",
        text: `Se reinicia en ${formatDurationMinutes(remMinutes)} · ${targetLabel}`,
        remMs,
        remMinutes,
        targetDate: target,
        targetLabel,
      };
    }

    // Respaldo: al menos quitar cualquier región entre paréntesis al final
    return {
      kind: "raw",
      text: withoutTz,
      remMs: null,
      remMinutes: null,
      targetDate: null,
      targetLabel: null,
    };
  }

  function formatResetText(rawText, capturedAtIso, nowDate = new Date()) {
    return parseResetInfo(rawText, capturedAtIso, nowDate).text;
  }

  // Duración de la ventana del límite; null si no se conoce (p. ej. "Uso extra",
  // que no es semanal: antes se asumían 7 días y el avance salía inventado).
  function getLimitWindowMs(lim) {
    const kind = limitKind(lim);
    if (kind === "five_hour") return 5 * 3600 * 1000;
    if (kind === "weekly" || kind === "weekly_model") return 7 * 24 * 3600 * 1000;
    return null;
  }

  function computeNextReset(snapshots, nowDate = new Date()) {
    const entries = [];
    const agy = snapshots?.antigravity;
    const claude = snapshots?.claude;

    if (agy && agy.parsed && Array.isArray(agy.parsed.groups)) {
      for (const grp of agy.parsed.groups) {
        const groupName = standardizeGroupName(grp.name);
        for (const lim of grp.limits || []) {
          entries.push({
            providerKey: "antigravity",
            providerName: "Antigravity CLI",
            groupName,
            limitLabel: standardizeLimitLabel(lim),
            lim,
            capturedAt: agy.captured_at,
          });
        }
      }
    }

    if (claude && claude.parsed && Array.isArray(claude.parsed.limits)) {
      for (const lim of claude.parsed.limits) {
        entries.push({
          providerKey: "claude",
          providerName: "Claude Code",
          groupName: "Modelos Claude",
          limitLabel: standardizeLimitLabel(lim),
          lim,
          capturedAt: claude.captured_at,
        });
      }
    }

    if (!entries.length) return { state: "none" };

    let best = null;
    let expired = null;
    let sawAvailable = false;

    for (const item of entries) {
      const info = parseResetInfo(item.lim.reset_text, item.capturedAt, nowDate);
      if (info.kind === "countdown" && info.remMs > 0) {
        if (!best || info.remMs < best.remMs) {
          // progressPct = parte de la ventana ya transcurrida (la barra se llena al acercarse el reinicio)
          const windowMs = getLimitWindowMs(item.lim);
          const progressPct =
            windowMs === null
              ? null
              : Math.round(
                  Math.max(0, Math.min(100, ((windowMs - info.remMs) / windowMs) * 100)) * 10
                ) / 10;
          best = {
            state: "upcoming",
            providerKey: item.providerKey,
            providerName: item.providerName,
            groupName: item.groupName,
            limitLabel: item.limitLabel,
            remMs: info.remMs,
            remMinutes: info.remMinutes,
            durationText: formatDurationMinutes(info.remMinutes),
            targetLabel: info.targetLabel,
            progressPct,
            remainingPct: item.lim.remaining_pct,
          };
        }
      } else if (info.kind === "expired") {
        expired = expired || {
          state: "expired",
          providerKey: item.providerKey,
          providerName: item.providerName,
          limitLabel: item.limitLabel,
          providerKeys: [],
        };
        if (!expired.providerKeys.includes(item.providerKey)) {
          expired.providerKeys.push(item.providerKey);
        }
      } else if (info.kind === "available") {
        sawAvailable = true;
      }
    }

    // Un reinicio ya cumplido significa que la captura está desactualizada: ese
    // límite podría volver a reiniciarse antes que el "ganador" calculado, así
    // que se pide actualizar en vez de anunciar un próximo reinicio engañoso.
    if (expired) return expired;
    if (best) return best;
    if (sawAvailable) return { state: "available" };
    return { state: "none" };
  }

  const PROVIDER_NAMES = { antigravity: "Antigravity CLI", claude: "Claude Code" };

  // Qué actualiza el botón de la barra: solo el asistente del límite mostrado
  // (o los afectados si hay reinicios vencidos). "all" queda para el botón
  // general y para los casos sin un asistente concreto.
  function nextResetRefreshTarget(next) {
    if (next.state === "expired" && next.providerKeys && next.providerKeys.length === 1) {
      return next.providerKeys[0];
    }
    if (next.state === "upcoming" && next.providerKey) return next.providerKey;
    return "all";
  }

  function renderNextReset() {
    const bar = el("next-reset-bar");
    const content = el("next-reset-content");
    const btn = el("btn-refresh-next");
    if (!bar || !content || !btn) return;
    const next = computeNextReset(state.snapshots);
    if (next.state === "none") {
      // Si el botón tenía el foco, no dejarlo dentro de un elemento oculto
      if (bar.contains(document.activeElement)) el("btn-refresh-all").focus();
      bar.classList.add("hidden");
      setHTML(content, "");
      return;
    }
    bar.classList.remove("hidden");

    const target = nextResetRefreshTarget(next);
    btn.dataset.provider = target;
    const label = target === "all" ? "Actualizar ambos asistentes" : `Actualizar ${PROVIDER_NAMES[target]}`;
    if (btn.title !== label) btn.title = label;
    if (btn.getAttribute("aria-label") !== label) btn.setAttribute("aria-label", label);
    setRefreshButtonBusy(btn, el("spinner-next"), isRefreshing(target));

    if (next.state === "expired") {
      setHTML(
        content,
        `<div class="next-reset-empty">${escapeHtml(next.providerName)} · ${escapeHtml(next.limitLabel)}: el reinicio ya se cumplió</div>`
      );
      return;
    }
    if (next.state === "available") {
      setHTML(
        content,
        `<div class="next-reset-empty">Sin reinicios pendientes · cuota completa disponible</div>`
      );
      return;
    }

    const dotClass = next.providerKey === "antigravity" ? "agy" : "claude";
    const fillClass = next.providerKey === "antigravity" ? "bar-agy" : "bar-claude";
    const timeSuffix = next.targetLabel
      ? `<span class="next-reset-at">· ${escapeHtml(next.targetLabel)}</span>`
      : "";

    setHTML(
      content,
      `
        <div class="next-reset-top">
          <div class="next-reset-meta">
            <span class="next-reset-tag">Próximo reinicio</span>
            <span class="provider-dot ${dotClass}" aria-hidden="true"></span>
            <strong>${escapeHtml(next.providerName)}</strong>
            <span class="summary-sep">·</span>
            <span>${escapeHtml(next.groupName)}</span>
            <span class="summary-sep">·</span>
            <span class="next-reset-limit">${escapeHtml(next.limitLabel)}</span>
          </div>
          <div class="next-reset-time">
            <strong>En ${escapeHtml(next.durationText)}</strong>
            ${timeSuffix}
          </div>
        </div>
        ${
          next.progressPct === null
            ? ""
            : `<div class="progress-track" role="progressbar" aria-label="Ventana transcurrida hasta el reinicio"
                aria-valuemin="0" aria-valuemax="100" aria-valuenow="${next.progressPct}"
                aria-valuetext="${next.progressPct}% de la ventana transcurrida; faltan ${escapeHtml(next.durationText)}">
                <div class="progress-fill ${fillClass}" style="width: ${next.progressPct}%"></div>
              </div>`
        }
      `
    );
  }

  function renderProgressBar({ title, remainingPct, usedPct, resetText }) {
    const tone = toneClass(remainingPct);
    const num = Number(remainingPct);
    const known = remainingPct !== null && remainingPct !== undefined && Number.isFinite(num);
    const width = known ? Math.max(0, Math.min(100, num)) : 0;
    const aria = known
      ? `aria-valuenow="${width}" aria-valuetext="${formatPct(width)} disponible"`
      : `aria-valuetext="Sin dato"`;
    return `
      <div class="limit-row">
        <div class="limit-top">
          <span class="limit-name">${escapeHtml(title)}</span>
          <span class="limit-stats">
            <span class="limit-avail tone-${tone}">${formatPct(remainingPct)} disponible</span>
            <span class="limit-used">(${formatPct(usedPct)} usado)</span>
          </span>
        </div>
        <div class="progress-track" role="progressbar" aria-label="${escapeHtml(title)}: cuota disponible"
          aria-valuemin="0" aria-valuemax="100" ${aria}>
          <div class="progress-fill bar-${tone}" style="width: ${width}%"></div>
        </div>
        ${resetText ? `<div class="limit-reset">${escapeHtml(resetText)}</div>` : ""}
      </div>
    `;
  }

  function renderBadge(badge, refreshing, snap) {
    let text = "En espera";
    let tone = "";
    if (refreshing) {
      text = "Consultando...";
      tone = "loading";
    } else if (snap && snap.ok) {
      text = `Listo · ${snap.elapsed_seconds}s`;
      tone = "ok";
    } else if (snap) {
      text = "Error";
      tone = "error";
    }
    badge.className = tone ? `status-badge ${tone}` : "status-badge";
    setText(badge, text);
  }

  function renderAntigravity() {
    const snap = state.snapshots.antigravity;
    const cfg = state.config || {};
    const cmdText = cfg.antigravity_conversation_id
      ? `agy --conversation=${cfg.antigravity_conversation_id}`
      : "agy";
    setText(el("agy-command-text"), cmdText);

    const badge = el("agy-status-badge");
    const meta = el("agy-meta");
    const errorBox = el("agy-error-box");
    const content = el("agy-content");
    const rawOut = el("agy-raw-output");

    renderBadge(badge, state.refreshing.antigravity, snap);

    if (!snap) {
      setHTML(meta, "<span>Sesión monitoreada</span>");
      showErrorBox(errorBox, null, state.requestError.antigravity);
      setRawOutput(rawOut, "", EMPTY_RAW);
      return;
    }

    const parsed = snap.parsed || {};
    setHTML(
      meta,
      snap.captured_at
        ? `<span>${escapeHtml(formatDate(snap.captured_at))}</span>`
        : "<span>Sesión monitoreada</span>"
    );

    showErrorBox(errorBox, snap.error, state.requestError.antigravity);

    const groups = parsed.groups || [];
    if (groups.length) {
      setHTML(content, groups
        .map((grp) => {
          const modelsLine = (grp.models || []).length
            ? `<div class="models-line">${escapeHtml(grp.models.join(" · "))}</div>`
            : "";
          const bars = sortLimits(grp.limits || [])
            .map((lim) =>
              renderProgressBar({
                title: standardizeLimitLabel(lim),
                remainingPct: lim.remaining_pct,
                usedPct: lim.used_pct,
                resetText: formatResetText(lim.reset_text, snap.captured_at),
              })
            )
            .join("");
          return `
            <div class="quota-group">
              <div class="group-header">
                <div class="group-title">${escapeHtml(standardizeGroupName(grp.name))}</div>
                ${modelsLine}
              </div>
              ${bars}
            </div>
          `;
        })
        .join(""));
    } else {
      // Sin datos en esta captura: no dejar barras de una captura anterior
      setHTML(content, `<div class="empty-state">${
        snap.error
          ? "La última captura falló; revisa el error y la salida capturada."
          : "No se detectaron grupos de cuota en la salida."
      }</div>`);
    }

    setRawOutput(rawOut, sanitizeRawPanel(parsed.raw_panel), "Sin salida capturada.");
  }

  function renderClaude() {
    const snap = state.snapshots.claude;
    const cfg = state.config || {};
    const cmdText = cfg.claude_session_id
      ? `claude --resume ${cfg.claude_session_id}`
      : "claude";
    setText(el("claude-command-text"), cmdText);

    const badge = el("claude-status-badge");
    const meta = el("claude-meta");
    const errorBox = el("claude-error-box");
    const content = el("claude-content");
    const rawOut = el("claude-raw-output");

    renderBadge(badge, state.refreshing.claude, snap);

    if (!snap) {
      setHTML(meta, "<span>Sesión monitoreada</span>");
      showErrorBox(errorBox, null, state.requestError.claude);
      setRawOutput(rawOut, "", EMPTY_RAW);
      return;
    }

    setHTML(
      meta,
      snap.captured_at
        ? `<span>${escapeHtml(formatDate(snap.captured_at))}</span>`
        : "<span>Sesión monitoreada</span>"
    );

    showErrorBox(errorBox, snap.error, state.requestError.claude);

    const parsed = snap.parsed || {};
    const limits = parsed.limits || [];
    const sess = parsed.session || {};
    const contribs = parsed.contributors || [];

    const blocks = [];

    if (limits.length) {
      const sortedLimits = sortLimits(limits);

      const bars = sortedLimits
        .map((lim) =>
          renderProgressBar({
            title: standardizeLimitLabel(lim),
            remainingPct: lim.remaining_pct,
            usedPct: lim.used_pct,
            resetText: formatResetText(lim.reset_text, snap.captured_at),
          })
        )
        .join("");

      blocks.push(`
        <div class="quota-group">
          <div class="group-title">Modelos Claude</div>
          ${bars}
        </div>
      `);
    }

    const hasModels = Boolean(sess.models && sess.models.length);
    const hasContribs = Boolean(contribs.length);

    if (hasModels || hasContribs) {
      let tableHtml = "";
      if (hasModels) {
        const rows = sess.models
          .map(
            (m) => `
              <tr>
                <td><code>${escapeHtml(m.model)}</code></td>
                <td class="mono">${escapeHtml(m.input)}</td>
                <td class="mono">${escapeHtml(m.output)}</td>
                <td class="mono">${escapeHtml(m.cache_read)}</td>
                <td class="mono">${escapeHtml(m.cache_write)}</td>
                <td class="mono">${escapeHtml(m.cost)}</td>
              </tr>
            `
          )
          .join("");
        tableHtml = `
          <div class="table-wrap">
            <table class="usage-table">
              <thead>
                <tr>
                  <th>Modelo</th>
                  <th>Input</th>
                  <th>Output</th>
                  <th>Cache R</th>
                  <th>Cache W</th>
                  <th>Costo</th>
                </tr>
              </thead>
              <tbody>${rows}</tbody>
            </table>
          </div>
        `;
      }

      let contribsHtml = "";
      if (hasContribs) {
        const items = contribs
          .map(
            (c) =>
              `<li><strong>${escapeHtml(c.pct)}</strong> · ${escapeHtml(c.tip)}</li>`
          )
          .join("");
        contribsHtml = `<ul class="contrib-list">${items}</ul>`;
      }

      blocks.push(`
        <details class="disclosure" data-key="claude-breakdown">
          <summary><span>Ver desglose por modelo y consejos</span></summary>
          <div class="disclosure-body">
            ${tableHtml}
            ${contribsHtml}
          </div>
        </details>
      `);
    }

    if (blocks.length) {
      setHTML(content, blocks.join(""));
    } else {
      setHTML(content, `<div class="empty-state">${
        snap.error
          ? "La última captura falló; revisa el error y la salida capturada."
          : "No se detectaron métricas de cuota en la salida."
      }</div>`);
    }

    setRawOutput(rawOut, sanitizeRawPanel(parsed.raw_panel), "Sin salida capturada.");
  }

  function updateGlobalControls() {
    const times = [
      state.snapshots.antigravity?.captured_at,
      state.snapshots.claude?.captured_at,
    ].filter(Boolean);

    if (times.length) {
      times.sort();
      setText(el("last-updated"), `Actualizado: ${formatDate(times[times.length - 1])}`);
    } else {
      setText(el("last-updated"), "Sin datos aún");
    }

    setRefreshButtonBusy(el("btn-refresh-all"), el("spinner-all"), isRefreshing("all"));
    setRefreshButtonBusy(el("btn-refresh-agy"), el("spinner-agy"), isRefreshing("antigravity"));
    setRefreshButtonBusy(el("btn-refresh-claude"), el("spinner-claude"), isRefreshing("claude"));

    if (state.config) {
      syncAutoRefreshSelect(state.config.auto_refresh_seconds || 0);
    }
  }

  function syncAutoRefreshSelect(seconds) {
    const select = el("auto-refresh-select");
    const value = String(seconds);
    // Limpiar opciones personalizadas previas que ya no coinciden con el valor actual
    select.querySelectorAll('option[data-custom="1"]').forEach((opt) => {
      if (opt.value !== value) opt.remove();
    });
    // Valores fijados desde el modal (p. ej. 120 s) no existen en el <select>
    if (![...select.options].some((o) => o.value === value)) {
      const opt = document.createElement("option");
      opt.value = value;
      opt.textContent = seconds % 60 === 0 ? `${seconds / 60} min` : `${seconds} s`;
      opt.dataset.custom = "1";
      select.appendChild(opt);
    }
    select.value = value;
  }

  // "all" = hay una actualización general en curso o ambos asistentes se están
  // consultando (así el botón general no gira cuando solo se actualiza uno);
  // "any" = al menos uno. allPending se lleva en el cliente porque el sondeo
  // de /api/status marca como terminado al primer asistente que acaba.
  function isRefreshing(target) {
    if (target === "all") {
      return state.allPending > 0 || (state.refreshing.antigravity && state.refreshing.claude);
    }
    if (target === "any") return state.refreshing.antigravity || state.refreshing.claude;
    return Boolean(state.refreshing[target]);
  }

  // `disabled` saca al botón del foco: tras pulsarlo con el teclado el foco
  // caía al <body>. aria-disabled lo mantiene enfocable y lo anuncia como no
  // disponible; los manejadores de clic comprueban el estado.
  function setRefreshButtonBusy(btn, spinner, busy) {
    const value = busy ? "true" : "false";
    if (btn.getAttribute("aria-disabled") !== value) btn.setAttribute("aria-disabled", value);
    if (spinner) spinner.classList.toggle("hidden", !busy);
  }

  function renderAll() {
    updateGlobalControls();
    renderAutoCountdown();
    renderNextReset();
    renderAntigravity();
    renderClaude();
  }

  // "1:05" / "1:02:09": tiempo hasta la próxima actualización automática
  function formatClock(totalSeconds) {
    const s = Math.max(0, Math.ceil(totalSeconds));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = String(s % 60).padStart(2, "0");
    return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
  }

  function computeAutoProgress(nextAutoAt, durationMs, nowMs = Date.now()) {
    if (!nextAutoAt || !durationMs || durationMs <= 0) return null;
    const remainingMs = Math.max(0, nextAutoAt - nowMs);
    const remainingSec = Math.ceil(remainingMs / 1000);
    const remainingPct =
      Math.round(Math.max(0, Math.min(100, (remainingMs / durationMs) * 100)) * 10) / 10;
    return {
      remainingMs,
      remainingSec,
      remainingPct,
      imminent: remainingSec > 0 && remainingSec <= 10,
    };
  }

  function renderAutoCountdown() {
    const node = el("next-auto");
    const box = el("next-auto-box");
    const track = el("next-auto-track");
    const fill = el("next-auto-fill");
    if (!node) return;

    let text = "";
    if (isRefreshing("all")) {
      text = "Actualizando ambos asistentes…";
      if (box) {
        box.dataset.mode = "refreshing";
        delete box.dataset.imminent;
      }
      if (track && fill) {
        track.classList.remove("hidden");
        track.removeAttribute("aria-valuenow");
        track.setAttribute("aria-valuetext", text);
        fill.style.width = "";
      }
    } else if (state.nextAutoAt && state.autoDurationMs > 0) {
      const prog = computeAutoProgress(state.nextAutoAt, state.autoDurationMs);
      text =
        prog.remainingSec > 0
          ? `Próxima actualización en ${formatClock(prog.remainingSec)}`
          : "Actualizando en breve…";
      if (box) {
        box.dataset.mode = "counting";
        if (prog.imminent) box.dataset.imminent = "true";
        else delete box.dataset.imminent;
      }
      if (track && fill) {
        track.classList.remove("hidden");
        track.setAttribute("aria-valuenow", String(prog.remainingPct));
        track.setAttribute("aria-valuetext", text);
        fill.style.width = `${prog.remainingPct}%`;
      }
    } else {
      const isOff = Boolean(state.config && !Number(state.config.auto_refresh_seconds));
      text = isOff ? "Actualización automática desactivada" : "";
      if (box) {
        box.dataset.mode = isOff ? "off" : "idle";
        delete box.dataset.imminent;
      }
      if (track) track.classList.add("hidden");
    }
    setText(node, text);
  }

  // La cuenta empieza tras cada actualización general (manual o automática),
  // así nunca se lanza una justo después de otra.
  function scheduleAutoRefresh() {
    clearTimeout(state.autoTimer);
    state.autoTimer = null;
    state.nextAutoAt = null;
    state.autoDurationMs = 0;
    const secs = Number(state.config?.auto_refresh_seconds || 0);
    if (secs > 0) {
      state.autoDurationMs = secs * 1000;
      state.nextAutoAt = Date.now() + state.autoDurationMs;
      state.autoTimer = setTimeout(onAutoTimer, state.autoDurationMs);
    }
    renderAutoCountdown();
  }

  function onAutoTimer() {
    state.autoTimer = null;
    if (isRefreshing("any")) {
      // Hay una captura individual en curso: reintentar en unos segundos.
      // autoDurationMs se conserva: la barra muestra 5 s sobre el intervalo
      // completo (casi vacía) en vez de rellenarse de golpe.
      state.nextAutoAt = Date.now() + 5000;
      state.autoTimer = setTimeout(onAutoTimer, 5000);
      renderAutoCountdown();
      return;
    }
    triggerRefresh("all");
  }

  function schedulePollIfBusy() {
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
    if (state.refreshing.antigravity || state.refreshing.claude) {
      state.pollTimer = setTimeout(() => {
        fetchStatus().catch((err) => console.error(err));
      }, 2000);
    }
  }

  async function fetchStatus() {
    const res = await fetch("/api/status");
    if (!res.ok) throw new Error("No se pudo obtener /api/status");
    const data = await res.json();
    const prevAuto = state.config?.auto_refresh_seconds;
    state.config = data.config;
    state.snapshots = data.snapshots || { antigravity: null, claude: null };
    state.refreshing = data.refreshing || { antigravity: false, claude: false };
    if (prevAuto !== state.config?.auto_refresh_seconds && state.allPending === 0) {
      scheduleAutoRefresh();
    }
    renderAll();
    schedulePollIfBusy();
  }

  async function triggerRefresh(provider) {
    if (provider === "all") {
      state.refreshing.antigravity = true;
      state.refreshing.claude = true;
      state.allPending += 1;
      // Mientras dura, la cuenta regresiva muestra "Actualizando…"
      clearTimeout(state.autoTimer);
      state.autoTimer = null;
      state.autoDurationMs = 0;
      state.nextAutoAt = null;
    } else {
      state.refreshing[provider] = true;
    }
    const affected = provider === "all" ? ["antigravity", "claude"] : [provider];
    affected.forEach((p) => {
      state.requestError[p] = null;
    });
    renderAll();

    try {
      const res = await fetch(`/api/refresh?provider=${encodeURIComponent(provider)}`, {
        method: "POST",
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errorMessage(errData, res.status));
      }
      const data = await res.json();
      state.config = data.config;
      state.snapshots = data.snapshots || { antigravity: null, claude: null };
      state.refreshing = data.refreshing || { antigravity: false, claude: false };
    } catch (err) {
      if (provider === "all" || provider === "antigravity") {
        state.refreshing.antigravity = false;
      }
      if (provider === "all" || provider === "claude") {
        state.refreshing.claude = false;
      }
      affected.forEach((p) => {
        state.requestError[p] = `No se pudo completar la actualización: ${err.message}`;
      });
      console.error("Error refrescando:", err);
    } finally {
      if (provider === "all") {
        state.allPending -= 1;
        if (state.allPending === 0) scheduleAutoRefresh();
      }
      renderAll();
      schedulePollIfBusy();
    }
  }

  // ---- Modal de configuración ----
  let modalReturnFocus = null;
  let modalSaving = false;

  const isModalOpen = () => !el("config-modal").classList.contains("hidden");

  function setModalBusy(busy) {
    modalSaving = busy;
    ["btn-save-config", "btn-save-and-refresh", "btn-cancel-config"].forEach((id) => {
      el(id).disabled = busy;
    });
  }

  async function saveConfigFromModal(refreshAfter) {
    if (modalSaving) return; // evita envíos dobles (Enter + clic)
    const errBox = el("config-error");
    errBox.classList.add("hidden");

    const payload = {
      antigravity_conversation_id: el("cfg-agy-id").value.trim(),
      claude_session_id: el("cfg-claude-id").value.trim(),
      workdir: el("cfg-workdir").value.trim(),
      auto_refresh_seconds: Number(el("cfg-auto-refresh").value || 0),
    };

    setModalBusy(true);
    try {
      const res = await fetch("/api/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errorMessage(errData, res.status));
      }
      state.config = await res.json();
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
      return;
    } finally {
      setModalBusy(false);
    }

    if (!refreshAfter && state.allPending === 0) scheduleAutoRefresh();
    closeConfigModal();
    renderAll();
    announce("Configuración guardada");
    if (refreshAfter) {
      await triggerRefresh("all");
    }
  }

  function openConfigModal() {
    const cfg = state.config || {};
    el("cfg-agy-id").value = cfg.antigravity_conversation_id || "";
    el("cfg-claude-id").value = cfg.claude_session_id || "";
    el("cfg-workdir").value = cfg.workdir || "";
    el("cfg-auto-refresh").value = String(cfg.auto_refresh_seconds || 0);
    el("config-error").classList.add("hidden");
    modalReturnFocus = document.activeElement;
    // El resto de la página queda fuera del foco y del lector de pantalla
    document.querySelector(".app-shell").inert = true;
    el("config-modal").classList.remove("hidden");
    el("cfg-agy-id").focus();
  }

  function closeConfigModal() {
    if (!isModalOpen()) return;
    el("config-modal").classList.add("hidden");
    document.querySelector(".app-shell").inert = false;
    if (modalReturnFocus && document.contains(modalReturnFocus)) {
      modalReturnFocus.focus();
    }
    modalReturnFocus = null;
  }

  function trapModalFocus(e) {
    const focusables = [
      ...el("config-modal").querySelectorAll("button, input, select, textarea, [tabindex]"),
    ].filter((n) => !n.disabled && n.tabIndex >= 0 && n.offsetParent !== null);
    if (!focusables.length) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  }

  // ---- Copiar al portapapeles ----
  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    // Respaldo para http:// no-localhost (p. ej. --host 0.0.0.0 vía IP de la LAN)
    const previousFocus = document.activeElement;
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      if (!document.execCommand("copy")) throw new Error("execCommand falló");
    } finally {
      ta.remove();
      if (previousFocus && previousFocus.focus) previousFocus.focus();
    }
  }

  function bindCopy(trigger, getText, feedbackTarget = trigger) {
    // Se guarda una vez: con clics rápidos el texto "Copiado" no debe quedar fijo
    const original = feedbackTarget.textContent;
    let resetTimer = null;
    trigger.addEventListener("click", async () => {
      const text = getText();
      let msg;
      if (!text) {
        msg = "Nada que copiar";
      } else {
        try {
          await copyText(text);
          msg = "Copiado";
        } catch {
          msg = "Error al copiar";
        }
      }
      feedbackTarget.textContent = msg;
      announce(msg);
      clearTimeout(resetTimer);
      resetTimer = setTimeout(() => {
        feedbackTarget.textContent = original;
      }, 1400);
    });
  }

  function init() {
    applyTheme(getCurrentTheme(), false);

    el("btn-theme-toggle").addEventListener("click", () => {
      const next = getCurrentTheme() === "dark" ? "light" : "dark";
      applyTheme(next, true);
    });

    // Seguir al sistema mientras el usuario no haya elegido un tema explícito
    const systemDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)");
    if (systemDark && systemDark.addEventListener) {
      systemDark.addEventListener("change", (e) => {
        if (!readSavedTheme()) applyTheme(e.matches ? "dark" : "light", false);
      });
    }

    const bindRefresh = (id, getTarget) => {
      el(id).addEventListener("click", () => {
        const target = getTarget();
        if (!isRefreshing(target)) triggerRefresh(target);
      });
    };
    bindRefresh("btn-refresh-all", () => "all");
    bindRefresh("btn-refresh-agy", () => "antigravity");
    bindRefresh("btn-refresh-claude", () => "claude");
    bindRefresh("btn-refresh-next", () => el("btn-refresh-next").dataset.provider || "all");

    el("auto-refresh-select").addEventListener("change", async (e) => {
      const secs = Number(e.target.value || 0);
      try {
        const res = await fetch("/api/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ auto_refresh_seconds: secs }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        state.config = await res.json();
        if (state.allPending === 0) scheduleAutoRefresh();
      } catch (err) {
        console.error(err);
        announce("No se pudo guardar el intervalo de actualización");
      }
      // Reflejar el valor realmente guardado (o revertir si falló)
      renderAll();
    });

    el("btn-open-config").addEventListener("click", openConfigModal);
    el("btn-close-config").addEventListener("click", closeConfigModal);
    el("btn-cancel-config").addEventListener("click", closeConfigModal);

    // Cerrar solo si el clic empezó y terminó en el fondo: arrastrar para
    // seleccionar texto de un input y soltar fuera no debe descartar el formulario
    let pressedOnBackdrop = false;
    el("config-modal").addEventListener("mousedown", (e) => {
      pressedOnBackdrop = e.target === el("config-modal");
    });
    el("config-modal").addEventListener("click", (e) => {
      if (pressedOnBackdrop && e.target === el("config-modal")) closeConfigModal();
      pressedOnBackdrop = false;
    });

    document.addEventListener("keydown", (e) => {
      if (!isModalOpen()) return;
      if (e.key === "Escape" && !modalSaving) {
        closeConfigModal();
      } else if (e.key === "Tab") {
        trapModalFocus(e);
      }
    });

    el("config-form").addEventListener("submit", (e) => {
      e.preventDefault();
      saveConfigFromModal(false);
    });
    el("btn-save-and-refresh").addEventListener("click", () =>
      saveConfigFromModal(true)
    );

    document.querySelectorAll("[data-copy-target]").forEach((btn) => {
      const hint = btn.querySelector(".copy-hint") || btn;
      bindCopy(btn, () => el(btn.dataset.copyTarget)?.textContent || "", hint);
    });
    const rawText = (id) => {
      const node = el(id);
      return node.dataset.empty ? "" : node.textContent || "";
    };
    bindCopy(el("agy-copy-raw"), () => rawText("agy-raw-output"));
    bindCopy(el("claude-copy-raw"), () => rawText("claude-raw-output"));

    // Al abrir el panel (doble clic en el lanzador o recarga) se actualiza solo.
    // Se omite si ambas capturas tienen menos de 1 min, para que recargar la
    // página varias veces no lance los CLIs una y otra vez.
    const isFresh = (snap) =>
      Boolean(snap?.captured_at) && Date.now() - new Date(snap.captured_at).getTime() < 60000;
    fetchStatus()
      .then(() => {
        const fresh = isFresh(state.snapshots.antigravity) && isFresh(state.snapshots.claude);
        if (!fresh && !isRefreshing("all")) triggerRefresh("all");
      })
      .catch((err) => {
        console.error("Error cargando estado inicial:", err);
        setText(el("last-updated"), "Servidor no disponible");
      });

    setInterval(renderAutoCountdown, 1000);

    // Mantener actualizadas las cuentas regresivas cada minuto sin volver a consultar CLIs
    const renderCountdowns = () => {
      if (state.snapshots.antigravity || state.snapshots.claude) renderAll();
    };
    setInterval(renderCountdowns, 60000);
    // En pestañas en segundo plano el navegador ralentiza los timers: al volver,
    // recalcular de inmediato y disparar si ya venció la próxima actualización.
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState !== "visible") return;
      if (state.nextAutoAt && Date.now() >= state.nextAutoAt && !isRefreshing("all")) {
        clearTimeout(state.autoTimer);
        onAutoTimer();
      }
      renderCountdowns();
    });
  }

  if (typeof document !== "undefined") {
    document.addEventListener("DOMContentLoaded", init);
  } else if (typeof globalThis !== "undefined") {
    globalThis.__dashboardFormatters = {
      computeAutoProgress,
      computeNextReset,
      formatDate,
      formatClock,
      formatDurationMinutes,
      formatResetText,
      formatTime12h,
      nextResetRefreshTarget,
      parseResetInfo,
      sanitizeRawPanel,
      getLimitWindowMs,
      limitKind,
      sortLimits,
      standardizeGroupName,
      standardizeLimitLabel,
    };
  }
})();
