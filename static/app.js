(() => {
  "use strict";

  const THEME_KEY = "dashboard-theme";
  const OVERVIEW_OPEN_KEY = "dashboard-overview-open";
  const EMPTY_RAW = "Sin captura todavía.";

  const state = {
    config: null,
    snapshots: { antigravity: null, claude: null, elevenlabs: null },
    refreshing: { antigravity: false, claude: false, elevenlabs: false },
    autoTimer: null,
    autoDurationMs: 0,
    nextAutoAt: null,
    allPending: 0, // actualizaciones generales en curso iniciadas por esta pestaña
    pollTimer: null,
    requestError: { antigravity: null, claude: null, elevenlabs: null },
    trendPoints: [],
    configProblem: null,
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

  function applyTheme(theme, persist = false, isInteractive = false) {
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
    if (isInteractive && luminaController && typeof luminaController.onThemeChanged === "function") {
      luminaController.onThemeChanged(normalized);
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

  // Umbrales de % disponible compartidos por barras, foco, notificación y
  // Lumina: cambiar aquí cambia todo el panel a la vez.
  //   < critical: crítica · < low: baja · >= healthy: holgada
  const QUOTA_LEVELS = Object.freeze({ critical: 10, low: 20, healthy: 50 });

  function toneClass(remainingPct) {
    if (remainingPct === null || remainingPct === undefined || Number.isNaN(remainingPct)) {
      return "muted";
    }
    if (remainingPct >= QUOTA_LEVELS.healthy) return "ok";
    if (remainingPct >= QUOTA_LEVELS.low) return "warn";
    return "danger";
  }

  // Por debajo de este % disponible la cuota se considera crítica: aviso
  // destacado, título de la pestaña, favicon, Lumina y notificación opcional.
  const CRITICAL_PCT = QUOTA_LEVELS.critical;

  // % disponible de un límite (o null si la captura no lo trae)
  function limitRemaining(lim) {
    if (typeof lim?.remaining_pct === "number" && Number.isFinite(lim.remaining_pct)) {
      return lim.remaining_pct;
    }
    if (typeof lim?.used_pct === "number" && Number.isFinite(lim.used_pct)) {
      return Math.max(0, 100 - lim.used_pct);
    }
    return null;
  }

  // Sin consumo en la ventana: su reinicio no devuelve nada, no merece foco
  function isUnconsumed(lim) {
    const rem = limitRemaining(lim);
    return rem !== null && rem >= 99.95;
  }

  function formatPct(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    const num = Math.round(Number(val) * 10) / 10;
    return `${String(num).replace(".", ",")}%`;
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

  // "Current week (Fable)" -> "Fable"; null si no nombra un modelo
  function weekModel(label) {
    const m = /\(([^)]+)\)/.exec(label || "");
    return m ? m[1].trim().replace(/\s+only$/i, "") : null;
  }

  // "Current session · 2x" -> "2x": Claude Code marca así un límite ampliado
  function limitMultiplier(lim) {
    const m = /·\s*(\d+(?:\.\d+)?)\s*[x×]\s*$/i.exec(lim?.label || "");
    return m ? `${m[1].replace(".", ",")}x` : "";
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
        const known = ["Sonnet", "Opus", "Haiku"].find((m) => both.includes(m.toLowerCase()));
        const model = known || weekModel(raw) || weekModel(disp);
        return model ? `Límite semanal (${model})` : disp || raw;
      }
      default:
        return disp || raw || "Cuota";
    }
  }

  // Grupo secundario de baja prioridad dentro de Antigravity (poca cuota, no
  // debe disparar alertas críticas ni dominar el resumen o las gráficas).
  function isSecondaryAgyGroup(groupName) {
    return /claude\s*(?:and|y)\s*gpt/i.test(String(groupName || ""));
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

  // "Quota available": Antigravity no da hora de reinicio porque la ventana no
  // está corriendo (Claude sí la da aunque marque 0 %). No se afirma "sin
  // consumo": el % usado ya se ve junto a la barra.
  const AVAILABLE_TEXT = "Sin reinicio pendiente";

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
        elapsedText: null,
      };
    }
    if (/^quota\s+available$/i.test(text)) {
      return {
        kind: "available",
        text: AVAILABLE_TEXT,
        remMs: null,
        remMinutes: null,
        targetDate: null,
        targetLabel: null,
        elapsedText: null,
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
          elapsedText: null,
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
        elapsedText: null,
      };
    }

    // Separar posible sufijo de ventana transcurrida ("· 1h 10m of 5h" / "· day 3 of 7")
    const dotIdx = text.indexOf("·");
    const baseText = dotIdx !== -1 ? text.slice(0, dotIdx).trim() : text;
    const elapsedText = dotIdx !== -1 ? text.slice(dotIdx + 1).trim() || null : null;

    // 2. Fecha/hora absoluta: "Resets 3:50am (America/Guayaquil)" / "Resets Nov 26, 6pm (America/Guayaquil)"
    const tzMatch = baseText.match(/\(([^)]+)\)\s*$/);
    const timeZone = tzMatch ? safeTimeZone(tzMatch[1].trim()) : null;
    const withoutTz = tzMatch ? baseText.slice(0, tzMatch.index).trim() : baseText;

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
          elapsedText,
        };
      }
      return {
        kind: "countdown",
        text: `Se reinicia en ${formatDurationMinutes(remMinutes)} · ${targetLabel}`,
        remMs,
        remMinutes,
        targetDate: target,
        targetLabel,
        elapsedText,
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
      elapsedText,
    };
  }

  function formatResetText(rawText, capturedAtIso, nowDate = new Date()) {
    return parseResetInfo(rawText, capturedAtIso, nowDate).text;
  }

  function formatElapsedLabel(elapsedText) {
    const text = String(elapsedText || "").trim();
    if (!text) return "";
    const mDay = text.match(/^day\s+(\d+)\s+of\s+(\d+)$/i);
    if (mDay) return `Día ${mDay[1]} de ${mDay[2]}`;
    const mOf = text.match(/^(.+?)\s+of\s+(.+)$/i);
    if (mOf) return `${mOf[1].trim()} de ${mOf[2].trim()}`;
    return text;
  }

  function parseTokenCount(text) {
    const raw = String(text || "").trim().replace(/,/g, "");
    if (!raw) return null;
    const m = raw.match(/^(\d+(?:\.\d+)?)\s*([kmb])?$/i);
    if (!m) return null;
    const num = Number(m[1]);
    if (!Number.isFinite(num)) return null;
    const suffix = (m[2] || "").toLowerCase();
    const mult = suffix === "b" ? 1e9 : suffix === "m" ? 1e6 : suffix === "k" ? 1e3 : 1;
    return num * mult;
  }

  // Clave de la serie en /api/history (misma regla que history_series en collectors.py)
  function historyKey(providerKey, groupName, lim) {
    const slug = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "x";
    let kind = limitKind(lim);
    if (kind === "weekly_model") kind = `weekly_${slug(weekModel(lim.label)).replace(/-/g, "_")}`;
    return `${providerKey}:${slug(providerKey === "claude" ? "CLAUDE CODE" : groupName)}:${kind}`;
  }

  // Tramo del historial con el que se estima el ritmo. El semanal mira un día
  // entero para que cuenten también las horas sin uso; `minMs` evita extrapolar
  // desde dos capturas casi seguidas y `maxAgeMs`, desde datos viejos.
  const FORECAST_WINDOWS = {
    five_hour: { lookbackMs: 90 * 60000, minMs: 20 * 60000, maxAgeMs: 45 * 60000 },
    weekly: { lookbackMs: 24 * 3600000, minMs: 6 * 3600000, maxAgeMs: 3 * 3600000 },
  };
  const FORECAST_MIN_DROP = 2; // puntos: menos que esto es ruido de redondeo

  // Hora (ms) a la que se agotaría el límite si sigue el ritmo reciente, o null
  // si no hay datos suficientes o se reinicia antes.
  function computeExhaustion(points, key, lim, resetInfo, nowMs = Date.now()) {
    const kind = limitKind(lim);
    const cfg = FORECAST_WINDOWS[kind === "weekly_model" ? "weekly" : kind];
    if (!cfg || resetInfo?.kind !== "countdown" || !resetInfo.targetDate) return null;
    let pts = [];
    for (const rec of points || []) {
      const t = Date.parse(rec?.t);
      if (!Number.isFinite(t) || t > nowMs || t < nowMs - cfg.lookbackMs) continue;
      const s = (rec.series || []).find((x) => x?.key === key);
      if (typeof s?.remaining_pct === "number") pts.push({ t, v: s.remaining_pct });
    }
    pts.sort((a, b) => a.t - b.t);
    // Una subida es un reinicio: solo vale lo que viene después
    for (let i = pts.length - 1; i > 0; i--) {
      if (pts[i].v > pts[i - 1].v + 1) {
        pts = pts.slice(i);
        break;
      }
    }
    if (pts.length < 2) return null;
    const first = pts[0];
    const last = pts[pts.length - 1];
    const drop = first.v - last.v;
    if (nowMs - last.t > cfg.maxAgeMs || last.t - first.t < cfg.minMs || drop < FORECAST_MIN_DROP) {
      return null;
    }
    const eta = last.t + (last.v / drop) * (last.t - first.t);
    return eta > nowMs && eta < resetInfo.targetDate.getTime() ? eta : null;
  }

  function forecastText(providerKey, groupName, lim, resetInfo) {
    const eta = computeExhaustion(
      state.trendPoints, historyKey(providerKey, groupName, lim), lim, resetInfo
    );
    if (eta === null) return "";
    // Redondeo a 10 min: más precisión sería falsa
    const at = new Date(Math.round(eta / 600000) * 600000);
    const sameDay = at.toDateString() === new Date().toDateString();
    return `A este ritmo se agota hacia las ${formatTime12h(at)}${sameDay ? "" : ` del ${formatDate(at.toISOString()).split(",")[0]}`}`;
  }

  function computePaceInfo(lim, resetInfo) {
    if (!lim || typeof lim.remaining_pct !== "number" || !Number.isFinite(lim.remaining_pct)) {
      return null;
    }
    if (resetInfo && (resetInfo.kind === "available" || resetInfo.kind === "expired")) {
      return null;
    }
    let elapsedPct = null;
    if (typeof lim.window_elapsed_pct === "number" && Number.isFinite(lim.window_elapsed_pct)) {
      elapsedPct = Math.max(0, Math.min(100, lim.window_elapsed_pct));
    } else if (resetInfo && resetInfo.kind === "countdown" && typeof resetInfo.remMs === "number") {
      const windowMs = getLimitWindowMs(lim);
      if (windowMs && windowMs > 0) {
        elapsedPct =
          Math.round(Math.max(0, Math.min(100, (1 - resetInfo.remMs / windowMs) * 100)) * 10) / 10;
      }
    }
    if (elapsedPct === null) return null;

    const expectedRemainingPct = Math.round((100 - elapsedPct) * 10) / 10;
    const usedPct =
      typeof lim.used_pct === "number" && Number.isFinite(lim.used_pct)
        ? lim.used_pct
        : 100 - lim.remaining_pct;
    const diff = lim.remaining_pct - expectedRemainingPct;

    let status = "on_track";
    if (elapsedPct < 3 && usedPct < 3) {
      status = "neutral";
    } else if (diff <= -8) {
      status = "behind";
    } else if (diff >= 5) {
      status = "ahead";
    }
    return { elapsedPct, expectedRemainingPct, status };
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
        if (isSecondaryAgyGroup(grp.name)) continue;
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
        if (isUnconsumed(item.lim)) {
          // Un límite al 100 % no gana nada al reiniciarse: no se anuncia
          sawAvailable = true;
        } else if (!best || info.remMs < best.remMs) {
          // progressPct = porcentaje de tiempo restante (cuenta regresiva / reversa, igual que la barra de auto-refresco)
          const windowMs = getLimitWindowMs(item.lim);
          const progressPct =
            windowMs === null
              ? null
              : Math.round(
                  Math.max(0, Math.min(100, (info.remMs / windowMs) * 100)) * 10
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
    if ((next.state === "upcoming" || next.state === "focus") && next.providerKey) {
      return next.providerKey;
    }
    return "all";
  }

  // Límite que merece estar en la barra superior: el que tiene menos cuota
  // disponible entre los que tienen consumo (a igualdad, el que se recupera
  // antes). Antes se mostraba el reinicio más próximo aunque el límite
  // estuviera al 100 %, y un 3 % semanal quedaba escondido en su tarjeta.
  function computeQuotaFocus(snapshots, nowDate = new Date()) {
    const next = computeNextReset(snapshots, nowDate);
    // Un reinicio ya cumplido indica captura vieja: primero hay que actualizar
    if (next.state === "expired") return next;

    const candidates = collectLimitEntries(snapshots)
      .filter((e) => !isUnconsumed(e.lim))
      .map((e) => {
        const info = parseResetInfo(e.lim.reset_text, e.snap.captured_at, nowDate);
        return { e, info, rem: limitRemaining(e.lim) };
      })
      .sort((a, b) => {
        if (a.rem !== b.rem) return a.rem - b.rem;
        const ra = a.info.kind === "countdown" ? a.info.remMs : Infinity;
        const rb = b.info.kind === "countdown" ? b.info.remMs : Infinity;
        return ra - rb;
      });

    if (!candidates.length) {
      return collectLimitEntries(snapshots).length ? { state: "available" } : { state: "none" };
    }

    const { e, info, rem } = candidates[0];
    const tone = toneClass(rem);
    const level = rem < CRITICAL_PCT ? "critical" : tone === "danger" ? "low" : tone === "warn" ? "warn" : "ok";
    const pace = computePaceInfo(e.lim, info);
    return {
      state: "focus",
      level,
      tone,
      providerKey: e.providerKey,
      providerName: PROVIDER_NAMES[e.providerKey],
      groupName: e.groupName,
      limitLabel: standardizeLimitLabel(e.lim),
      remainingPct: rem,
      remMinutes: info.kind === "countdown" ? info.remMinutes : null,
      durationText: info.kind === "countdown" ? formatDurationMinutes(info.remMinutes) : null,
      targetLabel: info.kind === "countdown" ? info.targetLabel : null,
      paceBehind: Boolean(pace && pace.status === "behind"),
    };
  }

  const FOCUS_TAGS = {
    critical: "Cuota crítica",
    low: "Cuota baja",
    warn: "Límite más usado",
    ok: "Límite más usado",
  };

  // Nombre corto para el título de la pestaña y las notificaciones
  function shortLimitName(focus) {
    const prov = focus.providerKey === "claude" ? "Claude" : "Antigravity";
    const group = focus.providerKey === "antigravity"
      ? ` ${String(focus.groupName || "").replace(/^Modelos\s+/i, "")}`
      : "";
    const lim = String(focus.limitLabel || "")
      .replace(/^Límite de 5 horas$/, "5 h")
      .replace(/^Límite semanal/, "semanal");
    return `${prov}${group} · ${lim}`;
  }

  const BASE_TITLE = "Uso de Tokens · /usage";

  // Título de la pestaña: avisa de una cuota baja aunque el panel esté detrás
  function computeDocumentTitle(focus) {
    if (focus && focus.state === "focus" && (focus.level === "critical" || focus.level === "low")) {
      const icon = focus.level === "critical" ? "⚠" : "▼";
      return `${icon} ${formatPct(focus.remainingPct)} ${shortLimitName(focus)} — ${BASE_TITLE}`;
    }
    if (focus && focus.state === "expired") return `↻ Actualiza — ${BASE_TITLE}`;
    return BASE_TITLE;
  }

  const FAVICON_COLORS = { ok: "#22c55e", warn: "#f59e0b", danger: "#ef4444", muted: "#71717a" };

  // Favicon SVG con el % disponible del límite en foco, del color de su tono
  function buildFaviconSvg(focus) {
    let tone = "muted";
    let label = "";
    if (focus && focus.state === "focus") {
      tone = focus.tone;
      label = String(Math.max(0, Math.min(99, Math.floor(focus.remainingPct))));
    } else if (focus && focus.state === "available") {
      tone = "ok";
    } else if (focus && focus.state === "expired") {
      label = "↻";
    }
    const fill = FAVICON_COLORS[tone] || FAVICON_COLORS.muted;
    const text = label
      ? `<text x="16" y="21.5" text-anchor="middle" font-family="system-ui,sans-serif" font-size="${label.length > 1 ? 15 : 17}" font-weight="700" fill="#fff">${escapeHtml(label)}</text>`
      : "";
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><circle cx="16" cy="16" r="15" fill="${fill}"/>${text}</svg>`;
  }

  function renderDocumentAlert(focus) {
    const title = computeDocumentTitle(focus);
    if (document.title !== title) document.title = title;
    const href = `data:image/svg+xml,${encodeURIComponent(buildFaviconSvg(focus))}`;
    let link = document.querySelector('link[rel="icon"]');
    if (!link) {
      link = document.createElement("link");
      link.rel = "icon";
      link.type = "image/svg+xml";
      document.head.appendChild(link);
    }
    if (link.getAttribute("href") !== href) link.setAttribute("href", href);
  }

  // ---- Notificación opcional al cruzar el umbral crítico ----
  const NOTIFY_PREF_KEY = "dashboard-notify-critical";
  const NOTIFIED_KEY = "dashboard-notified-critical";
  const LUMINA_PREF_KEY = "dashboard-lumina";
  // Atajos de una letra de Lumina (A, F, C, M, ?): lumina.js lee la misma clave
  const LUMINA_KEYS_PREF_KEY = "dashboard-lumina-keys";

  function readPref(key) {
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  }

  function writePref(key, value) {
    try {
      localStorage.setItem(key, value);
    } catch {
      // localStorage bloqueado: la preferencia dura solo esta visita
    }
  }

  // El mes de ElevenLabs ya se renovó: el % guardado es del periodo anterior
  function isElevenlabsExpired(parsed, nowMs) {
    const resetMs = Date.parse(parsed?.reset_at || "");
    return Number.isFinite(resetMs) && resetMs <= nowMs;
  }

  // Pura: qué límites acaban de bajar del umbral (avisar) y cuáles ya no lo
  // están (olvidar, para volver a avisar si caen otra vez).
  function diffCriticalLimits(snapshots, alreadyNotified, nowMs = Date.now()) {
    const notified = new Set(alreadyNotified || []);
    const current = new Map();
    for (const e of collectLimitEntries(snapshots)) {
      if (e.snap?.ok === false) continue;
      const rem = limitRemaining(e.lim);
      if (rem === null || rem >= CRITICAL_PCT) continue;
      const key = `${e.providerKey}|${e.groupName}|${standardizeLimitLabel(e.lim)}`;
      current.set(key, {
        key,
        text: `${shortLimitName({
          providerKey: e.providerKey,
          groupName: e.groupName,
          limitLabel: standardizeLimitLabel(e.lim),
        })}: ${formatPct(rem)} disponible`,
      });
    }
    // ElevenLabs no es un asistente de código: avisa, pero no entra en
    // collectLimitEntries (límite más ajustado, resumen y consejos de Lumina)
    const eleven = snapshots?.elevenlabs;
    const elevenRem =
      eleven?.ok && !isElevenlabsExpired(eleven.parsed, nowMs) ? limitRemaining(eleven.parsed) : null;
    if (elevenRem !== null && elevenRem < CRITICAL_PCT) {
      const key = "elevenlabs|créditos";
      current.set(key, { key, text: `ElevenLabs · créditos: ${formatPct(elevenRem)} disponible` });
    }
    // Un asistente sin captura válida (fallida o ausente) no trae límites: sus
    // avisos se conservan para no repetirlos tras la siguiente captura buena.
    const unknown = new Set(
      ["antigravity", "claude", "elevenlabs"].filter((p) => !snapshots?.[p] || snapshots[p].ok === false)
    );
    const fresh = [...current.values()].filter((c) => !notified.has(c.key));
    const keep = [...notified].filter((k) => current.has(k) || unknown.has(k.split("|")[0]));
    return { fresh, notified: [...new Set([...keep, ...current.keys()])] };
  }

  function maybeNotifyCritical() {
    if (typeof Notification === "undefined") return;
    // Solo capturas reales: sin datos aún no hay nada que comparar
    if (!state.snapshots.antigravity && !state.snapshots.claude) return;
    let saved = [];
    try {
      saved = JSON.parse(readPref(NOTIFIED_KEY) || "[]");
    } catch {
      saved = [];
    }
    const { fresh, notified } = diffCriticalLimits(state.snapshots, Array.isArray(saved) ? saved : []);
    const serialized = JSON.stringify(notified);
    if (serialized !== JSON.stringify(saved)) writePref(NOTIFIED_KEY, serialized);
    if (!fresh.length || readPref(NOTIFY_PREF_KEY) !== "1" || Notification.permission !== "granted") {
      return;
    }
    try {
      new Notification("Cuota crítica", {
        body: fresh.map((f) => f.text).join("\n"),
        tag: "dashboard-quota-critical",
      });
    } catch {
      // Algunos navegadores solo permiten notificaciones desde un service worker
    }
  }

  // ---- Lumina: estado y consejos (puros, probados desde Node) ----

  // Nivel de un % disponible con los umbrales compartidos del panel
  function quotaLevel(rem) {
    if (rem === null || rem === undefined || !Number.isFinite(rem)) return null;
    if (rem < QUOTA_LEVELS.critical) return "critical";
    if (rem < QUOTA_LEVELS.low) return "low";
    if (rem >= QUOTA_LEVELS.healthy) return "healthy";
    return "steady";
  }

  // Una "bolsa" de cuota es un asistente + grupo de modelos: en Antigravity
  // cada grupo (Gemini, Claude y GPT…) tiene su propia cuota, así que Gemini
  // agotado no significa que Antigravity entero lo esté. Cada bolsa se resume
  // con su límite más bajo; capturas fallidas no cuentan. Orden: más baja primero.
  function collectQuotaPools(snapshots) {
    const pools = new Map();
    for (const e of collectLimitEntries(snapshots)) {
      if (e.snap?.ok === false) continue;
      const rem = limitRemaining(e.lim);
      if (rem === null) continue;
      const key = `${e.providerKey}|${e.groupName}`;
      const prev = pools.get(key);
      if (!prev || rem < prev.rem) {
        pools.set(key, {
          key,
          providerKey: e.providerKey,
          groupName: e.groupName,
          where: e.where,
          rem,
          lim: e.lim,
          snap: e.snap,
        });
      }
    }
    return [...pools.values()].sort((a, b) => a.rem - b.rem);
  }

  // "· se recupera en 23h 57m" si el reinicio del límite es conocido
  function poolRecoveryText(pool, nowDate) {
    const info = parseResetInfo(pool.lim.reset_text, pool.snap?.captured_at, nowDate);
    return info.kind === "countdown" ? ` · se recupera en ${formatDurationMinutes(info.remMinutes)}` : "";
  }

  // Primer límite que va más rápido que su ventana (o null)
  function findFastPace(snapshots, nowDate = new Date()) {
    for (const e of collectLimitEntries(snapshots)) {
      if (e.snap?.ok === false) continue;
      const info = parseResetInfo(e.lim.reset_text, e.snap.captured_at, nowDate);
      const pace = computePaceInfo(e.lim, info);
      if (pace && pace.status === "behind") {
        return { where: e.where, limitLabel: standardizeLimitLabel(e.lim), rem: limitRemaining(e.lim) };
      }
    }
    return null;
  }

  function isSnapStale(snap, nowMs) {
    if (!snap?.captured_at) return false;
    const capTime = new Date(snap.captured_at).getTime();
    return !Number.isNaN(capTime) && nowMs - capTime > 2 * 3600 * 1000;
  }

  // Estado resumido para el ánimo de Lumina, con los mismos datos que la barra
  // de foco: level = "error" | "critical" | "low" | "steady" | "healthy" | null
  function computeLuminaStatus(snapshots, nowDate = new Date()) {
    const failed = ["antigravity", "claude"].filter((p) => snapshots?.[p]?.ok === false);
    const pools = collectQuotaPools(snapshots);
    const lowest = pools[0] || null;
    const next = computeNextReset(snapshots, nowDate);
    return {
      level: failed.length ? "error" : quotaLevel(lowest ? lowest.rem : null),
      failed,
      minRemaining: lowest ? lowest.rem : null,
      where: lowest ? lowest.where : null,
      limitLabel: lowest ? standardizeLimitLabel(lowest.lim) : null,
      expired: next.state === "expired",
      fastPace: findFastPace(snapshots, nowDate),
    };
  }

  // Consejo de Lumina: { text, action } donde action = { provider, label } es
  // un atajo opcional (botón en la burbuja) para resolver lo que dice el texto.
  function buildLuminaAdvice(snapshots, nowDate = new Date(), trendPoints = null) {
    const agySnap = snapshots?.antigravity;
    const claudeSnap = snapshots?.claude;
    const refreshAll = { provider: "all", label: "Actualizar ahora" };

    const pools = collectQuotaPools(snapshots);
    if (!pools.length && !agySnap?.captured_at && !claudeSnap?.captured_at) {
      return {
        text: "Haz clic en 'Actualizar' para consultar tus cuotas en tiempo real.",
        action: refreshAll,
      };
    }

    // 0. Error explícito de captura
    const agyFailed = agySnap?.ok === false;
    const claudeFailed = claudeSnap?.ok === false;
    if (agyFailed && claudeFailed) {
      return {
        text: "Falló la consulta de Antigravity y Claude Code. Revisa el error y pulsa 'Actualizar'.",
        action: { provider: "all", label: "Reintentar ambos" },
      };
    }
    if (agyFailed || claudeFailed) {
      const key = agyFailed ? "antigravity" : "claude";
      const prov = agyFailed ? "Antigravity" : "Claude Code";
      return {
        text: `La última captura de ${prov} falló. Revisa el error en su tarjeta y pulsa 'Actualizar'.`,
        action: { provider: key, label: `Reintentar ${prov}` },
      };
    }

    const nextReset = computeNextReset(snapshots, nowDate);
    const nowMs = nowDate.getTime();

    // 1. Capturas desactualizadas (reinicio ya cumplido o capturas con más de 2 horas)
    if (nextReset.state === "expired" || isSnapStale(agySnap, nowMs) || isSnapStale(claudeSnap, nowMs)) {
      return {
        text: "Parece que algunas capturas ya se cumplieron. Haz clic en 'Actualizar' para tener datos frescos.",
        action: refreshAll,
      };
    }

    // 2. Reinicio inminente (< 60 min): aprovechar lo que queda antes de que se renueve
    if (nextReset.state === "upcoming" && typeof nextReset.remMinutes === "number" && nextReset.remMinutes < 60) {
      const where =
        nextReset.providerKey === "claude"
          ? "Claude Code"
          : `Antigravity · ${String(nextReset.groupName || "").replace(/^Modelos\s+/i, "")}`;
      return {
        text: `Tu cuota de ${where} reinicia en ${nextReset.remMinutes} min. ¡Aprovecha para enviar ese prompt complejo!`,
        action: null,
      };
    }

    const lowest = pools[0] || null;

    // 3. Una bolsa baja con alternativas holgadas (otro grupo u otro asistente)
    if (lowest && lowest.rem < QUOTA_LEVELS.low) {
      const tag = lowest.rem < QUOTA_LEVELS.critical ? "Cuota crítica" : "Cuota baja";
      const head = `${tag} en ${lowest.where} · ${standardizeLimitLabel(lowest.lim)}: ${formatPct(lowest.rem)} disponible${poolRecoveryText(lowest, nowDate)}.`;
      const alternatives = pools
        .filter((p) => p.key !== lowest.key && p.rem >= QUOTA_LEVELS.healthy)
        .sort((a, b) => b.rem - a.rem)
        .slice(0, 2);
      if (alternatives.length) {
        const alts = alternatives.map((p) => `${p.where} (${formatPct(p.rem)})`).join(" o ");
        return { text: `${head} Apóyate en ${alts} mientras se recupera.`, action: null };
      }
      // 4. Sin alternativas holgadas: dosificar
      return { text: `${head} Dosifica los prompts largos hasta el reinicio.`, action: null };
    }

    // 4b. Ritmo de consumo acelerado (pace === "behind")
    const fast = findFastPace(snapshots, nowDate);
    if (fast) {
      return {
        text: `Vas más rápido que el ritmo de tu ${fast.limitLabel} en ${fast.where} (${formatPct(fast.rem)} disponible). Dosifica los prompts largos.`,
        action: null,
      };
    }

    // 4c. Caída rápida reciente en la tendencia de cuotas (últimos 90 min)
    if (Array.isArray(trendPoints) && trendPoints.length > 0) {
      const cutoffMs = nowMs - 90 * 60 * 1000;
      const byKey = new Map();
      for (const rec of trendPoints) {
        const t = Date.parse(rec?.t);
        if (!Number.isFinite(t) || t < cutoffMs || t > nowMs) continue;
        for (const s of rec.series || []) {
          if (typeof s?.remaining_pct !== "number" || !s?.key) continue;
          if (s.key.startsWith("antigravity:claude-and-gpt-models:")) continue;
          if (!byKey.has(s.key)) {
            byKey.set(s.key, { key: s.key, pts: [] });
          }
          byKey.get(s.key).pts.push({
            t,
            v: Math.max(0, Math.min(100, s.remaining_pct)),
          });
        }
      }
      let bestDrop = 0;
      let bestProv = "";
      for (const entry of byKey.values()) {
        if (entry.pts.length < 2) continue;
        entry.pts.sort((a, b) => a.t - b.t);
        const first = entry.pts[0];
        const last = entry.pts[entry.pts.length - 1];
        const drop = Math.round(first.v - last.v);
        if (drop >= 15 && last.v < 85 && drop > bestDrop) {
          bestDrop = drop;
          bestProv = entry.key.startsWith("claude:") ? "Claude Code" : "Antigravity";
        }
      }
      if (bestDrop >= 15) {
        return {
          text: `Consumo acelerado reciente en ${bestProv} (−${bestDrop}% en los últimos 90 min). Considera alternar de asistente.`,
          action: null,
        };
      }
    }

    // 5. Cuota holgada en todas las bolsas
    if (lowest && lowest.rem >= QUOTA_LEVELS.healthy) {
      const providers = new Set(pools.map((p) => p.providerKey));
      const subject =
        providers.size > 1
          ? "Todas tus cuotas están holgadas"
          : `${PROVIDER_NAMES[lowest.providerKey]} tiene cuota holgada`;
      return {
        text: `${subject} (mínimo ${formatPct(lowest.rem)}). Momento ideal para sesiones intensivas de código.`,
        action: null,
      };
    }

    // 6. Estado normal / equilibrado
    if (lowest) {
      return {
        text: `Tus cuotas están en niveles equilibrados (la más baja: ${lowest.where}, ${formatPct(lowest.rem)}). ¡Buen momento para seguir programando!`,
        action: null,
      };
    }
    return { text: "Tus cuotas están en niveles equilibrados. ¡Buen momento para seguir programando!", action: null };
  }

  // Solo el texto del consejo (compatibilidad con quien no usa la acción)
  function generateLuminaAdvice(snapshots, nowDate = new Date(), trendPoints = null) {
    return buildLuminaAdvice(snapshots, nowDate, trendPoints).text;
  }

  function renderQuotaFocus() {
    const bar = el("next-reset-bar");
    const content = el("next-reset-content");
    const btn = el("btn-refresh-next");
    if (!bar || !content || !btn) return;
    const focus = computeQuotaFocus(state.snapshots);
    renderDocumentAlert(focus);
    if (focus.state === "none") {
      // Si el botón tenía el foco, no dejarlo dentro de un elemento oculto
      if (bar.contains(document.activeElement)) el("btn-refresh-all").focus();
      bar.classList.add("hidden");
      delete bar.dataset.level;
      setHTML(content, "");
      return;
    }
    bar.classList.remove("hidden");

    const target = nextResetRefreshTarget(focus);
    btn.dataset.provider = target;
    const label = target === "all" ? "Actualizar ambos asistentes" : `Actualizar ${PROVIDER_NAMES[target]}`;
    if (btn.title !== label) btn.title = label;
    if (btn.getAttribute("aria-label") !== label) btn.setAttribute("aria-label", label);
    setRefreshButtonBusy(btn, el("spinner-next"), isRefreshing(target));

    const level = focus.state === "focus" ? focus.level : focus.state;
    if (bar.dataset.level !== level) bar.dataset.level = level;

    if (focus.state === "expired") {
      setHTML(
        content,
        `<div class="next-reset-empty">${escapeHtml(focus.providerName)} · ${escapeHtml(focus.limitLabel)}: el reinicio ya se cumplió · actualiza para ver la cuota nueva</div>`
      );
      return;
    }
    if (focus.state === "available") {
      setHTML(
        content,
        `<div class="next-reset-empty">Sin consumo en ningún límite · cuota completa disponible</div>`
      );
      return;
    }

    const dotClass = focus.providerKey === "antigravity" ? "agy" : "claude";
    const urgent = focus.level === "critical" || focus.level === "low";
    const timeHtml = focus.durationText
      ? `<strong>Se recupera en ${escapeHtml(focus.durationText)}</strong>${
          focus.targetLabel ? `<span class="next-reset-at">· ${escapeHtml(focus.targetLabel)}</span>` : ""
        }`
      : `<span class="next-reset-at">Sin hora de reinicio en la captura</span>`;
    const paceHtml = focus.paceBehind
      ? `<span class="pace-tag pace-behind" title="Has consumido más rápido que el ritmo lineal de la ventana">Ritmo alto</span>`
      : "";
    const width = Math.max(0, Math.min(100, focus.remainingPct));

    setHTML(
      content,
      `
        <div class="next-reset-top">
          <div class="next-reset-meta">
            ${urgent ? '<span class="focus-alert-icon" aria-hidden="true">⚠</span>' : ""}
            <span class="next-reset-tag">${escapeHtml(FOCUS_TAGS[focus.level])}</span>
            <span class="provider-dot ${dotClass}" aria-hidden="true"></span>
            <strong>${escapeHtml(focus.providerName)}</strong>
            <span class="summary-sep">·</span>
            <span>${escapeHtml(focus.groupName)}</span>
            <span class="summary-sep">·</span>
            <span class="next-reset-limit">${escapeHtml(focus.limitLabel)}</span>
          </div>
          <div class="next-reset-time">
            <span class="focus-pct tone-${focus.tone}">${formatPct(focus.remainingPct)} disponible</span>
            ${paceHtml}
          </div>
        </div>
        <div class="progress-track" role="progressbar"
          aria-label="${escapeHtml(`${focus.providerName}, ${focus.groupName}, ${focus.limitLabel}: cuota disponible`)}"
          aria-valuemin="0" aria-valuemax="100" aria-valuenow="${width}"
          aria-valuetext="${formatPct(width)} disponible${focus.durationText ? `; se recupera en ${escapeHtml(focus.durationText)}` : ""}">
          <div class="progress-fill bar-${focus.tone}" style="width: ${width}%"></div>
        </div>
        <div class="focus-recovery">${timeHtml}</div>
      `
    );
  }

  function renderProgressBar({ title, remainingPct, usedPct, resetText, paceInfo = null, elapsedLabel = "", forecast = "", multiplier = "" }) {
    const tone = toneClass(remainingPct);
    const num = Number(remainingPct);
    const known = remainingPct !== null && remainingPct !== undefined && Number.isFinite(num);
    const width = known ? Math.max(0, Math.min(100, num)) : 0;
    const aria = known
      ? `aria-valuenow="${width}" aria-valuetext="${formatPct(width)} disponible"`
      : `aria-valuetext="Sin dato"`;
    const markerHtml = paceInfo
      ? `<span class="progress-pace-marker" style="left: ${paceInfo.expectedRemainingPct}%" title="Esperado disponible según tiempo transcurrido: ${formatPct(paceInfo.expectedRemainingPct)}"></span>`
      : "";
    const paceTagHtml =
      paceInfo && paceInfo.status === "behind"
        ? `<span class="pace-tag pace-behind" title="Has consumido más rápido que el ritmo lineal de la ventana">Ritmo alto</span>`
        : "";
    const elapsedPillHtml = elapsedLabel
      ? `<span class="limit-elapsed-pill">${escapeHtml(elapsedLabel)}</span>`
      : "";
    const hasFooter = Boolean(resetText || elapsedPillHtml || paceTagHtml);

    return `
      <div class="limit-row">
        <div class="limit-top">
          <span class="limit-name">${escapeHtml(title)}${
            multiplier
              ? ` <span class="limit-multiplier" title="Claude Code indica «${escapeHtml(multiplier)}» en este límite">${escapeHtml(multiplier)}</span>`
              : ""
          }</span>
          <span class="limit-stats">
            <span class="limit-avail tone-${tone}">${formatPct(remainingPct)} disponible</span>
            <span class="limit-used">(${formatPct(usedPct)} usado)</span>
          </span>
        </div>
        <div class="progress-wrap">
          <div class="progress-track" role="progressbar" aria-label="${escapeHtml(title)}: cuota disponible"
            aria-valuemin="0" aria-valuemax="100" ${aria}>
            <div class="progress-fill bar-${tone}" style="width: ${width}%"></div>
          </div>
          ${markerHtml}
        </div>
        ${
          hasFooter
            ? `<div class="limit-reset-row">
                ${resetText ? `<div class="limit-reset">${escapeHtml(resetText)}</div>` : "<span></span>"}
                ${
                  elapsedPillHtml || paceTagHtml
                    ? `<div class="limit-elapsed-meta">${elapsedPillHtml}${paceTagHtml}</div>`
                    : ""
                }
              </div>`
            : ""
        }
        ${
          forecast
            ? `<div class="limit-forecast" title="Estimación según el consumo reciente del historial">${escapeHtml(forecast)}</div>`
            : ""
        }
      </div>
    `;
  }

  // 11.27 -> "11 s"; nunca "0 s" para una captura que sí tardó algo
  function formatElapsedSeconds(value) {
    const n = Number(value);
    if (!Number.isFinite(n) || n < 0) return "—";
    return `${Math.max(1, Math.round(n))} s`;
  }

  // "710 lines added, 12 lines removed" -> "+710 / −12" (cabe en la tarjeta)
  function formatCodeChanges(text) {
    const raw = String(text || "").trim();
    if (!raw) return "—";
    const added = raw.match(/([\d,.]+)\s*lines?\s+added/i);
    const removed = raw.match(/([\d,.]+)\s*lines?\s+removed/i);
    if (!added && !removed) return raw;
    const num = (m) => (m ? m[1].replace(/[,.]/g, "") : "0");
    return `+${num(added)} / −${num(removed)}`;
  }

  function translateCodeChanges(text) {
    return String(text || "")
      .replace(/lines?\s+added/i, "líneas añadidas")
      .replace(/lines?\s+removed/i, "líneas eliminadas");
  }

  function renderBadge(badge, refreshing, snap) {
    let text = "En espera";
    let tone = "";
    if (refreshing) {
      text = "Consultando...";
      tone = "loading";
    } else if (snap && snap.ok) {
      text = `Listo · ${formatElapsedSeconds(snap.elapsed_seconds)}`;
      tone = "ok";
    } else if (snap) {
      text = "Error";
      tone = "error";
    }
    badge.className = tone ? `status-badge ${tone}` : "status-badge";
    setText(badge, text);
  }

  // Hasta 3 modelos se muestran tal cual; con más, plegados en "N modelos"
  // para que la tarjeta de Antigravity no crezca tanto frente a la de Claude.
  const MAX_INLINE_MODELS = 3;

  function renderModelChips(models, key) {
    if (!models.length) return "";
    const chips = `<div class="models-chips">${models
      .map((m) => `<span class="model-chip">${escapeHtml(m)}</span>`)
      .join("")}</div>`;
    if (models.length <= MAX_INLINE_MODELS) return chips;
    return `
      <details class="models-disclosure" data-key="${escapeHtml(key)}">
        <summary title="${escapeHtml(models.join(", "))}">${models.length} modelos</summary>
        ${chips}
      </details>
    `;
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
      const renderGroupBars = (grp) =>
        sortLimits(grp.limits || [])
          .map((lim) => {
            const resetInfo = parseResetInfo(lim.reset_text, snap.captured_at);
            const paceInfo = computePaceInfo(lim, resetInfo);
            return renderProgressBar({
              title: standardizeLimitLabel(lim),
              remainingPct: lim.remaining_pct,
              usedPct: lim.used_pct,
              resetText: resetInfo.text,
              paceInfo,
              forecast: forecastText("antigravity", grp.name, lim, resetInfo),
            });
          })
          .join("");

      const primaryGroups = groups.filter((grp) => !isSecondaryAgyGroup(grp.name));
      const secondaryGroups = groups.filter((grp) => isSecondaryAgyGroup(grp.name));

      const blocks = primaryGroups.map((grp, gi) => {
        const modelsLine = renderModelChips(grp.models || [], `agy-models-${gi}`);
        const bars = renderGroupBars(grp);
        return `
          <div class="quota-group">
            <div class="group-header">
              <div class="group-title">${escapeHtml(standardizeGroupName(grp.name))}</div>
              ${modelsLine}
            </div>
            ${bars}
          </div>
        `;
      });

      secondaryGroups.forEach((grp, si) => {
        const modelsLine = renderModelChips(grp.models || [], `agy-sec-models-${si}`);
        const bars = renderGroupBars(grp);
        const pillsHtml = sortLimits(grp.limits || [])
          .map((lim) => {
            const kind = limitKind(lim);
            const shortLbl =
              kind === "five_hour" ? "5h" : /^weekly/.test(kind) ? "Semanal" : standardizeLimitLabel(lim);
            return `<span class="secondary-group-pill">${escapeHtml(shortLbl)} ${escapeHtml(formatPct(lim.remaining_pct))}</span>`;
          })
          .join("");
        blocks.push(`
          <details class="disclosure secondary-group-disclosure" data-key="agy-secondary-${si}">
            <summary class="secondary-group-summary">
              <span class="secondary-group-head">
                <span class="secondary-group-title">${escapeHtml(standardizeGroupName(grp.name))}</span>
                ${pillsHtml ? `<span class="secondary-group-pills">${pillsHtml}</span>` : ""}
              </span>
            </summary>
            <div class="disclosure-body">
              ${modelsLine}
              ${bars}
            </div>
          </details>
        `);
      });

      const convTok = parsed.conversation_tokens;
      if (convTok && (convTok.input || convTok.output)) {
        const tokCards = [
          { label: "Input conv.", value: convTok.input || "—" },
          { label: "Output conv.", value: convTok.output || "—" },
        ];
        if (convTok.thinking) {
          tokCards.push({ label: "Thinking", value: convTok.thinking });
        }
        const colsClass = tokCards.length === 3 ? " cols-3" : "";
        blocks.push(`
          <div class="session-metrics-strip${colsClass}">
            ${tokCards
              .map(
                (c) => `
                  <div class="session-metric">
                    <span class="session-metric-label">${escapeHtml(c.label)}</span>
                    <span class="session-metric-value">${escapeHtml(c.value)}</span>
                  </div>
                `
              )
              .join("")}
          </div>
        `);
      }

      if (parsed.quota_note) {
        blocks.push(`
          <details class="disclosure disclosure-subtle" data-key="agy-quota-note">
            <summary><span>Notas sobre límites</span></summary>
            <div class="disclosure-body">
              <p class="quota-note-text">${escapeHtml(parsed.quota_note)}</p>
            </div>
          </details>
        `);
      }

      setHTML(content, blocks.join(""));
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

  // Créditos mensuales: datos de la barra de ElevenLabs (pura, probada desde Node)
  function describeElevenlabs(parsed, nowDate = new Date()) {
    const count = (n) => String(Math.round(Number(n) || 0)).replace(/\B(?=(\d{3})+$)/g, ".");
    const expired = isElevenlabsExpired(parsed, nowDate.getTime());
    const rem = expired ? null : limitRemaining(parsed);
    const resetMs = Date.parse(parsed?.reset_at || "");
    let resetText = "";
    if (Number.isFinite(resetMs)) {
      const when = formatDate(parsed.reset_at);
      resetText = expired
        ? `Ya se reinició (actualiza) · ${when}`
        : `Se reinicia en ${formatDurationMinutes(minutesUntil(resetMs, nowDate.getTime()))} · ${when}`;
    }
    const level = quotaLevel(rem);
    return {
      title: level === "critical" || level === "low" ? `Créditos del mes · ${FOCUS_TAGS[level]}` : "Créditos del mes",
      remainingPct: rem,
      usedPct: rem === null ? null : 100 - rem,
      resetText,
      elapsedLabel: `${expired ? "Mes anterior: " : ""}${count(parsed?.used)} de ${count(parsed?.limit)} usados`,
    };
  }

  function renderElevenlabs() {
    const snap = state.snapshots.elevenlabs;
    el("panel-elevenlabs").classList.toggle("hidden", !snap);
    if (!snap) return;
    const parsed = snap.parsed;
    renderBadge(el("elevenlabs-status-badge"), state.refreshing.elevenlabs, snap);
    const tier = parsed?.tier ? `Plan ${parsed.tier.charAt(0).toUpperCase()}${parsed.tier.slice(1)}` : "";
    // Tras un fallo se muestran los créditos anteriores: la fecha es la de ese dato
    const when = parsed?.cached_at
      ? `Último dato: ${formatDate(parsed.cached_at)}`
      : formatDate(snap.captured_at);
    setHTML(
      el("elevenlabs-meta"),
      `<span>${escapeHtml([when, tier].filter(Boolean).join(" · "))}</span>`
    );
    showErrorBox(el("elevenlabs-error-box"), snap.error, state.requestError.elevenlabs);
    setHTML(
      el("elevenlabs-content"),
      parsed
        ? renderProgressBar(describeElevenlabs(parsed))
        : `<div class="empty-state">No se pudieron leer los créditos.</div>`
    );
  }

  const USAGE_TABLE_TITLES = {
    skills: "Skills",
    tools: "Herramientas",
    subagents: "Subagentes",
    "mcp servers": "Servidores MCP",
    models: "Modelos",
  };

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
    const contribsWindow = parsed.contributors_window || "";
    const contribsNote = parsed.contributors_note || "";

    const blocks = [];

    if (limits.length) {
      const sortedLimits = sortLimits(limits);

      const bars = sortedLimits
        .map((lim) => {
          const resetInfo = parseResetInfo(lim.reset_text, snap.captured_at);
          const paceInfo = computePaceInfo(lim, resetInfo);
          const rawElapsed = lim.elapsed_text || resetInfo.elapsedText || "";
          const elapsedLabel = rawElapsed ? formatElapsedLabel(rawElapsed) : "";
          return renderProgressBar({
            title: standardizeLimitLabel(lim),
            remainingPct: lim.remaining_pct,
            usedPct: lim.used_pct,
            resetText: resetInfo.text,
            paceInfo,
            elapsedLabel,
            forecast: forecastText("claude", "", lim, resetInfo),
            multiplier: limitMultiplier(lim),
          });
        })
        .join("");

      blocks.push(`
        <div class="quota-group">
          <div class="group-title">Modelos Claude</div>
          ${bars}
        </div>
      `);
    }

    const hasSessionTelemetry = Boolean(
      sess.estimated_cost || sess.duration_api || sess.duration_wall || sess.code_changes
    );
    if (hasSessionTelemetry) {
      const metrics = [
        { label: "Costo sesión", value: sess.estimated_cost || "—" },
        { label: "Duración API", value: sess.duration_api || "—" },
        { label: "Duración total", value: sess.duration_wall || "—" },
        {
          label: "Cambios código",
          value: formatCodeChanges(sess.code_changes),
          title: sess.code_changes ? translateCodeChanges(sess.code_changes) : "",
        },
      ];
      blocks.push(`
        <div class="session-metrics-strip">
          ${metrics
            .map(
              (m) => `
                <div class="session-metric">
                  <span class="session-metric-label">${escapeHtml(m.label)}</span>
                  <span class="session-metric-value" title="${escapeHtml(m.title || m.value)}">${escapeHtml(m.value)}</span>
                </div>
              `
            )
            .join("")}
        </div>
      `);
    }

    const hasModels = Boolean(sess.models && sess.models.length);
    const usageTables = (Array.isArray(parsed.usage_tables) ? parsed.usage_tables : []).filter(
      (t) => t && Array.isArray(t.rows) && t.rows.length
    );
    const hasContribs = Boolean(contribs.length || contribsNote || usageTables.length);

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
        const winHtml = contribsWindow
          ? `<div class="contrib-header">${escapeHtml(translateContribWindow(contribsWindow))}</div>`
          : "";
        if (contribs.length) {
          const items = contribs
            .map(
              (c) =>
                `<li><strong>${escapeHtml(c.pct)}</strong> · ${escapeHtml(c.tip)}</li>`
            )
            .join("");
          contribsHtml = `${winHtml}<ul class="contrib-list">${items}</ul>`;
        } else if (contribsNote) {
          contribsHtml = `${winHtml}<p class="contrib-note">${escapeHtml(contribsNote)}</p>`;
        } else {
          contribsHtml = winHtml;
        }
        contribsHtml += usageTables
          .map(
            (t) => `
              <div class="usage-share">
                <div class="usage-share-title">${escapeHtml(USAGE_TABLE_TITLES[t.title.toLowerCase()] || t.title)} <span>% del uso</span></div>
                ${t.rows
                  .map((r) => {
                    const pct = Math.max(0, Math.min(100, parseFloat(r.pct) || 0));
                    return `
                      <div class="usage-share-row">
                        <code>${escapeHtml(r.name)}</code>
                        <span class="usage-share-track" aria-hidden="true"><span class="usage-share-fill" style="width: ${pct}%"></span></span>
                        <span class="mono">${escapeHtml(r.pct)}</span>
                      </div>`;
                  })
                  .join("")}
              </div>`
          )
          .join("");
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
    setRefreshButtonBusy(
      el("btn-refresh-elevenlabs"), el("spinner-elevenlabs"), isRefreshing("elevenlabs")
    );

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

  const MONTH_ES = {
    Jan: "Ene", Feb: "Feb", Mar: "Mar", Apr: "Abr", May: "May", Jun: "Jun",
    Jul: "Jul", Aug: "Ago", Sep: "Sep", Oct: "Oct", Nov: "Nov", Dec: "Dic",
  };

  // "1 day" -> "1 día", "12 days" -> "12 días", "Dec 2" -> "2 dic" (Stats de Claude Code)
  const MONTH_SHORT_ES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];

  function translateStatValue(text) {
    if (!text) return text;
    return String(text)
      .replace(/\b(\d+)\s+days?\b/gi, (_, n) => `${n} ${n === "1" ? "día" : "días"}`)
      .replace(/^([A-Za-z]{3})\s+(\d{1,2})$/, (m, mon, day) => {
        const idx = MONTH_MAP[mon.toLowerCase()];
        return idx === undefined ? m : `${day} ${MONTH_SHORT_ES[idx]}`;
      });
  }

  function translateContribWindow(text) {
    return String(text || "")
      .replace(/^Last\s+(\d+)\s*h\b/i, "Últimas $1 h")
      .replace(/^Last\s+(\d+)\s*d\b/i, "Últimos $1 días")
      .replace(/shares overlap/i, "los porcentajes se solapan");
  }

  function renderClaudeStats() {
    const section = el("claude-stats-section");
    const badgesEl = el("claude-stats-badges");
    const bodyEl = el("claude-stats-content");
    const rawEl = el("claude-stats-raw");
    if (!section || !badgesEl || !bodyEl || !rawEl) return;

    const stats = state.snapshots.claude?.parsed?.stats || null;
    if (!stats) {
      section.classList.add("hidden");
      setHTML(badgesEl, "");
      setHTML(bodyEl, "");
      setRawOutput(rawEl, "", EMPTY_RAW);
      return;
    }

    section.classList.remove("hidden");

    const badgePills = [];
    if (stats.favorite_model) {
      badgePills.push(
        `<span class="stats-pill stats-pill-accent">Favorito: ${escapeHtml(stats.favorite_model)}</span>`
      );
    }
    if (stats.period) {
      const periodText = stats.period === "All time" ? "Todo el historial" : stats.period;
      badgePills.push(`<span class="stats-pill">${escapeHtml(periodText)}</span>`);
    }
    if (stats.cached) {
      const cachedTitle = stats.cached_at
        ? `Guardado el ${formatDate(stats.cached_at)}`
        : "Últimas estadísticas guardadas";
      badgePills.push(
        `<span class="stats-pill" title="${escapeHtml(cachedTitle)}">Último guardado</span>`
      );
    }
    setHTML(badgesEl, badgePills.join(""));

    const blocks = [];

    // 1. Mapa de calor
    const hm = stats.heatmap;
    if (hm && Array.isArray(hm.rows) && hm.rows.length) {
      const cols = Math.max(1, Number(hm.cols) || hm.rows[0]?.cells?.length || 52);
      const monthsHtml = (hm.months || [])
        .map((m) => {
          const labelEs = MONTH_ES[m.label] || m.label;
          const colPos = Math.min(cols, Math.max(1, Number(m.col || 0) + 1));
          return `<span class="heatmap-month-label" style="grid-column: ${colPos};">${escapeHtml(labelEs)}</span>`;
        })
        .join("");

      const dayLabels = ["", "Lun", "", "Mié", "", "Vie", ""];
      const daysHtml = hm.rows
        .map(
          (_, idx) =>
            `<span class="heatmap-day-label">${escapeHtml(dayLabels[idx] || "")}</span>`
        )
        .join("");

      const levelTitles = ["Sin actividad", "Baja", "Media", "Alta", "Muy alta"];
      const cellsHtml = hm.rows
        .map((row) =>
          (row.cells || [])
            .map((lvl) => {
              if (lvl === null || lvl === undefined) {
                return `<span class="heatmap-cell" data-empty="1" aria-hidden="true"></span>`;
              }
              const clamped = Math.max(0, Math.min(4, Number(lvl)));
              return `<span class="heatmap-cell" data-level="${clamped}" title="${levelTitles[clamped]}"></span>`;
            })
            .join("")
        )
        .join("");

      blocks.push(`
        <div class="heatmap-section">
          <div class="heatmap-scroll">
            <div class="heatmap-layout" style="--hm-cols: ${cols};">
              <div class="heatmap-months">${monthsHtml}</div>
              <div class="heatmap-days" aria-hidden="true">${daysHtml}</div>
              <div class="heatmap-grid" role="img" aria-label="Mapa de calor de actividad anual en Claude Code">${cellsHtml}</div>
            </div>
          </div>
          <div class="heatmap-footer">
            <span class="heatmap-caption">Actividad registrada en las últimas ${cols} semanas</span>
            <div class="heatmap-legend" aria-hidden="true">
              <span>Menos</span>
              <span class="heatmap-cell" data-level="0"></span>
              <span class="heatmap-cell" data-level="1"></span>
              <span class="heatmap-cell" data-level="2"></span>
              <span class="heatmap-cell" data-level="3"></span>
              <span class="heatmap-cell" data-level="4"></span>
              <span>Más</span>
            </div>
          </div>
        </div>
      `);
    }

    // 2. Grid de métricas históricas
    const statCards = [
      {
        label: "Tokens totales",
        value: stats.total_tokens || "—",
        sub: stats.favorite_model ? `Modelo favorito: ${stats.favorite_model}` : "Acumulado global",
      },
      {
        label: "Sesiones",
        value: stats.sessions || "—",
        sub: stats.longest_session ? `Más larga: ${stats.longest_session}` : "Historial local",
      },
      {
        label: "Días activos",
        value: stats.active_days || "—",
        sub: stats.most_active_day ? `Día pico: ${translateStatValue(stats.most_active_day)}` : "Constancia",
      },
      {
        label: "Racha actual",
        value: translateStatValue(stats.current_streak) || "—",
        sub: stats.longest_streak ? `Mejor racha: ${translateStatValue(stats.longest_streak)}` : "Seguimiento diario",
      },
    ];
    blocks.push(`
      <div class="stats-kpis-grid">
        ${statCards
          .map(
            (c) => `
              <div class="stats-metric-card">
                <span class="stats-metric-label">${escapeHtml(c.label)}</span>
                <span class="stats-metric-val">${escapeHtml(c.value)}</span>
                <span class="stats-metric-sub">${escapeHtml(c.sub)}</span>
              </div>
            `
          )
          .join("")}
      </div>
    `);

    // 3. Desglose proporcional de tokens
    const tb = stats.token_breakdown;
    if (tb) {
      const items = [
        { key: "input", label: "Input", raw: tb.input || "0", cls: "seg-input" },
        { key: "output", label: "Output", raw: tb.output || "0", cls: "seg-output" },
        { key: "cache_read", label: "Cache read", raw: tb.cache_read || "0", cls: "seg-cache-read" },
        { key: "cache_write", label: "Cache write", raw: tb.cache_write || "0", cls: "seg-cache-write" },
      ];
      const counts = items.map((it) => parseTokenCount(it.raw) || 0);
      const totalCount = counts.reduce((acc, v) => acc + v, 0);
      const inputPlusCache = counts[0] + counts[2] + counts[3];
      const cacheHitPct =
        inputPlusCache > 0 ? Math.round((counts[2] / inputPlusCache) * 1000) / 10 : null;

      const barHtml =
        totalCount > 0
          ? `<div class="token-mix-bar" aria-hidden="true">${items
              .map((it, idx) => {
                if (counts[idx] <= 0) return "";
                const pct = Math.max(0.5, (counts[idx] / totalCount) * 100);
                return `<span class="token-mix-seg ${it.cls}" style="width: ${pct.toFixed(2)}%" title="${escapeHtml(it.label)}: ${escapeHtml(it.raw)}"></span>`;
              })
              .join("")}</div>`
          : "";

      blocks.push(`
        <div class="token-mix-box">
          <div class="token-mix-head">
            <span class="token-mix-title">Distribución acumulada de tokens</span>
            ${
              cacheHitPct !== null
                ? `<span class="token-cache-ratio">Eficiencia caché: ${cacheHitPct}% lecturas</span>`
                : ""
            }
          </div>
          ${barHtml}
          <div class="token-mix-legend">
            ${items
              .map(
                (it) => `
                  <span class="token-mix-item">
                    <span class="token-dot ${it.cls}" aria-hidden="true"></span>
                    <span>${escapeHtml(it.label)}: <strong>${escapeHtml(it.raw)}</strong></span>
                  </span>
                `
              )
              .join("")}
          </div>
        </div>
      `);
    }

    // 4. Dato curioso
    if (stats.fun_fact) {
      blocks.push(`
        <div class="stats-fun-fact">
          <span aria-hidden="true">✦</span>
          <span>${escapeHtml(stats.fun_fact)}</span>
        </div>
      `);
    }

    setHTML(bodyEl, blocks.join(""));
    setRawOutput(rawEl, sanitizeRawPanel(stats.raw_stats), "Sin salida capturada.");
  }

  // ---- Tira de KPI (resumen superior) ----
  // computeOverviewKpis es pura (testeable con node); renderOverviewStrip pinta.

  // "3.6b" -> "3,6 mil M", "18.8m" -> "18,8 M", "28.5k" -> "28,5 mil"
  function formatTokensEs(text) {
    const n = parseTokenCount(text);
    if (n === null) return text || "—";
    const fmt = (v) => String(Math.round(v * 10) / 10).replace(".", ",");
    if (n >= 1e9) return `${fmt(n / 1e9)} mil M`;
    if (n >= 1e6) return `${fmt(n / 1e6)} M`;
    if (n >= 1e3) return `${fmt(n / 1e3)} mil`;
    return String(Math.round(n));
  }

  function collectLimitEntries(snapshots, { includeSecondary = false } = {}) {
    const out = [];
    const agy = snapshots?.antigravity;
    const claude = snapshots?.claude;
    for (const grp of agy?.parsed?.groups || []) {
      if (!includeSecondary && isSecondaryAgyGroup(grp.name)) continue;
      const groupName = standardizeGroupName(grp.name);
      for (const lim of grp.limits || []) {
        out.push({
          providerKey: "antigravity",
          groupName,
          where: `Antigravity · ${groupName.replace(/^Modelos\s+/i, "")}`,
          lim,
          snap: agy,
        });
      }
    }
    for (const lim of claude?.parsed?.limits || []) {
      out.push({ providerKey: "claude", groupName: "Modelos Claude", where: "Claude Code", lim, snap: claude });
    }
    return out.filter(
      (e) => typeof e.lim.remaining_pct === "number" && Number.isFinite(e.lim.remaining_pct)
    );
  }

  // Marca de dato viejo: captura fallida, o más antigua de lo esperado
  function staleFlag(snap, autoRefreshSeconds, nowDate = new Date()) {
    if (!snap) return null;
    if (snap.ok === false) {
      return { level: "error", text: "captura fallida", title: snap.error || "La última captura falló" };
    }
    const captured = Date.parse(snap.captured_at || "");
    if (!Number.isFinite(captured)) return null;
    const ageMin = Math.floor((nowDate.getTime() - captured) / 60000);
    const auto = Number(autoRefreshSeconds) || 0;
    const thresholdMin = auto > 0 ? Math.max(10, Math.ceil((2 * auto) / 60)) : 60;
    if (ageMin < thresholdMin) return null;
    return {
      level: "stale",
      text: `de hace ${formatDurationMinutes(ageMin)}`,
      title: `Última captura: ${formatDate(snap.captured_at)}`,
    };
  }

  const PACE_LABELS = {
    ahead: { value: "Holgado", tone: "ok" },
    on_track: { value: "En ritmo", tone: "ok" },
    neutral: { value: "Sin consumo aún", tone: "" },
    behind: { value: "Ajustado", tone: "warn" },
  };

  const PENDING = "Pendiente de la próxima captura";

  function computeOverviewKpis(snapshots, config, nowDate = new Date()) {
    const auto = config?.auto_refresh_seconds || 0;
    const entries = collectLimitEntries(snapshots);
    const claudeSnap = snapshots?.claude || null;
    const stats = claudeSnap?.parsed?.stats || null;
    const kpis = [];

    // 1. Cuota de 5 h más baja: cuál es y cuándo se recupera
    const five = entries
      .filter((e) => limitKind(e.lim) === "five_hour")
      .sort((a, b) => a.lim.remaining_pct - b.lim.remaining_pct);
    if (five.length) {
      const e = five[0];
      const info = parseResetInfo(e.lim.reset_text, e.snap.captured_at, nowDate);
      let sub = "";
      if (info.kind === "countdown") {
        sub = `Se reinicia en ${formatDurationMinutes(info.remMinutes)}${info.targetLabel ? ` · ${info.targetLabel}` : ""}`;
      } else if (info.kind === "expired") {
        sub = "Ya se reinició: actualiza para ver el valor nuevo";
      } else if (info.kind === "available") {
        sub = AVAILABLE_TEXT;
      } else {
        sub = info.text || "";
      }
      kpis.push({
        key: "min5h",
        label: "Cuota mínima (5 h)",
        value: formatPct(e.lim.remaining_pct),
        note: e.where,
        tone: toneClass(e.lim.remaining_pct),
        sub,
        flag: staleFlag(e.snap, auto, nowDate),
      });
    } else {
      kpis.push({ key: "min5h", label: "Cuota mínima (5 h)", value: "—", note: "", tone: "", sub: PENDING, flag: null });
    }

    // 2. Ritmo semanal: el límite semanal que va peor respecto al tiempo transcurrido
    const weekly = entries.filter((e) => /^weekly/.test(limitKind(e.lim)));
    const paced = weekly
      .map((e) => {
        const info = parseResetInfo(e.lim.reset_text, e.snap.captured_at, nowDate);
        const pace = computePaceInfo(e.lim, info);
        return pace ? { e, pace, diff: e.lim.remaining_pct - pace.expectedRemainingPct } : null;
      })
      .filter(Boolean)
      .sort((a, b) => a.diff - b.diff);
    if (paced.length) {
      const { e, pace, diff } = paced[0];
      const meta = PACE_LABELS[pace.status] || PACE_LABELS.on_track;
      const pts = Math.round(Math.abs(diff));
      const tone =
        pace.status === "behind" ? (e.lim.remaining_pct < QUOTA_LEVELS.low ? "danger" : "warn") : meta.tone;
      const vsPace =
        pace.status === "neutral"
          ? "la ventana acaba de empezar"
          : `esperado ~${formatPct(pace.expectedRemainingPct)}`;
      kpis.push({
        key: "pace",
        label: "Ritmo semanal",
        value: meta.value,
        note: e.where,
        tone,
        sub: `${formatPct(e.lim.remaining_pct)} disponible · ${vsPace}`,
        title: `Al ritmo justo te quedaría ${formatPct(pace.expectedRemainingPct)} a estas alturas de la semana (${formatPct(pace.elapsedPct)} transcurrido).`,
        flag: staleFlag(e.snap, auto, nowDate),
      });
    } else if (weekly.length) {
      const minWeekly = weekly.reduce((a, b) => (b.lim.remaining_pct < a.lim.remaining_pct ? b : a));
      kpis.push({
        key: "pace",
        label: "Ritmo semanal",
        value: minWeekly.lim.remaining_pct >= 99.95 ? "Sin consumo" : formatPct(minWeekly.lim.remaining_pct),
        note: minWeekly.where,
        tone: toneClass(minWeekly.lim.remaining_pct),
        sub: "Sin datos de la ventana para calcular el ritmo",
        flag: staleFlag(minWeekly.snap, auto, nowDate),
      });
    } else {
      kpis.push({ key: "pace", label: "Ritmo semanal", value: "—", note: "", tone: "", sub: PENDING, flag: null });
    }

    // 3 y 4. Acumulados de la pestaña Stats de Claude Code
    const claudeFlag = staleFlag(claudeSnap, auto, nowDate);
    const statsFlag = stats?.cached
      ? {
          level: "stale",
          text: "último guardado",
          title: stats.cached_at
            ? `Estadísticas guardadas el ${formatDate(stats.cached_at)}`
            : "Últimas estadísticas guardadas",
        }
      : claudeFlag;
    if (stats?.total_tokens) {
      const tb = stats.token_breakdown || null;
      let cacheHit = null;
      if (tb) {
        const inp = parseTokenCount(tb.input) || 0;
        const cr = parseTokenCount(tb.cache_read) || 0;
        const cw = parseTokenCount(tb.cache_write) || 0;
        if (inp + cr + cw > 0) cacheHit = Math.round((cr / (inp + cr + cw)) * 100);
      }
      kpis.push({
        key: "tokens",
        label: "Tokens totales",
        value: formatTokensEs(stats.total_tokens),
        note: "Claude Code",
        tone: "",
        sub: [stats.favorite_model, cacheHit !== null ? `${cacheHit}% lecturas de caché` : null]
          .filter(Boolean)
          .join(" · ") || "Acumulado de todas las sesiones",
        flag: statsFlag,
      });
    } else {
      kpis.push({ key: "tokens", label: "Tokens totales", value: "—", note: "Claude Code", tone: "", sub: PENDING, flag: claudeFlag });
    }

    if (stats?.current_streak) {
      kpis.push({
        key: "streak",
        label: "Racha actual",
        value: translateStatValue(stats.current_streak),
        note: "Claude Code",
        tone: "",
        sub: [
          stats.longest_streak ? `Mejor: ${translateStatValue(stats.longest_streak)}` : null,
          stats.active_days ? `${stats.active_days} días activos` : null,
        ]
          .filter(Boolean)
          .join(" · "),
        flag: statsFlag,
      });
    } else {
      kpis.push({ key: "streak", label: "Racha actual", value: "—", note: "Claude Code", tone: "", sub: PENDING, flag: claudeFlag });
    }

    return kpis;
  }

  function shortOverviewNote(note) {
    const raw = String(note || "").trim();
    if (!raw) return "";
    if (raw === "Claude Code") return "Claude";
    if (raw === "Antigravity · Gemini") return "Gemini";
    if (raw === "Antigravity · Claude y GPT") return "Claude/GPT";
    return raw.replace(/^Antigravity\s*·\s*/i, "");
  }

  function summarizeOverviewBanner(kpis) {
    const shortLabels = {
      min5h: "5h mín",
      pace: "Semanal",
      tokens: "Tokens",
      streak: "Racha",
    };
    const items = [];
    let errorFlag = null;
    let staleOnlyFlag = null;

    for (const k of kpis || []) {
      if (k.flag) {
        if (k.flag.level === "error" && !errorFlag) errorFlag = k.flag;
        else if (k.flag.level === "stale" && !staleOnlyFlag) staleOnlyFlag = k.flag;
      }
      if (!k.value || k.value === "—") continue;
      const keepNote = k.key === "min5h" || k.key === "pace";
      items.push({
        key: k.key,
        shortLabel: shortLabels[k.key] || k.label,
        value: k.value,
        note: keepNote ? shortOverviewNote(k.note) : "",
        tone: k.tone || "",
      });
    }

    return { items, flag: errorFlag || staleOnlyFlag || null };
  }

  function isOverviewSavedOpen() {
    try {
      return localStorage.getItem(OVERVIEW_OPEN_KEY) === "1";
    } catch {
      return false;
    }
  }

  function renderOverviewStrip() {
    const strip = el("overview-strip");
    if (!strip) return;
    if (!state.snapshots.antigravity && !state.snapshots.claude) {
      strip.classList.add("hidden");
      setHTML(strip, "");
      return;
    }
    strip.classList.remove("hidden");

    if (!strip.dataset.boundOverview) {
      strip.dataset.boundOverview = "1";
      strip.addEventListener(
        "toggle",
        (e) => {
          const target = e.target;
          if (target && target.matches && target.matches("details.overview-disclosure")) {
            try {
              localStorage.setItem(OVERVIEW_OPEN_KEY, target.open ? "1" : "0");
            } catch {
              // localStorage bloqueado
            }
          }
        },
        true
      );
    }

    const kpis = computeOverviewKpis(state.snapshots, state.config);
    const banner = summarizeOverviewBanner(kpis);
    const openAttr = isOverviewSavedOpen() ? " open" : "";

    const inlineItemsHtml = banner.items.length
      ? banner.items
          .map(
            (it) => `
              <span class="overview-item">
                <span class="overview-item-label">${escapeHtml(it.shortLabel)}:</span>
                <strong class="overview-item-val${it.tone ? ` tone-${it.tone}` : ""}">${escapeHtml(it.value)}</strong>${
                  it.note ? ` <span class="overview-item-note">(${escapeHtml(it.note)})</span>` : ""
                }
              </span>
            `
          )
          .join('<span class="summary-sep" aria-hidden="true">·</span>')
      : '<span class="overview-item-note">Sin datos suficientes todavía</span>';

    const headerFlagHtml = banner.flag
      ? `<span class="kpi-flag kpi-flag-${banner.flag.level}" title="${escapeHtml(banner.flag.title)}">${escapeHtml(banner.flag.text)}</span>`
      : "";

    const cardsHtml = kpis
      .map((k) => {
        const showCardFlag =
          k.flag &&
          (!banner.flag ||
            k.flag.text !== banner.flag.text ||
            k.flag.level !== banner.flag.level);
        return `
          <div class="kpi-card" data-kpi="${k.key}"${k.title ? ` title="${escapeHtml(k.title)}"` : ""}>
            <div class="kpi-label">
              <span>${escapeHtml(k.label)}</span>
              ${
                showCardFlag
                  ? `<span class="kpi-flag kpi-flag-${k.flag.level}" title="${escapeHtml(k.flag.title)}">${escapeHtml(k.flag.text)}</span>`
                  : ""
              }
            </div>
            <div class="kpi-value">
              <span class="${k.tone ? `tone-${k.tone}` : ""}">${escapeHtml(k.value)}</span>
              ${k.note ? `<span class="kpi-note">${escapeHtml(k.note)}</span>` : ""}
            </div>
            <div class="kpi-sub">${escapeHtml(k.sub)}</div>
          </div>
        `;
      })
      .join("");

    setHTML(
      strip,
      `
        <details class="overview-disclosure" data-key="overview-summary"${openAttr}>
          <summary class="overview-summary">
            <div class="overview-inline">
              <span class="overview-title">Resumen</span>
              ${inlineItemsHtml}
            </div>
            <div class="overview-summary-right">
              ${headerFlagHtml}
            </div>
          </summary>
          <div class="overview-grid">${cardsHtml}</div>
        </details>
      `
    );
  }

  function renderAll() {
    showErrorBox(el("config-warning"), state.configProblem, null);
    updateGlobalControls();
    renderAutoCountdown();
    renderQuotaFocus();
    renderOverviewStrip();
    renderAntigravity();
    renderClaude();
    renderElevenlabs();
    renderClaudeStats();
    syncLumina();
    maybeNotifyCritical();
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
    if (state.refreshing.antigravity || state.refreshing.claude || state.refreshing.elevenlabs) {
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
    state.configProblem = data.config_problem || null;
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
    // En "all", el servidor decide si toca consultar también ElevenLabs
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
      affected.forEach((p) => {
        state.refreshing[p] = false;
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
      document.dispatchEvent(new CustomEvent("dashboard:refreshed", { detail: { provider } }));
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
      state.configProblem = null; // al guardar se reescribe entero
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

  // ---- Preferencias de este navegador (no van a config.json) ----
  function isLuminaVisible() {
    return document.documentElement.dataset.lumina !== "off";
  }

  function setLuminaVisible(visible) {
    if (visible) delete document.documentElement.dataset.lumina;
    else document.documentElement.dataset.lumina = "off";
    writePref(LUMINA_PREF_KEY, visible ? "on" : "off");
    if (!visible && luminaController && typeof luminaController.hideSpeech === "function") {
      luminaController.hideSpeech();
    }
    // Oculta: pausa animaciones y seguimiento del cursor; visible: los reanuda
    if (luminaController && typeof luminaController.syncActivity === "function") {
      luminaController.syncActivity();
    }
  }

  function areLuminaKeysEnabled() {
    return readPref(LUMINA_KEYS_PREF_KEY) !== "off";
  }

  function renderNotifyStatus(message) {
    const node = el("pref-notify-status");
    if (!node) return;
    setText(node, message || "");
    node.classList.toggle("hidden", !message);
  }

  function syncPrefsForm() {
    el("pref-lumina").checked = isLuminaVisible();
    el("pref-lumina-keys").checked = areLuminaKeysEnabled();
    const supported = typeof Notification !== "undefined";
    const notify = el("pref-notify");
    notify.disabled = !supported;
    notify.checked = supported && readPref(NOTIFY_PREF_KEY) === "1" && Notification.permission === "granted";
    if (!supported) renderNotifyStatus("Este navegador no admite notificaciones.");
    else if (Notification.permission === "denied") {
      renderNotifyStatus("Las notificaciones están bloqueadas para este sitio en el navegador.");
    } else renderNotifyStatus("");
  }

  async function onNotifyPrefChange(e) {
    const wanted = e.target.checked;
    if (!wanted) {
      writePref(NOTIFY_PREF_KEY, "0");
      renderNotifyStatus("");
      return;
    }
    let permission = Notification.permission;
    if (permission === "default") {
      try {
        permission = await Notification.requestPermission();
      } catch {
        permission = "denied";
      }
    }
    if (permission !== "granted") {
      e.target.checked = false;
      writePref(NOTIFY_PREF_KEY, "0");
      renderNotifyStatus("Sin permiso del navegador: no se enviarán notificaciones.");
      return;
    }
    writePref(NOTIFY_PREF_KEY, "1");
    // Avisar ya de lo que esté por debajo del umbral, no solo de lo que caiga después
    writePref(NOTIFIED_KEY, "[]");
    renderNotifyStatus("Listo: te avisaremos cuando una cuota baje del 10 %.");
    maybeNotifyCritical();
  }

  function openConfigModal() {
    const cfg = state.config || {};
    syncPrefsForm();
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

  // ---- Lumina: Criatura y Chispa AI interactiva ----
  let luminaController = null;

  function syncLumina() {
    if (luminaController) {
      luminaController.syncState();
    }
  }

  function init() {
    luminaController =
      typeof window !== "undefined" && typeof window.setupLumina === "function"
        ? window.setupLumina({
            state,
            el,
            setText,
            isRefreshing,
            isModalOpen,
            generateLuminaAdvice,
            buildLuminaAdvice,
            computeLuminaStatus,
            formatPct,
            announce,
            getTrendPoints: () => state.trendPoints,
            // Botón de acción de la burbuja ("Actualizar ahora", "Reintentar…")
            onAction: (provider) => {
              const target = provider === "antigravity" || provider === "claude" ? provider : "all";
              if (!isRefreshing(target)) triggerRefresh(target);
            },
          })
        : null;
    document.addEventListener("dashboard:trends-updated", (e) => {
      state.trendPoints = Array.isArray(e.detail?.points) ? e.detail.points : [];
      if (state.snapshots.antigravity || state.snapshots.claude) renderAll();
      else syncLumina();
    });
    applyTheme(getCurrentTheme(), false);

    el("btn-theme-toggle").addEventListener("click", () => {
      const next = getCurrentTheme() === "dark" ? "light" : "dark";
      applyTheme(next, true, true);
    });

    // Imprimir siempre en claro: el tema oscuro gasta tinta y se lee mal en papel
    let themeBeforePrint = null;
    window.addEventListener("beforeprint", () => {
      themeBeforePrint = getCurrentTheme();
      document.documentElement.dataset.theme = "light";
    });
    window.addEventListener("afterprint", () => {
      if (themeBeforePrint) document.documentElement.dataset.theme = themeBeforePrint;
      themeBeforePrint = null;
    });

    // Seguir al sistema mientras el usuario no haya elegido un tema explícito
    const systemDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)");
    if (systemDark && systemDark.addEventListener) {
      systemDark.addEventListener("change", (e) => {
        if (!readSavedTheme()) applyTheme(e.matches ? "dark" : "light", false, true);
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
    bindRefresh("btn-refresh-elevenlabs", () => "elevenlabs");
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
    el("pref-lumina").addEventListener("change", (e) => setLuminaVisible(e.target.checked));
    el("pref-lumina-keys").addEventListener("change", (e) =>
      writePref(LUMINA_KEYS_PREF_KEY, e.target.checked ? "on" : "off")
    );
    el("pref-notify").addEventListener("change", onNotifyPrefChange);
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
    bindCopy(el("claude-copy-stats"), () => rawText("claude-stats-raw"));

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

    // Un solo temporizador por segundo para sincronizar la barra de auto-refresco y
    // actualizar el próximo reinicio (y las listas de límites al cambiar de minuto)
    // sin consultar los CLIs ni causar desajustes entre contadores.
    let prevMinuteTick = Math.floor(Date.now() / 60000);
    const tickSecond = () => {
      renderAutoCountdown();
      const currentMinute = Math.floor(Date.now() / 60000);
      const hasSnapshots = Boolean(state.snapshots.antigravity || state.snapshots.claude);
      if (currentMinute !== prevMinuteTick) {
        prevMinuteTick = currentMinute;
        if (hasSnapshots) renderAll();
      } else if (hasSnapshots) {
        renderQuotaFocus();
      }
    };
    setInterval(tickSecond, 1000);

    // En pestañas en segundo plano el navegador ralentiza los timers: al volver,
    // recalcular de inmediato y disparar si ya venció la próxima actualización.
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState !== "visible") return;
      if (state.nextAutoAt && Date.now() >= state.nextAutoAt && !isRefreshing("all")) {
        clearTimeout(state.autoTimer);
        onAutoTimer();
      }
      prevMinuteTick = Math.floor(Date.now() / 60000);
      if (state.snapshots.antigravity || state.snapshots.claude) {
        renderAll();
      } else {
        renderAutoCountdown();
      }
    });
  }

  if (typeof document !== "undefined") {
    document.addEventListener("DOMContentLoaded", init);
  } else if (typeof globalThis !== "undefined") {
    globalThis.__dashboardFormatters = {
      computeAutoProgress,
      computeNextReset,
      computeQuotaFocus,
      computeDocumentTitle,
      buildFaviconSvg,
      diffCriticalLimits,
      describeElevenlabs,
      formatCodeChanges,
      formatElapsedSeconds,
      renderModelChips,
      formatDate,
      formatClock,
      formatDurationMinutes,
      formatElapsedLabel,
      formatResetText,
      formatTime12h,
      nextResetRefreshTarget,
      parseResetInfo,
      parseTokenCount,
      computePaceInfo,
      computeExhaustion,
      historyKey,
      sanitizeRawPanel,
      getLimitWindowMs,
      limitKind,
      limitMultiplier,
      sortLimits,
      translateStatValue,
      collectLimitEntries,
      collectQuotaPools,
      computeLuminaStatus,
      buildLuminaAdvice,
      quotaLevel,
      QUOTA_LEVELS,
      computeOverviewKpis,
      summarizeOverviewBanner,
      formatTokensEs,
      staleFlag,
      translateContribWindow,
      isSecondaryAgyGroup,
      standardizeGroupName,
      standardizeLimitLabel,
      generateLuminaAdvice,
    };
  }
})();
