// Lumina: Criatura y Chispa AI interactiva
(() => {
  "use strict";

  const MUTE_KEY = "lumina-muted";
  const ACCESSORY_KEY = "lumina-accessory";
  // Misma clave que escribe Configurar → Este navegador (app.js)
  const KEYS_PREF_KEY = "dashboard-lumina-keys";

  const SHORTCUTS_TEXT =
    "Atajos: A cambia accesorio · F me alimenta · C da un consejo · M silencia · ? muestra esta ayuda. Se desactivan en Configurar → Este navegador.";

  function setupLumina(deps) {
    const {
      state,
      el,
      setText,
      isRefreshing,
      isModalOpen,
      generateLuminaAdvice,
      buildLuminaAdvice,
      computeLuminaStatus,
      getTrendPoints,
      onAction,
    } = deps;
    const announce = typeof deps.announce === "function" ? deps.announce : () => {};
    const formatPct =
      typeof deps.formatPct === "function"
        ? deps.formatPct
        : (pct) => `${String(Math.round(pct * 10) / 10).replace(".", ",")}%`;

    const companion = el("lumina-companion");
    const creature = el("lumina-creature");
    // Zona interactiva (role=button): la criatura, separada de los botones
    const trigger = el("lumina-trigger") || companion;
    const vibe = el("lumina-vibe");
    const burstContainer = el("lumina-bursts");
    const speechBubble = el("lumina-speech-bubble");
    const speechText = el("lumina-speech-text");
    const speechAction = el("lumina-speech-action");
    const adviceBtn = el("btn-lumina-advice");
    const muteBtn = el("btn-lumina-mute");
    if (!companion || !creature) return null;

    let isJumping = false;
    let isFlipping = false;
    let clickTimeout = null;
    let lastClickTime = 0;
    let moodTimer = null;
    // Temporizador propio de la reacción al tema: si compartiera moodTimer,
    // cancelaría el ciclo de micro-expresiones y éste no volvería a programarse.
    let themeMoodTimer = null;
    let vibeResetTimer = null;
    let speechTimer = null;
    let hideSpeechTimer = null;
    let hoverAdviceTimer = null;
    let sharedAudioCtx = null;
    let currentAction = null;

    // Visible en Configurar y con la pestaña en primer plano: si no, no se
    // anima, no sigue el cursor ni lanza zzz (ahorra CPU y batería).
    function isActive() {
      if (typeof document === "undefined") return true;
      if (document.documentElement.dataset.lumina === "off") return false;
      return document.visibilityState !== "hidden";
    }

    const friendlyVibes = [
      "¡hola! ✨",
      "¡a tu lado! 💫",
      "¡brillando! ⚡",
      "¡contigo! 🌟",
      "¡todo listo! 💖",
      "¡aquí estoy! ✦",
    ];

    const flipVibes = [
      "¡wuuu! 🌀✨",
      "¡voltereta estelar! 💫",
      "¡giro cósmico! 🌟",
      "¡pirueta 360°! 💖",
    ];

    // Consulta de movimiento reducido
    const prefersReducedMotion =
      typeof window !== "undefined" && window.matchMedia
        ? window.matchMedia("(prefers-reduced-motion: reduce)")
        : { matches: false };

    // Preferencia de silencio persistida
    let isMuted = false;
    try {
      isMuted = localStorage.getItem(MUTE_KEY) === "1";
    } catch {
      isMuted = false;
    }

    function syncMuteButton() {
      if (!muteBtn) return;
      muteBtn.textContent = isMuted ? "🔇" : "🔊";
      muteBtn.setAttribute("aria-pressed", isMuted ? "true" : "false");
      const label = isMuted
        ? "Activar sonido de Lumina (Tecla M)"
        : "Silenciar sonido de Lumina (Tecla M)";
      muteBtn.setAttribute("aria-label", label);
      muteBtn.title = isMuted ? "Activar sonido (Tecla M)" : "Silenciar sonido (Tecla M)";
    }

    function toggleMute() {
      if (isSleeping) {
        wakeUp();
      }
      isMuted = !isMuted;
      try {
        localStorage.setItem(MUTE_KEY, isMuted ? "1" : "0");
      } catch {
        // Ignorar si localStorage no está disponible
      }
      syncMuteButton();
      if (!isMuted) {
        playHarmonicChime([880, 1174.66], "sine", 0.24);
      }
      setVibeTemporary(isMuted ? "sonido silenciado 🔇" : "sonido activado 🔊", 2000);
    }

    syncMuteButton();

    // Burbuja de Diálogo y Consejos Inteligentes
    function cancelHideSpeech() {
      if (hideSpeechTimer) {
        clearTimeout(hideSpeechTimer);
        hideSpeechTimer = null;
      }
    }

    function scheduleHideSpeech(delayMs = 180) {
      cancelHideSpeech();
      hideSpeechTimer = setTimeout(() => {
        hideSpeechTimer = null;
        hideSpeech();
      }, delayMs);
    }

    // opts.action = { provider, label }: botón en la burbuja para resolverlo
    // opts.announce: leerlo también en el lector de pantalla (#sr-status)
    function speak(text, durationMs = 6000, opts = {}) {
      if (!speechBubble || !speechText) return;
      cancelHideSpeech();
      if (speechTimer) {
        clearTimeout(speechTimer);
        speechTimer = null;
      }
      setText(speechText, text);
      currentAction = opts.action && typeof onAction === "function" ? opts.action : null;
      if (speechAction) {
        if (currentAction) {
          setText(speechAction, currentAction.label);
          speechAction.hidden = false;
        } else {
          speechAction.hidden = true;
        }
      }
      if (opts.announce) announce(`Lumina: ${text}`);
      speechBubble.style.setProperty("--lumina-bubble-shift", "0px");
      speechBubble.classList.add("is-visible");
      speechBubble.setAttribute("aria-hidden", "false");

      if (
        typeof window !== "undefined" &&
        typeof speechBubble.getBoundingClientRect === "function"
      ) {
        const margin = 12;
        const rect = speechBubble.getBoundingClientRect();
        let shift = 0;
        if (rect.left < margin) {
          shift = margin - rect.left;
        } else if (rect.right > window.innerWidth - margin) {
          shift = window.innerWidth - margin - rect.right;
        }
        if (shift !== 0) {
          speechBubble.style.setProperty(
            "--lumina-bubble-shift",
            `${Math.round(shift)}px`
          );
        }
      }

      if (durationMs > 0) {
        speechTimer = setTimeout(() => {
          hideSpeech();
        }, durationMs);
      }
    }

    function hideSpeech() {
      cancelHideSpeech();
      if (speechTimer) {
        clearTimeout(speechTimer);
        speechTimer = null;
      }
      if (speechBubble) {
        speechBubble.classList.remove("is-visible");
        speechBubble.setAttribute("aria-hidden", "true");
      }
      if (speechAction) speechAction.hidden = true;
      currentAction = null;
    }

    function getAdvice() {
      const trendPoints =
        typeof getTrendPoints === "function" ? getTrendPoints() : null;
      if (typeof buildLuminaAdvice === "function") {
        return buildLuminaAdvice(state.snapshots, new Date(), trendPoints);
      }
      return { text: generateLuminaAdvice(state.snapshots, new Date(), trendPoints), action: null };
    }

    // explicit: pedido con C o 💡 (suena y se anuncia); el hover no hace ninguna
    function showAdvice(playSound = true, explicit = playSound) {
      if (isSleeping) {
        wakeUp();
      }
      const advice = getAdvice();
      speak(advice.text, advice.action ? 10000 : 7500, {
        action: advice.action,
        announce: explicit,
      });
      if (playSound) {
        playHarmonicChime([987.77, 1318.51], "sine", 0.28);
      }
    }

    function showShortcuts() {
      if (isSleeping) {
        wakeUp();
      }
      speak(SHORTCUTS_TEXT, 8000, { announce: true });
    }

    // Síntesis auditiva sutil y celestial con Web Audio API (único AudioContext reutilizable)
    function playHarmonicChime(notes = [880, 1174.66, 1760], type = "sine", duration = 0.32) {
      if (isMuted) return;
      // Oculta desde Configurar: sigue durmiendo y despertando por dentro, pero en silencio
      if (typeof document !== "undefined" && document.documentElement.dataset.lumina === "off") return;
      try {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) return;
        if (!sharedAudioCtx) {
          sharedAudioCtx = new AudioCtx();
        }
        const ctx = sharedAudioCtx;
        if (ctx.state === "suspended" && typeof ctx.resume === "function") {
          ctx.resume().catch(() => {});
        }
        notes.forEach((freq, idx) => {
          const osc = ctx.createOscillator();
          const gain = ctx.createGain();
          osc.type = type;
          const start = ctx.currentTime + idx * 0.065;
          osc.frequency.setValueAtTime(freq, start);
          gain.gain.setValueAtTime(0.0001, start);
          gain.gain.exponentialRampToValueAtTime(0.028, start + 0.02);
          gain.gain.exponentialRampToValueAtTime(0.0001, start + duration);
          osc.connect(gain);
          gain.connect(ctx.destination);
          osc.start(start);
          osc.stop(start + duration + 0.05);
        });
      } catch {
        // En caso de bloqueo de autoplay o error de audio, silenciar de forma segura
      }
    }

    function playCelestialChime() {
      playHarmonicChime([880, 1174.66, 1760], "sine", 0.34);
    }

    function getDefaultVibeText() {
      const quotaState = companion.dataset.quota;
      if (quotaState === "error") return "revisar captura ⚠️";
      if (quotaState === "critical") return "¡cuota crítica! 🚨";
      if (quotaState === "low") return "cuidando tu cuota 🛡️";
      // Holgada pero gastándose más rápido que su ventana
      if (companion.dataset.pace === "fast") return "ritmo alto 🏃";
      if (quotaState === "healthy") return "energía radiante ⚡";
      return "chispa creativa";
    }

    function setVibeTemporary(text, durationMs = 2400) {
      if (!vibe) return;
      if (vibeResetTimer) clearTimeout(vibeResetTimer);
      setText(vibe, text);
      vibeResetTimer = setTimeout(() => {
        vibeResetTimer = null;
        if (!companion.dataset.state) {
          setText(vibe, getDefaultVibeText());
        }
      }, durationMs);
    }

    // Generador de partículas y polvo estelar cósmico
    function spawnParticles(count = 7, isPrismatic = false) {
      if (!burstContainer || !isActive()) return;
      const symbols = isPrismatic
        ? ["✦", "✧", "⋆", "•", "✨", "💫", "💖", "⭐"]
        : ["✦", "✧", "⋆", "•", "✨"];
      const colors = isPrismatic
        ? ["#38bdf8", "#818cf8", "#c084fc", "#f472b6", "#fbbf24", "#ffffff"]
        : [
            "var(--lumina-sparkle)",
            "var(--lumina-eye)",
            "#ffffff",
            "var(--lumina-body-top)",
          ];

      for (let i = 0; i < count; i++) {
        const star = document.createElement("span");
        star.className = "lumina-burst-star";
        star.textContent = symbols[Math.floor(Math.random() * symbols.length)];
        const baseAngle = isPrismatic
          ? (i / count) * 2 * Math.PI + (Math.random() - 0.5) * 0.4
          : -Math.PI / 2 + (Math.random() - 0.5) * 1.6;
        const dist = (isPrismatic ? 22 : 18) + Math.random() * 26;
        const dx = Math.cos(baseAngle) * dist;
        const dy = Math.sin(baseAngle) * dist;
        const rot = (Math.random() - 0.5) * 180;
        star.style.setProperty("--dx", `${dx.toFixed(1)}px`);
        star.style.setProperty("--dy", `${dy.toFixed(1)}px`);
        star.style.setProperty("--rot", `${rot.toFixed(0)}deg`);
        star.style.color = colors[i % colors.length];
        star.style.fontSize = `${(isPrismatic ? 0.65 : 0.55) + Math.random() * 0.35}rem`;
        burstContainer.appendChild(star);
        setTimeout(() => star.remove(), 950);
      }
    }

    // Partículas temáticas (Sol / Luna)
    function spawnThemeParticles(mode = "dark") {
      if (!burstContainer || prefersReducedMotion.matches) return;
      const symbols =
        mode === "dark"
          ? ["✦", "✧", "⋆", "✨", "🌙", "⭐"]
          : ["✦", "✧", "⋆", "✨", "☀️", "⚡"];
      const colors =
        mode === "dark"
          ? ["#818cf8", "#c084fc", "#a855f7", "#e879f9", "#ffffff"]
          : ["#fbbf24", "#f59e0b", "#fef08a", "#ffffff", "#fde047"];
      const count = 12;
      for (let i = 0; i < count; i++) {
        const star = document.createElement("span");
        star.className = "lumina-burst-star";
        star.textContent = symbols[Math.floor(Math.random() * symbols.length)];
        const baseAngle = (i / count) * 2 * Math.PI + (Math.random() - 0.5) * 0.4;
        const dist = 22 + Math.random() * 26;
        const dx = Math.cos(baseAngle) * dist;
        const dy = Math.sin(baseAngle) * dist;
        const rot = (Math.random() - 0.5) * 180;
        star.style.setProperty("--dx", `${dx.toFixed(1)}px`);
        star.style.setProperty("--dy", `${dy.toFixed(1)}px`);
        star.style.setProperty("--rot", `${rot.toFixed(0)}deg`);
        star.style.color = colors[i % colors.length];
        star.style.fontSize = `${0.65 + Math.random() * 0.35}rem`;
        burstContainer.appendChild(star);
        setTimeout(() => star.remove(), 950);
      }
    }

    // Reacción expresiva al cambio de tema (Sol / Luna)
    function onThemeChanged(newTheme) {
      if (!isActive()) return;
      if (isSleeping) {
        wakeUp();
      }
      if (newTheme === "dark") {
        creature.dataset.mood = "starry";
        companion.classList.add("is-theme-flash-dark");
        setTimeout(() => {
          companion.classList.remove("is-theme-flash-dark");
        }, 1400);

        if (themeMoodTimer) clearTimeout(themeMoodTimer);
        themeMoodTimer = setTimeout(() => {
          themeMoodTimer = null;
          if (creature.dataset.mood === "starry") {
            creature.removeAttribute("data-mood");
          }
        }, 3200);

        spawnThemeParticles("dark");
        speak("¡Modo Noche activado! Las estrellas brillan mejor en la oscuridad 🌙✨", 4200);
        setVibeTemporary("noche estelar 🌙✨", 3200);
        playHarmonicChime([1046.5, 1318.51, 1567.98, 2093], "sine", 0.42);
      } else {
        creature.dataset.mood = "sunny";
        companion.classList.add("is-theme-flash-light");
        setTimeout(() => {
          companion.classList.remove("is-theme-flash-light");
        }, 1400);

        if (themeMoodTimer) clearTimeout(themeMoodTimer);
        themeMoodTimer = setTimeout(() => {
          themeMoodTimer = null;
          if (creature.dataset.mood === "sunny") {
            creature.removeAttribute("data-mood");
          }
        }, 3200);

        spawnThemeParticles("light");
        speak("¡Modo Día! Energía solar y claridad para trabajar ☀️⚡", 4200);
        setVibeTemporary("energía solar ☀️⚡", 3200);
        playHarmonicChime([523.25, 659.25, 783.99, 1046.5], "triangle", 0.38);
      }
    }

    // ---- Modo Sueño por Inactividad (Zzz...) ----
    let sleepTimer = null;
    let zzzInterval = null;
    let isSleeping = false;
    let isEating = false;
    let eyeRaf = null;
    const SLEEP_TIMEOUT_MS =
      (typeof window !== "undefined" && window.LUMINA_SLEEP_TIMEOUT_MS) || 90000;

    function resetSleepTimer() {
      if (sleepTimer) clearTimeout(sleepTimer);
      if (isSleeping) {
        wakeUp();
      }
      sleepTimer = setTimeout(goToSleep, SLEEP_TIMEOUT_MS);
    }

    function spawnZzz() {
      if (!isSleeping || !burstContainer || prefersReducedMotion.matches || !isActive()) return;
      const zzz = document.createElement("span");
      zzz.className = "lumina-zzz";
      const variants = ["z", "zz", "zZ", "zzz"];
      zzz.textContent = variants[Math.floor(Math.random() * variants.length)];
      const dx = (Math.random() - 0.25) * 22;
      const rot = (Math.random() - 0.5) * 28;
      zzz.style.setProperty("--zzz-dx", `${dx.toFixed(1)}px`);
      zzz.style.setProperty("--zzz-rot", `${rot.toFixed(0)}deg`);
      burstContainer.appendChild(zzz);
      setTimeout(() => zzz.remove(), 2450);
    }

    function goToSleep() {
      sleepTimer = null;
      if (!isActive()) return;
      if (
        isSleeping ||
        isJumping ||
        isFlipping ||
        isEating ||
        isRefreshing("any")
      ) {
        sleepTimer = setTimeout(goToSleep, 15000);
        return;
      }
      isSleeping = true;
      if (eyeRaf) {
        cancelAnimationFrame(eyeRaf);
        eyeRaf = null;
      }
      companion.classList.add("is-sleeping");
      creature.classList.add("is-sleeping");
      creature.removeAttribute("data-mood");
      if (vibe) setText(vibe, "durmiendo… zzz");

      if (zzzInterval) clearInterval(zzzInterval);
      zzzInterval = null;
      // Oculta o en segundo plano: duerme sin lanzar zzz (syncActivity los reanuda)
      if (isActive()) {
        spawnZzz();
        zzzInterval = setInterval(spawnZzz, 2400);
      }
    }

    function wakeUp() {
      if (!isSleeping) return;
      isSleeping = false;
      companion.classList.remove("is-sleeping");
      creature.classList.remove("is-sleeping");
      if (zzzInterval) {
        clearInterval(zzzInterval);
        zzzInterval = null;
      }
      const existingZzz = burstContainer
        ? burstContainer.querySelectorAll(".lumina-zzz")
        : [];
      existingZzz.forEach((node) => node.remove());

      creature.classList.add("is-waking");
      creature.dataset.mood = "happy";
      playHarmonicChime([987.77, 1318.51], "sine", 0.28);
      spawnParticles(6, false);

      const wakeVibes = [
        "¡buenos días! ✨",
        "¡despierta y lista! 💫",
        "¡aquí estoy! ✨",
        "¡a tu lado! 🌟",
      ];
      setVibeTemporary(
        wakeVibes[Math.floor(Math.random() * wakeVibes.length)],
        2500
      );

      setTimeout(() => {
        creature.classList.remove("is-waking");
        if (!companion.dataset.state) {
          creature.removeAttribute("data-mood");
        }
      }, 750);
    }

    // ---- Micro-accesorios mágicos / coleccionables ----
    const ACCESSORIES = [
      { id: "none", name: "Al natural", vibe: "¡al natural! ✦" },
      { id: "glasses", name: "Gafas Cyberpunk", vibe: "¡modo cyberpunk! 🕶️" },
      { id: "crown", name: "Corona Estelar", vibe: "¡realeza estelar! 👑" },
      { id: "cap", name: "Birrete Cósmico", vibe: "¡sabiduría cósmica! 🎓" },
      { id: "bow", name: "Lazo Galáctico", vibe: "¡estilo galáctico! 🎀" },
    ];

    const ACCESSORY_SVGS = {
      glasses: `<svg viewBox="0 0 24 10" class="acc-glasses-svg" aria-hidden="true">
        <rect x="1" y="2" width="9" height="6" rx="2" fill="#0f172a" stroke="#38bdf8" stroke-width="1"/>
        <rect x="14" y="2" width="9" height="6" rx="2" fill="#0f172a" stroke="#38bdf8" stroke-width="1"/>
        <path d="M10 4 L14 4" stroke="#38bdf8" stroke-width="1.2"/>
        <path d="M2.5 3.5 L7.5 3.5" stroke="#ec4899" stroke-width="0.8" stroke-linecap="round"/>
        <path d="M15.5 3.5 L20.5 3.5" stroke="#ec4899" stroke-width="0.8" stroke-linecap="round"/>
        <circle cx="3" cy="7" r="0.6" fill="#38bdf8"/>
        <circle cx="16" cy="7" r="0.6" fill="#38bdf8"/>
      </svg>`,
      crown: `<svg viewBox="0 0 24 16" class="acc-crown-svg" aria-hidden="true">
        <defs>
          <linearGradient id="lumina-crown-gold" x1="0%" y1="0%" x2="100%" y2="100%">
            <stop offset="0%" stop-color="#fef08a" />
            <stop offset="50%" stop-color="#fbbf24" />
            <stop offset="100%" stop-color="#f59e0b" />
          </linearGradient>
        </defs>
        <path d="M2 13 L3 5 L8 9 L12 2 L16 9 L21 5 L22 13 Z" fill="url(#lumina-crown-gold)" stroke="#d97706" stroke-width="0.75" stroke-linejoin="round"/>
        <circle cx="12" cy="2" r="1.3" fill="#38bdf8"/>
        <circle cx="3" cy="5" r="1.1" fill="#f43f5e"/>
        <circle cx="21" cy="5" r="1.1" fill="#a855f7"/>
        <circle cx="12" cy="11" r="1.1" fill="#ffffff"/>
      </svg>`,
      cap: `<svg viewBox="0 0 26 16" class="acc-cap-svg" aria-hidden="true">
        <polygon points="13,1 25,6 13,11 1,6" fill="#1e1b4b" stroke="#818cf8" stroke-width="0.8"/>
        <polygon points="5,8 5,12 13,15 21,12 21,8 13,11" fill="#312e81"/>
        <circle cx="13" cy="6" r="1" fill="#fbbf24"/>
        <path d="M13 6 C17 7 19 9 20 12" fill="none" stroke="#fbbf24" stroke-width="0.9" stroke-linecap="round"/>
        <polygon points="19,12 21,12 20.5,14 19.5,14" fill="#f59e0b"/>
      </svg>`,
      bow: `<svg viewBox="0 0 20 14" class="acc-bow-svg" aria-hidden="true">
        <defs>
          <linearGradient id="lumina-bow-grad" x1="0%" y1="0%" x2="100%" y2="100%">
            <stop offset="0%" stop-color="#f472b6" />
            <stop offset="100%" stop-color="#ec4899" />
          </linearGradient>
        </defs>
        <polygon points="10,6 2,1 3,11" fill="url(#lumina-bow-grad)" stroke="#db2777" stroke-width="0.6"/>
        <polygon points="10,6 18,1 17,11" fill="url(#lumina-bow-grad)" stroke="#db2777" stroke-width="0.6"/>
        <circle cx="10" cy="6" r="1.8" fill="#fbcfe8" stroke="#be185d" stroke-width="0.6"/>
        <circle cx="10" cy="6" r="0.7" fill="#ffffff"/>
        <path d="M9 7 L7 13 L9 12" fill="#db2777"/>
        <path d="M11 7 L13 13 L11 12" fill="#db2777"/>
      </svg>`,
    };

    let currentAccessoryId = "none";
    try {
      const saved = localStorage.getItem(ACCESSORY_KEY);
      if (saved && ACCESSORIES.some((a) => a.id === saved)) {
        currentAccessoryId = saved;
      }
    } catch {}

    function renderAccessory(accId) {
      const accContainer = el("lumina-accessory");
      if (!accContainer) return;
      if (accId === "none" || !ACCESSORY_SVGS[accId]) {
        accContainer.innerHTML = "";
        creature.removeAttribute("data-accessory");
      } else {
        accContainer.innerHTML = ACCESSORY_SVGS[accId];
        creature.dataset.accessory = accId;
      }
    }

    function cycleAccessory() {
      if (isSleeping) {
        wakeUp();
      }
      const currentIndex = ACCESSORIES.findIndex(
        (a) => a.id === currentAccessoryId
      );
      const nextIndex = (currentIndex + 1) % ACCESSORIES.length;
      const nextAcc = ACCESSORIES[nextIndex];
      currentAccessoryId = nextAcc.id;

      try {
        localStorage.setItem(ACCESSORY_KEY, currentAccessoryId);
      } catch {}

      renderAccessory(currentAccessoryId);
      playHarmonicChime([1046.5, 1318.51, 1567.98], "sine", 0.32);
      spawnParticles(8, true);
      setVibeTemporary(nextAcc.vibe, 2400);
    }

    // Inicializar accesorio guardado
    renderAccessory(currentAccessoryId);

    // ---- Alimentar a Lumina (Snack de Tokens Mágico) ----
    function feedLumina() {
      if (isEating || isFlipping) return;
      if (isSleeping) {
        wakeUp();
      }
      isEating = true;

      const tokens = ["💎", "✨", "🍬", "⭐"];
      const tokenSymbol = tokens[Math.floor(Math.random() * tokens.length)];
      const flyingToken = document.createElement("span");
      flyingToken.className = "lumina-flying-token";
      flyingToken.textContent = tokenSymbol;

      const feedBtn = el("btn-lumina-feed");
      if (feedBtn && burstContainer) {
        const btnRect = feedBtn.getBoundingClientRect();
        const visor = creature.querySelector(".lumina-visor") || creature;
        const visorRect = visor.getBoundingClientRect();
        const startX =
          btnRect.left + btnRect.width / 2 - (visorRect.left + visorRect.width / 2);
        const startY =
          btnRect.top + btnRect.height / 2 - (visorRect.top + visorRect.height / 2);
        flyingToken.style.setProperty("--token-start-x", `${startX.toFixed(1)}px`);
        flyingToken.style.setProperty("--token-start-y", `${startY.toFixed(1)}px`);
        burstContainer.appendChild(flyingToken);
      } else if (burstContainer) {
        flyingToken.style.setProperty("--token-start-x", "45px");
        flyingToken.style.setProperty("--token-start-y", "-4px");
        burstContainer.appendChild(flyingToken);
      }

      setTimeout(() => {
        flyingToken.remove();
        if (prefersReducedMotion.matches) {
          isEating = false;
          return;
        }

        creature.classList.add("is-munching");
        creature.dataset.mood = "happy";
        playHarmonicChime([523.25, 659.25, 783.99, 1046.5], "sine", 0.35);
        try {
          if (typeof navigator !== "undefined" && navigator.vibrate) {
            navigator.vibrate([25, 30, 40]);
          }
        } catch {}

        spawnParticles(12, true);

        const feedVibes = [
          "¡ñam! snack estelar 💎",
          "¡delicioso snack! 💖✨",
          "¡energía al máximo! ⚡",
          "¡gracias por el snack! 🌟",
          "¡ñam ñam! ¡sabrosísimo! 😋",
        ];
        setVibeTemporary(
          feedVibes[Math.floor(Math.random() * feedVibes.length)],
          2800
        );

        setTimeout(() => {
          creature.classList.remove("is-munching");
          isEating = false;
          if (!companion.dataset.state) {
            creature.removeAttribute("data-mood");
          }
        }, 720);
      }, 420);
    }

    // Interacción 1: Salto amistoso (un solo clic)
    function triggerInteraction() {
      if (isJumping || isFlipping || isEating) return;
      if (isSleeping) {
        wakeUp();
        return;
      }
      isJumping = true;
      creature.classList.add("is-jumping");
      creature.dataset.mood = "happy";
      spawnParticles(7, false);

      const randomVibe =
        friendlyVibes[Math.floor(Math.random() * friendlyVibes.length)];
      setVibeTemporary(randomVibe, 2400);

      setTimeout(() => {
        creature.classList.remove("is-jumping");
        isJumping = false;
        if (!companion.dataset.state && !isFlipping) {
          creature.removeAttribute("data-mood");
        }
      }, 700);
    }

    // Interacción 2: Voltereta 360° cósmica (doble clic / caricia)
    function triggerFlipInteraction() {
      if (isFlipping || isEating) return;
      if (isSleeping) {
        wakeUp();
        return;
      }
      if (clickTimeout) {
        clearTimeout(clickTimeout);
        clickTimeout = null;
      }
      isFlipping = true;
      isJumping = false;
      creature.classList.remove("is-jumping");
      creature.classList.add("is-flipping");
      creature.dataset.mood = "happy";

      playCelestialChime();
      try {
        if (typeof navigator !== "undefined" && navigator.vibrate) {
          navigator.vibrate([25, 35, 45]);
        }
      } catch {}

      spawnParticles(14, true);
      // Segunda estela a mitad de giro
      setTimeout(() => {
        if (isFlipping) spawnParticles(6, true);
      }, 340);

      const randomFlip =
        flipVibes[Math.floor(Math.random() * flipVibes.length)];
      setVibeTemporary(randomFlip, 2800);

      setTimeout(() => {
        creature.classList.remove("is-flipping");
        isFlipping = false;
        if (!companion.dataset.state) {
          creature.removeAttribute("data-mood");
        }
      }, 980);
    }

    // Gestión coordinada de clics (1 clic = salto, 2 = voltereta, 3 = accesorio)
    let clickCount = 0;
    let longPressTimer = null;
    let longPressTriggered = false;
    let pointerDownPos = null;

    // Botones propios y burbuja (con su botón de acción) no cuentan como
    // caricias: tienen su propia acción
    function isOwnControl(target) {
      return Boolean(
        target &&
          typeof target.closest === "function" &&
          (target.closest("button") || target.closest("#lumina-speech-bubble"))
      );
    }

    companion.addEventListener("click", (e) => {
      if (isOwnControl(e.target)) return;
      if (longPressTriggered) {
        longPressTriggered = false;
        return;
      }
      if (isSleeping) {
        wakeUp();
        return;
      }

      clickCount++;
      if (clickTimeout) {
        clearTimeout(clickTimeout);
        clickTimeout = null;
      }

      if (clickCount >= 3) {
        clickCount = 0;
        cycleAccessory();
      } else if (clickCount === 2) {
        clickTimeout = setTimeout(() => {
          if (clickCount === 2) {
            triggerFlipInteraction();
          }
          clickCount = 0;
          clickTimeout = null;
        }, 210);
      } else {
        clickTimeout = setTimeout(() => {
          if (clickCount === 1) {
            triggerInteraction();
          }
          clickCount = 0;
          clickTimeout = null;
        }, 220);
      }
    });

    companion.addEventListener("dblclick", (e) => {
      e.preventDefault();
    });

    // Clic sostenido (Long-press de ~580ms para cambiar accesorios)
    companion.addEventListener("pointerdown", (e) => {
      if (isOwnControl(e.target)) return;
      pointerDownPos = { x: e.clientX, y: e.clientY };
      longPressTriggered = false;
      if (longPressTimer) clearTimeout(longPressTimer);
      longPressTimer = setTimeout(() => {
        longPressTriggered = true;
        if (isSleeping) {
          wakeUp();
        } else {
          cycleAccessory();
        }
      }, 580);
    });

    function cancelLongPress() {
      if (longPressTimer) {
        clearTimeout(longPressTimer);
        longPressTimer = null;
      }
    }

    companion.addEventListener("pointerup", cancelLongPress);
    companion.addEventListener("pointercancel", cancelLongPress);
    companion.addEventListener("pointermove", (e) => {
      if (pointerDownPos && longPressTimer) {
        const dist = Math.hypot(
          e.clientX - pointerDownPos.x,
          e.clientY - pointerDownPos.y
        );
        if (dist > 8) {
          cancelLongPress();
        }
      }
    });

    // Hover sobre la criatura (no sobre 💡/✨/🔊) muestra el consejo (~400ms, sin audio)
    trigger.addEventListener("mouseenter", () => {
      cancelHideSpeech();
      if (hoverAdviceTimer) clearTimeout(hoverAdviceTimer);
      hoverAdviceTimer = setTimeout(() => {
        hoverAdviceTimer = null;
        showAdvice(false, false);
      }, 400);
    });

    trigger.addEventListener("mouseleave", () => {
      // Salir hacia los botones no debe abrir el consejo pendiente
      if (hoverAdviceTimer) {
        clearTimeout(hoverAdviceTimer);
        hoverAdviceTimer = null;
      }
    });

    companion.addEventListener("mouseleave", (e) => {
      if (hoverAdviceTimer) {
        clearTimeout(hoverAdviceTimer);
        hoverAdviceTimer = null;
      }
      if (!e.relatedTarget || !speechBubble || !speechBubble.contains(e.relatedTarget)) {
        scheduleHideSpeech(180);
      }
    });

    if (speechBubble) {
      speechBubble.addEventListener("mouseenter", () => {
        cancelHideSpeech();
      });
      speechBubble.addEventListener("mouseleave", (e) => {
        if (!e.relatedTarget || !companion.contains(e.relatedTarget)) {
          scheduleHideSpeech(180);
        }
      });
    }

    // Acción de la burbuja ("Actualizar ahora", "Reintentar Claude Code"…)
    if (speechAction) {
      speechAction.addEventListener("click", (e) => {
        e.stopPropagation();
        const action = currentAction;
        hideSpeech();
        if (action && typeof onAction === "function") {
          onAction(action.provider);
        }
      });
    }

    // Botón de consejo inteligente
    if (adviceBtn) {
      adviceBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (speechBubble && speechBubble.classList.contains("is-visible")) {
          hideSpeech();
        } else {
          showAdvice(true);
        }
      });
    }

    // Botón de alimentación directa
    const feedBtn = el("btn-lumina-feed");
    if (feedBtn) {
      feedBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        feedLumina();
      });
    }

    // Botón de silencio
    if (muteBtn) {
      muteBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        toggleMute();
      });
    }

    // Accesibilidad por teclado: Enter/Espacio sobre la criatura. Solo cuando
    // el foco está en ella: si se escuchara en el contenedor, Enter en 💡/✨/🔊
    // haría saltar a Lumina y el preventDefault anularía el clic del botón.
    trigger.addEventListener("keydown", (e) => {
      if (e.target !== trigger) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        if (isSleeping) {
          wakeUp();
          return;
        }
        const now = Date.now();
        if (now - lastClickTime < 320) {
          lastClickTime = 0;
          triggerFlipInteraction();
        } else {
          lastClickTime = now;
          triggerInteraction();
        }
      }
    });

    // Atajos globales de teclado (A: Accesorio, F: Alimentar, C: Consejo, M: Silenciar, ?: ayuda)
    function isInputElementFocused() {
      if (typeof document === "undefined") return false;
      const active = document.activeElement;
      if (!active) return false;
      const tag = active.tagName.toLowerCase();
      return (
        tag === "input" ||
        tag === "textarea" ||
        tag === "select" ||
        active.isContentEditable
      );
    }

    function areShortcutsEnabled() {
      try {
        return localStorage.getItem(KEYS_PREF_KEY) !== "off";
      } catch {
        return true;
      }
    }

    if (typeof window !== "undefined") {
      window.addEventListener("keydown", (e) => {
        if (e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
        // Oculta desde Configurar: sus atajos no deben hacer nada a ciegas
        if (document.documentElement.dataset.lumina === "off") return;
        if (!areShortcutsEnabled()) return;
        if (isInputElementFocused()) return;
        if (typeof isModalOpen === "function" && isModalOpen()) return;
        if (e.key === "a" || e.key === "A") {
          e.preventDefault();
          cycleAccessory();
        } else if (e.key === "f" || e.key === "F") {
          e.preventDefault();
          feedLumina();
        } else if (e.key === "c" || e.key === "C") {
          e.preventDefault();
          if (speechBubble && speechBubble.classList.contains("is-visible")) {
            hideSpeech();
          } else {
            showAdvice(true);
          }
        } else if (e.key === "m" || e.key === "M") {
          e.preventDefault();
          toggleMute();
        } else if (e.key === "?") {
          e.preventDefault();
          showShortcuts();
        }
      });
    }

    // Seguimiento de actividad del usuario para el Modo Sueño
    let lastActivityTime = 0;
    function onUserActivity() {
      if (!isActive()) return;
      const now = Date.now();
      if (isSleeping) {
        wakeUp();
        lastActivityTime = now;
        resetSleepTimer();
        return;
      }
      if (now - lastActivityTime > 1000) {
        lastActivityTime = now;
        resetSleepTimer();
      }
    }

    // Posición de Lumina en pantalla, cacheada: leerla en cada movimiento del
    // cursor obliga al navegador a recalcular el layout. Se invalida al
    // desplazar, redimensionar o cambiar de visibilidad.
    let cachedRect = null;
    function invalidateRect() {
      cachedRect = null;
    }

    if (typeof window !== "undefined") {
      window.addEventListener("pointermove", onUserActivity, { passive: true });
      window.addEventListener("mousedown", onUserActivity, { passive: true });
      window.addEventListener("keydown", onUserActivity, { passive: true });
      window.addEventListener("touchstart", onUserActivity, { passive: true });
      window.addEventListener("scroll", onUserActivity, { passive: true });
      window.addEventListener("scroll", invalidateRect, { passive: true });
      window.addEventListener("resize", invalidateRect, { passive: true });
      if (isActive()) resetSleepTimer();
    }

    // Seguimiento ocular suave con el cursor (Mouse-tracking no invasivo)
    let targetEyeX = 0;
    let targetEyeY = 0;
    let currentEyeX = 0;
    let currentEyeY = 0;

    function stepEyeMotion() {
      if (prefersReducedMotion.matches || isSleeping || !isActive()) {
        eyeRaf = null;
        return;
      }
      currentEyeX += (targetEyeX - currentEyeX) * 0.28;
      currentEyeY += (targetEyeY - currentEyeY) * 0.28;

      if (
        Math.abs(targetEyeX - currentEyeX) > 0.02 ||
        Math.abs(targetEyeY - currentEyeY) > 0.02
      ) {
        companion.style.setProperty("--lumina-eye-x", `${currentEyeX.toFixed(2)}px`);
        companion.style.setProperty("--lumina-eye-y", `${currentEyeY.toFixed(2)}px`);
        eyeRaf = requestAnimationFrame(stepEyeMotion);
      } else {
        currentEyeX = targetEyeX;
        currentEyeY = targetEyeY;
        companion.style.setProperty("--lumina-eye-x", `${currentEyeX.toFixed(2)}px`);
        companion.style.setProperty("--lumina-eye-y", `${currentEyeY.toFixed(2)}px`);
        eyeRaf = null;
      }
    }

    function queueEyeMotion(x, y) {
      if (prefersReducedMotion.matches || isSleeping || !isActive()) return;
      targetEyeX = x;
      targetEyeY = y;
      if (!eyeRaf) {
        eyeRaf = requestAnimationFrame(stepEyeMotion);
      }
    }

    function onPointerMove(e) {
      if (prefersReducedMotion.matches || isFlipping || isSleeping || !isActive()) return;
      if (!cachedRect) cachedRect = companion.getBoundingClientRect();
      const rect = cachedRect;
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const dx = e.clientX - cx;
      const dy = e.clientY - cy;
      const dist = Math.hypot(dx, dy);

      if (dist < 2) {
        queueEyeMotion(0, 0);
      } else {
        const angle = Math.atan2(dy, dx);
        const factor = Math.min(1, dist / 280);
        const sx = Math.cos(angle) * 1.9 * factor;
        const sy = Math.sin(angle) * 1.35 * factor;
        queueEyeMotion(sx, sy);
      }
    }

    function onPointerLeave() {
      queueEyeMotion(0, 0);
    }

    if (typeof window !== "undefined") {
      window.addEventListener("pointermove", onPointerMove, { passive: true });
      window.addEventListener("mouseleave", onPointerLeave, { passive: true });
    }

    // Pausa / reanuda lo que corre por su cuenta según isActive(): al ocultarla
    // en Configurar (app.js llama aquí) o al cambiar de pestaña.
    function syncActivity() {
      invalidateRect();
      if (!isActive()) {
        if (sleepTimer) {
          clearTimeout(sleepTimer);
          sleepTimer = null;
        }
        if (moodTimer) {
          clearTimeout(moodTimer);
          moodTimer = null;
        }
        if (zzzInterval) {
          clearInterval(zzzInterval);
          zzzInterval = null;
        }
        if (eyeRaf) {
          cancelAnimationFrame(eyeRaf);
          eyeRaf = null;
        }
        if (hoverAdviceTimer) {
          clearTimeout(hoverAdviceTimer);
          hoverAdviceTimer = null;
        }
      } else {
        if (!moodTimer) {
          scheduleNextMood();
        }
        if (isSleeping && !zzzInterval) {
          spawnZzz();
          zzzInterval = setInterval(spawnZzz, 2400);
        } else if (!isSleeping && !sleepTimer) {
          resetSleepTimer();
        }
      }
    }

    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      document.addEventListener("visibilitychange", syncActivity);
    }

    // Ciclo autónomo de micro-expresiones periódicas (se pausa si está inactiva)
    function scheduleNextMood() {
      if (moodTimer) {
        clearTimeout(moodTimer);
        moodTimer = null;
      }
      if (!isActive()) return;
      const delay = 6000 + Math.random() * 7000;
      moodTimer = setTimeout(() => {
        moodTimer = null;
        if (!isActive()) return;
        if (
          !companion.dataset.state &&
          !isJumping &&
          !isFlipping &&
          !isSleeping &&
          !isEating
        ) {
          const moods = ["curious-left", "curious-right", "wink", "happy"];
          const chosen = moods[Math.floor(Math.random() * moods.length)];
          creature.dataset.mood = chosen;
          const moodDuration = chosen === "wink" ? 1100 : 1800;
          setTimeout(() => {
            if (
              !companion.dataset.state &&
              !isJumping &&
              !isFlipping &&
              !isSleeping &&
              !isEating
            ) {
              creature.removeAttribute("data-mood");
            }
          }, moodDuration);
        }
        scheduleNextMood();
      }, delay);
    }
    if (isActive()) scheduleNextMood();

    // ---- Estado de cuota y avisos proactivos ----
    const BASE_LABEL = "Lumina, consejera de cuota";
    // null = aún sin datos: el primer estado conocido no se anuncia (al abrir
    // el panel no debe hablar sola); solo los cambios posteriores.
    let prevLevel = null;
    let prevExpired = false;

    function statusLabel(status) {
      const pct = status.minRemaining !== null ? formatPct(status.minRemaining) : "";
      switch (status.level) {
        case "error":
          return "error en la última captura";
        case "critical":
          return `cuota crítica, ${pct} disponible en ${status.where}`;
        case "low":
          return `cuota baja, ${pct} disponible en ${status.where}`;
        case "healthy":
          return `cuotas holgadas, mínimo ${pct}`;
        case "steady":
          return `cuotas equilibradas, mínimo ${pct}`;
        default:
          return "";
      }
    }

    // Habla sola cuando algo importante cambia entre dos capturas
    function maybeSpeakProactively(status) {
      const before = prevLevel;
      const level = status.level;
      const changed = before !== null && level !== null && level !== before;
      const justExpired = before !== null && status.expired && !prevExpired;
      if (level !== null) prevLevel = level;
      prevExpired = status.expired;
      // Oculta o en otra pestaña: se registra el estado pero no habla
      if (!isActive()) return;

      if (changed && (level === "critical" || level === "error")) {
        showAdvice(true, true);
        return;
      }
      if (changed && (level === "healthy" || level === "steady") && (before === "critical" || before === "low")) {
        speak(
          `¡Cuota recuperada! Ahora el mínimo es ${formatPct(status.minRemaining)}. ¡A seguir programando! ✨`,
          6000,
          { announce: true }
        );
        playHarmonicChime([523.25, 659.25, 783.99, 1046.5], "sine", 0.35);
        return;
      }
      if (justExpired) {
        speak("Ya se cumplió un reinicio de cuota. Actualiza para ver la cuota nueva.", 10000, {
          announce: true,
          action: { provider: "all", label: "Actualizar ahora" },
        });
      }
    }

    // Sincronización con el estado de refresco del panel y niveles de cuota
    let wasRefreshing = false;
    function syncState() {
      // 1. Estado de refresco
      const busy = isRefreshing("any");
      if (busy) {
        if (isSleeping) {
          wakeUp();
        }
        if (!wasRefreshing) {
          wasRefreshing = true;
          companion.dataset.state = "refreshing";
          creature.dataset.mood = "meditating";
          if (vibe) setText(vibe, "sintonizando…");
        }
      } else if (wasRefreshing) {
        wasRefreshing = false;
        companion.removeAttribute("data-state");
        creature.removeAttribute("data-mood");
        if (vibe) {
          setVibeTemporary("¡sincronizado! ✨", 2200);
        }
      }

      // 2. Estado de error o cuota (mismos datos y umbrales que el resto del panel)
      const status =
        typeof computeLuminaStatus === "function"
          ? computeLuminaStatus(state.snapshots, new Date())
          : { level: null, minRemaining: null, where: null, expired: false, fastPace: null };

      if (status.level && status.level !== "steady") {
        if (companion.dataset.quota !== status.level) companion.dataset.quota = status.level;
      } else {
        companion.removeAttribute("data-quota");
      }
      if (status.fastPace) companion.dataset.pace = "fast";
      else companion.removeAttribute("data-pace");

      const extra = statusLabel(status);
      const label = extra ? `${BASE_LABEL} · ${extra}` : BASE_LABEL;
      if (trigger.getAttribute("aria-label") !== label) trigger.setAttribute("aria-label", label);

      // 3. Avisos proactivos (no durante una captura: se espera su resultado)
      if (!busy) {
        maybeSpeakProactively(status);
      }

      // Si no hay un vibe temporal y no está refrescando ni durmiendo, mantener el texto coherente con el estado
      if (!vibeResetTimer && !busy && !isSleeping && vibe) {
        setText(vibe, getDefaultVibeText());
      }
    }

    return {
      syncState,
      syncActivity,
      triggerInteraction,
      triggerFlipInteraction,
      cycleAccessory,
      feedLumina,
      goToSleep,
      wakeUp,
      showAdvice,
      showShortcuts,
      hideSpeech,
      speak,
      toggleMute,
      onThemeChanged,
    };
  }

  if (typeof window !== "undefined") {
    window.setupLumina = setupLumina;
  } else if (typeof globalThis !== "undefined") {
    globalThis.__dashboardLumina = { setupLumina };
  }
})();
