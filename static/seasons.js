/* Temporada activa del tema decorativo. Se carga en el <head>, antes del CSS,
   para que <html data-festive="…"> sea correcto desde el primer pintado.
   Sin temporada, el atributo no existe y el panel se ve como siempre. */
(() => {
  "use strict";

  const PREF_KEY = "dashboard-festive";
  const HANUKKAH_NIGHTS = 8;
  const DAY_MS = 86400000;

  // Noche de Janucá (1-8) o 0 si no es Janucá. El día hebreo empieza al
  // anochecer: se aproxima a las 18:00 locales sumando 6 h. Se busca el 25 de
  // Kislev hacia atrás porque Kislev puede tener 29 o 30 días.
  function hanukkahNight(date = new Date()) {
    let format;
    try {
      format = new Intl.DateTimeFormat("en-u-ca-hebrew", { day: "numeric", month: "long" });
    } catch {
      return 0;
    }
    const start = date.getTime() + 6 * 3600000;
    for (let i = 0; i < HANUKKAH_NIGHTS; i++) {
      const parts = format.formatToParts(new Date(start - i * DAY_MS));
      const get = (type) => parts.find((p) => p.type === type)?.value;
      if (get("month") === "Kislev" && get("day") === "25") return i + 1;
    }
    return 0;
  }

  // Domingo de Pascua (algoritmo gregoriano anónimo)
  function easterSunday(year) {
    const a = year % 19;
    const b = Math.floor(year / 100);
    const c = year % 100;
    const d = (19 * a + b - Math.floor(b / 4) - Math.floor((b - Math.floor((b + 8) / 25) + 1) / 3) + 15) % 30;
    const e = (32 + 2 * (b % 4) + 2 * Math.floor(c / 4) - d - (c % 4)) % 7;
    const f = d + e - 7 * Math.floor((a + 11 * d + 22 * e) / 451) + 114;
    return new Date(year, Math.floor(f / 31) - 1, (f % 31) + 1);
  }

  // Lunes y martes de Carnaval: 48 y 47 días antes de Pascua
  function isCarnival(date) {
    const easter = easterSunday(date.getFullYear());
    return [48, 47].some((days) => {
      const day = new Date(easter.getFullYear(), easter.getMonth(), easter.getDate() - days);
      return day.toDateString() === date.toDateString();
    });
  }

  // `md` es mes*100 + día. De la más corta a la más larga: si dos coinciden,
  // gana la primera.
  const SEASONS = [
    { id: "carnaval", name: "Carnaval", active: (md, date) => isCarnival(date) },
    { id: "difuntos", name: "Día de los Difuntos", active: (md) => md === 1101 || md === 1102 },
    { id: "ano-nuevo", name: "Año Nuevo", active: (md) => md >= 1230 || md <= 102 },
    { id: "san-valentin", name: "San Valentín", active: (md) => md >= 210 && md <= 214 },
    { id: "halloween", name: "Halloween", active: (md) => md >= 1024 && md <= 1031 },
    {
      id: "navidad",
      name: "Navidad y Janucá",
      // Janucá puede empezar a finales de noviembre
      active: (md, date) => (md >= 1201 && md <= 1229) || hanukkahNight(date) > 0,
    },
  ];

  function seasonForDate(date = new Date()) {
    const md = (date.getMonth() + 1) * 100 + date.getDate();
    return SEASONS.find((s) => s.active(md, date))?.id || null;
  }

  // "auto", "off" o una temporada fija. Lo desconocido (p. ej. el antiguo "on") es "auto".
  function normalizePref(value) {
    return value === "off" || SEASONS.some((s) => s.id === value) ? value : "auto";
  }

  function resolveSeason(pref, date = new Date()) {
    const value = normalizePref(pref);
    if (value === "off") return null;
    return value === "auto" ? seasonForDate(date) : value;
  }

  function readPref() {
    try {
      return normalizePref(localStorage.getItem(PREF_KEY));
    } catch {
      return "auto"; // localStorage bloqueado
    }
  }

  function writePref(value) {
    try {
      localStorage.setItem(PREF_KEY, value);
    } catch {
      // localStorage bloqueado: el cambio dura hasta recargar
    }
  }

  function applySeason(season) {
    if (season) document.documentElement.dataset.festive = season;
    else delete document.documentElement.dataset.festive;
  }

  globalThis.dashboardSeasons = {
    SEASONS,
    HANUKKAH_NIGHTS,
    hanukkahNight,
    seasonForDate,
    resolveSeason,
    readPref,
    writePref,
    applySeason,
  };

  if (typeof document !== "undefined") applySeason(resolveSeason(readPref()));
})();
