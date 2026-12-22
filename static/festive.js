/* Decoración de temporada: guirnalda, partículas, iconos, gorro de Lumina y
   escena del pie (todo aria-hidden). Las fechas las decide seasons.js y los
   colores están en festive.css. */
(() => {
  "use strict";

  const seasons = window.dashboardSeasons;
  const select = document.getElementById("pref-festive");
  if (!seasons || !select) return;

  const GOLD = "#f5b82e";
  const OUTLINE = "rgba(20,35,58,.3)";

  // ---- Piezas reutilizables ----
  const svg = (width, height, body) =>
    `<svg width="${width}" viewBox="0 0 ${width} ${height}">${body}</svg>`;
  const at = (x, y, scale, body, rotate = 0) =>
    `<g transform="translate(${x} ${y}) rotate(${rotate}) scale(${scale})">${body}</g>`;
  // Centradas en (0,0)
  const heart = (fill) =>
    `<path d="M0 9C-14 0-10-10-4-9-1-9 0-6 0-5 0-6 1-9 4-9 10-10 14 0 0 9Z" fill="${fill}"/>`;
  const flower = (fill) =>
    [0, 72, 144, 216, 288]
      .map((r) => `<ellipse cy="-6" rx="4" ry="5.500" transform="rotate(${r})" fill="${fill}"/>`)
      .join("") + `<circle r="3.500" fill="${GOLD}"/>`;
  const flame = (x, y) =>
    `<path class="fest-flame" d="M${x} ${y - 13} C${x + 5} ${y - 6} ${x + 4} ${y} ${x} ${y} C${x - 4} ${y} ${x - 5} ${y - 6} ${x} ${y - 13}Z" fill="#fbbf24" stroke="#f97316" stroke-width="1"/>`;
  const BAT =
    '<path d="M0-3l2-3 1 4C7-6 12-5 15-1 11-1 10 1 9 4 7 2 5 2 4 4 2 3 1 4 0 7-1 4-2 3-4 4-5 2-7 2-9 4-10 1-11-1-15-1-12-5-7-6-3-2l1-4Z" fill="var(--fest-bat)"/>';
  const PUMPKIN = `<path d="M-2-15q0-9 7-10l2 4q-4 1-4 7Z" fill="#3f7d3a"/>
    <ellipse cx="-13" cy="2" rx="14" ry="17" fill="#ea6a12"/><ellipse cx="13" cy="2" rx="14" ry="17" fill="#ea6a12"/><ellipse cy="2" rx="13" ry="18" fill="#f98224"/>
    <path d="M-14-3l5-8 5 8ZM4-3l5-8 5 8ZM-16 5q16 7 32 0-3 11-10 11l-2-4-4 5-4-5-3 4Q-14 15-16 5Z" fill="#3b1503"/>`;
  const BALLOON = (fill) =>
    `<path d="M0 16C-18 6-15-18 0-18S18 6 0 16Z" fill="${fill}"/><path d="M-4 20l4-5 4 5Z" fill="${fill}"/><ellipse cx="-6" cy="-8" rx="2.500" ry="5" fill="#fff" opacity=".6" transform="rotate(20 -6 -8)"/>`;
  const burst = (color, r) =>
    Array.from({ length: 12 }, (_, i) =>
      `<path d="M0 ${-r * 0.35}V${-r}" transform="rotate(${i * 30})" stroke="${color}" stroke-width="2.500" stroke-linecap="round"/>`
    ).join("");
  const dreidel = (color, letter) =>
    `<rect x="-3" y="-44" width="6" height="18" rx="2" fill="var(--fest-metal)"/>
    <path d="M-22-26H22V14L0 36-22 14Z" fill="${color}" stroke="${OUTLINE}"/>
    <text y="7" text-anchor="middle" font-size="30" font-weight="700" font-family="Arial,sans-serif" fill="#fff">${letter}</text>`;
  const MUG = `<path d="M22-8h8q9 0 9 11t-13 11" fill="none" stroke="#e7dccb" stroke-width="5"/>
    <path d="M-26-18H26L21 22H-21Z" fill="#f3e9da" stroke="${OUTLINE}"/><ellipse cy="-18" rx="26" ry="6" fill="#6b1f5c" stroke="#f3e9da" stroke-width="2"/>
    <circle cx="-8" cy="-19" r="2.500" fill="#c81e3a"/><circle cx="6" cy="-17" r="2.500" fill="${GOLD}"/>`;
  const GUAGUA = `<path d="M-18-6C-24 20-16 44 0 44S24 20 18-6Z" fill="#c98138" stroke="#8a5320" stroke-width="1.500"/>
    <circle cy="-20" r="17" fill="#dc9a50" stroke="#8a5320" stroke-width="1.500"/>
    <circle cx="-6" cy="-21" r="2" fill="#3b2008"/><circle cx="6" cy="-21" r="2" fill="#3b2008"/><path d="M-5-13q5 4 10 0" fill="none" stroke="#c81e3a" stroke-width="2" stroke-linecap="round"/>
    <path d="M-20 6q20 9 40 0M-20 22q20 9 39 0" fill="none" stroke="#fff" stroke-width="3"/><path d="M-20 14q20 9 40 0" fill="none" stroke="#a21caf" stroke-width="3"/>`;
  const MASK = `<path d="M0-6C-10-18-38-18-42-10-40 10-26 18-14 14-6 11-4 5 0 5S6 11 14 14C26 18 40 10 42-10 38-18 10-18 0-6Z" fill="#7c3aed" stroke="${GOLD}" stroke-width="2"/>
    <ellipse cx="-20" rx="9" ry="5" fill="var(--bg)"/><ellipse cx="20" rx="9" ry="5" fill="var(--bg)"/>`;
  const ENVELOPE = `<rect x="-40" y="-26" width="80" height="54" rx="4" fill="#fff" stroke="#f0a6bd" stroke-width="2"/>
    <path d="M-40-24L0 8 40-24" fill="none" stroke="#f0a6bd" stroke-width="2"/>${at(0, 7, 1.3, heart("#e11d5b"))}`;

  // ---- Navidad y Janucá ----
  const HOLLY = `<path d="M0 2C-3-5-7-3-8-7-11-4-9-2-11 0-7 0-5 5 0 2Z" fill="#15803d"/>
    <path d="M0 2C3-5 7-3 8-7 11-4 9-2 11 0 7 0 5 5 0 2Z" fill="#16a34a"/>
    <g fill="#dc2f4b"><circle cx="-2.500" cy="4" r="3"/><circle cx="2.500" cy="4" r="3"/><circle cy="7.500" r="3"/></g>`;

  // Janukiá: el shamash (centro, más alto) siempre arde; las demás velas se
  // encienden de derecha a izquierda, una por noche.
  function menorah(lit) {
    const candle = (x, y, color) =>
      `<rect x="${x - 3}" y="${y}" width="6" height="22" rx="1" fill="${color}" stroke="${OUTLINE}" stroke-width=".6"/>
       <rect x="${x - 6}" y="${y + 21}" width="12" height="5" rx="2" fill="var(--fest-metal)"/>`;
    const arms = [20, 40, 60, 80]
      .map((r) => `<path d="M${100 - r} 62 A${r} ${r * 0.75} 0 0 0 ${100 + r} 62"/>`)
      .join("");
    let candles = "";
    let flames = "";
    for (let i = 0; i < seasons.HANUKKAH_NIGHTS; i++) {
      const x = i < 4 ? 180 - i * 20 : 80 - (i - 4) * 20;
      candles += candle(x, 38, i % 2 ? "#ffffff" : "#60a5fa");
      if (i < lit) flames += flame(x, 37);
    }
    return svg(200, 145, `<g fill="none" stroke="var(--fest-metal)" stroke-width="5" stroke-linecap="round">${arms}<path d="M100 46 V136"/></g>
      <path d="M68 143 Q100 120 132 143Z" fill="var(--fest-metal)"/>
      ${candles}${candle(100, 24, "#fde68a")}<g>${flames}${flame(100, 23)}</g>`);
  }

  const TREE = svg(170, 170, `<rect x="66" y="138" width="16" height="26" fill="#7c4a21"/>
    <path d="M74 84 L124 144 H24Z" fill="#14532d"/><path d="M74 52 L114 108 H34Z" fill="#166534"/><path d="M74 22 L102 72 H46Z" fill="#15803d"/>
    <g fill="none" stroke="${GOLD}" stroke-width="2"><path d="M53 60 Q76 72 98 64"/><path d="M42 97 Q76 112 108 99"/><path d="M34 132 Q78 148 116 134"/></g>
    <path d="M74 6 l4 9 10 1 -7.500 6.500 2.300 9.500 -8.800-5 -8.800 5 2.300-9.500 -7.500-6.500 10-1z" fill="#fbbf24"/>
    <g fill="#dc2f4b"><circle cx="66" cy="54" r="4"/><circle cx="92" cy="92" r="4.500"/><circle cx="50" cy="126" r="4.500"/></g>
    <g fill="#60a5fa"><circle cx="84" cy="74" r="4"/><circle cx="58" cy="88" r="4.500"/><circle cx="98" cy="128" r="4.500"/></g>
    <g fill="#fff"><circle cx="75" cy="118" r="4"/><circle cx="76" cy="44" r="3"/></g>
    <rect x="110" y="134" width="34" height="30" rx="2" fill="#c81e3a"/><path d="M127 134v30M110 146h34" stroke="#fff" stroke-width="4"/><path d="M127 134q-13-13-13-3 0 3 13 3 13 0 13-3 0-10-13 3" fill="none" stroke="#fff" stroke-width="3"/>
    <rect x="6" y="142" width="30" height="22" rx="2" fill="#2563eb"/><path d="M21 142v22M6 152h30" stroke="#fbbf24" stroke-width="4"/>`);

  // ---- Partículas: cada función devuelve el contenido de una ----
  const pick = (list) => list[Math.floor(Math.random() * list.length)];
  const particle = (body) => `<svg viewBox="-12 -12 24 24">${body}</svg>`;
  const confetti = (colors) => () =>
    particle(`<rect x="-7" y="-4" width="14" height="8" rx="1" fill="${pick(colors)}"/>`);

  // ---- Colgantes de la guirnalda, con el punto de enganche en (0,0) ----
  const bulb = (color) =>
    `<rect x="-2" y="-1" width="4" height="4" fill="var(--fest-wire)"/><ellipse cy="8" rx="4" ry="6" fill="${color}" stroke="${OUTLINE}" stroke-width=".6"/>`;
  const pennant = (color) => `<path d="M-13-1H13L0 17Z" fill="${color}"/>`;

  const PARTY = ["#ec4899", "#f59e0b", "#06b6d4", "#8b5cf6", "#22c55e"];

  // hat usa un lienzo de 32x22 cuyo borde inferior apoya en la cabeza de Lumina
  const DECOR = {
    navidad: {
      greeting: "¡Feliz Navidad y feliz Janucá!",
      note: (now) => {
        const night = seasons.hanukkahNight(now);
        return night ? `Janucá · noche ${night} de ${seasons.HANUKKAH_NIGHTS}` : "";
      },
      garland: ["#c81e3a", GOLD, "#15803d", "#ffffff", "#2563eb"].map(bulb),
      particle: () => particle('<circle r="8" fill="var(--fest-flake)"/>'),
      icons: [at(0, 2, 0.27, dreidel("#2563eb", "ג")), HOLLY],
      hat: `<path d="M5 17C7 6 15 1 22 4c4 2 5 6 6 10l-4-3 1 6Z" fill="#c81e3a"/>
        <rect x="2" y="15" width="25" height="6" rx="3" fill="#fff" stroke="#c9d6e5" stroke-width=".6"/><circle cx="28" cy="14" r="3.300" fill="#fff" stroke="#c9d6e5" stroke-width=".6"/>`,
      scene: (now) => [
        TREE,
        menorah(seasons.hanukkahNight(now) || seasons.HANUKKAH_NIGHTS),
        // Letras de la diáspora: nun y guímel
        svg(170, 120, `${at(56, 70, 1, dreidel("#2563eb", "נ"), -14)}${at(116, 78, 0.86, dreidel("#1e40af", "ג"), 16)}
          <g fill="${GOLD}" stroke="#b7791f" stroke-width="1.500"><circle cx="20" cy="106" r="9"/><circle cx="84" cy="109" r="9"/><circle cx="150" cy="107" r="9"/></g>`),
      ],
    },
    "ano-nuevo": {
      greeting: (now) => `¡Feliz ${now.getMonth() === 0 ? now.getFullYear() : now.getFullYear() + 1}!`,
      garland: [GOLD, "#ffffff", "#c9ced8", GOLD, "#ffffff"].map(bulb),
      particle: confetti([GOLD, "#fde68a", "#c9ced8", "#b7791f"]),
      icons: [
        burst(GOLD, 11),
        `<path d="M-6-10H6L4 0Q0 5-4 0ZM0 2V9M-4 10H4" fill="${GOLD}" stroke="var(--fest-metal)" stroke-width="1.500" stroke-linecap="round"/>`,
      ],
      hat: `<path d="M8 1H24L23 17H9Z" fill="#334155" stroke="#94a3b8" stroke-width=".8"/><path d="M8.800 11H23.300L23 16H9Z" fill="${GOLD}"/><rect x="2" y="16" width="28" height="4" rx="2" fill="#334155" stroke="#94a3b8" stroke-width=".8"/>`,
      scene: () => [
        // Monigote de Año Viejo
        svg(120, 160, `<path d="M44 100L36 154M76 100L84 154" stroke="#334155" stroke-width="15" stroke-linecap="round"/>
          <path d="M34 78L12 100M86 78L108 100" stroke="#b45309" stroke-width="13" stroke-linecap="round"/>
          <path d="M34 66H86L82 116H38Z" fill="#b45309"/><path d="M60 66V114M36 88H84" stroke="${GOLD}" stroke-width="3" opacity=".7"/>
          <circle cx="60" cy="44" r="21" fill="#f1d3a4" stroke="${OUTLINE}"/><circle cx="52" cy="42" r="2.500" fill="#3b2008"/><circle cx="68" cy="42" r="2.500" fill="#3b2008"/><path d="M50 51q10 8 20 0" fill="none" stroke="#3b2008" stroke-width="2.500" stroke-linecap="round"/>
          <path d="M32 28H88M42 28L46 8H74L78 28Z" fill="#a16207" stroke="#a16207" stroke-width="5" stroke-linecap="round"/>
          <path d="M8 100l-6 9M112 100l6 9" stroke="${GOLD}" stroke-width="3" stroke-linecap="round"/>`),
        // Reloj a medianoche con fuegos artificiales
        svg(200, 160, `<g class="fest-bulb">${at(38, 42, 1, burst("#ec4899", 34))}</g><g class="fest-bulb">${at(164, 38, 1, burst("#38bdf8", 32))}</g>
          <circle cx="100" cy="102" r="50" fill="#fff" stroke="var(--fest-metal)" stroke-width="7"/>
          <g transform="translate(100 102)" stroke="#1f2937" stroke-linecap="round">${[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11].map((h) => `<path d="M0-40V-35" stroke-width="3" transform="rotate(${h * 30})"/>`).join("")}<path d="M0 0V-22" stroke-width="5"/><path d="M0 0L-3-32" stroke-width="3"/></g>
          <circle cx="100" cy="102" r="4" fill="${GOLD}"/>`),
        // Copas de brindis
        svg(150, 130, [[48, 12], [102, -12]].map(([x, r]) =>
          at(x, 60, 1, `<path d="M0 20V60M-15 61H15" stroke="#94a3b8" stroke-width="4" stroke-linecap="round"/><path d="M-15-40H15L12 8Q0 26-12 8Z" fill="#fff" fill-opacity=".35" stroke="#94a3b8" stroke-width="2"/><path d="M-14-22H14L12 7Q0 24-12 7Z" fill="${GOLD}"/><g fill="#fff"><circle cx="-4" cy="-8" r="2"/><circle cx="5" cy="-14" r="2"/><circle cx="2" cy="3" r="1.500"/></g>`, r)).join("")),
      ],
    },
    "san-valentin": {
      greeting: "¡Feliz San Valentín!",
      garland: ["#e11d5b", "#f9a8c4", "#ffffff", "#f472a0", "#be123c"].map((c) => at(0, 9, 0.85, heart(c))),
      particle: () => particle(heart(pick(["#e11d5b", "#f472a0", "#f9a8c4"]))),
      rises: true,
      icons: [at(0, 0, 0.27, ENVELOPE), heart("#e11d5b")],
      hat: `<path d="M4 21Q16 10 28 21" fill="none" stroke="#be123c" stroke-width="2"/><path d="M10 16V9M22 16V9" stroke="#be123c" stroke-width="1.500"/>${at(10, 7, 0.65, heart("#f43f75"))}${at(22, 7, 0.65, heart("#f43f75"))}`,
      scene: () => [
        svg(130, 100, at(65, 58, 1.35, ENVELOPE, -5)),
        svg(200, 140, `${at(78, 72, 6, heart("#e11d5b"), -8)}${at(134, 88, 4.2, heart("#f472a0"), 10)}`),
        svg(130, 140, [[38, 46, -14], [65, 32, 0], [92, 46, 14]].map(([x, y]) => `<path d="M${x} ${y}Q${x} 80 65 118" fill="none" stroke="#15803d" stroke-width="4"/>${at(x, y, 1, `<circle r="16" fill="#be123c"/><path d="M-9 1Q-7-9 2-8 9-6 6 2 1 8-3 3-4-2 1-2" fill="none" stroke="#fda4bd" stroke-width="2.500" stroke-linecap="round"/>`)}`).join("") +
          `<path d="M36 78H94L74 136H56Z" fill="#f9a8c4" stroke="#e11d5b" stroke-width="1.500"/>${at(65, 98, 0.9, heart("#e11d5b"))}`),
      ],
    },
    carnaval: {
      greeting: "¡Feliz Carnaval!",
      garland: PARTY.map(pennant),
      particle: confetti(PARTY),
      icons: [at(0, 0, 0.55, BALLOON("#06b6d4")), at(0, 0, 0.27, MASK)],
      hat: `<path d="M16 0L25 20H7Z" fill="#8b5cf6"/><path d="M12.500 8L20.500 11M9.500 15L23 17" stroke="${GOLD}" stroke-width="2"/><circle cx="16" cy="2" r="2.800" fill="#ec4899"/>`,
      scene: () => [
        // Globos de agua
        svg(150, 110, `${at(38, 66, 1.4, BALLOON("#ec4899"), -12)}${at(78, 56, 1.7, BALLOON("#06b6d4"))}${at(118, 68, 1.35, BALLOON("#f59e0b"), 12)}
          <g fill="#38bdf8"><circle cx="14" cy="98" r="4"/><circle cx="56" cy="102" r="3"/><circle cx="138" cy="102" r="4"/></g>`),
        svg(200, 120, `<g stroke-width="5" stroke-linecap="round" fill="none"><path d="M88 40Q70 24 72 6" stroke="#ec4899"/><path d="M100 38V4" stroke="${GOLD}"/><path d="M112 40Q130 24 128 6" stroke="#06b6d4"/></g>${at(100, 66, 2, MASK)}`),
        // Espuma de carnaval
        svg(140, 130, `<rect x="78" y="42" width="38" height="84" rx="6" fill="#7c3aed"/><rect x="78" y="64" width="38" height="34" fill="#fff"/><path d="M86 72h22M86 81h22M86 90h14" stroke="#ec4899" stroke-width="4" stroke-linecap="round"/><path d="M84 42Q86 32 97 32t13 10Z" fill="#c9ced8"/><rect x="90" y="20" width="14" height="13" rx="2" fill="${GOLD}"/>
          <g fill="#fff" stroke="#bcd0e6"><circle cx="76" cy="24" r="6"/><circle cx="58" cy="24" r="11"/><circle cx="36" cy="16" r="13"/><circle cx="34" cy="38" r="14"/><circle cx="16" cy="28" r="11"/></g>`),
      ],
    },
    halloween: {
      greeting: "¡Feliz Halloween!",
      garland: [at(0, 9, 0.36, PUMPKIN), at(0, 8, 0.8, BAT), at(0, 9, 0.36, PUMPKIN), at(0, 8, 0.8, BAT), at(0, 9, 0.36, PUMPKIN)],
      particle: () => particle(at(0, 0, 0.78, BAT)),
      rises: true,
      icons: [at(0, 0, 0.75, BAT), at(0, 1, 0.4, PUMPKIN)],
      hat: `<path d="M8 18Q14 10 15 1L22 5Q19 6 24 18Z" fill="#3b1d63"/><path d="M9.500 14H22.800L24 18H8Z" fill="#f97316"/><ellipse cx="16" cy="18.500" rx="15" ry="3" fill="#3b1d63"/>`,
      scene: () => [
        svg(150, 110, `${at(54, 66, 1.9, PUMPKIN)}${at(120, 86, 1, PUMPKIN)}`),
        // Casa encantada
        svg(200, 160, `<circle cx="150" cy="44" r="32" fill="#fde68a"/>${at(140, 34, 1, BAT)}${at(168, 54, 0.7, BAT)}
          <path d="M48 158V84L78 54 108 84V158ZM108 158V104H156V158ZM100 106L132 80 164 106ZM88 66V38H100V78Z" fill="#3b1d63"/>
          <g fill="#fbbf24"><rect x="60" y="88" width="13" height="18"/><rect x="84" y="88" width="13" height="18"/><rect x="124" y="114" width="16" height="16"/></g><path d="M68 158V132Q78 118 88 132V158Z" fill="#f97316"/>`),
        // Fantasma
        svg(110, 130, `<path class="fest-ghost" d="M18 116V56Q18 14 55 14T92 56V116L79 104 67 116 55 104 43 116 31 104Z" fill="#f8fafc" stroke="#b9bfd0" stroke-width="1.500"/><ellipse cx="43" cy="52" rx="5" ry="8" fill="#1f1533"/><ellipse cx="67" cy="52" rx="5" ry="8" fill="#1f1533"/><ellipse cx="55" cy="73" rx="6" ry="8" fill="#1f1533"/>`),
      ],
    },
    difuntos: {
      greeting: "Día de los Difuntos",
      note: () => "Con cariño, en su memoria",
      garland: ["#7e22ce", "#ffffff", "#c084fc", "#ffffff", "#7e22ce"].map((c) => at(0, 8, 0.75, flower(c))),
      particle: () => particle(`<ellipse rx="5" ry="9" fill="${pick(["#a855f7", "#d8b4fe", "#e9d5ff"])}"/>`),
      count: 18,
      icons: [at(-2, 0, 0.3, MUG), at(0, -3, 0.26, GUAGUA)],
      hat: at(23, 13, 0.75, flower("#c084fc")),
      scene: () => [
        svg(130, 130, `<g fill="none" stroke="#c4a9b8" stroke-width="3" stroke-linecap="round" opacity=".7"><path d="M44 42q-7-9 0-18t0-16"/><path d="M66 42q-7-9 0-18t0-16"/></g>${at(56, 88, 1.6, MUG)}`),
        svg(200, 140, [[50, 80], [78, 58], [106, 44], [134, 62], [160, 84]].map(([x, y]) => `<rect x="${x - 9}" y="${y}" width="18" height="${136 - y}" rx="3" fill="#f5efe6" stroke="${OUTLINE}"/>`).join("") +
          `<g>${flame(50, 78)}${flame(78, 56)}${flame(106, 42)}${flame(134, 60)}${flame(160, 82)}</g>${at(34, 126, 1.1, flower("#a855f7"))}${at(92, 128, 1.1, flower("#ffffff"))}${at(148, 126, 1.1, flower("#7e22ce"))}`),
        svg(130, 130, `${at(44, 62, 1.25, GUAGUA, -6)}${at(94, 78, 0.95, GUAGUA, 8)}`),
      ],
    },
  };

  // ---- Montaje ----
  function decoration(tag, className, html) {
    const node = document.createElement(tag);
    node.className = `fest ${className}`;
    node.setAttribute("aria-hidden", "true");
    node.innerHTML = html;
    return node;
  }

  function garlandTile(items) {
    const hung = items
      .map((item, i) => {
        const t = (20 + i * 40) / 200;
        return `<g class="fest-bulb">${at(t * 200, 6 + 56 * t * (1 - t), 1, item)}</g>`;
      })
      .join("");
    return `<svg viewBox="0 0 200 38"><path class="fest-wire" d="M0 6 Q100 34 200 6"/>${hung}</svg>`;
  }

  function particles({ particle: draw, count = 30 }) {
    const rand = (min, max) => min + Math.random() * (max - min);
    return Array.from({ length: count }, () => {
      const secs = rand(12, 26);
      return `<span class="fest-flake" style="left:${rand(0, 100).toFixed(1)}%;width:${rand(6, 15).toFixed(1)}px;opacity:${rand(0.4, 0.9).toFixed(2)};--drift:${rand(-50, 50).toFixed(0)}px;--spin:${rand(-50, 50).toFixed(0)}deg;animation-duration:${secs.toFixed(1)}s;animation-delay:-${rand(0, secs).toFixed(1)}s">${draw()}</span>`;
    }).join("");
  }

  function build(season, now) {
    const decor = DECOR[season];
    const greeting = typeof decor.greeting === "function" ? decor.greeting(now) : decor.greeting;
    const note = decor.note ? decor.note(now) : "";
    document.body.prepend(
      decoration("div", `fest-particles${decor.rises ? " fest-rises" : ""}`, particles(decor)),
      decoration("div", "fest-garland", garlandTile(decor.garland).repeat(20))
    );
    document.querySelector(".app-shell").append(
      decoration(
        "div",
        "fest-scene",
        `<p class="fest-greeting">${greeting}${note ? `<small>${note}</small>` : ""}</p>
         <div class="fest-row"><div class="fest-ground"></div>${decor.scene(now).join("")}</div>`
      )
    );
    ["panel-antigravity", "panel-claude"].forEach((panel, i) => {
      document
        .querySelector(`#${panel} .provider-title-row h2`)
        .after(decoration("span", "fest-title-icon", particle(decor.icons[i])));
    });
    document
      .getElementById("lumina-creature")
      .append(decoration("span", "fest-hat", `<svg viewBox="0 0 32 22">${decor.hat}</svg>`));
  }

  // Solo reconstruye si cambió la temporada o la noche de Janucá
  let renderedKey = "";
  let pref = seasons.readPref();

  function render() {
    const now = new Date();
    const season = seasons.resolveSeason(pref, now);
    const key = `${season}:${season === "navidad" ? seasons.hanukkahNight(now) : ""}`;
    const current = seasons.SEASONS.find((s) => s.id === seasons.seasonForDate(now));
    const autoLabel = `Automático (ahora: ${current ? current.name : "sin temporada"})`;
    if (select.options[0].textContent !== autoLabel) select.options[0].textContent = autoLabel;
    if (key === renderedKey) return;
    renderedKey = key;
    document.querySelectorAll(".fest").forEach((node) => node.remove());
    seasons.applySeason(season);
    if (season) build(season, now);
  }

  const calendarOrder = ["ano-nuevo", "san-valentin", "carnaval", "halloween", "difuntos", "navidad"];
  select.append(
    new Option("Automático", "auto"),
    new Option("Sin tema", "off"),
    ...calendarOrder.map((id) => new Option(seasons.SEASONS.find((s) => s.id === id).name, id))
  );
  select.value = pref;
  select.addEventListener("change", () => {
    pref = select.value;
    seasons.writePref(pref);
    render();
  });
  render();

  // El panel puede quedar abierto días: revisar la fecha cada minuto y al volver
  setInterval(render, 60000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") render();
  });
})();
