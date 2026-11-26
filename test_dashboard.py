"""Pruebas unitarias para el emulador VT100, parsers de /usage y API FastAPI."""

from __future__ import annotations

import json
import os
import re
import sys
import time

from fastapi.testclient import TestClient

from app import app
from collectors import (
    CONFIG_PATH,
    capture_cli_usage,
    parse_antigravity_usage,
    parse_claude_usage,
)
from vt100 import TerminalScreen


def test_vt100_cursor_movements_and_ink_partial_redraw() -> None:
    screen = TerminalScreen(cols=80, rows=20)
    # Escribe una línea completa y luego usa cursor-up + cursor-forward para cambiar solo un carácter
    screen.feed("claude-haiku-5-5: 1.2k input\r\n")
    screen.feed("claude-opus-5-5: 4 input\r\n")
    # Subir 2 líneas y mover 7 columnas adelante sin borrar ni sobreescribir
    screen.feed("\x1b[2A\x1b[7CHAIKU")
    rendered = screen.render()
    assert "claude-HAIKU-5-5: 1.2k input" in rendered
    assert "claude-opus-5-5: 4 input" in rendered


def test_vt100_erase_and_alternate_screen() -> None:
    screen = TerminalScreen(cols=40, rows=10)
    screen.feed("Pantalla principal")
    screen.feed("\x1b[?1049h")
    screen.feed("\x1b[2;3HAlterna")
    assert "Alterna" in screen.render()
    assert "Pantalla principal" not in screen.render()

    screen.feed("\x1b[K")
    screen.feed("\x1b[?1049l")
    assert "Pantalla principal" in screen.render()


def test_parse_antigravity_usage() -> None:
    pre_screen = (
        "39.3k in | 6.8k out | 4.2k thinking\n"
        "auto · Orchestrator · Gemini 4 Neon · high\n"
    )
    sample = """
└ Models & Quota
Account: usuario@ejemplo.com
GEMINI MODELS
Models within this group: Gemini 4 Neon, Gemini 4 Carbon, Gemini 4 Argon
Weekly Limit Remaining
[ ████████████████████████████████████████████████ ░░ ] 95.65%
Refreshes in 164h 22m
Five Hour Limit Remaining
[ ███████████████████████████████████████████ ░░░░░░░ ] 85.59%
Refreshes in 1h 22m
CLAUDE AND GPT MODELS
Models within this group: Claude Opus 5.5, Claude Sonnet 5.5, GPT-OSS 120B
Weekly Limit Remaining
[ ████████████████████ ░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░ ] 40.11%
Refreshes in 129h 44m
Five Hour Limit Remaining
[ ██████████████████████████████████████████████████ ] 100.00%
Quota available
↑/↓ Scroll · pgup/pgdown Page · esc Close
"""
    parsed = parse_antigravity_usage(sample, pre_screen)
    assert "account" not in parsed
    assert "active_status" not in parsed
    assert "usuario@ejemplo.com" not in parsed["raw_panel"]
    assert "Account:" not in parsed["raw_panel"]
    assert parsed["conversation_tokens"] == {
        "input": "39.3k",
        "output": "6.8k",
        "thinking": "4.2k",
        "raw": "39.3k in | 6.8k out | 4.2k thinking",
    }
    assert len(parsed["groups"]) == 2
    assert parsed["groups"][0]["name"] == "GEMINI MODELS"
    assert parsed["groups"][0]["models"] == [
        "Gemini 4 Neon",
        "Gemini 4 Carbon",
        "Gemini 4 Argon",
    ]
    assert parsed["groups"][0]["limits"][0]["remaining_pct"] == 95.65
    assert parsed["groups"][0]["limits"][0]["used_pct"] == 4.35
    assert parsed["groups"][0]["limits"][1]["remaining_pct"] == 85.59
    assert parsed["groups"][1]["limits"][1]["reset_text"] == "Quota available"
    assert "↑/↓ Scroll" not in parsed["raw_panel"]


def test_parse_claude_usage() -> None:
    sample = """
Settings   Status   Config   Usage   Stats
Current session
██████▌                                            13% used
Resets 3:50am (America/Guayaquil)
Current week (all models)
██████▌                                            13% used
Resets Nov 26, 6pm (America/Guayaquil)
What's contributing to your usage?
Last 24h · shares overlap
93% Start fresh when you switch tasks · run /clear
59% Compact before you step away · run /compact
Session
Estimated cost:        $0.2547
Total duration (API):  13s
Total duration (wall): 2m 4s
Total code changes:    56 lines added, 0 lines removed
Usage by model:
    claude-haiku-5-5: 1.2k input, 23 output, 0 cache read, 0 cache write ($0.0001)
     claude-opus-5-5: 4 input, 1.3k output, 78.7k cache read, 26.6k cache write ($0.2546)
←/→ to switch · f to fix 1 of 3 · d to show day · w to show week · Esc to close
"""
    parsed = parse_claude_usage(sample)
    assert len(parsed["limits"]) == 2
    assert parsed["limits"][0]["label"] == "Current session"
    assert parsed["limits"][0]["used_pct"] == 13.0
    assert parsed["limits"][0]["remaining_pct"] == 87.0
    assert parsed["limits"][0]["reset_text"] == "Resets 3:50am (America/Guayaquil)"

    assert parsed["session"]["estimated_cost"] == "$0.2547"
    assert parsed["session"]["duration_api"] == "13s"
    assert parsed["session"]["duration_wall"] == "2m 4s"
    assert parsed["session"]["code_changes"] == "56 lines added, 0 lines removed"
    assert len(parsed["session"]["models"]) == 2
    assert parsed["session"]["models"][0]["model"] == "claude-haiku-5-5"
    assert parsed["session"]["models"][1]["cache_read"] == "78.7k"
    assert len(parsed["contributors"]) == 2
    assert parsed["contributors"][0]["pct"] == "93%"


def test_fastapi_endpoints() -> None:
    client = TestClient(app)

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "Uso de Tokens" in r_root.text
    assert "btn-theme-toggle" in r_root.text
    assert "next-reset-bar" in r_root.text

    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    data = r_status.json()
    assert "config" in data
    assert "snapshots" in data
    assert "refreshing" in data

    r_cfg = client.get("/api/config")
    assert r_cfg.status_code == 200
    orig_cfg = r_cfg.json()

    before = CONFIG_PATH.read_text(encoding="utf-8") if CONFIG_PATH.exists() else None
    try:
        r_post = client.post(
            "/api/config",
            json={"auto_refresh_seconds": orig_cfg.get("auto_refresh_seconds", 0)},
        )
        assert r_post.status_code == 200
    finally:
        if before is not None:
            CONFIG_PATH.write_text(before, encoding="utf-8")


# ---------------------------------------------------------------------------
# Regresiones de la auditoría
# ---------------------------------------------------------------------------


def test_vt100_wide_char_overwrite_keeps_neighbours() -> None:
    screen = TerminalScreen(cols=20, rows=5)
    screen.feed("漢字")
    screen.feed("\r")
    screen.feed("ab")  # 'a' pisa la mitad izquierda de 漢, 'b' la derecha
    assert screen.render() == "ab字"


def test_vt100_cursor_up_outside_scroll_region() -> None:
    screen = TerminalScreen(cols=20, rows=10)
    screen.feed("\x1b[5;9r")  # región 5-9; el cursor vuelve a (1,1)
    screen.feed("\x1b[3;1H")  # fila 3, fuera (encima) de la región
    screen.feed("\x1b[1A")
    assert screen.cursor_pos() == (2, 1)  # sube; no salta a la fila 5


def test_vt100_ignores_extra_byte_escapes_and_del() -> None:
    screen = TerminalScreen(cols=20, rows=5)
    screen.feed("\x1b%G\x1b#8ok\x7f")
    assert screen.render() == "ok"


def test_vt100_sequence_split_between_reads() -> None:
    screen = TerminalScreen(cols=20, rows=5)
    screen.feed("hola\x1b[")
    screen.feed("2K\rchau")
    assert screen.render() == "chau"


def test_parse_claude_ignores_history_above_panel() -> None:
    sample = """
> el usuario escribió: llevo 40% used de la semana
Settings   Status   Config   Usage   Stats
Current session
███                                                5% used
Resets 3:50am (America/Guayaquil)
Session
Usage by model:
  claude-opus-5-5[1m]: 4 input, 1.3k output, 78.7k cache read, 26.6k cache write ($0.2546)
←/→ to switch · Esc to close
"""
    parsed = parse_claude_usage(sample)
    assert [lim["used_pct"] for lim in parsed["limits"]] == [5.0]
    assert parsed["session"]["models"][0]["model"] == "claude-opus-5-5[1m]"


def test_config_rejects_option_like_ids_and_bad_workdir() -> None:
    client = TestClient(app)
    before = CONFIG_PATH.read_text(encoding="utf-8") if CONFIG_PATH.exists() else None
    try:
        r = client.post(
            "/api/config", json={"claude_session_id": "--dangerously-skip-permissions"}
        )
        assert r.status_code == 400
        r = client.post("/api/config", json={"workdir": "/no/existe/este/dir"})
        assert r.status_code == 400
        r = client.post("/api/config", json={"auto_refresh_seconds": -5})
        assert r.status_code == 422
        if before is not None:
            assert CONFIG_PATH.read_text(encoding="utf-8") == before
        else:
            assert not CONFIG_PATH.exists()
    finally:
        if before is not None:
            CONFIG_PATH.write_text(before, encoding="utf-8")
        elif CONFIG_PATH.exists():
            CONFIG_PATH.unlink()


def test_config_auto_refresh_is_clamped() -> None:
    client = TestClient(app)
    before = CONFIG_PATH.read_text(encoding="utf-8") if CONFIG_PATH.exists() else None
    try:
        r = client.post("/api/config", json={"auto_refresh_seconds": 5})
        assert r.status_code == 200
        assert r.json()["auto_refresh_seconds"] == 30
    finally:
        if before is not None:
            CONFIG_PATH.write_text(before, encoding="utf-8")
        elif CONFIG_PATH.exists():
            CONFIG_PATH.unlink()


def test_cross_origin_and_foreign_host_are_blocked() -> None:
    client = TestClient(app)
    r = client.post(
        "/api/refresh?provider=claude", headers={"Origin": "https://evil.example"}
    )
    assert r.status_code == 403
    r = client.get("/api/status", headers={"Host": "evil.example:8080"})
    assert r.status_code == 403
    r = client.get("/api/status", headers={"Host": "localhost:8080"})
    assert r.status_code == 200


def test_capture_detects_early_exit_quickly() -> None:
    t0 = time.monotonic()
    cap = capture_cli_usage(
        cmd=[sys.executable, "-c", "print('adios')"],
        workdir=".",
        ready_check=lambda t: False,
        done_check=lambda t, e: False,
        max_ready_wait=8.0,
    )
    assert not cap["ok"]
    assert "terminó" in cap["error"]
    assert time.monotonic() - t0 < 4.0


def test_capture_fake_tui_end_to_end() -> None:
    script = (
        "import sys, time\n"
        "print('READY >', flush=True)\n"
        "line = sys.stdin.readline().strip()\n"
        "print(f'PANEL {line} 42% DONE', flush=True)\n"
        "time.sleep(30)\n"
    )
    cap = capture_cli_usage(
        cmd=[sys.executable, "-c", script],
        workdir=".",
        ready_check=lambda t: "READY" in t,
        done_check=lambda t, e: "DONE" in t,
        settle_seconds=0.3,
    )
    assert cap["ok"], cap["error"]
    assert "PANEL /usage 42% DONE" in cap["screen"]
    assert cap["elapsed_seconds"] < 10


# ---------------------------------------------------------------------------
# Interfaz: tema claro/oscuro y recursos estáticos
# ---------------------------------------------------------------------------


def test_theme_is_applied_before_stylesheet_to_avoid_fouc() -> None:
    html = TestClient(app).get("/").text
    theme_script = html.find("dashboard-theme")
    stylesheet = html.find('href="/static/styles.css')
    assert 0 <= theme_script < stylesheet
    assert "prefers-color-scheme: dark" in html
    # Iconos del botón presentes en el HTML (sin depender de JS para el primer pintado)
    assert "icon-sun" in html and "icon-moon" in html


def test_static_assets_served_and_themes_defined() -> None:
    client = TestClient(app)
    index = client.get("/")
    css = client.get("/static/styles.css")
    js = client.get("/static/app.js")
    assert index.status_code == 200 and css.status_code == 200 and js.status_code == 200
    assert "no-cache" in index.headers.get("cache-control", "")
    assert "no-cache" in css.headers.get("cache-control", "")
    assert '[data-theme="dark"]' in css.text
    assert "color-scheme: dark" in css.text
    # Los textos de la API solo entran al DOM escapados o vía textContent
    assert "function escapeHtml" in js.text
    assert not re.search(r"innerHTML\s*=\s*[^;]*\b(snap|parsed)\.", js.text)
    # No se renderiza cuenta ni estado/modelo actual, y la barra de reinicio incluye Actualizar
    assert "parsed.account" not in js.text
    assert "parsed.active_status" not in js.text
    html = index.text
    # Botón fijo en el HTML (no regenerado), para no perder el foco al refrescar
    assert 'id="btn-refresh-next"' in html
    assert 'bindRefresh("btn-refresh-next"' in js.text
    # Indicador animado de próxima actualización automática (solo barra, sin anillo SVG)
    assert 'id="next-auto-fill"' in html
    assert "auto-ring" not in html and "next-auto-ring" not in html
    assert "@keyframes auto-indeterminate" in css.text
    assert "@keyframes auto-pulse" in css.text


def test_frontend_time_reset_and_limit_order() -> None:
    import os
    import subprocess
    from pathlib import Path

    app_js = Path(__file__).resolve().parent / "static" / "app.js"
    node_script = """
const assert = require("assert");
require(process.argv[1]);
const f = globalThis.__dashboardFormatters;
assert.ok(f, "formatters exported");

// 1. Formato 12h am/pm sin segundos
const morning = f.formatDate("2026-11-24T00:44:17-05:00");
assert.ok(morning.includes("12:44 am"), morning);
assert.ok(!morning.includes(":17"), morning);

const afternoon = f.formatDate("2026-11-24T14:05:59-05:00");
assert.ok(afternoon.includes("2:05 pm"), afternoon);
assert.ok(!afternoon.includes(":59"), afternoon);

// 2. Orden: cuota actual primero, luego semanal
const agySorted = f.sortLimits([
  { label: "Weekly Limit Remaining", display_label: "Límite semanal" },
  { label: "Five Hour Limit Remaining", display_label: "Límite de 5 horas" },
]);
assert.strictEqual(agySorted[0].label, "Five Hour Limit Remaining");
assert.strictEqual(agySorted[1].label, "Weekly Limit Remaining");

const claudeSorted = f.sortLimits([
  { label: "Current week (Sonnet only)", display_label: "Semana actual (Sonnet)" },
  { label: "Current week (all models)", display_label: "Semana actual (todos los modelos)" },
  { label: "Current session", display_label: "Sesión actual (5h)" },
]);
assert.strictEqual(claudeSorted[0].label, "Current session");
assert.strictEqual(claudeSorted[1].label, "Current week (all models)");

// 3. Reinicios relativos (>24h en días y horas, <=24h en horas y minutos)
const base = "2026-11-24T02:50:00-05:00";
const now = new Date(base);
const relLong = f.formatResetText("Refreshes in 164h 3m", base, now);
assert.ok(relLong.startsWith("Se reinicia en 6 días 20h · "), relLong);
const relShort = f.formatResetText("Refreshes in 1h 3m", base, now);
assert.strictEqual(relShort, "Se reinicia en 1h 3m · 3:53 am");
assert.strictEqual(f.formatResetText("Quota available"), "Cuota disponible");

// 4. Estandarización de etiquetas y grupos
assert.strictEqual(f.standardizeLimitLabel({ label: "Five Hour Limit Remaining" }), "Límite de 5 horas");
assert.strictEqual(f.standardizeLimitLabel({ label: "Current session" }), "Límite de 5 horas");
assert.strictEqual(f.standardizeLimitLabel({ label: "Weekly Limit Remaining" }), "Límite semanal");
assert.strictEqual(f.standardizeLimitLabel({ label: "Current week (all models)" }), "Límite semanal");
assert.strictEqual(f.standardizeGroupName("GEMINI MODELS"), "Modelos Gemini");
assert.strictEqual(f.standardizeGroupName("CLAUDE AND GPT MODELS"), "Modelos Claude y GPT");

// 5. Barra de próximo reinicio: elige el menor tiempo restante y calcula avance
const nextReset = f.computeNextReset({
  antigravity: {
    captured_at: base,
    parsed: {
      groups: [
        {
          name: "GEMINI MODELS",
          limits: [
            { label: "Five Hour Limit Remaining", remaining_pct: 80, reset_text: "Refreshes in 1h 0m" },
            { label: "Weekly Limit Remaining", remaining_pct: 95, reset_text: "Refreshes in 164h 3m" },
          ],
        },
        {
          name: "CLAUDE AND GPT MODELS",
          limits: [
            { label: "Five Hour Limit Remaining", remaining_pct: 100, reset_text: "Quota available" },
          ],
        },
      ],
    },
  },
  claude: {
    captured_at: base,
    parsed: {
      limits: [
        { label: "Current session", remaining_pct: 86, reset_text: "Resets 4:20am (America/Guayaquil)" },
      ],
    },
  },
}, now);
assert.strictEqual(nextReset.state, "upcoming");
assert.strictEqual(nextReset.providerKey, "antigravity");
assert.strictEqual(nextReset.groupName, "Modelos Gemini");
assert.strictEqual(nextReset.limitLabel, "Límite de 5 horas");
assert.strictEqual(nextReset.durationText, "1h");
assert.strictEqual(nextReset.progressPct, 80);

// Todos disponibles o todos vencidos
const allAvail = f.computeNextReset({
  antigravity: {
    captured_at: base,
    parsed: { groups: [{ name: "GEMINI MODELS", limits: [{ label: "Five Hour Limit Remaining", reset_text: "Quota available" }] }] },
  },
}, now);
assert.strictEqual(allAvail.state, "available");

const allExpired = f.computeNextReset({
  antigravity: {
    captured_at: base,
    parsed: { groups: [{ name: "GEMINI MODELS", limits: [{ label: "Five Hour Limit Remaining", reset_text: "Refreshes in 1h 0m" }] }] },
  },
}, new Date("2026-11-24T05:00:00-05:00"));
assert.strictEqual(allExpired.state, "expired");

// 4. Reinicios absolutos de Claude sin región
const capClaude = "2026-11-24T02:51:00-05:00";
const nowClaude = new Date(capClaude);
const sameDay = f.formatResetText("Resets 3:50am (America/Guayaquil)", capClaude, nowClaude);
assert.ok(sameDay.includes("59m"), sameDay);
assert.ok(sameDay.includes("3:50 am"), sameDay);
assert.ok(!sameDay.includes("America/Guayaquil"), sameDay);

const weekReset = f.formatResetText("Resets Nov 26, 6pm (America/Guayaquil)", capClaude, nowClaude);
assert.ok(weekReset.includes("2 días 15h"), weekReset);
assert.ok(weekReset.includes("6:00 pm"), weekReset);
assert.ok(!weekReset.includes("America/Guayaquil"), weekReset);
"""
    env = dict(os.environ, TZ="America/Guayaquil")
    res = subprocess.run(
        ["node", "-e", node_script, str(app_js)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout


_NODE_EDGE_CASES = r"""
const assert = require("assert");
require(process.argv[1]);
const f = globalThis.__dashboardFormatters;
const cap = "2026-11-24T02:51:00-05:00";  // martes
const now = new Date(cap);
const remaining = (s) => s.split(" · ")[0];

// La cuenta regresiva no depende de la zona horaria del navegador
assert.strictEqual(remaining(f.formatResetText("Resets 3:50am (America/Guayaquil)", cap, now)), "Se reinicia en 59m");
assert.strictEqual(remaining(f.formatResetText("Resets Nov 26, 6pm (America/Guayaquil)", cap, now)), "Se reinicia en 2 días 15h");

// Región desconocida para Intl: no debe lanzar (antes rompía todo el render)
const bad = f.formatResetText("Resets 3:50am (Hora de Ecuador)", cap, now);
assert.ok(bad.startsWith("Se reinicia en"), bad);
assert.ok(!bad.includes("Hora de Ecuador"), bad);

// Día de la semana y palabra desconocida
assert.strictEqual(remaining(f.formatResetText("Resets Thu 6pm (America/Guayaquil)", cap, now)), "Se reinicia en 2 días 15h");
assert.strictEqual(f.formatResetText("Resets Someday 26, 6pm (America/Guayaquil)", cap, now), "Resets Someday 26, 6pm");

// Cambio de año
const dec = "2026-12-30T10:00:00-05:00";
assert.strictEqual(remaining(f.formatResetText("Resets Jan 2, 6pm (America/Guayaquil)", dec, new Date(dec))), "Se reinicia en 3 días 8h");

// DST en Nueva York (fin: 1-nov-2026; inicio: 8-mar-2026)
const fall = "2026-11-01T00:30:00-04:00";
assert.strictEqual(remaining(f.formatResetText("Resets 3am (America/New_York)", fall, new Date(fall))), "Se reinicia en 3h 30m");
const spring = "2026-03-08T00:30:00-05:00";
assert.strictEqual(remaining(f.formatResetText("Resets 4am (America/New_York)", spring, new Date(spring))), "Se reinicia en 2h 30m");

// Redondeo: quedan 20-30 s -> "1m", nunca "Ya se reinició"
assert.strictEqual(remaining(f.formatResetText("Refreshes in 1h 0m", "2026-11-24T01:00:00-05:00", new Date("2026-11-24T01:59:40-05:00"))), "Se reinicia en 1m");
assert.strictEqual(remaining(f.formatResetText("Resets 3:00am (America/Guayaquil)", cap, new Date("2026-11-24T02:59:40-05:00"))), "Se reinicia en 1m");

// Frontera de 24 h y segundos
assert.strictEqual(remaining(f.formatResetText("Refreshes in 24h 0m", cap, now)), "Se reinicia en 24h");
assert.strictEqual(remaining(f.formatResetText("Refreshes in 24h 1m", cap, now)), "Se reinicia en 1 día");
assert.strictEqual(remaining(f.formatResetText("Resets in 30s", cap, now)), "Se reinicia en 1m");

// Captura vieja (caché): ya pasó el reinicio
assert.ok(f.formatResetText("Resets 3:50am (America/Guayaquil)", cap, new Date("2026-11-26T09:00:00-05:00")).startsWith("Ya se reinició"));
assert.strictEqual(remaining(f.formatResetText("Refreshes in 1h 3m", cap, new Date("2026-11-24T05:00:00-05:00"))), "Ya se reinició (actualiza)");
"""


def test_frontend_reset_edge_cases_across_timezones() -> None:
    import os
    import subprocess
    from pathlib import Path

    app_js = Path(__file__).resolve().parent / "static" / "app.js"
    for tz in ("America/Guayaquil", "Europe/Madrid", "Asia/Tokyo"):
        res = subprocess.run(
            ["node", "-e", _NODE_EDGE_CASES, str(app_js)],
            capture_output=True,
            text=True,
            env=dict(os.environ, TZ=tz),
            check=False,
        )
        assert res.returncode == 0, f"TZ={tz}: {res.stderr or res.stdout}"


_NODE_NEXT_RESET_CASES = r"""
const assert = require("assert");
require(process.argv[1]);
const f = globalThis.__dashboardFormatters;
const base = "2026-11-24T02:50:00-05:00";
const now = new Date(base);
const agy = (limits) => ({ captured_at: base, parsed: { groups: [{ name: "GEMINI MODELS", limits }] } });
const claude = (limits) => ({ captured_at: base, parsed: { limits } });

// Clasificación única y consistente entre proveedores
assert.strictEqual(f.limitKind({ label: "Five Hour Limit Remaining" }), "five_hour");
assert.strictEqual(f.limitKind({ label: "Current session" }), "five_hour");
assert.strictEqual(f.limitKind({ label: "Weekly Limit Remaining" }), "weekly");
assert.strictEqual(f.limitKind({ label: "Current week (all models)" }), "weekly");
assert.strictEqual(f.limitKind({ label: "Current week (Sonnet only)" }), "weekly_model");
assert.strictEqual(f.limitKind({ label: "Extra usage" }), "extra");
assert.strictEqual(f.standardizeLimitLabel({ label: "Current week (Opus)" }), "Límite semanal (Opus)");
assert.strictEqual(f.standardizeLimitLabel({ label: "Extra usage" }), "Uso extra");

// Ventana desconocida (Uso extra): sin progreso inventado
assert.strictEqual(f.getLimitWindowMs({ label: "Extra usage" }), null);
const extra = f.computeNextReset({ claude: claude([{ label: "Extra usage", reset_text: "Resets in 2h 0m" }]) }, now);
assert.strictEqual(extra.state, "upcoming");
assert.strictEqual(extra.progressPct, null);

// Semanal: 164h 3m restantes de 168h -> 237/10080 = 2.35 % -> 2.4
const weekly = f.computeNextReset({ antigravity: agy([{ label: "Weekly Limit Remaining", reset_text: "Refreshes in 164h 3m" }]) }, now);
assert.strictEqual(weekly.progressPct, 2.4);

// Gana el menor tiempo restante entre proveedores (Claude 30 min vs Antigravity 1 h)
const win = f.computeNextReset({
  antigravity: agy([{ label: "Five Hour Limit Remaining", reset_text: "Refreshes in 1h 0m" }]),
  claude: claude([{ label: "Current session", reset_text: "Resets 3:20am (America/Guayaquil)" }]),
}, now);
assert.strictEqual(win.providerKey, "claude");
assert.strictEqual(win.groupName, "Modelos Claude");
assert.strictEqual(win.durationText, "30m");
assert.strictEqual(win.progressPct, 90);

// Un reinicio ya cumplido (captura vieja) tiene prioridad sobre uno futuro
const stale = f.computeNextReset({
  antigravity: agy([{ label: "Weekly Limit Remaining", reset_text: "Refreshes in 164h 3m" }]),
  claude: claude([{ label: "Current session", reset_text: "Resets 3:20am (America/Guayaquil)" }]),
}, new Date("2026-11-24T04:00:00-05:00"));
assert.strictEqual(stale.state, "expired");
assert.strictEqual(stale.providerName, "Claude Code");

// Sin datos o solo textos no interpretables -> none
assert.strictEqual(f.computeNextReset({}, now).state, "none");
assert.strictEqual(f.computeNextReset({ claude: claude([{ label: "Current session", reset_text: "Resets soon" }]) }, now).state, "none");
"""


def test_frontend_next_reset_bar_edge_cases() -> None:
    import os
    import subprocess
    from pathlib import Path

    app_js = Path(__file__).resolve().parent / "static" / "app.js"
    res = subprocess.run(
        ["node", "-e", _NODE_NEXT_RESET_CASES, str(app_js)],
        capture_output=True,
        text=True,
        env=dict(os.environ, TZ="America/Guayaquil"),
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout


def test_private_data_is_stripped_from_cache_and_panels(tmp_path, monkeypatch) -> None:
    import collectors

    cache = tmp_path / "last_snapshot.json"
    monkeypatch.setattr(collectors, "CACHE_PATH", cache)
    # Caché con el formato antiguo (correo y estado activo incluidos)
    old = {
        "antigravity": {
            "ok": True,
            "parsed": {
                "account": "persona@ejemplo.com",
                "active_status": "auto · Orchestrator · Gemini · high",
                "groups": [],
                "raw_panel": "└ Models & Quota\n  Account: persona@ejemplo.com\nGEMINI MODELS",
            },
        },
        "claude": {"ok": True, "parsed": {"raw_panel": "Signed in as otra.persona+x@correo.org"}},
    }
    cache.write_text(json.dumps(old), encoding="utf-8")

    loaded = collectors.load_cache()
    agy = loaded["antigravity"]["parsed"]
    assert "account" not in agy and "active_status" not in agy
    assert agy["raw_panel"] == "└ Models & Quota\nGEMINI MODELS"
    assert loaded["claude"]["parsed"]["raw_panel"] == "Signed in as [correo oculto]"

    collectors.save_cache(old)  # guardar también sanea, aunque reciba datos crudos
    assert "@" not in cache.read_text(encoding="utf-8")


_NODE_NEXT_RESET_BUTTON = r"""
const assert = require("assert");
require(process.argv[1]);
const f = globalThis.__dashboardFormatters;
assert.strictEqual(f.nextResetRefreshTarget({ state: "expired", providerKeys: ["claude"] }), "claude");
assert.strictEqual(f.nextResetRefreshTarget({ state: "expired", providerKeys: ["claude", "antigravity"] }), "all");
assert.strictEqual(f.nextResetRefreshTarget({ state: "upcoming", providerKey: "claude" }), "claude");
assert.strictEqual(f.nextResetRefreshTarget({ state: "upcoming", providerKey: "antigravity" }), "antigravity");
assert.strictEqual(f.formatClock(65), "1:05");
assert.strictEqual(f.formatClock(3729), "1:02:09");
assert.strictEqual(f.computeAutoProgress(null, 60000, 1000), null);
assert.strictEqual(f.computeAutoProgress(1000, 0, 1000), null);
const midAuto = f.computeAutoProgress(100000, 100000, 50000);
assert.deepStrictEqual(midAuto, { remainingMs: 50000, remainingSec: 50, remainingPct: 50, imminent: false });
const immAuto = f.computeAutoProgress(100000, 100000, 91500);
assert.deepStrictEqual(immAuto, { remainingMs: 8500, remainingSec: 9, remainingPct: 8.5, imminent: true });
const doneAuto = f.computeAutoProgress(100000, 100000, 102000);
assert.deepStrictEqual(doneAuto, { remainingMs: 0, remainingSec: 0, remainingPct: 0, imminent: false });
assert.strictEqual(f.nextResetRefreshTarget({ state: "available" }), "all");

const base = "2026-11-24T02:50:00-05:00";
const stale = f.computeNextReset({
  claude: { captured_at: base, parsed: { limits: [{ label: "Current session", reset_text: "Resets 3:20am (America/Guayaquil)" }] } },
  antigravity: { captured_at: base, parsed: { groups: [{ name: "GEMINI MODELS", limits: [{ label: "Weekly Limit Remaining", reset_text: "Refreshes in 164h 3m" }] }] } },
}, new Date("2026-11-24T04:00:00-05:00"));
assert.deepStrictEqual(stale.providerKeys, ["claude"]);

assert.strictEqual(
  f.sanitizeRawPanel("A\n  Account: x@y.com\nB z.w+q@dominio.co"),
  "A\nB [correo oculto]"
);
"""


def test_frontend_next_reset_button_target_and_sanitizer() -> None:
    import os
    import subprocess
    from pathlib import Path

    app_js = Path(__file__).resolve().parent / "static" / "app.js"
    res = subprocess.run(
        ["node", "-e", _NODE_NEXT_RESET_BUTTON, str(app_js)],
        capture_output=True,
        text=True,
        env=dict(os.environ, TZ="America/Guayaquil"),
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout


def test_windows_launchers_and_panel_ctl_exist() -> None:
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parent
    expected = [
        root / "Abrir Panel AI.vbs",
        root / "Detener Panel AI.vbs",
        root / "Instalar Acceso Directo.bat",
        root / "scripts" / "launch.ps1",
        root / "scripts" / "start-bg.vbs",
        root / "scripts" / "panel-ctl.sh",
    ]
    for path in expected:
        assert path.is_file(), f"Falta el lanzador: {path}"

    res = subprocess.run(
        ["bash", "-n", str(root / "scripts" / "panel-ctl.sh")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout

    # Codificación: PowerShell 5.1 necesita BOM para leer acentos; cmd.exe, CRLF
    ps1 = (root / "scripts" / "launch.ps1").read_bytes()
    assert ps1.startswith(b"\xef\xbb\xbf")
    bat = (root / "Instalar Acceso Directo.bat").read_bytes()
    assert b"\r\n" in bat and b"\n" not in bat.replace(b"\r\n", b"")
    # Sin "bash -c" armado como texto (se partía en Start-Process y era inyectable)
    ps1_text = ps1.decode("utf-8-sig")
    assert '"bash", "-c"' not in ps1_text and "-ArgumentList @(" not in ps1_text
    assert '"-e"' in ps1_text


def test_panel_ctl_port_checks() -> None:
    import os
    import socket
    import subprocess
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from pathlib import Path

    ctl = Path(__file__).resolve().parent / "scripts" / "panel-ctl.sh"

    def run(action: str, port: int) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(ctl), action],
            capture_output=True,
            text=True,
            env=dict(os.environ, PORT=str(port)),
            timeout=30,
            check=False,
        )

    assert run("status", 70000).returncode == 2  # puerto inválido

    # Otro servicio en el puerto: start no lo confunde con el panel (código 3)
    class Other(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"otro": true}')

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        port = srv.server_address[1]
        res = run("start", port)
        assert res.returncode == 3, res.stdout + res.stderr
        assert run("stop", port).returncode == 0  # nada que detener: no lo toca
    finally:
        srv.shutdown()

    # Puerto libre: status informa detenido (1)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    assert run("status", free).returncode == 1


def test_load_config_fallback_when_config_json_missing(tmp_path, monkeypatch) -> None:
    import collectors

    # Simular ausencia de config.json y presencia de config.example.json
    non_existent = tmp_path / "does_not_exist_config.json"
    example_cfg = tmp_path / "config.example.json"
    example_cfg.write_text(
        json.dumps({
            "antigravity_conversation_id": "",
            "claude_session_id": "",
            "workdir": str(tmp_path),
            "auto_refresh_seconds": 60,
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(collectors, "CONFIG_PATH", non_existent)
    monkeypatch.setattr(collectors, "EXAMPLE_CONFIG_PATH", example_cfg)

    cfg = collectors.load_config()
    assert cfg["auto_refresh_seconds"] == 60
    assert cfg["antigravity_conversation_id"] == ""
    assert cfg["claude_session_id"] == ""
    assert cfg["workdir"] == str(tmp_path)

    # Simular ausencia total de ambos archivos
    monkeypatch.setattr(collectors, "EXAMPLE_CONFIG_PATH", tmp_path / "none.json")
    fallback_cfg = collectors.load_config()
    assert fallback_cfg["auto_refresh_seconds"] == 0
    assert fallback_cfg["antigravity_conversation_id"] == ""
    assert fallback_cfg["claude_session_id"] == ""
    assert os.path.isdir(fallback_cfg["workdir"])

