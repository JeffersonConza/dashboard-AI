"""Pruebas unitarias para el emulador VT100, parsers de /usage y API FastAPI."""

from __future__ import annotations

import json
import os
import re
import sys
import time

import pytest
from fastapi.testclient import TestClient

import collectors
from app import app
from collectors import (
    capture_cli_usage,
    parse_antigravity_usage,
    parse_claude_stats,
    parse_claude_usage,
    preserve_last_claude_stats,
    sanitize_snapshot,
)
from vt100 import TerminalScreen


@pytest.fixture(autouse=True)
def _isolated_files(tmp_path, monkeypatch) -> None:
    """Ninguna prueba toca config.json ni .cache del usuario."""
    monkeypatch.setattr(collectors, "CONFIG_PATH", tmp_path / "isolated-config.json")
    monkeypatch.setattr(collectors, "CACHE_DIR", tmp_path / "isolated-cache")
    monkeypatch.setattr(collectors, "CACHE_PATH", tmp_path / "isolated-cache" / "last_snapshot.json")
    monkeypatch.setattr(collectors, "HISTORY_PATH", tmp_path / "isolated-cache" / "history.jsonl")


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

    before = collectors.CONFIG_PATH.read_text(encoding="utf-8") if collectors.CONFIG_PATH.exists() else None
    try:
        r_post = client.post(
            "/api/config",
            json={"auto_refresh_seconds": orig_cfg.get("auto_refresh_seconds", 0)},
        )
        assert r_post.status_code == 200
    finally:
        if before is not None:
            collectors.CONFIG_PATH.write_text(before, encoding="utf-8")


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
    before = collectors.CONFIG_PATH.read_text(encoding="utf-8") if collectors.CONFIG_PATH.exists() else None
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
            assert collectors.CONFIG_PATH.read_text(encoding="utf-8") == before
        else:
            assert not collectors.CONFIG_PATH.exists()
    finally:
        if before is not None:
            collectors.CONFIG_PATH.write_text(before, encoding="utf-8")
        elif collectors.CONFIG_PATH.exists():
            collectors.CONFIG_PATH.unlink()


def test_config_auto_refresh_is_clamped() -> None:
    client = TestClient(app)
    before = collectors.CONFIG_PATH.read_text(encoding="utf-8") if collectors.CONFIG_PATH.exists() else None
    try:
        r = client.post("/api/config", json={"auto_refresh_seconds": 5})
        assert r.status_code == 200
        assert r.json()["auto_refresh_seconds"] == 30
    finally:
        if before is not None:
            collectors.CONFIG_PATH.write_text(before, encoding="utf-8")
        elif collectors.CONFIG_PATH.exists():
            collectors.CONFIG_PATH.unlink()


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
    # Nuevos contenedores v2.0
    assert 'id="claude-stats-section"' in html
    assert 'id="claude-copy-stats"' in html
    assert 'bindCopy(el("claude-copy-stats")' in js.text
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
assert.strictEqual(f.formatResetText("Quota available"), "Sin reinicio pendiente");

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
assert.strictEqual(nextReset.progressPct, 20);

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

// Semanal: 164h 3m restantes de 168h -> 9843/10080 = 97.64 % -> 97.6
const weekly = f.computeNextReset({ antigravity: agy([{ label: "Weekly Limit Remaining", reset_text: "Refreshes in 164h 3m" }]) }, now);
assert.strictEqual(weekly.progressPct, 97.6);

// Gana el menor tiempo restante entre proveedores (Claude 30 min vs Antigravity 1 h)
const win = f.computeNextReset({
  antigravity: agy([{ label: "Five Hour Limit Remaining", reset_text: "Refreshes in 1h 0m" }]),
  claude: claude([{ label: "Current session", reset_text: "Resets 3:20am (America/Guayaquil)" }]),
}, now);
assert.strictEqual(win.providerKey, "claude");
assert.strictEqual(win.groupName, "Modelos Claude");
assert.strictEqual(win.durationText, "30m");
assert.strictEqual(win.progressPct, 10);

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


def test_lumina_interactive_features() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parent
    index_html = (root / "static" / "index.html").read_text(encoding="utf-8")
    styles_css = (root / "static" / "styles.css").read_text(encoding="utf-8")
    app_js = (root / "static" / "app.js").read_text(encoding="utf-8")
    lumina_js = (root / "static" / "lumina.js").read_text(encoding="utf-8")

    # 1. Versionado y estructura en HTML
    assert "/static/styles.css?v=19" in index_html
    assert "/static/lumina.js?v=17" in index_html
    assert "/static/app.js?v=19" in index_html
    assert 'id="lumina-companion"' in index_html
    assert 'id="lumina-creature"' in index_html
    assert 'id="lumina-accessory"' in index_html
    assert 'id="btn-lumina-feed"' in index_html
    assert 'id="btn-lumina-advice"' in index_html
    assert 'id="btn-lumina-mute"' in index_html
    assert 'id="lumina-speech-bubble"' in index_html
    assert 'id="lumina-speech-text"' in index_html
    assert 'class="lumina-mouth"' in index_html
    assert 'id="lumina-vibe"' in index_html
    # Sin title nativo en #lumina-companion que tape la burbuja personalizada
    comp_match = re.search(r'<div[^>]*id="lumina-companion"[^>]*>', index_html)
    assert comp_match and "title=" not in comp_match.group(0)
    assert TestClient(app).get("/static/lumina.js").status_code == 200

    # 2. Estilos para Sueño, Accesorios, Alimentación, Silencio, Error, Burbuja y Temas
    assert ".lumina-companion.is-sleeping" in styles_css
    assert ".lumina-creature.is-sleeping" in styles_css
    assert ".lumina-zzz" in styles_css
    assert ".lumina-creature.is-waking" in styles_css
    assert ".lumina-accessory" in styles_css
    assert ".acc-glasses-svg" in styles_css
    assert ".acc-crown-svg" in styles_css
    assert ".acc-cap-svg" in styles_css
    assert ".acc-bow-svg" in styles_css
    assert ".lumina-feed-btn" in styles_css
    assert ".lumina-advice-btn" in styles_css
    assert ".lumina-mute-btn" in styles_css
    assert '.lumina-companion[data-quota="error"]' in styles_css
    assert ".lumina-flying-token" in styles_css
    assert ".lumina-creature.is-munching" in styles_css
    assert ".lumina-mouth" in styles_css
    assert ".lumina-speech-bubble" in styles_css
    assert ".lumina-speech-bubble.is-visible" in styles_css
    assert "top: calc(100% + 12px)" in styles_css
    assert "bottom: calc(100% + 12px)" not in styles_css
    assert "--lumina-bubble-shift" in styles_css
    assert "--lumina-bubble-shift" in lumina_js
    assert ".is-theme-flash-dark" in styles_css
    assert ".is-theme-flash-light" in styles_css
    assert '.lumina-creature[data-mood="starry"]' in styles_css
    assert '.lumina-creature[data-mood="sunny"]' in styles_css

    # 3. Lógica modular en lumina.js y generación de consejos en app.js
    assert "ACCESSORIES" in lumina_js
    assert "lumina-accessory" in lumina_js
    assert "goToSleep" in lumina_js
    assert "wakeUp" in lumina_js
    assert "cycleAccessory" in lumina_js
    assert "feedLumina" in lumina_js
    assert "btn-lumina-feed" in lumina_js
    assert "btn-lumina-advice" in lumina_js
    assert "btn-lumina-mute" in lumina_js
    assert "lumina-muted" in lumina_js
    assert "e.ctrlKey || e.metaKey || e.altKey" in lumina_js
    assert "eyeRaf = null" in lumina_js
    assert "scheduleHideSpeech" in lumina_js
    assert "sharedAudioCtx" in lumina_js
    assert "computeLuminaStatus" in lumina_js
    assert "companion.dataset.quota = status.level" in lumina_js
    assert "themeMoodTimer" in lumina_js
    assert 'id="lumina-trigger"' in index_html
    assert 'id="lumina-speech-action"' in index_html
    assert 'aria-describedby="lumina-hint"' in index_html
    assert "syncActivity" in lumina_js
    assert "maybeSpeakProactively" in lumina_js
    assert 'id="pref-lumina-keys"' in index_html
    assert "generateLuminaAdvice" in app_js
    assert "showAdvice" in lumina_js
    assert "hideSpeech" in lumina_js
    assert "speak" in lumina_js
    assert "spawnThemeParticles" in lumina_js
    assert "onThemeChanged" in lumina_js
    assert "¡Modo Noche activado!" in lumina_js
    assert "¡Modo Día!" in lumina_js


def test_lumina_smart_advice_logic() -> None:
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parent
    app_js = root / "static" / "app.js"

    node_script = r"""
const assert = require("assert");
require(process.argv[1]);
const f = globalThis.__dashboardFormatters;

const baseDate = "2026-11-26T08:00:00-05:00";
const nowDate = new Date(baseDate);

// 1. Sin capturas
const emptyAdvice = f.generateLuminaAdvice({ antigravity: null, claude: null }, nowDate);
assert.strictEqual(emptyAdvice, "Haz clic en 'Actualizar' para consultar tus cuotas en tiempo real.");

// 2. Reinicio ya expirado (capturas desactualizadas)
const staleAdvice = f.generateLuminaAdvice({
  antigravity: {
    captured_at: baseDate,
    parsed: {
      groups: [{
        name: "GEMINI MODELS",
        limits: [{ label: "Five Hour Limit Remaining", reset_text: "Refreshes in 1h 0m", remaining_pct: 50 }]
      }]
    }
  }
}, new Date("2026-11-26T10:00:00-05:00"));
assert.strictEqual(staleAdvice, "Parece que algunas capturas ya se cumplieron. Haz clic en 'Actualizar' para tener datos frescos.");

// 3. Reinicio inminente (< 60 min)
const imminentAdvice = f.generateLuminaAdvice({
  claude: {
    captured_at: baseDate,
    parsed: {
      limits: [{ label: "5-hour limit", reset_text: "Resets 8:45am", remaining_pct: 40 }]
    }
  }
}, nowDate);
assert.ok(imminentAdvice.includes("reinicia en 45 min"), imminentAdvice);
assert.ok(imminentAdvice.includes("¡Aprovecha para enviar ese prompt complejo!"), imminentAdvice);

// 4. Bolsa baja con alternativa holgada: Claude bajo (< 20%), Antigravity holgado (>= 50%)
const desbalanceClaude = f.generateLuminaAdvice({
  antigravity: {
    captured_at: baseDate,
    parsed: {
      groups: [{
        name: "GEMINI MODELS",
        limits: [{ label: "Five Hour Limit Remaining", reset_text: "Refreshes in 3h", remaining_pct: 85 }]
      }]
    }
  },
  claude: {
    captured_at: baseDate,
    parsed: {
      limits: [{ label: "5-hour limit", reset_text: "Resets 11:30am", remaining_pct: 15 }]
    }
  }
}, nowDate);
assert.strictEqual(
  desbalanceClaude,
  "Cuota baja en Claude Code · Límite de 5 horas: 15% disponible · se recupera en 3h 30m. Apóyate en Antigravity · Gemini (85%) mientras se recupera."
);

// 5. Inverso: Antigravity crítico (< 10%), Claude holgado
const desbalanceAgy = f.generateLuminaAdvice({
  antigravity: {
    captured_at: baseDate,
    parsed: {
      groups: [{
        name: "GEMINI MODELS",
        limits: [{ label: "Five Hour Limit Remaining", reset_text: "Refreshes in 3h", remaining_pct: 8 }]
      }]
    }
  },
  claude: {
    captured_at: baseDate,
    parsed: {
      limits: [{ label: "5-hour limit", reset_text: "Resets 11:30am", remaining_pct: 90 }]
    }
  }
}, nowDate);
assert.strictEqual(
  desbalanceAgy,
  "Cuota crítica en Antigravity · Gemini · Límite de 5 horas: 8% disponible · se recupera en 3h. Apóyate en Claude Code (90%) mientras se recupera."
);

// 6. Cuota crítica sin alternativas holgadas: dosificar, con asistente, grupo y reinicio
const criticalAdvice = f.generateLuminaAdvice({
  antigravity: {
    captured_at: baseDate,
    parsed: {
      groups: [{
        name: "GEMINI MODELS",
        limits: [{ label: "Five Hour Limit Remaining", reset_text: "Refreshes in 3h", remaining_pct: 8 }]
      }]
    }
  },
  claude: {
    captured_at: baseDate,
    parsed: {
      limits: [{ label: "5-hour limit", reset_text: "Resets 11:30am", remaining_pct: 12 }]
    }
  }
}, nowDate);
assert.strictEqual(
  criticalAdvice,
  "Cuota crítica en Antigravity · Gemini · Límite de 5 horas: 8% disponible · se recupera en 3h. Dosifica los prompts largos hasta el reinicio."
);

// 6b. Frontera exacta: 10% es cuota baja (crítica es estrictamente < 10%)
const boundaryLowAdvice = f.generateLuminaAdvice({
  antigravity: {
    captured_at: baseDate,
    parsed: {
      groups: [{
        name: "GEMINI MODELS",
        limits: [{ label: "Five Hour Limit Remaining", reset_text: "Refreshes in 3h", remaining_pct: 10 }]
      }]
    }
  },
  claude: {
    captured_at: baseDate,
    parsed: {
      limits: [{ label: "5-hour limit", reset_text: "Resets 11:30am", remaining_pct: 12 }]
    }
  }
}, nowDate);
assert.ok(boundaryLowAdvice.startsWith("Cuota baja en Antigravity · Gemini"), boundaryLowAdvice);
assert.ok(!boundaryLowAdvice.includes("Cuota crítica"), boundaryLowAdvice);

// 7. Cuota holgada (>= 50% en todas las bolsas)
const healthyAdvice = f.generateLuminaAdvice({
  antigravity: {
    captured_at: baseDate,
    parsed: {
      groups: [{
        name: "GEMINI MODELS",
        limits: [{ label: "Five Hour Limit Remaining", reset_text: "Refreshes in 3h", remaining_pct: 75 }]
      }]
    }
  },
  claude: {
    captured_at: baseDate,
    parsed: {
      limits: [{ label: "5-hour limit", reset_text: "Resets 11:30am", remaining_pct: 80 }]
    }
  }
}, nowDate);
assert.strictEqual(
  healthyAdvice,
  "Todas tus cuotas están holgadas (mínimo 75%). Momento ideal para sesiones intensivas de código."
);

// 8. Error de captura en un proveedor y en ambos
const singleErrAdvice = f.generateLuminaAdvice({
  antigravity: { ok: true, captured_at: baseDate, parsed: { groups: [] } },
  claude: { ok: false, captured_at: baseDate, error: "timeout", parsed: null },
}, nowDate);
assert.ok(singleErrAdvice.includes("Claude Code falló"), singleErrAdvice);

const bothErrAdvice = f.generateLuminaAdvice({
  antigravity: { ok: false, captured_at: baseDate, error: "fail", parsed: null },
  claude: { ok: false, captured_at: baseDate, error: "fail", parsed: null },
}, nowDate);
assert.ok(bothErrAdvice.includes("Antigravity y Claude Code"), bothErrAdvice);

// 9. Ritmo acelerado (pace === "behind")
const paceAdvice = f.generateLuminaAdvice({
  claude: {
    ok: true,
    captured_at: baseDate,
    parsed: {
      limits: [{
        label: "Current week (all models)",
        remaining_pct: 40,
        used_pct: 60,
        reset_text: "Resets Nov 29, 8:00am",
        window_elapsed_pct: 20,
      }],
    },
  },
}, nowDate);
assert.ok(paceAdvice.includes("Vas más rápido que el ritmo"), paceAdvice);
assert.ok(paceAdvice.includes("Claude Code"), paceAdvice);

// 10. Caída rápida reciente en tendencia (-20% en 45 min)
const t1 = new Date(nowDate.getTime() - 45 * 60000).toISOString();
const t2 = nowDate.toISOString();
const trendDropAdvice = f.generateLuminaAdvice({
  antigravity: {
    ok: true,
    captured_at: baseDate,
    parsed: {
      groups: [{
        name: "GEMINI MODELS",
        limits: [{ label: "Five Hour Limit Remaining", reset_text: "Refreshes in 2h", remaining_pct: 65 }],
      }],
    },
  },
}, nowDate, [
  { t: t1, provider: "antigravity", series: [{ key: "antigravity:gemini-models:five_hour", remaining_pct: 85 }] },
  { t: t2, provider: "antigravity", series: [{ key: "antigravity:gemini-models:five_hour", remaining_pct: 65 }] },
]);
assert.ok(trendDropAdvice.includes("−20% en los últimos 90 min"), trendDropAdvice);
assert.ok(trendDropAdvice.includes("Antigravity"), trendDropAdvice);

// 11. Consejo por grupo dentro de Antigravity (escenario Vista.png)
const vistaSnaps = {
  antigravity: {
    ok: true,
    captured_at: baseDate,
    parsed: {
      groups: [
        {
          name: "GEMINI MODELS",
          limits: [{ label: "Weekly Limit Remaining", reset_text: "Refreshes in 23h 57m", remaining_pct: 3.2 }],
        },
        {
          name: "CLAUDE AND GPT MODELS",
          limits: [{ label: "Weekly Limit Remaining", reset_text: "Quota available", remaining_pct: 100 }],
        },
      ],
    },
  },
  claude: {
    ok: true,
    captured_at: baseDate,
    parsed: {
      limits: [{ label: "5-hour limit", reset_text: "Resets 11:30am", remaining_pct: 90 }],
    },
  },
};
const perGroupAdvice = f.generateLuminaAdvice(vistaSnaps, nowDate);
assert.ok(perGroupAdvice.includes("Antigravity · Gemini"), perGroupAdvice);
assert.ok(perGroupAdvice.includes("3,2%"), perGroupAdvice);
assert.ok(!perGroupAdvice.includes("Claude y GPT"), perGroupAdvice);
assert.ok(perGroupAdvice.includes("Claude Code (90%)"), perGroupAdvice);

// 12. Acciones de buildLuminaAdvice y niveles de computeLuminaStatus
const errActionAdvice = f.buildLuminaAdvice({
  antigravity: { ok: true, captured_at: baseDate, parsed: { groups: [] } },
  claude: { ok: false, captured_at: baseDate, error: "timeout", parsed: null },
}, nowDate);
assert.deepStrictEqual(errActionAdvice.action, { provider: "claude", label: "Reintentar Claude Code" });

const expiredActionAdvice = f.buildLuminaAdvice({
  antigravity: {
    ok: true,
    captured_at: baseDate,
    parsed: {
      groups: [{
        name: "GEMINI MODELS",
        limits: [{ label: "Five Hour Limit Remaining", reset_text: "Refreshes in 1h 0m", remaining_pct: 50 }],
      }],
    },
  },
}, new Date("2026-11-26T10:00:00-05:00"));
assert.deepStrictEqual(expiredActionAdvice.action, { provider: "all", label: "Actualizar ahora" });

const healthyActionAdvice = f.buildLuminaAdvice({
  claude: {
    ok: true,
    captured_at: baseDate,
    parsed: { limits: [{ label: "5-hour limit", reset_text: "Resets 11:30am", remaining_pct: 85 }] },
  },
}, nowDate);
assert.strictEqual(healthyActionAdvice.action, null);

assert.strictEqual(
  f.computeLuminaStatus({ claude: { ok: false, parsed: null } }, nowDate).level,
  "error"
);
assert.strictEqual(
  f.computeLuminaStatus({ claude: { ok: true, captured_at: baseDate, parsed: { limits: [{ label: "5-hour limit", remaining_pct: 5 }] } } }, nowDate).level,
  "critical"
);
assert.strictEqual(
  f.computeLuminaStatus({ claude: { ok: true, captured_at: baseDate, parsed: { limits: [{ label: "5-hour limit", remaining_pct: 15 }] } } }, nowDate).level,
  "low"
);
assert.strictEqual(
  f.computeLuminaStatus({ claude: { ok: true, captured_at: baseDate, parsed: { limits: [{ label: "5-hour limit", remaining_pct: 35 }] } } }, nowDate).level,
  "steady"
);
const fastStatus = f.computeLuminaStatus({
  claude: {
    ok: true,
    captured_at: baseDate,
    parsed: {
      limits: [{
        label: "Current week (all models)",
        remaining_pct: 60,
        used_pct: 40,
        reset_text: "Resets Nov 29, 8:00am",
        window_elapsed_pct: 20,
      }],
    },
  },
}, nowDate);
assert.strictEqual(fastStatus.level, "healthy");
assert.ok(fastStatus.fastPace, "Se esperaba fastPace cuando pace === 'behind'");
"""
    res = subprocess.run(
        ["node", "-e", node_script, str(app_js)],
        capture_output=True,
        text=True,
        env=dict(os.environ, TZ="America/Guayaquil"),
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout


# ---------------------------------------------------------------------------
# Pruebas v2.0: nuevos formatos de /usage, /stats, ritmo y captura extendida
# ---------------------------------------------------------------------------


def test_parse_antigravity_usage_v2_format() -> None:
    sample = """
/ usage 
>
────────────────────────────────────────────────────────────────────────
└ Models & Quota

  Account: persona@ejemplo.com

GEMINI MODELS
  Models within this group: Gemini 4 Neon, Gemini 4 Carbon, Gemini 4 Hyd

  Weekly Limit Remaining
    [██████████████████████████████████████████████████] 99.92%
    Refreshes in 6d 22h 44m

  Five Hour Limit Remaining
    [██████████████████████████████████████████████████] 99.67%
    Refreshes in 4h 55m


CLAUDE AND GPT MODELS
  Models within this group: Claude Opus 5.5, Claude Sonnet 5.5

  Weekly Limit Remaining
    [██████████████████████████████████████████████████] 100.00%
    Quota available

  Five Hour Limit Remaining
    [██████████████████████████████████████████████████] 100.00%
    Quota available


  │Within each group, models share a weekly limit and a 5-hour limit.
  │Quota is consumed proportionally to the cost of the tokens. Thus,
  │limits will last longer with shorter tasks or using more cost-
  │effective models. The 5-hour limit smooths out aggregate demand to
  │fairly distribute global capacity across all users, while your weekly
  │limit is tied directly to your individual tier.
  (30 of 30 lines)
"""
    parsed = parse_antigravity_usage(sample)
    assert "persona@ejemplo.com" not in parsed["raw_panel"]
    assert "Account:" not in parsed["raw_panel"]
    assert "(30 of 30 lines)" not in parsed["raw_panel"]
    assert len(parsed["groups"]) == 2
    assert parsed["groups"][0]["models"] == [
        "Gemini 4 Neon",
        "Gemini 4 Carbon",
        "Gemini 4 Hyd",
    ]
    assert parsed["groups"][1]["models"] == [
        "Claude Opus 5.5",
        "Claude Sonnet 5.5",
    ]
    assert parsed["groups"][0]["limits"][0]["remaining_pct"] == 99.92
    assert parsed["groups"][0]["limits"][1]["remaining_pct"] == 99.67
    assert "Within each group, models share a weekly limit" in parsed["quota_note"]
    assert "individual tier." in parsed["quota_note"]


def test_parse_claude_usage_v2_format() -> None:
    sample = """
Settings  Status   Config   Usage   Stats

Current session
▌          ┃                                       1% used
Resets 8pm (America/Bogota) · 1h 10m of 5h

Current week (all models)
██████████▌         ┃                              21% used
Resets Dec 17, 6pm (America/Bogota) · day 3 of 7

What's contributing to your usage?
Approximate · sessions on this computer only

Last 24h · shares overlap

Nothing over 10% in this period — try the other window.

Session
Estimated cost:         $0.3057
Total duration (API):   24s
Total duration (wall):  3m 33s
Total code changes:     0 lines added, 0 lines removed
Usage by model:
claude-haiku-5-5:       1.2k input, 21 output, 0 cache read, 0 cache write ($0.0001)
claude-opus-5-5:        514 input, 2.0k output, 191.8k cache read, 28.2k cache write ($0.3056)

←/→ to switch · d to show day · w to show week · esc to close
"""
    parsed = parse_claude_usage(sample)
    assert len(parsed["limits"]) == 2
    sess_lim, week_lim = parsed["limits"]
    assert sess_lim["used_pct"] == 1.0
    assert sess_lim["remaining_pct"] == 99.0
    assert sess_lim["elapsed_text"] == "1h 10m of 5h"
    assert sess_lim["window_elapsed_pct"] == 23.3
    assert week_lim["used_pct"] == 21.0
    assert week_lim["remaining_pct"] == 79.0
    assert week_lim["elapsed_text"] == "day 3 of 7"
    assert week_lim["window_elapsed_pct"] == 42.9

    assert parsed["contributors_window"] == "Last 24h · shares overlap"
    assert (
        parsed["contributors_note"]
        == "Nothing over 10% in this period — try the other window."
    )
    assert parsed["contributors"] == []
    assert parsed["session"]["estimated_cost"] == "$0.3057"
    assert parsed["session"]["duration_api"] == "24s"
    assert parsed["session"]["duration_wall"] == "3m 33s"
    assert parsed["session"]["code_changes"] == "0 lines added, 0 lines removed"
    assert len(parsed["session"]["models"]) == 2
    assert parsed["session"]["models"][1]["model"] == "claude-opus-5-5"


def test_parse_claude_stats() -> None:
    sample = """
  Settings  Status   Config   Usage   Stats

   Overview   Models


        Jan Feb Mar  Apr May  Jun Jul Aug  Sep Oct Nov  Dec
      ··············································░·▓█▒░
  Mon ··············································▓░░▓▒
      ··············································░░▒░·
  Wed ··············································▒▓██▒
      ··············································▓·██▓
  Fri ··············································▒·▓·█
      ·············································█··▒··

      Less ░ ▒ ▓ █ More

  All time · Last 7 days · Last 30 days

  Favorite model: Opus 5.5        Total tokens: 3.6b

  Sessions: 48                    Longest session: 8d 12h 8m
  Active days: 28/37              Longest streak: 12 days
  Most active day: Dec 2          Current streak: 1 day
  Input 28.4k · Output 18.7m · Cache read 3.5b · Cache write 94.9m

  Your input and output are ~226x the tokens in Brave New World

  ←/→ to switch ···
"""
    stats = parse_claude_stats(sample)
    assert stats is not None
    assert stats["period"] == "All time"
    assert stats["favorite_model"] == "Opus 5.5"
    assert stats["total_tokens"] == "3.6b"
    assert stats["sessions"] == "48"
    assert stats["longest_session"] == "8d 12h 8m"
    assert stats["active_days"] == "28/37"
    assert stats["longest_streak"] == "12 days"
    assert stats["most_active_day"] == "Dec 2"
    assert stats["current_streak"] == "1 day"
    assert stats["token_breakdown"] == {
        "input": "28.4k",
        "output": "18.7m",
        "cache_read": "3.5b",
        "cache_write": "94.9m",
    }
    assert (
        stats["fun_fact"]
        == "Your input and output are ~226x the tokens in Brave New World"
    )

    hm = stats["heatmap"]
    assert hm is not None
    assert hm["cols"] == 52
    assert len(hm["rows"]) == 7
    assert hm["rows"][1]["day"] == "Mon"
    assert hm["rows"][1]["cells"][-1] is None  # padded from 51 to 52
    assert hm["rows"][0]["cells"][-1] == 1  # ░
    months = hm["months"]
    assert [m["label"] for m in months] == [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ]
    assert months == sorted(months, key=lambda m: m["col"])

    sanitized = sanitize_snapshot(
        {
            "ok": True,
            "parsed": {
                "raw_panel": "ok",
                "stats": {**stats, "raw_stats": "Account: user@test.com\nTotal tokens: 3.6b"},
            },
        }
    )
    assert "user@test.com" not in sanitized["parsed"]["stats"]["raw_stats"]
    assert "Account:" not in sanitized["parsed"]["stats"]["raw_stats"]


def test_capture_fake_tui_with_extra_stats_step() -> None:
    script = (
        "import sys, tty, termios, time\n"
        "print('READY >', flush=True)\n"
        "fd = sys.stdin.fileno()\n"
        "old = termios.tcgetattr(fd)\n"
        "tty.setraw(fd)\n"
        "try:\n"
        "  buf = b''\n"
        "  while True:\n"
        "    ch = sys.stdin.read(1).encode('latin1')\n"
        "    if not ch:\n"
        "      break\n"
        "    buf += ch\n"
        "    if b'/usage\\r' in buf:\n"
        "      buf = buf.replace(b'/usage\\r', b'')\n"
        "      sys.stdout.write('\\r\\nSettings Usage\\r\\n1% used\\r\\nesc to close\\r\\n')\n"
        "      sys.stdout.flush()\n"
        "    if b'\\x1b[C' in buf:\n"
        "      buf = buf.replace(b'\\x1b[C', b'')\n"
        "      sys.stdout.write('\\r\\nSettings Stats\\r\\nFavorite model: Opus 5.5\\r\\nTotal tokens: 3.6b\\r\\n')\n"
        "      sys.stdout.flush()\n"
        "      time.sleep(5)\n"
        "finally:\n"
        "  termios.tcsetattr(fd, termios.TCSADRAIN, old)\n"
    )
    cap = capture_cli_usage(
        cmd=[sys.executable, "-c", script],
        workdir=".",
        ready_check=lambda t: "READY" in t,
        done_check=lambda t, e: "1% used" in t and "esc to close" in t.lower(),
        settle_seconds=0.25,
        extra_capture_key=b"\x1b[C",
        extra_done_check=lambda t, e: "Total tokens:" in t,
        max_extra_wait=3.0,
        extra_settle_seconds=0.25,
    )
    assert cap["ok"], cap["error"]
    assert "1% used" in cap["screen"]
    assert "Total tokens: 3.6b" in cap["extra_screen"]


def test_frontend_v2_reset_elapsed_pace_and_tokens() -> None:
    import os
    import subprocess
    from pathlib import Path

    app_js = Path(__file__).resolve().parent / "static" / "app.js"
    node_script = r"""
const assert = require("assert");
require(process.argv[1]);
const f = globalThis.__dashboardFormatters;

const cap = "2026-12-13T16:11:40-05:00";
const now = new Date(cap);

// 1. parseResetInfo & formatResetText con sufijo de ventana ("· 1h 10m of 5h" y "· day 3 of 7")
const sessInfo = f.parseResetInfo("Resets 8pm (America/Bogota) · 1h 10m of 5h", cap, now);
assert.strictEqual(sessInfo.kind, "countdown");
assert.strictEqual(sessInfo.elapsedText, "1h 10m of 5h");
assert.strictEqual(sessInfo.text, "Se reinicia en 3h 49m · 8:00 pm");

const weekInfo = f.parseResetInfo("Resets Dec 17, 6pm (America/Bogota) · day 3 of 7", cap, now);
assert.strictEqual(weekInfo.kind, "countdown");
assert.strictEqual(weekInfo.elapsedText, "day 3 of 7");
assert.ok(weekInfo.text.startsWith("Se reinicia en 4 días 1h · "), weekInfo.text);
assert.ok(!weekInfo.text.includes("America/Bogota"), weekInfo.text);

// 2. formatElapsedLabel
assert.strictEqual(f.formatElapsedLabel("1h 10m of 5h"), "1h 10m de 5h");
assert.strictEqual(f.formatElapsedLabel("day 3 of 7"), "Día 3 de 7");

// 3. parseTokenCount
assert.strictEqual(f.parseTokenCount("28.4k"), 28400);
assert.strictEqual(f.parseTokenCount("18.7m"), 18700000);
assert.strictEqual(f.parseTokenCount("3.5b"), 3500000000);
assert.strictEqual(f.parseTokenCount("514"), 514);
assert.strictEqual(f.parseTokenCount("0"), 0);
assert.strictEqual(f.parseTokenCount("bad"), null);

// 4. computePaceInfo
const ahead = f.computePaceInfo(
  { label: "Current session", remaining_pct: 99, used_pct: 1, window_elapsed_pct: 23.3 },
  sessInfo
);
assert.deepStrictEqual(ahead, { elapsedPct: 23.3, expectedRemainingPct: 76.7, status: "ahead" });

const behind = f.computePaceInfo(
  { label: "Current week (all models)", remaining_pct: 35, used_pct: 65, window_elapsed_pct: 42.9 },
  weekInfo
);
assert.deepStrictEqual(behind, { elapsedPct: 42.9, expectedRemainingPct: 57.1, status: "behind" });

// 5. computeNextReset con el nuevo formato de Claude y Antigravity
const next = f.computeNextReset({
  antigravity: {
    captured_at: cap,
    parsed: {
      groups: [{
        name: "GEMINI MODELS",
        limits: [{ label: "Five Hour Limit Remaining", remaining_pct: 99.67, reset_text: "Refreshes in 4h 55m" }],
      }],
    },
  },
  claude: {
    captured_at: cap,
    parsed: {
      limits: [{ label: "Current session", remaining_pct: 99, reset_text: "Resets 8pm (America/Bogota) · 1h 10m of 5h" }],
    },
  },
}, now);
assert.strictEqual(next.state, "upcoming");
assert.strictEqual(next.providerKey, "claude");
assert.strictEqual(next.durationText, "3h 49m");
"""
    res = subprocess.run(
        ["node", "-e", node_script, str(app_js)],
        capture_output=True,
        text=True,
        env=dict(os.environ, TZ="America/Bogota"),
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout






# ---------------------------------------------------------------------------
# v3: panel anclado al pie, consejos multilínea, tablas e historial
# ---------------------------------------------------------------------------

# Historial de una conversación reanudada que contiene un /usage pegado (con
# "% used", "esc to close", "Refreshing usage"...) sobre el panel real.
_CLAUDE_HISTORY_ABOVE = """\
> Mira esta salida que copié:
  Settings  Status   Config   Usage   Stats
  Current session
  ████████████████████         ┃            90% used
  Resets 8pm (America/Bogota) · 4h of 5h
  Refreshing usage…
  Total tokens: 9.9b
  ←/→ to switch · esc to close
● Entendido, lo reviso.
"""

_CLAUDE_REAL_PANEL = """\
▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔
  Settings  Status   Config   Usage   Stats

  Current session
  █▌              ┃                                  3% used
  Resets 8pm (America/Bogota) · 1h 36m of 5h

  Current week (all models)
  ███████████          ┃                             22% used
  Resets Dec 17, 6pm (America/Bogota) · day 3 of 7

  What's contributing to your usage?
  Approximate · sessions on this computer only

  Last 24h · shares overlap

  16%  Run /dataviz on a cheaper model
  15%  Read /repo/collectors.py in parts · up
       to 20k tokens

  Skills                  % of usage
  /dataviz                       16%

  Session
  Estimated cost:         $0.3057
  Usage by model:
  claude-opus-5-5:        514 input, 2.0k output, 191.8k cache read, 28.2k cache write ($0.3056)

  ←/→ to switch · f to fix both · d to show day · w to show week · esc to close
"""


def test_claude_bottom_panel_ignores_conversation_history() -> None:
    from collectors import claude_bottom_panel

    # Solo historial (el panel real aún no se abre): no hay panel al pie
    assert claude_bottom_panel(_CLAUDE_HISTORY_ABOVE + "\n❯ \n  ? for shortcuts\n") == ""

    screen = _CLAUDE_HISTORY_ABOVE + _CLAUDE_REAL_PANEL + "\n\n"
    panel = claude_bottom_panel(screen)
    assert panel.lstrip().startswith("Settings")
    assert "Refreshing usage" not in panel
    assert "90% used" not in panel

    parsed = parse_claude_usage(screen)
    assert [l["used_pct"] for l in parsed["limits"]] == [3.0, 22.0]


def test_parse_claude_multiline_tips_and_usage_tables() -> None:
    parsed = parse_claude_usage(_CLAUDE_REAL_PANEL)
    assert parsed["contributors"] == [
        {"pct": "16%", "tip": "Run /dataviz on a cheaper model"},
        {"pct": "15%", "tip": "Read /repo/collectors.py in parts · up to 20k tokens"},
    ]
    assert parsed["contributors_note"] == ""
    assert parsed["usage_tables"] == [
        {"title": "Skills", "rows": [{"name": "/dataviz", "pct": "16%"}]}
    ]
    # "Nothing over 10%" sigue yendo a la nota
    quiet = _CLAUDE_REAL_PANEL.replace(
        "  16%  Run /dataviz on a cheaper model\n  15%  Read /repo/collectors.py in parts · up\n       to 20k tokens\n",
        "  Nothing over 10% in this period — try the other window.\n",
    )
    parsed_quiet = parse_claude_usage(quiet)
    assert parsed_quiet["contributors"] == []
    assert parsed_quiet["contributors_note"].startswith("Nothing over 10%")


def test_claude_stats_ignore_history_markers() -> None:
    stats_panel = """\
  Settings  Status   Config   Usage   Stats
   Overview   Models
  Favorite model: Opus 5.5        Total tokens: 3.6b
  Sessions: 48                    Longest session: 8d 12h 8m
  ↓ to navigate · ←/→ to switch · esc to close
"""
    stats = parse_claude_stats(_CLAUDE_HISTORY_ABOVE + stats_panel)
    assert stats["total_tokens"] == "3.6b"
    assert stats["sessions"] == "48"


def _snap(provider: str, captured_at: str, parsed: dict, ok: bool = True) -> dict:
    return {"provider": provider, "ok": ok, "captured_at": captured_at, "parsed": parsed}


def test_history_append_load_and_privacy(tmp_path, monkeypatch) -> None:
    import collectors
    from datetime import datetime, timedelta, timezone

    monkeypatch.setattr(collectors, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(collectors, "HISTORY_PATH", tmp_path / "history.jsonl")

    now = datetime.now(timezone.utc).astimezone()
    recent = (now - timedelta(hours=1)).isoformat(timespec="seconds")
    old = (now - timedelta(hours=50)).isoformat(timespec="seconds")

    agy = _snap(
        "antigravity",
        recent,
        {
            "groups": [
                {
                    "name": "GEMINI MODELS",
                    "limits": [
                        {"label": "Weekly Limit Remaining", "remaining_pct": 99.92},
                        {"label": "Five Hour Limit Remaining", "remaining_pct": 99.67},
                    ],
                }
            ],
            "raw_panel": "Account: persona@ejemplo.com",
        },
    )
    claude_old = _snap(
        "claude",
        old,
        {"limits": [{"label": "Current session", "remaining_pct": 99.0},
                    {"label": "Current week (all models)", "remaining_pct": 79.0},
                    {"label": "Current week (Sonnet only)", "remaining_pct": 95.0}]},
    )
    assert collectors.append_history(agy) is True
    assert collectors.append_history(claude_old) is True
    # Capturas fallidas o sin límites no se guardan
    assert collectors.append_history(_snap("claude", recent, {"limits": []})) is False
    assert collectors.append_history(_snap("claude", recent, {"limits": [{"label": "Current session", "remaining_pct": 5}]}, ok=False)) is False

    raw = (tmp_path / "history.jsonl").read_text(encoding="utf-8")
    assert "persona@" not in raw and "Account" not in raw
    # Una línea a medias no rompe la lectura
    (tmp_path / "history.jsonl").write_text(raw + '{"t": "2026-', encoding="utf-8")

    last_day = collectors.load_history(24)
    assert [r["provider"] for r in last_day] == ["antigravity"]
    keys = {s["key"]: s["remaining_pct"] for s in last_day[0]["series"]}
    assert keys == {
        "antigravity:gemini-models:weekly": 99.92,
        "antigravity:gemini-models:five_hour": 99.67,
    }

    week = collectors.load_history(24 * 7)
    assert [r["provider"] for r in week] == ["claude", "antigravity"]  # orden por fecha
    claude_keys = [s["key"] for s in week[0]["series"]]
    assert claude_keys == [
        "claude:claude-code:five_hour",
        "claude:claude-code:weekly",
        "claude:claude-code:weekly_sonnet",
    ]


def test_history_prune_drops_old_records(tmp_path, monkeypatch) -> None:
    import collectors
    from datetime import datetime, timedelta, timezone

    hist = tmp_path / "history.jsonl"
    monkeypatch.setattr(collectors, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(collectors, "HISTORY_PATH", hist)
    monkeypatch.setattr(collectors, "HISTORY_MAX_LINES", 50)

    now = datetime.now(timezone.utc)
    lines = []
    series = [{"key": "claude:claude-code:five_hour", "group": "CLAUDE CODE", "kind": "five_hour", "remaining_pct": 50.0}]
    pad = "x" * 300  # para superar el umbral de tamaño que activa el recorte
    for days_ago in (45, 40):
        lines.append(json.dumps({"t": (now - timedelta(days=days_ago)).isoformat(), "provider": "claude", "series": series, "pad": pad}))
    for i in range(900):
        lines.append(json.dumps({"t": (now - timedelta(minutes=900 - i)).isoformat(), "provider": "claude", "series": series, "pad": pad}))
    hist.write_text("\n".join(lines) + "\n", encoding="utf-8")

    snap = _snap("claude", now.isoformat(), {"limits": [{"label": "Current session", "remaining_pct": 42.0}]})
    collectors.append_history(snap)

    kept = collectors._read_history_records()
    assert len(kept) == 50
    assert kept[-1]["series"][0]["remaining_pct"] == 42.0
    assert all((now - collectors._record_time(r)).days < 30 for r in kept)


def test_history_endpoint(tmp_path, monkeypatch) -> None:
    import collectors
    import app as app_module

    monkeypatch.setattr(collectors, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(collectors, "HISTORY_PATH", tmp_path / "history.jsonl")
    collectors.append_history(
        _snap("claude", collectors._now_iso(), {"limits": [{"label": "Current session", "remaining_pct": 97.0}]})
    )
    client = TestClient(app_module.app)
    res = client.get("/api/history?hours=24")
    assert res.status_code == 200
    body = res.json()
    assert body["hours"] == 24
    assert body["points"][0]["series"][0]["remaining_pct"] == 97.0
    assert client.get("/api/history?hours=0").status_code == 422
    assert client.get("/api/history?hours=100000").status_code == 422


_NODE_V3_FRONTEND = r"""
const assert = require("assert");
require(process.argv[1]);
require(process.argv[2]);
const f = globalThis.__dashboardFormatters;
const tr = globalThis.__dashboardTrends;

// KPI "Cuota mínima (5h)": los límites extraídos se siguen reconociendo como 5 h
const lims = f.collectLimitEntries({
  antigravity: {
    parsed: {
      groups: [{ name: "GEMINI MODELS", limits: [
        { label: "Five Hour Limit Remaining", remaining_pct: 92.79 },
        { label: "Weekly Limit Remaining", remaining_pct: 97.45 },
      ] }],
    },
  },
}).map((e) => f.limitKind(e.lim));
assert.deepStrictEqual(lims, ["five_hour", "weekly"]);
const claudeLims = f.collectLimitEntries({
  claude: {
    parsed: { limits: [
      { label: "Current session", remaining_pct: 99 },
      { label: "Current week (all models)", remaining_pct: 79 },
    ] },
  },
}).map((e) => f.limitKind(e.lim));
assert.deepStrictEqual(claudeLims, ["five_hour", "weekly"]);

// Traducciones de Stats y de la ventana de consejos
assert.strictEqual(f.translateStatValue("1 day"), "1 día");
assert.strictEqual(f.translateStatValue("12 days"), "12 días");
assert.strictEqual(f.translateStatValue("Dec 2"), "2 dic");
assert.strictEqual(f.translateStatValue("8d 12h 8m"), "8d 12h 8m");
assert.strictEqual(f.translateContribWindow("Last 24h · shares overlap"), "Últimas 24 h · los porcentajes se solapan");

// Series de la tendencia: color fijo por entidad, sin importar el orden de llegada
const pts = [
  { t: "2026-12-13T10:00:00-05:00", provider: "claude", series: [
    { key: "claude:claude-code:five_hour", group: "CLAUDE CODE", kind: "five_hour", remaining_pct: 99 },
    { key: "claude:claude-code:weekly_sonnet", group: "CLAUDE CODE", kind: "weekly_sonnet", remaining_pct: 95 },
  ] },
  { t: "2026-12-13T10:00:20-05:00", provider: "antigravity", series: [
    { key: "antigravity:new-thing-models:five_hour", group: "NEW THING MODELS", kind: "five_hour", remaining_pct: 50 },
    { key: "antigravity:claude-and-gpt-models:five_hour", group: "CLAUDE AND GPT MODELS", kind: "five_hour", remaining_pct: 100 },
    { key: "antigravity:gemini-models:five_hour", group: "GEMINI MODELS", kind: "five_hour", remaining_pct: 120 },
  ] },
  { t: "2026-12-13T09:00:00-05:00", provider: "claude", series: [
    { key: "claude:claude-code:five_hour", group: "CLAUDE CODE", kind: "five_hour", remaining_pct: 100 },
  ] },
  { t: "fecha rota", provider: "claude", series: [
    { key: "claude:claude-code:five_hour", group: "CLAUDE CODE", kind: "five_hour", remaining_pct: 1 },
  ] },
];
const series = tr.buildSeries(pts);
const byKey = Object.fromEntries(series.map((s) => [s.key, s]));
assert.strictEqual(byKey["antigravity:gemini-models:five_hour"].slot, 1);
assert.strictEqual(byKey["claude:claude-code:five_hour"].slot, 2);
assert.strictEqual(byKey["antigravity:claude-and-gpt-models:five_hour"].slot, 3);
assert.strictEqual(byKey["antigravity:new-thing-models:five_hour"].slot, 4);
assert.strictEqual(byKey["antigravity:new-thing-models:five_hour"].name, "New Thing · Antigravity");
assert.strictEqual(byKey["claude:claude-code:weekly_sonnet"].name, "Claude Code (Sonnet)");
// Puntos ordenados por fecha, recortados a 0–100 y sin fechas inválidas
assert.deepStrictEqual(byKey["claude:claude-code:five_hour"].pts.map((p) => p.v), [100, 99]);
assert.strictEqual(byKey["antigravity:gemini-models:five_hour"].pts[0].v, 100);

// Los huecos largos cortan la línea
const segs = tr.splitSegments([{ t: 0 }, { t: 1000 }, { t: 10000 }], 5000);
assert.deepStrictEqual(segs.map((s) => s.length), [2, 1]);

// Tabla: capturas a menos de 90 s se unen en una fila; la misma serie nunca se pisa
const rows = tr.tableRows([
  { pts: [{ t: 0, v: 10 }, { t: 60000, v: 20 }] },
  { pts: [{ t: 30000, v: 30 }] },
]);
assert.strictEqual(rows.length, 2);
assert.deepStrictEqual([...rows[0].vals.entries()], [[0, 20], [1, 30]]);
assert.deepStrictEqual([...rows[1].vals.entries()], [[0, 10]]);
"""


def test_frontend_v3_trends_and_kpi_fixes() -> None:
    import subprocess
    from pathlib import Path

    static = Path(__file__).resolve().parent / "static"
    res = subprocess.run(
        ["node", "-e", _NODE_V3_FRONTEND, str(static / "app.js"), str(static / "trends.js")],
        capture_output=True,
        text=True,
        env=dict(os.environ, TZ="America/Bogota"),
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout


def test_trend_section_and_script_are_served() -> None:
    client = TestClient(app)
    html = client.get("/").text
    assert 'id="trend-section"' in html
    assert "/static/trends.js?v=18" in html
    js = client.get("/static/trends.js")
    assert js.status_code == 200
    assert "/api/history" in js.text


def test_antigravity_label_ignores_spinner_glued_to_line() -> None:
    screen = """\
└ Models & Quota
GEMINI MODELS
  Models within this group: Gemini 4 Neon

  Weekly Limit Remaining
    [██████████████████████████████████████████████████] 96.72%
    Refreshes in 6d 22h 4m

  Five Hour Limit Remainingthinking
    [█████████████████████████████████████████████     ] 90.88%
    Refreshes in 4h 15m
"""
    parsed = parse_antigravity_usage(screen)
    labels = [l["label"] for l in parsed["groups"][0]["limits"]]
    assert labels == ["Weekly Limit Remaining", "Five Hour Limit Remaining"]
    assert parsed["groups"][0]["limits"][1]["remaining_pct"] == 90.88


_NODE_KPI_STRIP = r"""
const assert = require("assert");
require(process.argv[1]);
const f = globalThis.__dashboardFormatters;

// Porcentajes: 1 decimal como máximo, coma decimal
assert.strictEqual(f.formatTokensEs("3.6b"), "3,6 mil M");
assert.strictEqual(f.formatTokensEs("18.8m"), "18,8 M");
assert.strictEqual(f.formatTokensEs("28.5k"), "28,5 mil");
assert.strictEqual(f.formatTokensEs("514"), "514");

const now = new Date("2026-12-13T18:10:00-05:00");
const cap = "2026-12-13T18:00:00-05:00";
const snapshots = {
  antigravity: {
    ok: true, captured_at: cap,
    parsed: { groups: [
      { name: "GEMINI MODELS", limits: [
        { label: "Weekly Limit Remaining", remaining_pct: 96.72, reset_text: "Refreshes in 6d 22h 4m" },
        { label: "Five Hour Limit Remaining", remaining_pct: 92.79, reset_text: "Refreshes in 4h 32m" },
      ] },
      { name: "CLAUDE AND GPT MODELS", limits: [
        { label: "Weekly Limit Remaining", remaining_pct: 100, reset_text: "Quota available" },
        { label: "Five Hour Limit Remaining", remaining_pct: 100, reset_text: "Quota available" },
      ] },
    ] },
  },
  claude: {
    ok: true, captured_at: cap,
    parsed: {
      limits: [
        { label: "Current session", remaining_pct: 90, reset_text: "Resets 8pm (America/Bogota) · 1h 50m of 5h", window_elapsed_pct: 36.7 },
        { label: "Current week (all models)", remaining_pct: 77, reset_text: "Resets Dec 17, 6pm (America/Bogota) · day 3 of 7", window_elapsed_pct: 42.9 },
      ],
      stats: {
        total_tokens: "3.6b", favorite_model: "Opus 5.5", current_streak: "1 day",
        longest_streak: "12 days", active_days: "28/37",
        token_breakdown: { input: "28.5k", output: "18.8m", cache_read: "3.5b", cache_write: "95.1m" },
      },
    },
  },
};
const k = Object.fromEntries(f.computeOverviewKpis(snapshots, { auto_refresh_seconds: 900 }, now).map((x) => [x.key, x]));

// 1. La mínima dice cuál es y cuándo se recupera (antes: "Mayor margen: …")
assert.strictEqual(k.min5h.value, "90%");
assert.strictEqual(k.min5h.note, "Claude Code");
assert.strictEqual(k.min5h.sub, "Se reinicia en 1h 50m · 8:00 pm");
assert.strictEqual(k.min5h.flag, null);

// 2. Ritmo semanal: el peor respecto al tiempo transcurrido (Gemini va justo, Claude holgado)
assert.strictEqual(k.pace.note, "Antigravity · Gemini");
assert.strictEqual(k.pace.value, "En ritmo");
assert.ok(k.pace.sub.startsWith("96,7% disponible · "), k.pace.sub);

// Si Gemini no existiera, Claude Code (77% el día 3 de 7) sale holgado
const onlyClaude = { claude: snapshots.claude };
const kc = Object.fromEntries(f.computeOverviewKpis(onlyClaude, {}, now).map((x) => [x.key, x]));
assert.strictEqual(kc.pace.value, "Holgado");
assert.strictEqual(kc.pace.sub, "77% disponible · esperado ~57,1%");

// 3 y 4. Tokens en español y racha traducida
assert.strictEqual(k.tokens.value, "3,6 mil M");
assert.strictEqual(k.tokens.sub, "Opus 5.5 · 97% lecturas de caché");
assert.strictEqual(k.streak.value, "1 día");
assert.strictEqual(k.streak.sub, "Mejor: 12 días · 28/37 días activos");

// Banner compacto con datos completos: 4 ítems, sin badge de alerta
const fullBanner = f.summarizeOverviewBanner(f.computeOverviewKpis(snapshots, { auto_refresh_seconds: 900 }, now));
assert.strictEqual(fullBanner.flag, null);
assert.deepStrictEqual(fullBanner.items.map((x) => x.shortLabel), ["5h mín", "Semanal", "Tokens", "Racha"]);
assert.strictEqual(fullBanner.items[0].note, "Claude");
assert.strictEqual(fullBanner.items[1].note, "Gemini");

// 5. Captura fallida sin Stats: en tarjetas queda pendiente, pero en el banner se omiten los "—" y hay un único badge
const failed = { ...snapshots, claude: { ...snapshots.claude, ok: false, error: "timeout", parsed: { limits: snapshots.claude.parsed.limits } } };
const failedKpis = f.computeOverviewKpis(failed, { auto_refresh_seconds: 900 }, now);
const kf = Object.fromEntries(failedKpis.map((x) => [x.key, x]));
assert.strictEqual(kf.tokens.value, "—");
assert.strictEqual(kf.tokens.sub, "Pendiente de la próxima captura");
assert.strictEqual(kf.tokens.flag.level, "error");
assert.strictEqual(kf.min5h.flag.text, "captura fallida");
const failedBanner = f.summarizeOverviewBanner(failedKpis);
assert.deepStrictEqual(failedBanner.items.map((x) => x.key), ["min5h", "pace"]);
assert.deepStrictEqual(failedBanner.flag, {
  level: "error",
  text: "captura fallida",
  title: "timeout",
});

// 6. Stats conservados de caché previa (cached: true): no muestra "—" y marca "último guardado"
const withCachedStats = {
  ...snapshots,
  claude: {
    ...snapshots.claude,
    ok: false,
    error: "timeout",
    parsed: {
      limits: snapshots.claude.parsed.limits,
      stats: { ...snapshots.claude.parsed.stats, cached: true, cached_at: cap },
    },
  },
};
const kcStats = Object.fromEntries(f.computeOverviewKpis(withCachedStats, { auto_refresh_seconds: 900 }, now).map((x) => [x.key, x]));
assert.strictEqual(kcStats.tokens.value, "3,6 mil M");
assert.strictEqual(kcStats.tokens.flag.text, "último guardado");
assert.strictEqual(kcStats.streak.value, "1 día");
assert.strictEqual(kcStats.streak.flag.text, "último guardado");

// Dato viejo: más de 2 intervalos automáticos (o 1 h en modo manual)
assert.strictEqual(f.staleFlag({ ok: true, captured_at: cap }, 900, new Date("2026-12-13T18:29:00-05:00")), null);
assert.strictEqual(f.staleFlag({ ok: true, captured_at: cap }, 900, new Date("2026-12-13T18:40:00-05:00")).text, "de hace 40m");
assert.strictEqual(f.staleFlag({ ok: true, captured_at: cap }, 0, new Date("2026-12-13T18:59:00-05:00")), null);
assert.strictEqual(f.staleFlag({ ok: true, captured_at: cap }, 0, new Date("2026-12-13T20:00:00-05:00")).text, "de hace 2h");

// Sin datos
const empty = f.computeOverviewKpis({ antigravity: null, claude: null }, {}, now);
assert.ok(empty.every((x) => x.value === "—" && x.sub === "Pendiente de la próxima captura"));
assert.strictEqual(f.summarizeOverviewBanner(empty).items.length, 0);
"""


def test_frontend_kpi_strip_redesign() -> None:
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parent
    app_js = root / "static" / "app.js"
    styles_css = (root / "static" / "styles.css").read_text(encoding="utf-8")
    app_js_text = app_js.read_text(encoding="utf-8")
    res = subprocess.run(
        ["node", "-e", _NODE_KPI_STRIP, str(app_js)],
        capture_output=True,
        text=True,
        env=dict(os.environ, TZ="America/Bogota"),
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout

    assert ".overview-disclosure" in styles_css
    assert ".overview-summary" in styles_css
    assert ".overview-grid" in styles_css
    assert "dashboard-overview-open" in app_js_text

    client = TestClient(app)
    assert 'id="overview-strip"' in client.get("/").text


def test_kpi_strip_is_at_the_end_of_the_dashboard() -> None:
    html = TestClient(app).get("/").text
    strip = html.index('id="overview-strip"')
    assert strip > html.index('id="claude-stats-section"')
    assert strip > html.index('id="trend-section"')
    assert strip < html.index('id="config-modal"')


def test_preserve_last_claude_stats() -> None:
    prev = {
        "provider": "claude",
        "ok": True,
        "captured_at": "2026-12-13T16:00:00-05:00",
        "parsed": {
            "limits": [],
            "stats": {
                "total_tokens": "3.6b",
                "current_streak": "1 day",
                "raw_stats": "Total tokens: 3.6b",
            },
        },
    }
    failed_new = {
        "provider": "claude",
        "ok": False,
        "captured_at": "2026-12-13T18:00:00-05:00",
        "error": "timeout",
        "parsed": {"limits": [], "stats": None},
    }
    merged = preserve_last_claude_stats(failed_new, prev)
    assert merged["parsed"]["stats"]["total_tokens"] == "3.6b"
    assert merged["parsed"]["stats"]["cached"] is True
    assert merged["parsed"]["stats"]["cached_at"] == "2026-12-13T16:00:00-05:00"
    # No muta el diccionario original
    assert failed_new["parsed"]["stats"] is None

    # Si la nueva captura sí trae stats frescos, no se sobrescriben
    fresh_new = {
        "provider": "claude",
        "ok": True,
        "captured_at": "2026-12-13T18:15:00-05:00",
        "parsed": {
            "limits": [],
            "stats": {"total_tokens": "3.7b", "current_streak": "2 days"},
        },
    }
    kept = preserve_last_claude_stats(fresh_new, prev)
    assert kept["parsed"]["stats"]["total_tokens"] == "3.7b"
    assert "cached" not in kept["parsed"]["stats"]


_NODE_QUOTA_FOCUS = r"""
const assert = require("assert");
require(process.argv[1]);
const f = globalThis.__dashboardFormatters;
const base = "2026-12-19T13:35:00-05:00";
const now = new Date(base);
const agy = (groups) => ({ ok: true, captured_at: base, parsed: { groups } });
const claude = (limits) => ({ ok: true, captured_at: base, parsed: { limits } });

// Caso de la captura de la Vista: Claude al 100 % reinicia antes, pero lo
// importante es el 3,2 % semanal de Antigravity.
const vista = {
  antigravity: agy([
    { name: "GEMINI MODELS", limits: [
      { label: "Weekly Limit Remaining", remaining_pct: 3.2, used_pct: 96.8, reset_text: "Refreshes in 1d 1h 19m" },
      { label: "Five Hour Limit Remaining", remaining_pct: 100, used_pct: 0, reset_text: "Quota available" },
    ] },
    { name: "CLAUDE AND GPT MODELS", limits: [
      { label: "Weekly Limit Remaining", remaining_pct: 100, used_pct: 0, reset_text: "Quota available" },
    ] },
  ]),
  claude: claude([
    { label: "Current session", remaining_pct: 100, used_pct: 0, reset_text: "Resets 6:30pm (America/Bogota) · 4m of 5h" },
    { label: "Current week (all models)", remaining_pct: 100, used_pct: 0, reset_text: "Resets Dec 24, 6pm (America/Bogota) · day 2 of 7" },
  ]),
};
const focus = f.computeQuotaFocus(vista, now);
assert.strictEqual(focus.state, "focus");
assert.strictEqual(focus.level, "critical");
assert.strictEqual(focus.tone, "danger");
assert.strictEqual(focus.providerKey, "antigravity");
assert.strictEqual(focus.groupName, "Modelos Gemini");
assert.strictEqual(focus.limitLabel, "Límite semanal");
assert.strictEqual(focus.remainingPct, 3.2);
assert.strictEqual(focus.durationText, "1 día 1h");
assert.strictEqual(f.nextResetRefreshTarget(focus), "antigravity");

// El próximo reinicio ya no anuncia límites al 100 % (no devuelven nada)
assert.strictEqual(f.computeNextReset({ claude: vista.claude }, now).state, "available");
const nr = f.computeNextReset(vista, now);
assert.strictEqual(nr.providerKey, "antigravity");

// Título y favicon reflejan el aviso
const title = f.computeDocumentTitle(focus);
assert.ok(title.startsWith("⚠ 3,2% Antigravity Gemini · semanal"), title);
assert.ok(title.endsWith("Uso de Tokens · /usage"), title);
const svg = f.buildFaviconSvg(focus);
assert.ok(svg.includes('fill="#ef4444"'), svg);
assert.ok(svg.includes(">3</text>"), svg);
assert.strictEqual(f.computeDocumentTitle({ state: "focus", level: "ok", tone: "ok", remainingPct: 80 }), "Uso de Tokens · /usage");
assert.ok(f.computeDocumentTitle({ state: "expired" }).startsWith("↻"));
assert.ok(f.buildFaviconSvg({ state: "available" }).includes("#22c55e"));
assert.ok(!f.buildFaviconSvg({ state: "none" }).includes("<text"));

// Nivel según el % disponible
const lvl = (rem) => f.computeQuotaFocus({ claude: claude([{ label: "Current session", remaining_pct: rem, reset_text: "Resets in 2h" }]) }, now).level;
assert.strictEqual(lvl(9.9), "critical");
assert.strictEqual(lvl(15), "low");
assert.strictEqual(lvl(35), "warn");
assert.strictEqual(lvl(80), "ok");

// Empate en % disponible: gana el que se recupera antes
const tie = f.computeQuotaFocus({
  antigravity: agy([{ name: "GEMINI MODELS", limits: [{ label: "Weekly Limit Remaining", remaining_pct: 40, reset_text: "Refreshes in 50h" }] }]),
  claude: claude([{ label: "Current session", remaining_pct: 40, reset_text: "Resets in 2h" }]),
}, now);
assert.strictEqual(tie.providerKey, "claude");

// Sin consumo en ningún límite -> available; sin límites -> none
assert.strictEqual(f.computeQuotaFocus({ claude: vista.claude }, now).state, "available");
assert.strictEqual(f.computeQuotaFocus({}, now).state, "none");

// Una captura vieja (reinicio ya cumplido) sigue teniendo prioridad
const expired = f.computeQuotaFocus({
  claude: claude([{ label: "Current session", remaining_pct: 50, reset_text: "Resets in 1h" }]),
}, new Date("2026-12-19T15:00:00-05:00"));
assert.strictEqual(expired.state, "expired");

// Sin hora de reinicio en la captura: se muestra igual, sin duración
const noReset = f.computeQuotaFocus({ claude: claude([{ label: "Current session", remaining_pct: 30, reset_text: "" }]) }, now);
assert.strictEqual(noReset.state, "focus");
assert.strictEqual(noReset.durationText, null);

// Notificación: solo los que acaban de cruzar el umbral, sin repetir
const d1 = f.diffCriticalLimits(vista, []);
assert.strictEqual(d1.fresh.length, 1);
assert.ok(d1.fresh[0].text.includes("3,2% disponible"), d1.fresh[0].text);
const d2 = f.diffCriticalLimits(vista, d1.notified);
assert.strictEqual(d2.fresh.length, 0);
// Se recupera (captura buena por encima del umbral): se olvida para volver a avisar
const healthyAgy = agy([{ name: "GEMINI MODELS", limits: [
  { label: "Weekly Limit Remaining", remaining_pct: 100, reset_text: "Quota available" },
] }]);
const recovered = f.diffCriticalLimits({ antigravity: healthyAgy, claude: vista.claude }, d1.notified);
assert.deepStrictEqual(recovered.notified, []);
assert.strictEqual(f.diffCriticalLimits(vista, recovered.notified).fresh.length, 1);
const failedSnap = { antigravity: { ...vista.antigravity, ok: false } };
assert.strictEqual(f.diffCriticalLimits(failedSnap, []).fresh.length, 0);
// Una captura fallida (sin límites) no olvida el aviso: no se repite después
const failedEmpty = { antigravity: { ok: false, captured_at: base, parsed: null }, claude: vista.claude };
const d3 = f.diffCriticalLimits(failedEmpty, d1.notified);
assert.deepStrictEqual(d3.notified, d1.notified);
assert.strictEqual(f.diffCriticalLimits(vista, d3.notified).fresh.length, 0);

// Formatos compactos de las tarjetas
assert.strictEqual(f.formatCodeChanges("710 lines added, 12 lines removed"), "+710 / −12");
assert.strictEqual(f.formatCodeChanges("1,204 lines added, 0 lines removed"), "+1204 / −0");
assert.strictEqual(f.formatCodeChanges("1 line added"), "+1 / −0");
assert.strictEqual(f.formatCodeChanges(""), "—");
assert.strictEqual(f.formatCodeChanges("algo raro"), "algo raro");
assert.strictEqual(f.formatElapsedSeconds(11.27), "11 s");
assert.strictEqual(f.formatElapsedSeconds(0.2), "1 s");
assert.strictEqual(f.formatElapsedSeconds(undefined), "—");

// Chips de modelos: hasta 3 en línea, con más se pliegan
const few = f.renderModelChips(["Claude Opus 5.5", "Claude Sonnet 5.5"], "k");
assert.ok(!few.includes("<details"), few);
const many = f.renderModelChips(["a", "b", "c", "d", "e", "f"], "agy-models-0");
assert.ok(many.includes('<details class="models-disclosure" data-key="agy-models-0">'), many);
assert.ok(many.includes(">6 modelos</summary>"), many);
assert.strictEqual(f.renderModelChips([], "k"), "");
"""


def test_frontend_quota_focus_alerts_and_compact_formats() -> None:
    import subprocess
    from pathlib import Path

    app_js = Path(__file__).resolve().parent / "static" / "app.js"
    res = subprocess.run(
        ["node", "-e", _NODE_QUOTA_FOCUS, str(app_js)],
        capture_output=True,
        text=True,
        env=dict(os.environ, TZ="America/Bogota"),
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout


def test_browser_prefs_lumina_toggle_and_critical_state() -> None:
    from pathlib import Path

    static = Path(__file__).resolve().parent / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    css = (static / "styles.css").read_text(encoding="utf-8")
    lumina = (static / "lumina.js").read_text(encoding="utf-8")
    app_js = (static / "app.js").read_text(encoding="utf-8")

    # Preferencias de este navegador en el modal
    assert 'id="pref-lumina"' in html
    assert 'id="pref-lumina-keys"' in html
    assert 'id="pref-notify"' in html
    assert 'aria-describedby="lumina-hint"' in html
    # Lumina oculta desde el primer pintado (antes de cargar el CSS)
    head = html.split('<link rel="stylesheet"', 1)[0]
    assert 'localStorage.getItem("dashboard-lumina") === "off"' in head
    assert '[data-lumina="off"] .lumina-companion' in css
    # Sus atajos de teclado no actúan si está oculta
    assert 'document.documentElement.dataset.lumina === "off"' in lumina
    # Ni sonidos: al despertar (actividad o actualización) no debe sonar oculta
    chime = lumina.split("function playHarmonicChime", 1)[1].split("try {", 1)[0]
    assert 'dataset.lumina === "off"' in chime
    # Estado crítico con texto y estilo propios
    assert '"critical"' in lumina and "¡cuota crítica!" in lumina
    assert '.lumina-companion[data-quota="critical"]' in css
    # La barra superior: botón solo icono y estilos por nivel de urgencia
    assert 'class="btn btn-secondary btn-sm btn-icon-only"' in html
    assert '.next-reset-bar[data-level="critical"]' in css
    assert "renderQuotaFocus();" in app_js


_NODE_LUMINA_BEHAVIOR = r"""
const assert = require("assert");
const fs = require("fs");
const vm = require("vm");

// Primero cargamos app.js en un entorno sin document para obtener los helpers puros
require(process.argv[1]);
const f = globalThis.__dashboardFormatters;

// Reloj y temporizadores falsos
let nowMs = 0;
let nextId = 1;
const timers = new Map();
const rafs = new Map();
let nextRafId = 1;

function fakeSetTimeout(fn, ms = 0) {
  const id = nextId++;
  timers.set(id, { id, fn, at: nowMs + ms, interval: null });
  return id;
}
function fakeClearTimeout(id) {
  timers.delete(id);
}
function fakeSetInterval(fn, ms = 0) {
  const id = nextId++;
  timers.set(id, { id, fn, at: nowMs + ms, interval: ms });
  return id;
}
function fakeClearInterval(id) {
  timers.delete(id);
}
function advanceTimers(deltaMs) {
  const target = nowMs + deltaMs;
  let guard = 0;
  while (guard++ < 500) {
    let soonest = null;
    for (const t of timers.values()) {
      if (t.at <= target && (!soonest || t.at < soonest.at)) soonest = t;
    }
    if (!soonest) break;
    nowMs = soonest.at;
    if (soonest.interval !== null) {
      soonest.at = nowMs + soonest.interval;
    } else {
      timers.delete(soonest.id);
    }
    soonest.fn();
  }
  nowMs = target;
}
function fakeRaf(fn) {
  const id = nextRafId++;
  rafs.set(id, fn);
  return id;
}
function fakeCancelRaf(id) {
  rafs.delete(id);
}

// DOM mínimo
function makeClassList() {
  const s = new Set();
  return {
    add: (...cs) => cs.forEach((c) => s.add(c)),
    remove: (...cs) => cs.forEach((c) => s.delete(c)),
    contains: (c) => s.has(c),
  };
}
function makeEmitter() {
  const map = new Map();
  return {
    addEventListener(type, fn) {
      if (!map.has(type)) map.set(type, []);
      map.get(type).push(fn);
    },
    dispatchEvent(evt) {
      const list = map.get(evt.type) || [];
      for (const fn of list) fn(evt);
    },
  };
}
function makeEl(id, tag = "div") {
  const attrs = new Map();
  const emitter = makeEmitter();
  const dataset = {};
  const styleProps = new Map();
  let rectCalls = 0;
  const node = {
    id,
    tagName: tag.toUpperCase(),
    textContent: "",
    innerHTML: "",
    hidden: false,
    title: "",
    dataset,
    classList: makeClassList(),
    style: {
      setProperty(k, v) { styleProps.set(k, v); },
      getPropertyValue(k) { return styleProps.get(k) || ""; },
    },
    children: [],
    appendChild(child) { this.children.push(child); return child; },
    remove() {},
    contains(other) { return other === node; },
    closest() { return null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    setAttribute(k, v) { attrs.set(k, String(v)); },
    removeAttribute(k) {
      attrs.delete(k);
      if (k.startsWith("data-")) {
        const key = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        delete dataset[key];
      }
    },
    getBoundingClientRect() {
      rectCalls++;
      return { left: 100, top: 20, width: 120, height: 50, right: 220, bottom: 70 };
    },
    get _rectCalls() { return rectCalls; },
    resetRectCalls() { rectCalls = 0; },
    ...emitter,
  };
  return node;
}

const elements = {
  "lumina-companion": makeEl("lumina-companion", "div"),
  "lumina-creature": makeEl("lumina-creature", "div"),
  "lumina-trigger": makeEl("lumina-trigger", "div"),
  "lumina-vibe": makeEl("lumina-vibe", "span"),
  "lumina-bursts": makeEl("lumina-bursts", "div"),
  "lumina-speech-bubble": makeEl("lumina-speech-bubble", "div"),
  "lumina-speech-text": makeEl("lumina-speech-text", "span"),
  "lumina-speech-action": makeEl("lumina-speech-action", "button"),
  "btn-lumina-advice": makeEl("btn-lumina-advice", "button"),
  "btn-lumina-feed": makeEl("btn-lumina-feed", "button"),
  "btn-lumina-mute": makeEl("btn-lumina-mute", "button"),
  "lumina-accessory": makeEl("lumina-accessory", "div"),
};
elements["lumina-speech-action"].hidden = true;
elements["lumina-companion"].contains = (n) => Object.values(elements).includes(n);

const store = new Map();
const localStorageMock = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
};

const winEmitter = makeEmitter();
const docEmitter = makeEmitter();
const docEl = { dataset: {} };
const documentMock = {
  documentElement: docEl,
  visibilityState: "visible",
  activeElement: null,
  getElementById: (id) => elements[id] || null,
  createElement: (tag) => makeEl("", tag),
  ...docEmitter,
};
const windowMock = {
  innerWidth: 1280,
  innerHeight: 800,
  localStorage: localStorageMock,
  matchMedia: () => ({ matches: false }),
  AudioContext: null,
  ...winEmitter,
};

const sandbox = {
  window: windowMock,
  document: documentMock,
  localStorage: localStorageMock,
  setTimeout: fakeSetTimeout,
  clearTimeout: fakeClearTimeout,
  setInterval: fakeSetInterval,
  clearInterval: fakeClearInterval,
  requestAnimationFrame: fakeRaf,
  cancelAnimationFrame: fakeCancelRaf,
  Date,
  Math,
  Array,
  Object,
  Number,
  String,
  Boolean,
  Set,
  Map,
  console,
  navigator: {},
};
vm.createContext(sandbox);
const luminaSrc = fs.readFileSync(process.argv[2], "utf8");
vm.runInContext(luminaSrc, sandbox, { filename: "lumina.js" });

const state = { snapshots: { antigravity: null, claude: null }, trendPoints: [] };
const announcements = [];
const actions = [];
let busyFlag = false;

const lumina = windowMock.setupLumina({
  state,
  el: (id) => elements[id] || null,
  setText: (n, t) => { if (n) n.textContent = String(t ?? ""); },
  isRefreshing: () => busyFlag,
  isModalOpen: () => false,
  generateLuminaAdvice: f.generateLuminaAdvice,
  buildLuminaAdvice: f.buildLuminaAdvice,
  computeLuminaStatus: f.computeLuminaStatus,
  formatPct: f.formatPct,
  announce: (msg) => announcements.push(msg),
  getTrendPoints: () => state.trendPoints,
  onAction: (provider) => actions.push(provider),
});

const companion = elements["lumina-companion"];
const creature = elements["lumina-creature"];
const trigger = elements["lumina-trigger"];
const bubble = elements["lumina-speech-bubble"];
const speechText = elements["lumina-speech-text"];
const speechAction = elements["lumina-speech-action"];
const adviceBtn = elements["btn-lumina-advice"];

function makeKeyEvent(key, target = null) {
  const evt = {
    type: "keydown",
    key,
    target,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    repeat: false,
    defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() {},
  };
  return evt;
}

// 1. El cambio de tema no rompe el ciclo autónomo de micro-expresiones
lumina.onThemeChanged("dark");
assert.strictEqual(creature.dataset.mood, "starry");
advanceTimers(3300);
assert.strictEqual(creature.dataset.mood, undefined, "starry debía limpiarse tras 3,2 s");
// Avanza hasta 14 s (el delay de scheduleNextMood es 6-13 s)
const validMoods = ["curious-left", "curious-right", "wink", "happy"];
let sawMood = false;
for (let i = 0; i < 140; i++) {
  advanceTimers(100);
  if (validMoods.includes(creature.dataset.mood)) {
    sawMood = true;
    break;
  }
}
assert.ok(sawMood, "El ciclo de micro-expresiones debió continuar tras cambiar de tema");
// Dejar terminar el mood actual
advanceTimers(2000);
lumina.hideSpeech();

// 2. Acceso por teclado: Enter en botón hijo no hace saltar a Lumina; Enter en trigger sí
const childEnter = makeKeyEvent("Enter", adviceBtn);
trigger.dispatchEvent(childEnter);
assert.strictEqual(childEnter.defaultPrevented, false, "Enter en botón hijo no debe prevenirse");
assert.strictEqual(creature.classList.contains("is-jumping"), false);

const triggerEnter = makeKeyEvent("Enter", trigger);
trigger.dispatchEvent(triggerEnter);
assert.strictEqual(triggerEnter.defaultPrevented, true, "Enter en trigger debe prevenirse");
assert.strictEqual(creature.classList.contains("is-jumping"), true);
advanceTimers(800);
assert.strictEqual(creature.classList.contains("is-jumping"), false);
// Dejar vencer los timers transitorios de partículas (950 ms) y vibe (2400 ms)
advanceTimers(1700);
assert.ok(timers.size >= 2, "Antes de ocultar deben estar activos moodTimer y sleepTimer");

// 3. Pausa cuando está oculta y caché de getBoundingClientRect
docEl.dataset.lumina = "off";
lumina.syncActivity();
assert.strictEqual(timers.size, 0, "Con Lumina oculta no deben quedar moodTimer ni sleepTimer activos");
companion.resetRectCalls();
windowMock.dispatchEvent({ type: "pointermove", clientX: 200, clientY: 100 });
assert.strictEqual(companion._rectCalls, 0, "Oculta no debe medir getBoundingClientRect");

delete docEl.dataset.lumina;
lumina.syncActivity();
assert.ok(timers.size >= 2, "Al volver a mostrarse debe reanudar moodTimer y sleepTimer");
companion.resetRectCalls();
windowMock.dispatchEvent({ type: "pointermove", clientX: 200, clientY: 100 });
windowMock.dispatchEvent({ type: "pointermove", clientX: 240, clientY: 120 });
assert.strictEqual(companion._rectCalls, 1, "Debe cachear getBoundingClientRect entre movimientos");
windowMock.dispatchEvent({ type: "resize" });
windowMock.dispatchEvent({ type: "pointermove", clientX: 260, clientY: 130 });
assert.strictEqual(companion._rectCalls, 2, "resize debe invalidar el rect cacheado");

// También pausar con la pestaña en segundo plano
documentMock.visibilityState = "hidden";
docEmitter.dispatchEvent({ type: "visibilitychange" });
assert.strictEqual(timers.size, 0, "En pestaña oculta deben pausarse los timers");
documentMock.visibilityState = "visible";
docEmitter.dispatchEvent({ type: "visibilitychange" });
assert.ok(timers.size >= 2);

// 4. Avisos proactivos y acción de la burbuja
const nowIso = new Date().toISOString();
const snap = (pct, ok = true) => ({
  ok,
  captured_at: nowIso,
  parsed: ok ? { limits: [{ label: "5-hour limit", reset_text: "Resets in 3h", remaining_pct: pct }] } : null,
});

// Primera lectura: estado inicial, no debe hablar sola
lumina.hideSpeech();
announcements.length = 0;
state.snapshots = { claude: snap(85), antigravity: null };
lumina.syncState();
assert.strictEqual(bubble.classList.contains("is-visible"), false, "El primer estado no debe anunciarse");

// Cambio a cuota crítica (5%): debe abrir burbuja y anunciar
state.snapshots = { claude: snap(5), antigravity: null };
lumina.syncState();
assert.strictEqual(bubble.classList.contains("is-visible"), true, "Debe hablar al cruzar a crítico");
assert.ok(speechText.textContent.includes("Cuota crítica"), speechText.textContent);
assert.ok(announcements.length >= 1, "Debe anunciar el consejo crítico");

// Recuperación a 90%
announcements.length = 0;
state.snapshots = { claude: snap(90), antigravity: null };
lumina.syncState();
assert.strictEqual(bubble.classList.contains("is-visible"), true);
assert.ok(speechText.textContent.includes("¡Cuota recuperada!"), speechText.textContent);
assert.ok(announcements.some((m) => m.includes("¡Cuota recuperada!")));

// Error en Claude: aparece botón de acción y al pulsarlo llama onAction("claude") y oculta la burbuja
state.snapshots = { claude: snap(0, false), antigravity: null };
lumina.syncState();
assert.strictEqual(speechAction.hidden, false, "Debe mostrarse el botón de acción ante error");
assert.strictEqual(speechAction.textContent, "Reintentar Claude Code");
speechAction.dispatchEvent({ type: "click", stopPropagation() {} });
assert.deepStrictEqual(actions, ["claude"]);
assert.strictEqual(bubble.classList.contains("is-visible"), false);

// 5. Atajo '?' y desactivar atajos desde Configurar
announcements.length = 0;
const helpEvt = makeKeyEvent("?");
windowMock.dispatchEvent(helpEvt);
assert.strictEqual(helpEvt.defaultPrevented, true);
assert.strictEqual(bubble.classList.contains("is-visible"), true);
assert.ok(speechText.textContent.includes("Atajos:"), speechText.textContent);
assert.ok(announcements.some((m) => m.includes("Atajos:")));

localStorageMock.setItem("dashboard-lumina-keys", "off");
lumina.hideSpeech();
const cEvt = makeKeyEvent("c");
const qEvt = makeKeyEvent("?");
windowMock.dispatchEvent(cEvt);
windowMock.dispatchEvent(qEvt);
assert.strictEqual(cEvt.defaultPrevented, false);
assert.strictEqual(qEvt.defaultPrevented, false);
assert.strictEqual(bubble.classList.contains("is-visible"), false);
"""


def test_lumina_behavior_and_regressions() -> None:
    import subprocess
    from pathlib import Path

    static = Path(__file__).resolve().parent / "static"
    res = subprocess.run(
        ["node", "-e", _NODE_LUMINA_BEHAVIOR, str(static / "app.js"), str(static / "lumina.js")],
        capture_output=True,
        text=True,
        env=dict(os.environ, TZ="America/Bogota"),
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout


def test_festive_theme_is_optional_and_keeps_quota_colors() -> None:
    client = TestClient(app)
    html = client.get("/").text
    css = client.get("/static/festive.css").text
    # La temporada se decide antes de cargar el CSS (sin destello)
    assert 0 <= html.find("/static/seasons.js") < html.find('href="/static/styles.css')
    assert 'id="pref-festive"' in html
    assert client.get("/static/seasons.js").status_code == 200
    festive_js = client.get("/static/festive.js").text
    for season in ("ano-nuevo", "san-valentin", "carnaval", "halloween", "difuntos", "navidad"):
        assert f'[data-festive="{season}"]' in css
        assert season in festive_js
    # La decoración no puede alterar los colores que informan del estado
    assert not re.search(r"--(ok|warn|danger|bar-\w+|tok-[\w-]+|agy-dot|claude-dot)\s*:", css)
    assert "prefers-reduced-motion: reduce" in css


def test_festive_season_by_date() -> None:
    import shutil
    import subprocess
    from pathlib import Path

    import pytest

    node = shutil.which("node")
    if not node:
        pytest.skip("node no disponible")
    seasons_js = Path(__file__).resolve().parent / "static" / "seasons.js"
    nights = {
        "2026-12-04T12:00": 0,
        "2026-12-04T20:00": 1,
        "2026-12-08T20:00": 5,
        "2026-12-12T12:00": 8,
        "2026-12-12T20:00": 0,
        "2027-12-24T20:00": 1,
    }
    expected = {
        "2026-12-21": "navidad",
        "2026-12-29": "navidad",
        "2026-12-30": "ano-nuevo",
        "2027-01-02": "ano-nuevo",
        "2027-01-03": None,
        "2027-02-07": None,
        "2027-02-08": "carnaval",
        "2027-02-09": "carnaval",
        "2027-02-10": "san-valentin",
        "2027-02-14": "san-valentin",
        "2027-02-15": None,
        "2028-02-28": "carnaval",
        "2028-02-29": "carnaval",
        "2029-02-12": "carnaval",  # dentro de San Valentín: gana la más corta
        "2027-10-23": None,
        "2027-10-24": "halloween",
        "2027-10-31": "halloween",
        "2027-11-01": "difuntos",
        "2027-11-02": "difuntos",
        "2027-11-03": None,
        "2027-11-30": None,
        "2027-12-01": "navidad",
        "2027-12-31": "ano-nuevo",  # también es Janucá
        "2013-11-28": "navidad",  # Janucá en noviembre
    }
    script = f"""
require({json.dumps(str(seasons_js))});
const s = dashboardSeasons;
console.log(JSON.stringify({{
  nights: {json.dumps(list(nights))}.map((d) => s.hanukkahNight(new Date(d))),
  seasons: {json.dumps(list(expected))}.map((d) => s.seasonForDate(new Date(d + "T12:00"))),
  prefs: ["off", "halloween", "on", null].map((p) => s.resolveSeason(p, new Date("2026-12-21T12:00"))),
}}));
"""
    out = subprocess.run(
        [node, "-e", script],
        capture_output=True,
        text=True,
        check=True,
        env=dict(os.environ, TZ="America/Guayaquil"),
    )
    data = json.loads(out.stdout)
    assert data["nights"] == list(nights.values())
    assert dict(zip(expected, data["seasons"])) == expected
    assert data["prefs"] == [None, "halloween", "navidad", "navidad"]


def test_antigravity_group_name_drops_conversation_text() -> None:
    sample = """
└ Models & Quota
GEMINI MODELStaron las tres mejoras para el resumen
Models within this group: Gemini Pro
Weekly Limit Remaining
[████] 82.22%
Refreshes in 164h 3m
CLAUDE AND GPT MODELS
Models within this group: Claude Opus 5.5
Weekly Limit Remaining
[████] 50.00%
Quota available
"""
    parsed = parse_antigravity_usage(sample)
    assert [g["name"] for g in parsed["groups"]] == ["GEMINI MODELS", "CLAUDE AND GPT MODELS"]
    series = collectors.history_series({"provider": "antigravity", "ok": True, "parsed": parsed})
    assert series[0]["key"] == "antigravity:gemini-models:weekly"
    assert collectors._clean_group_name("OTHER THINGS y texto privado") == "OTHER THINGS"
    assert collectors._clean_group_name("texto privado") == "OTHER MODELS"


def test_weekly_limits_of_any_model_are_kept_apart() -> None:
    kinds = {
        "Current week (all models)": "weekly",
        "Current week (Opus)": "weekly_opus",
        "Current week (Sonnet only)": "weekly_sonnet",
        "Current week (Fable)": "weekly_fable",
        "Current week (Fable 5.2)": "weekly_fable_5_2",
        "Weekly Limit Remaining": "weekly",
        "Current session": "five_hour",
    }
    assert {k: collectors._history_kind(k) for k in kinds} == kinds
    assert collectors._translate_claude_limit("Current week (Fable)") == "Límite semanal (Fable)"
    assert collectors._translate_claude_limit("Current week (all models)") == "Límite semanal"


def test_broken_config_is_reported_and_backed_up() -> None:
    client = TestClient(app)
    assert client.get("/api/status").json()["config_problem"] is None
    broken = '{"claude_session_id": "abc-123", roto'
    collectors.CONFIG_PATH.write_text(broken, encoding="utf-8")
    assert "config.json" in client.get("/api/status").json()["config_problem"]

    assert client.post("/api/config", json={"auto_refresh_seconds": 300}).status_code == 200
    backups = list(collectors.CONFIG_PATH.parent.glob("isolated-config.json.bak-*"))
    assert [b.read_text(encoding="utf-8") for b in backups] == [broken]
    assert client.get("/api/status").json()["config_problem"] is None
    # Un config.json sano no genera copias
    assert client.post("/api/config", json={"auto_refresh_seconds": 60}).status_code == 200
    assert len(list(collectors.CONFIG_PATH.parent.glob("isolated-config.json.bak-*"))) == 1


def test_history_csv_and_favicon() -> None:
    client = TestClient(app)
    collectors.append_history(
        {
            "provider": "claude",
            "ok": True,
            "captured_at": collectors._now_iso(),
            "parsed": {"limits": [{"label": "Current session", "remaining_pct": 88.0}]},
        }
    )
    res = client.get("/api/history.csv")
    assert res.status_code == 200 and "attachment" in res.headers["content-disposition"]
    rows = res.content.decode("utf-8-sig").splitlines()
    assert rows[0] == "captura,proveedor,grupo,limite,disponible_pct"
    assert rows[1].endswith(",claude,CLAUDE CODE,five_hour,88.0") and len(rows) == 2
    assert client.get("/favicon.ico").headers["content-type"].startswith("image/svg+xml")


def test_exhaustion_forecast() -> None:
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        pytest.skip("node no disponible")
    app_js = Path(__file__).resolve().parent / "static" / "app.js"
    # Las claves de JS deben coincidir con las que guarda Python
    labels = [
        ("antigravity", "GEMINI MODELS", "Weekly Limit Remaining"),
        ("antigravity", "CLAUDE AND GPT MODELS", "Five Hour Limit Remaining"),
        ("claude", "CLAUDE CODE", "Current session"),
        ("claude", "CLAUDE CODE", "Current week (all models)"),
        ("claude", "CLAUDE CODE", "Current week (Sonnet only)"),
        ("claude", "CLAUDE CODE", "Current week (Fable 5.2)"),
    ]
    expected_keys = [
        f"{p}:{collectors._slug(g)}:{collectors._history_kind(lbl)}" for p, g, lbl in labels
    ]
    script = f"""
require({json.dumps(str(app_js))});
const f = globalThis.__dashboardFormatters;
const H = 3600000, now = Date.parse("2026-12-21T12:00:00Z");
const run = (label, vals, resetH) => {{
  const key = f.historyKey("claude", "", {{ label }});
  const pts = vals.map(([h, v]) => ({{ t: new Date(now + h * H).toISOString(), series: [{{ key, remaining_pct: v }}] }}));
  const eta = f.computeExhaustion(pts, key, {{ label }}, {{ kind: "countdown", targetDate: new Date(now + resetH * H) }}, now);
  return eta === null ? null : Math.round(((eta - now) / H) * 100) / 100;
}};
const S = "Current session", W = "Current week (all models)";
console.log(JSON.stringify({{
  keys: {json.dumps(labels)}.map(([p, g, label]) => f.historyKey(p, g, {{ label }})),
  etas: [
    run(S, [[-1, 60], [0, 30]], 3),              // 30 puntos/h: se agota en 1 h
    run(S, [[-1, 60], [0, 30]], 0.5),            // se reinicia antes
    run(S, [[-1, 60], [0, 59]], 3),              // casi sin consumo
    run(S, [[-0.1, 60], [0, 30]], 3),            // muy pocas muestras
    run(S, [[-1.4, 5], [-1, 100], [0, 60]], 4),  // ignora lo anterior al reinicio
    run(S, [[-1.4, 60], [-0.9, 30]], 3),         // captura vieja
    run(W, [[-12, 50], [0, 38]], 100),           // 1 punto/h: 38 h
    run(W, [[-2, 50], [0, 38]], 100),            // tramo corto para la semana
  ],
}}));
"""
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["keys"] == expected_keys
    assert data["etas"] == [1, None, None, None, 1.5, None, 38, None]


def _fake_capture(screen: str, ok: bool):
    def capture(**kwargs):
        # Como la captura real: solo es correcta si done_check acepta la pantalla
        good = ok and kwargs["done_check"](screen, 1.0)
        return {
            "ok": good,
            "pre_screen": "",
            "screen": screen,
            "extra_screen": "",
            "elapsed_seconds": 1.0,
            "command_display": kwargs["cmd"][0],
            "error": None if good else "tiempo agotado",
        }

    return capture


def _agy_panel(pct: int) -> str:
    return (
        "└ Models & Quota\nGEMINI MODELS\nModels within this group: Gemini Pro\n"
        f"Weekly Limit Remaining\n[██] {pct}%\nRefreshes in 10h 3m\n"
        "↑/↓ Scroll · pgup/pgdown Page · esc Close\n"
    )


def test_failed_claude_capture_does_not_read_conversation(monkeypatch) -> None:
    screen = (
        "  Settings  Status  Config  Usage\n  Current session\n  ███ 97% used\n"
        "  Resets 3:50am (America/Guayaquil)\n  texto privado\n  más texto\n  y más\n❯ /usage\n"
    )
    monkeypatch.setattr(collectors, "capture_cli_usage", _fake_capture(screen, ok=False))
    snap = collectors.collect_claude("", "")
    assert snap["ok"] is False and snap["error"]
    assert snap["parsed"]["limits"] == []
    assert "texto privado" not in json.dumps(snap, ensure_ascii=False)


def test_antigravity_uses_last_panel_and_ignores_conversation(monkeypatch) -> None:
    screen = "historial\n" + _agy_panel(5) + "más conversación\n" + _agy_panel(80)
    monkeypatch.setattr(collectors, "capture_cli_usage", _fake_capture(screen, ok=True))
    snap = collectors.collect_antigravity("", "")
    assert snap["ok"] is True
    assert [l["remaining_pct"] for g in snap["parsed"]["groups"] for l in g["limits"]] == [80.0]
    assert "más conversación" not in snap["parsed"]["raw_panel"]

    # El panel nuevo aún carga: el porcentaje del viejo no lo da por terminado
    loading = _agy_panel(5) + "└ Models & Quota\nLoading...\n"
    monkeypatch.setattr(collectors, "capture_cli_usage", _fake_capture(loading, ok=True))
    assert collectors.collect_antigravity("", "")["ok"] is False

    # Solo hay un panel viejo: el nuevo todavía no se ha abierto
    old = _agy_panel(5) + "respuesta del asistente\n> /usage\n? for shortcuts\n"
    monkeypatch.setattr(collectors, "capture_cli_usage", _fake_capture(old, ok=True))
    snap = collectors.collect_antigravity("", "")
    assert snap["ok"] is False and snap["parsed"]["groups"] == []

    # Pantalla real: bajo el pie queda la línea de estado del CLI
    real = _agy_panel(80) + "\n? for shortcuts            Gemini\n"
    monkeypatch.setattr(collectors, "capture_cli_usage", _fake_capture(real, ok=True))
    assert collectors.collect_antigravity("", "")["ok"] is True

    # Sin panel no se leen cuotas ni se guarda la conversación
    chat = "GEMINI MODELS\nWeekly Limit Remaining\n[██] 5%\ntexto privado\n"
    monkeypatch.setattr(collectors, "capture_cli_usage", _fake_capture(chat, ok=False))
    parsed = collectors.collect_antigravity("", "")["parsed"]
    assert parsed["groups"] == [] and parsed["raw_panel"] == ""


@pytest.mark.parametrize(
    "raw, expected",
    [("5", 30), ("99999999", 86400), ("-3", 0), ('"abc"', 0), ("null", 0), ("1e999", 0), ("900", 900)],
)
def test_hand_edited_auto_refresh_is_bounded(raw, expected) -> None:
    collectors.CONFIG_PATH.write_text(f'{{"auto_refresh_seconds": {raw}}}', encoding="utf-8")
    assert collectors.load_config()["auto_refresh_seconds"] == expected


def test_trend_range_change_discards_stale_response() -> None:
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        pytest.skip("node no disponible")
    trends_js = Path(__file__).resolve().parent / "static" / "trends.js"
    script = f"""
const nodes = {{ "trend-section": {{}}, "trend-meta": {{}}, "trend-body": {{}} }};
const buttons = ["24h", "7d"].map((range) => ({{
  dataset: {{ range }}, setAttribute() {{}}, addEventListener(_, fn) {{ this.click = fn; }},
}}));
let start;
globalThis.CustomEvent = class {{}};
globalThis.localStorage = {{ getItem: () => null, setItem() {{}} }};
globalThis.setInterval = () => 0;
globalThis.document = {{
  getElementById: (id) => nodes[id],
  querySelectorAll: () => buttons,
  addEventListener: (name, fn) => {{ if (name === "DOMContentLoaded") start = fn; }},
  dispatchEvent() {{}},
}};
const pending = [];
globalThis.fetch = (url) => new Promise((resolve) => pending.push({{ url, resolve }}));
const answer = async (i, n) => {{
  pending[i].resolve({{ ok: true, json: async () => ({{ points: Array(n).fill({{ series: [] }}) }}) }});
  await new Promise((r) => setTimeout(r, 5));
}};
require({json.dumps(str(trends_js))});
(async () => {{
  start();
  buttons[1].click();
  await answer(1, 7);
  await answer(0, 2);  // la de 24 h llega tarde
  console.log(JSON.stringify({{ urls: pending.map((p) => p.url), meta: nodes["trend-meta"].textContent }}));
}})();
"""
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["urls"] == ["/api/history?hours=24", "/api/history?hours=168"]
    assert data["meta"] == "7 capturas en los últimos 7 días"


_ELEVEN_JSON = {
    "tier": "starter",
    "character_count": 1174,
    "character_limit": 40000,
    "next_character_count_reset_unix": 1800759478,
    "next_invoice": {"amount_due_cents": 600},
    "open_invoices": ["https://pagos.example/privado"],
}


def _fake_elevenlabs(tmp_path, monkeypatch, body: str) -> None:
    """Pone en PATH un CLI falso: ninguna prueba llama al real."""
    exe = tmp_path / "elevenlabs"
    exe.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")


def test_elevenlabs_reads_credits_and_drops_billing(tmp_path, monkeypatch) -> None:
    _fake_elevenlabs(tmp_path, monkeypatch, f"echo '{json.dumps(_ELEVEN_JSON)}'")
    snap = collectors.collect_elevenlabs()
    assert snap["ok"] is True and snap["error"] is None
    assert snap["parsed"] == {
        "tier": "starter",
        "used": 1174,
        "limit": 40000,
        "remaining_pct": 97.06,
        "used_pct": 2.94,
        "reset_at": "2027-01-24T02:57:58+00:00",
    }
    collectors.save_cache({"elevenlabs": snap})
    assert collectors.load_cache()["elevenlabs"] == snap
    assert collectors.append_history(snap) is False  # no se mezcla con la tendencia


def test_elevenlabs_failures_do_not_leak_output(tmp_path, monkeypatch) -> None:
    for body in (
        "echo https://x.example/?oobCode=secreto; echo secreto >&2; exit 3",
        "echo secreto",
        "echo '{}'",
        "echo '{\"character_count\": 1, \"character_limit\": 0}'",
    ):
        _fake_elevenlabs(tmp_path, monkeypatch, body)
        snap = collectors.collect_elevenlabs()
        assert snap["ok"] is False and snap["error"] and snap["parsed"] is None
        assert "secreto" not in json.dumps(snap)

    monkeypatch.setattr(collectors, "ELEVENLABS_TIMEOUT_SECONDS", 0.3)
    _fake_elevenlabs(tmp_path, monkeypatch, "sleep 30 & sleep 30")
    started = time.monotonic()
    assert "tiempo límite" in collectors.collect_elevenlabs()["error"]
    assert time.monotonic() - started < 5


def test_elevenlabs_without_cli_has_no_card(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    assert collectors.collect_elevenlabs() is None


def test_elevenlabs_is_due() -> None:
    from datetime import datetime, timedelta

    now = datetime.fromisoformat("2027-01-10T12:00:00+00:00")

    def snap(minutes, ok=True, reset="2027-01-24T00:00:00+00:00"):
        at = (now - timedelta(minutes=minutes)).isoformat()
        return {"ok": ok, "captured_at": at, "parsed": {"reset_at": reset} if ok else None}

    due = lambda s: collectors.elevenlabs_is_due(s, now)  # noqa: E731
    assert due(None) and due({"ok": True})
    assert not due(snap(59)) and due(snap(60))
    assert not due(snap(9, ok=False)) and due(snap(10, ok=False))
    assert due(snap(30, reset="2027-01-10T11:45:00+00:00"))  # renovado tras la captura


def test_refresh_all_queries_elevenlabs_once_per_hour(monkeypatch) -> None:
    import app as app_module

    calls = []

    def fake(name):
        def collect(*_args):
            calls.append(name)
            return {"provider": name, "ok": True, "captured_at": collectors._now_iso(), "parsed": {}}

        return collect

    for name in collectors.PROVIDERS:
        monkeypatch.setattr(app_module, f"collect_{name}", fake(name))
    monkeypatch.setattr(app_module, "_CACHE", dict.fromkeys(collectors.PROVIDERS))
    with TestClient(app) as client:
        assert client.post("/api/refresh").json()["snapshots"]["elevenlabs"]["ok"] is True
        client.post("/api/refresh")
        assert (calls.count("claude"), calls.count("elevenlabs")) == (2, 1)
        assert client.post("/api/refresh?provider=elevenlabs").status_code == 200
        assert (calls.count("claude"), calls.count("elevenlabs")) == (2, 2)


def test_elevenlabs_card_text_and_alerts() -> None:
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        pytest.skip("node no disponible")
    app_js = Path(__file__).resolve().parent / "static" / "app.js"
    script = f"""
require({json.dumps(str(app_js))});
const f = globalThis.__dashboardFormatters;
const now = new Date("2026-12-25T12:00:00Z");
const parsed = (pct) => ({{ used: 1174, limit: 40000, remaining_pct: pct, reset_at: "2027-01-24T02:57:58+00:00" }});
const snaps = (pct, ok = true) => ({{ elevenlabs: {{ ok, parsed: ok ? parsed(pct) : null }} }});
const at = now.getTime(), later = Date.parse("2027-01-25T00:00:00Z");
const first = f.diffCriticalLimits(snaps(9), [], at);
console.log(JSON.stringify({{
  card: f.describeElevenlabs(parsed(97.06), now),
  titles: [15, 9].map((p) => f.describeElevenlabs(parsed(p), now).title),
  expired: f.describeElevenlabs(parsed(3), new Date(later)),
  renewed: f.diffCriticalLimits(snaps(3), first.notified, later),
  fresh: first.fresh.map((x) => x.text),
  again: f.diffCriticalLimits(snaps(9), first.notified, at).fresh.length,
  failed: f.diffCriticalLimits(snaps(0, false), first.notified, at).notified,
  recovered: f.diffCriticalLimits(snaps(100), first.notified, at).notified,
  focus: f.computeQuotaFocus(snaps(3), now).state,
}}));
"""
    out = subprocess.run(
        [node, "-e", script],
        capture_output=True,
        text=True,
        check=False,
        env=dict(os.environ, TZ="America/Guayaquil"),
    )
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["card"]["title"] == "Créditos del mes"
    assert data["card"]["elapsedLabel"] == "1.174 de 40.000 usados"
    assert data["card"]["resetText"].startswith("Se reinicia en 29 días 14h · 23 ")
    assert data["titles"] == ["Créditos del mes · Cuota baja", "Créditos del mes · Cuota crítica"]
    # Mes renovado: ni alerta ni % del periodo anterior
    assert data["expired"]["title"] == "Créditos del mes"
    assert data["expired"]["remainingPct"] is None
    assert data["expired"]["resetText"].startswith("Ya se reinició")
    assert data["expired"]["elapsedLabel"].startswith("Mes anterior: ")
    assert data["renewed"] == {"fresh": [], "notified": []}
    assert data["fresh"] == ["ElevenLabs · créditos: 9% disponible"]
    assert data["again"] == 0 and data["failed"] == ["elevenlabs|créditos"]
    assert data["recovered"] == [] and data["focus"] == "none"


def test_claude_panel_without_header_is_rejected(monkeypatch) -> None:
    screen = (
        "charla privada\n  Current session\n  ███ 97% used\n  Resets 3am\n"
        "  Current week (all models)\n  ██ 20% used\n  Resets Dec 31, 6pm\n  Esc to close\n"
    )
    seen = {}

    def capture(**kwargs):
        seen["open"] = kwargs["panel_open_check"](screen)
        return _fake_capture(screen, ok=True)(**kwargs)

    monkeypatch.setattr(collectors, "capture_cli_usage", capture)
    snap = collectors.collect_claude("", "")
    assert snap["ok"] is False and snap["parsed"]["limits"] == []
    assert "charla privada" not in json.dumps(snap)
    assert seen["open"] is True  # el panel está abierto: no se reenvía Enter


def test_elevenlabs_failure_keeps_last_credits() -> None:
    good = {"ok": True, "captured_at": "2027-01-10T10:00:00+00:00", "parsed": {"used": 5}}
    bad = {"ok": False, "captured_at": "2027-01-10T11:00:00+00:00", "error": "x", "parsed": None}
    keep = collectors.preserve_last_elevenlabs
    first = keep(bad, good)
    assert first["ok"] is False and first["error"] == "x"
    assert first["parsed"] == {"used": 5, "cached_at": good["captured_at"]}
    # Varios fallos seguidos: la fecha sigue siendo la del dato bueno
    assert keep({**bad, "captured_at": "2027-01-10T12:00:00+00:00"}, first)["parsed"] == first["parsed"]
    assert keep(good, first) == good and keep(None, good) is None and keep(bad, None) == bad


def test_limit_multiplier_keeps_series_and_label() -> None:
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        pytest.skip("node no disponible")
    app_js = Path(__file__).resolve().parent / "static" / "app.js"
    labels = ["Current session · 2x", "Current week (all models) · 1.5x", "Current week (Opus) · 2x", "Current session"]
    script = f"""
require({json.dumps(str(app_js))});
const f = globalThis.__dashboardFormatters;
console.log(JSON.stringify({json.dumps(labels)}.map((label) =>
  [f.limitMultiplier({{ label }}), f.standardizeLimitLabel({{ label }}), f.historyKey("claude", "", {{ label }})])));
"""
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    rows = json.loads(out.stdout)
    assert [r[0] for r in rows] == ["2x", "1,5x", "2x", ""]
    assert [r[1] for r in rows] == [
        "Límite de 5 horas", "Límite semanal", "Límite semanal (Opus)", "Límite de 5 horas",
    ]
    # La marca no abre una serie nueva en el historial
    assert [r[2] for r in rows] == [f"claude:claude-code:{collectors._history_kind(x)}" for x in labels]


def test_secondary_agy_group_is_deprioritized() -> None:
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parent
    app_js = root / "static" / "app.js"
    trends_js = root / "static" / "trends.js"
    styles_css = (root / "static" / "styles.css").read_text(encoding="utf-8")
    app_js_text = app_js.read_text(encoding="utf-8")

    assert ".secondary-group-disclosure" in styles_css
    assert "secondary-group-disclosure" in app_js_text

    node_script = r"""
const assert = require("assert");
require(process.argv[1]);
require(process.argv[2]);
const f = globalThis.__dashboardFormatters;
const tr = globalThis.__dashboardTrends;

assert.strictEqual(f.isSecondaryAgyGroup("CLAUDE AND GPT MODELS"), true);
assert.strictEqual(f.isSecondaryAgyGroup("Modelos Claude y GPT"), true);
assert.strictEqual(f.isSecondaryAgyGroup("GEMINI MODELS"), false);

const cap = "2026-12-25T23:06:00-05:00";
const now = new Date("2026-12-25T23:14:00-05:00");
const snaps = {
  antigravity: {
    ok: true,
    captured_at: cap,
    parsed: {
      groups: [
        {
          name: "GEMINI MODELS",
          limits: [
            { label: "Five Hour Limit Remaining", remaining_pct: 75.4, reset_text: "Refreshes in 52m" },
            { label: "Weekly Limit Remaining", remaining_pct: 42, reset_text: "Refreshes in 2d 16h" },
          ],
        },
        {
          name: "CLAUDE AND GPT MODELS",
          limits: [
            { label: "Weekly Limit Remaining", remaining_pct: 0, used_pct: 100, reset_text: "Refreshes in 1d 14h" },
          ],
        },
      ],
    },
  },
  claude: {
    ok: true,
    captured_at: cap,
    parsed: {
      limits: [
        { label: "Current session · 2x", remaining_pct: 82, reset_text: "Resets 11:40pm (America/Bogota) · 4h 26m of 5h", window_elapsed_pct: 88.7 },
        { label: "Current week (all models) · 2x", remaining_pct: 67, reset_text: "Resets Dec 31, 6pm (America/Bogota) · day 2 of 7", window_elapsed_pct: 28.6 },
      ],
    },
  },
};

// 1. El 0% de Claude y GPT no domina foco, título ni notificaciones
const focus = f.computeQuotaFocus(snaps, now);
assert.strictEqual(focus.state, "focus");
assert.strictEqual(focus.groupName, "Modelos Gemini");
assert.strictEqual(focus.remainingPct, 42);
assert.strictEqual(focus.level, "warn");
assert.ok(!f.computeDocumentTitle(focus).includes("Claude y GPT"));

const diff = f.diffCriticalLimits(snaps, [], now.getTime());
assert.deepStrictEqual(diff.fresh, []);
assert.deepStrictEqual(diff.notified, []);

// 2. Lumina y el resumen inferior no se ponen críticos/ajustados por Claude y GPT
const status = f.computeLuminaStatus(snaps, now);
assert.notStrictEqual(status.level, "critical");
assert.strictEqual(status.where, "Antigravity · Gemini");
const advice = f.generateLuminaAdvice(snaps, now);
assert.ok(!advice.includes("Claude y GPT"), advice);

const kpis = Object.fromEntries(f.computeOverviewKpis(snaps, { auto_refresh_seconds: 900 }, now).map((x) => [x.key, x]));
assert.strictEqual(kpis.pace.note, "Claude Code");
assert.notStrictEqual(kpis.pace.value, "Ajustado");

// 3. Tendencia: la serie de Claude y GPT se identifica como secundaria
assert.strictEqual(tr.isSecondarySeries({ key: "antigravity:claude-and-gpt-models:weekly" }), true);
assert.strictEqual(tr.isSecondarySeries({ key: "antigravity:claude-and-gpt-models:five_hour" }), true);
assert.strictEqual(tr.isSecondarySeries({ key: "antigravity:gemini-models:weekly" }), false);
assert.strictEqual(tr.isSecondarySeries({ key: "claude:claude-code:weekly" }), false);
"""
    res = subprocess.run(
        ["node", "-e", node_script, str(app_js), str(trends_js)],
        capture_output=True,
        text=True,
        env=dict(os.environ, TZ="America/Bogota"),
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout
