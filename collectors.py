"""Colectores PTY y parsers de /usage para Antigravity CLI y Claude Code."""

from __future__ import annotations

import codecs
import fcntl
import json
import os
import pty
import re
import select
import shutil
import signal
import struct
import tempfile
import termios
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from vt100 import TerminalScreen

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
EXAMPLE_CONFIG_PATH = BASE_DIR / "config.example.json"
CACHE_DIR = BASE_DIR / ".cache"
CACHE_PATH = CACHE_DIR / "last_snapshot.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "antigravity_conversation_id": "",
    "claude_session_id": "",
    "workdir": str(BASE_DIR),
    "auto_refresh_seconds": 0,
}

# Caracteres residuales de barras de progreso en texto limpio
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")

# IDs de conversación/sesión: sin espacios y sin guion inicial (evita que se
# interpreten como opciones de línea de comandos, p. ej. "--dangerously-...").
SESSION_ID_RE = re.compile(r"^(?:[A-Za-z0-9][A-Za-z0-9._:-]{0,127})?$")
AUTO_REFRESH_MIN_SECONDS = 30
AUTO_REFRESH_MAX_SECONDS = 86400


def is_valid_session_id(value: str) -> bool:
    """Indica si un ID es seguro para pasarlo como argumento al CLI."""
    return bool(SESSION_ID_RE.match(value))


def normalize_auto_refresh(secs: int) -> int:
    """0 desactiva; cualquier otro valor se acota a [30 s, 24 h]."""
    if secs <= 0:
        return 0
    return max(AUTO_REFRESH_MIN_SECONDS, min(AUTO_REFRESH_MAX_SECONDS, secs))


def _atomic_write_json(path: Path, payload: Any) -> None:
    """Escribe JSON en un archivo temporal y lo renombra (sin archivos a medias)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def load_config() -> dict[str, Any]:
    """Lee config.json (o config.example.json si existe) o devuelve la configuración por defecto."""
    cfg = dict(DEFAULT_CONFIG)
    target = CONFIG_PATH if CONFIG_PATH.is_file() else (EXAMPLE_CONFIG_PATH if EXAMPLE_CONFIG_PATH.is_file() else None)
    if target is not None:
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    if not cfg.get("workdir") or not os.path.isdir(str(cfg.get("workdir"))):
        cfg["workdir"] = str(BASE_DIR)
    return cfg


def save_config(new_cfg: dict[str, Any]) -> dict[str, Any]:
    """Valida y persiste la configuración en config.json."""
    current = load_config()
    for key in ("antigravity_conversation_id", "claude_session_id"):
        if key in new_cfg:
            value = str(new_cfg[key] or "").strip()
            if not is_valid_session_id(value):
                raise ValueError(f"ID no válido para {key}: {value!r}")
            current[key] = value
    if "workdir" in new_cfg:
        workdir = str(new_cfg["workdir"] or "").strip()
        if workdir:
            resolved = Path(workdir).expanduser().resolve()
            if not resolved.is_dir():
                raise ValueError(f"El directorio no existe: {workdir}")
            current["workdir"] = str(resolved)
    if "auto_refresh_seconds" in new_cfg:
        try:
            secs = int(new_cfg["auto_refresh_seconds"])
            current["auto_refresh_seconds"] = normalize_auto_refresh(secs)
        except (TypeError, ValueError):
            pass

    _atomic_write_json(CONFIG_PATH, current)
    return current


_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Campos con datos personales/estado que ya no se muestran ni deben viajar a /api/status
_PRIVATE_PARSED_KEYS = ("account", "active_status")


def sanitize_raw_panel(text: str) -> str:
    """Quita la línea "Account: ..." y oculta cualquier correo de la captura."""
    lines = [
        line
        for line in (text or "").splitlines()
        if not line.lstrip().lower().startswith("account:")
    ]
    return _EMAIL_RE.sub("[correo oculto]", "\n".join(lines)).strip()


def sanitize_snapshot(snapshot: Any) -> Any:
    """Elimina correo y estado activo de un snapshot (incluidas cachés antiguas)."""
    if not isinstance(snapshot, dict):
        return snapshot
    parsed = snapshot.get("parsed")
    if isinstance(parsed, dict):
        parsed = {k: v for k, v in parsed.items() if k not in _PRIVATE_PARSED_KEYS}
        if isinstance(parsed.get("raw_panel"), str):
            parsed["raw_panel"] = sanitize_raw_panel(parsed["raw_panel"])
        snapshot = {**snapshot, "parsed": parsed}
    return snapshot


def load_cache() -> dict[str, Any]:
    """Carga el último snapshot guardado en disco (saneado)."""
    if not CACHE_PATH.exists():
        return {"antigravity": None, "claude": None}
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "antigravity": sanitize_snapshot(data.get("antigravity")),
                "claude": sanitize_snapshot(data.get("claude")),
            }
    except Exception:
        pass
    return {"antigravity": None, "claude": None}


def save_cache(data: dict[str, Any]) -> None:
    """Guarda en disco el snapshot más reciente."""
    payload = {
        "antigravity": sanitize_snapshot(data.get("antigravity")),
        "claude": sanitize_snapshot(data.get("claude")),
    }
    _atomic_write_json(CACHE_PATH, payload)


def resolve_binary(name: str) -> str:
    """Resuelve la ruta absoluta de un binario CLI."""
    found = shutil.which(name)
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / name
    if candidate.exists() and os.access(candidate, os.X_OK):
        return str(candidate)
    raise FileNotFoundError(
        f"No se encontró el binario '{name}' en PATH ni en {candidate}."
    )


def _invalid_id_result(provider: str, command: str, value: str) -> dict[str, Any]:
    return {
        "provider": provider,
        "ok": False,
        "captured_at": _now_iso(),
        "elapsed_seconds": 0.0,
        "command": command,
        "error": f"ID no válido en config.json: {value!r}. Corrígelo en «Configurar IDs».",
        "parsed": None,
    }


def capture_cli_usage(
    cmd: list[str],
    workdir: str,
    ready_check: Callable[[str], bool],
    done_check: Callable[[str, float], bool],
    panel_open_check: Callable[[str], bool] | None = None,
    max_ready_wait: float = 8.0,
    max_usage_wait: float = 18.0,
    settle_seconds: float = 1.2,
    cols: int = 150,
    rows: int = 55,
) -> dict[str, Any]:
    """Ejecuta un CLI interactivo en un PTY, envía '/usage' y captura la pantalla."""
    started = time.monotonic()
    command_display = " ".join(cmd)

    try:
        binary = resolve_binary(cmd[0])
    except FileNotFoundError as exc:
        return {
            "ok": False,
            "pre_screen": "",
            "screen": "",
            "elapsed_seconds": 0.0,
            "command_display": command_display,
            "error": str(exc),
        }

    exec_cmd = [binary, *cmd[1:]]
    cwd = workdir if workdir and os.path.isdir(workdir) else str(BASE_DIR)

    # El entorno se prepara ANTES del fork: el proceso es multihilo (asyncio.to_thread)
    # y tras fork() el hijo solo debe hacer llamadas simples hasta exec.
    child_env = dict(os.environ)
    child_env.update(
        {"TERM": "xterm-256color", "COLUMNS": str(cols), "LINES": str(rows)}
    )
    child_env.pop("NO_COLOR", None)

    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        pid = os.fork()
    except OSError as exc:
        os.close(master)
        os.close(slave)
        return {
            "ok": False,
            "pre_screen": "",
            "screen": "",
            "elapsed_seconds": round(time.monotonic() - started, 2),
            "command_display": command_display,
            "error": f"No se pudo iniciar el proceso: {exc}",
        }

    if pid == 0:  # pragma: no cover - proceso hijo
        try:
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
            os.dup2(slave, 0)
            os.dup2(slave, 1)
            os.dup2(slave, 2)
            os.close(master)
            if slave > 2:
                os.close(slave)
            os.chdir(cwd)
            os.execve(exec_cmd[0], exec_cmd, child_env)
        finally:
            os._exit(127)

    os.close(slave)

    screen = TerminalScreen(cols=cols, rows=rows)
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    last_data_at = time.monotonic()
    eof = False
    pending = ""  # posible consulta de terminal partida entre dos lecturas

    def _reply(data: bytes) -> None:
        try:
            os.write(master, data)
        except OSError:
            pass

    def _feed_with_queries(text: str) -> None:
        """Alimenta el emulador respondiendo DSR (6n) y DA en su posición exacta."""
        nonlocal pending
        text = pending + text
        pending = ""
        query_re = re.compile(r"\x1b\[(?:6n|0?c)")
        pos = 0
        for m in query_re.finditer(text):
            screen.feed(text[pos : m.start()])
            if m.group(0).endswith("n"):
                cur_r, cur_c = screen.cursor_pos()
                _reply(f"\x1b[{cur_r};{cur_c}R".encode("ascii"))
            else:
                _reply(b"\x1b[?1;2c")
            pos = m.end()
        rest = text[pos:]
        # Retener un ESC final incompleto ("\x1b", "\x1b[", "\x1b[6", "\x1b[0")
        tail = rest[-3:]
        idx = tail.rfind("\x1b")
        if idx != -1 and re.fullmatch(r"\x1b(?:\[[0-9]?)?", tail[idx:]):
            cut = len(rest) - len(tail) + idx
            pending = rest[cut:]
            rest = rest[:cut]
        screen.feed(rest)

    def _read_step(timeout: float = 0.08) -> bool:
        nonlocal last_data_at, eof
        if eof:
            time.sleep(min(timeout, 0.05))
            return False
        r, _, _ = select.select([master], [], [], timeout)
        if not r:
            return False
        try:
            chunk = os.read(master, 65536)
        except OSError:
            chunk = b""  # EIO: el proceso hijo cerró el PTY
        if not chunk:
            eof = True
            return False

        text = decoder.decode(chunk, final=False)
        if text:
            _feed_with_queries(text)
            last_data_at = time.monotonic()
        return True

    def _drain_for(duration: float) -> None:
        end = time.monotonic() + duration
        while time.monotonic() < end and not eof:
            _read_step(min(0.08, max(0.01, end - time.monotonic())))

    pre_screen = ""
    error_msg: str | None = None

    try:
        # Fase 1: Esperar a que la TUI inicial esté lista
        ready_deadline = time.monotonic() + max_ready_wait
        ready_detected = False
        while time.monotonic() < ready_deadline and not eof:
            _read_step(0.08)
            rendered = screen.render()
            if ready_check(rendered):
                ready_detected = True
                _drain_for(0.8)
                break

        pre_screen = screen.render()
        if eof:
            error_msg = "El CLI terminó antes de poder ejecutar /usage."
        elif not ready_detected and not pre_screen.strip():
            error_msg = "El CLI no mostró pantalla inicial dentro del tiempo esperado."

        # Fase 2: Enviar /usage
        if not error_msg:
            os.write(master, b"/usage")
            _drain_for(0.35)
            os.write(master, b"\r")

            # Fase 3: Esperar a que el panel de uso termine de cargarse y se estabilice
            usage_start = time.monotonic()
            usage_deadline = usage_start + max_usage_wait
            retried_enter = False
            done_since: float | None = None
            last_rendered = screen.render()

            while time.monotonic() < usage_deadline and not eof:
                _read_step(0.08)
                current_rendered = screen.render()
                elapsed_usage = time.monotonic() - usage_start

                if current_rendered != last_rendered:
                    last_rendered = current_rendered
                    last_data_at = time.monotonic()

                # Si tras 2s sigue abierto un menú de autocompletado sin panel, reintentar
                # Enter. Nunca si el panel ya está abierto (p. ej. aún cargando), pues
                # el Enter extra podría cerrarlo o activar otra opción.
                panel_open = (
                    panel_open_check(current_rendered)
                    if panel_open_check
                    else done_check(current_rendered, elapsed_usage)
                )
                if (
                    not retried_enter
                    and elapsed_usage > 2.0
                    and not panel_open
                    and (
                        "/usage" in current_rendered
                        or "Navigate" in current_rendered
                        or "Complete" in current_rendered
                    )
                ):
                    retried_enter = True
                    try:
                        os.write(master, b"\r")
                    except OSError:
                        pass

                if done_check(current_rendered, elapsed_usage):
                    if done_since is None:
                        done_since = time.monotonic()
                    if (
                        time.monotonic() - last_data_at >= settle_seconds
                        and time.monotonic() - done_since >= min(0.6, settle_seconds)
                    ):
                        break
                else:
                    done_since = None

        final_screen = screen.render()
        if not error_msg and not done_check(
            final_screen, time.monotonic() - started
        ):
            error_msg = (
                "El CLI terminó antes de mostrar la salida de /usage."
                if eof
                else "No se pudo detectar la salida completa de /usage dentro del tiempo límite."
            )

    except Exception as exc:
        final_screen = screen.render()
        error_msg = f"Error durante la captura PTY: {exc}"
    finally:
        try:
            os.write(master, b"\x1b")
        except OSError:
            pass
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except Exception:
            pass

        wait_deadline = time.monotonic() + 0.35
        exited = False
        while time.monotonic() < wait_deadline:
            try:
                wpid, _ = os.waitpid(pid, os.WNOHANG)
                if wpid == pid:
                    exited = True
                    break
            except ChildProcessError:
                exited = True
                break
            time.sleep(0.05)

        if not exited:
            for killer in (os.killpg, os.kill):  # kill directo por si aún no hizo setsid
                try:
                    killer(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass

        try:
            os.close(master)
        except OSError:
            pass

    elapsed = round(time.monotonic() - started, 2)
    return {
        "ok": error_msg is None,
        "pre_screen": pre_screen,
        "screen": final_screen,
        "elapsed_seconds": elapsed,
        "command_display": command_display,
        "error": error_msg,
    }


def _translate_agy_limit(label: str) -> str:
    lower = label.lower()
    if "weekly" in lower:
        return "Límite semanal"
    if "five hour" in lower or "5-hour" in lower or "5 hour" in lower:
        return "Límite de 5 horas"
    return label


def parse_antigravity_usage(
    screen_text: str, pre_screen: str = ""
) -> dict[str, Any]:
    """Extrae grupos de modelos, cuotas disponibles y tokens de Antigravity CLI."""
    lines = [line.rstrip() for line in screen_text.splitlines()]
    pre_lines = [line.rstrip() for line in pre_screen.splitlines()]

    conversation_tokens: dict[str, str] | None = None

    # Buscar tokens de la conversación en la pantalla previa (y en la final por respaldo)
    tokens_re = re.compile(
        r"([\d.,]+[kKmM]?)\s+in\s*\|\s*([\d.,]+[kKmM]?)\s+out(?:\s*\|\s*([\d.,]+[kKmM]?)\s+thinking)?"
    )

    for line in pre_lines + lines:
        m_tok = tokens_re.search(line.strip())
        if m_tok:
            conversation_tokens = {
                "input": m_tok.group(1),
                "output": m_tok.group(2),
                "thinking": m_tok.group(3) or "",
                "raw": m_tok.group(0),
            }

    # Extraer panel limpio desde "Models & Quota" hasta la barra de navegación inferior
    start_idx = 0
    end_idx = len(lines)
    for idx, line in enumerate(lines):
        if "Models & Quota" in line:
            start_idx = idx
            break

    for idx in range(start_idx + 1, len(lines)):
        stripped = lines[idx].strip()
        if "↑/↓ Scroll" in stripped or "esc Close" in stripped:
            end_idx = idx
            break

    panel_lines = [
        l
        for l in lines[start_idx:end_idx]
        if l.strip() and not l.lstrip().lower().startswith("account:")
    ]
    raw_panel = sanitize_raw_panel("\n".join(panel_lines))

    # Parsear grupos de modelos y sus límites
    groups: list[dict[str, Any]] = []
    current_group: dict[str, Any] | None = None
    i = 0
    while i < len(panel_lines):
        line = panel_lines[i].strip()

        # Inicio de grupo: título en mayúsculas (ej. GEMINI MODELS) o seguido por "Models within this group:"
        next_line = panel_lines[i + 1].strip() if i + 1 < len(panel_lines) else ""
        if (
            next_line.startswith("Models within this group:")
            or (
                line.isupper()
                and len(line) >= 4
                and "MODELS" in line
                and not line.startswith("ACCOUNT")
            )
        ):
            models_list: list[str] = []
            if next_line.startswith("Models within this group:"):
                raw_models = next_line.split(":", 1)[1].strip()
                models_list = [m.strip() for m in raw_models.split(",") if m.strip()]
                i += 1
            current_group = {
                "name": line,
                "models": models_list,
                "limits": [],
            }
            groups.append(current_group)
            i += 1
            continue

        if current_group is not None and "Limit Remaining" in line:
            label = line
            remaining_pct: float | None = None
            reset_text = ""

            # La barra con porcentaje suele estar en la línea siguiente
            if i + 1 < len(panel_lines):
                m_pct = _PERCENT_RE.search(panel_lines[i + 1])
                if m_pct:
                    remaining_pct = round(float(m_pct.group(1)), 2)
                    i += 1

            # Texto de refresco o disponibilidad en la línea posterior
            if i + 1 < len(panel_lines):
                cand = panel_lines[i + 1].strip()
                if cand.startswith("Refreshes in") or cand.startswith("Quota"):
                    reset_text = cand
                    i += 1

            if remaining_pct is not None:
                used_pct = round(max(0.0, 100.0 - remaining_pct), 2)
                current_group["limits"].append(
                    {
                        "label": label,
                        "display_label": _translate_agy_limit(label),
                        "remaining_pct": remaining_pct,
                        "used_pct": used_pct,
                        "reset_text": reset_text,
                    }
                )
        i += 1

    return {
        "conversation_tokens": conversation_tokens,
        "groups": groups,
        "raw_panel": raw_panel,
    }


def collect_antigravity(conversation_id: str, workdir: str) -> dict[str, Any]:
    """Captura y parsea el estado de /usage de Antigravity CLI."""
    conversation_id = (conversation_id or "").strip()
    if not is_valid_session_id(conversation_id):
        return _invalid_id_result("antigravity", "agy", conversation_id)
    cmd = ["agy"]
    if conversation_id:
        cmd.append(f"--conversation={conversation_id}")

    def ready_check(text: str) -> bool:
        return any(
            token in text
            for token in (">", "esc to", "auto ·", "plan ·", "accept-edits")
        )

    def panel_open_check(text: str) -> bool:
        return "Models & Quota" in text

    def done_check(text: str, _elapsed: float) -> bool:
        # El porcentaje debe aparecer DENTRO del panel, no en el historial previo
        idx = text.find("Models & Quota")
        return idx != -1 and bool(_PERCENT_RE.search(text, idx))

    cap = capture_cli_usage(
        cmd=cmd,
        workdir=workdir,
        ready_check=ready_check,
        done_check=done_check,
        panel_open_check=panel_open_check,
        cols=200,
        max_ready_wait=9.0,
        max_usage_wait=16.0,
        settle_seconds=1.1,
    )

    parsed = parse_antigravity_usage(cap["screen"], cap["pre_screen"])
    if cap["ok"] and not parsed["groups"]:
        cap["ok"] = False
        cap["error"] = (
            "Se abrió el panel de Antigravity, pero no se pudieron leer grupos de cuota."
        )

    return {
        "provider": "antigravity",
        "ok": cap["ok"],
        "captured_at": _now_iso(),
        "elapsed_seconds": cap["elapsed_seconds"],
        "command": cap["command_display"],
        "error": cap["error"],
        "parsed": parsed,
    }


def _translate_claude_limit(label: str) -> str:
    lower = label.lower()
    if "current session" in lower:
        return "Límite de 5 horas"
    if "all models" in lower:
        return "Límite semanal"
    if "sonnet" in lower:
        return "Límite semanal (Sonnet)"
    if "opus" in lower:
        return "Límite semanal (Opus)"
    if "extra usage" in lower:
        return "Uso extra"
    return label


def parse_claude_usage(screen_text: str) -> dict[str, Any]:
    """Extrae cuotas, tiempos de reinicio, costo y desglose por modelo de Claude Code."""
    lines = [line.rstrip() for line in screen_text.splitlines()]

    # Delimitar el panel limpio de /usage
    # El panel es la última pestaña "Settings ... Usage" de la pantalla; el
    # historial de la conversación reanudada queda arriba y puede contener
    # textos como "40% used" que no deben interpretarse como cuota.
    start_idx = 0
    end_idx = len(lines)
    header_idx = [
        i for i, l in enumerate(lines) if "Settings" in l and "Usage" in l
    ]
    if header_idx:
        start_idx = header_idx[-1]
    else:
        for idx, line in enumerate(lines):
            if line.strip().startswith("Current session"):
                start_idx = idx
                break

    for idx in range(start_idx + 1, len(lines)):
        if "Esc to close" in lines[idx]:
            end_idx = idx + 1
            break

    panel_lines = [l for l in lines[start_idx:end_idx] if l.strip()]
    raw_panel = sanitize_raw_panel("\n".join(panel_lines))

    limits: list[dict[str, Any]] = []
    used_re = re.compile(r"(\d+(?:\.\d+)?)%\s*used", re.IGNORECASE)
    model_re = re.compile(
        r"^([^\s:]+):\s*([\d.,]+[kKmMbB]?)\s*input,\s*([\d.,]+[kKmMbB]?)\s*output,\s*"
        r"([\d.,]+[kKmMbB]?)\s*cache read,\s*([\d.,]+[kKmMbB]?)\s*cache write\s*\(([^)]+)\)"
    )
    contrib_re = re.compile(r"^(\d+%)\s+(.+)$")

    session_info: dict[str, Any] = {
        "estimated_cost": None,
        "duration_api": None,
        "duration_wall": None,
        "code_changes": None,
        "models": [],
    }
    contributors: list[dict[str, str]] = []

    in_contributing = False
    in_session = False
    in_models = False

    for idx, raw_line in enumerate(panel_lines):
        s = raw_line.strip()

        # Límites de cuota (Current session, Current week, etc.)
        m_used = used_re.search(s)
        if m_used:
            used_pct = round(float(m_used.group(1)), 2)
            remaining_pct = round(max(0.0, 100.0 - used_pct), 2)

            label = "Uso"
            if idx > 0:
                prev = panel_lines[idx - 1].strip()
                if not prev.startswith("Settings") and not prev.startswith("Resets"):
                    label = prev

            reset_text = ""
            if idx + 1 < len(panel_lines):
                nxt = panel_lines[idx + 1].strip()
                if nxt.startswith("Resets") or "reset" in nxt.lower():
                    reset_text = nxt

            limits.append(
                {
                    "label": label,
                    "display_label": _translate_claude_limit(label),
                    "used_pct": used_pct,
                    "remaining_pct": remaining_pct,
                    "reset_text": reset_text,
                }
            )
            continue

        if s.startswith("What's contributing to your usage"):
            in_contributing = True
            in_session = False
            in_models = False
            continue

        if s == "Session":
            in_session = True
            in_contributing = False
            in_models = False
            continue

        if s.startswith("Esc to close") or s.startswith("←/→"):
            in_contributing = False
            in_session = False
            in_models = False
            continue

        if in_contributing:
            m_contrib = contrib_re.match(s)
            if m_contrib:
                contributors.append(
                    {"pct": m_contrib.group(1), "tip": m_contrib.group(2).strip()}
                )
            continue

        if in_session:
            if s.startswith("Estimated cost:"):
                session_info["estimated_cost"] = s.split(":", 1)[1].strip()
            elif s.startswith("Total duration (API):"):
                session_info["duration_api"] = s.split(":", 1)[1].strip()
            elif s.startswith("Total duration (wall):"):
                session_info["duration_wall"] = s.split(":", 1)[1].strip()
            elif s.startswith("Total code changes:"):
                session_info["code_changes"] = s.split(":", 1)[1].strip()
            elif s.startswith("Usage by model:"):
                in_models = True
            elif in_models:
                m_mod = model_re.match(s)
                if m_mod:
                    session_info["models"].append(
                        {
                            "model": m_mod.group(1),
                            "input": m_mod.group(2),
                            "output": m_mod.group(3),
                            "cache_read": m_mod.group(4),
                            "cache_write": m_mod.group(5),
                            "cost": m_mod.group(6).strip(),
                        }
                    )

    return {
        "limits": limits,
        "session": session_info,
        "contributors": contributors,
        "raw_panel": raw_panel,
    }


def collect_claude(session_id: str, workdir: str) -> dict[str, Any]:
    """Captura y parsea el estado de /usage de Claude Code."""
    session_id = (session_id or "").strip()
    if not is_valid_session_id(session_id):
        return _invalid_id_result("claude", "claude", session_id)
    cmd = ["claude"]
    if session_id:
        cmd.extend(["--resume", session_id])

    def ready_check(text: str) -> bool:
        return any(
            token in text for token in ("❯", 'Try "', "esc to", "Crunched")
        )

    def panel_open_check(text: str) -> bool:
        return "Esc to close" in text or "Refreshing usage" in text

    def done_check(text: str, elapsed: float) -> bool:
        has_base = "% used" in text and "Esc to close" in text
        if not has_base:
            return False
        if "Refreshing usage" in text:
            return False
        if "Scanning local sessions" in text:
            return elapsed >= 12.0 and (
                "Usage by model:" in text
                or "Session" in text
                or "Resets" in text
            )
        return True

    cap = capture_cli_usage(
        cmd=cmd,
        workdir=workdir,
        ready_check=ready_check,
        done_check=done_check,
        panel_open_check=panel_open_check,
        max_ready_wait=9.0,
        max_usage_wait=20.0,
        settle_seconds=1.3,
    )

    parsed = parse_claude_usage(cap["screen"])
    if cap["ok"] and not parsed["limits"]:
        cap["ok"] = False
        cap["error"] = (
            "Se abrió el panel de Claude Code, pero no se encontraron porcentajes de cuota."
        )

    return {
        "provider": "claude",
        "ok": cap["ok"],
        "captured_at": _now_iso(),
        "elapsed_seconds": cap["elapsed_seconds"],
        "command": cap["command_display"],
        "error": cap["error"],
        "parsed": parsed,
    }
