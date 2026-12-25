"""Colectores PTY y parsers de /usage para Antigravity CLI y Claude Code."""

from __future__ import annotations

import codecs
import csv
import fcntl
import io
import json
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import tempfile
import termios
import threading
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


def config_problem() -> str | None:
    """Describe por qué no se puede leer config.json, o None si está bien o no existe."""
    if not CONFIG_PATH.is_file():
        return None
    try:
        if isinstance(json.loads(CONFIG_PATH.read_text(encoding="utf-8")), dict):
            return None
    except (OSError, ValueError):
        pass
    return (
        "No se puede leer config.json: se usan valores por defecto. "
        "Al guardar desde «Configurar» se conservará una copia del archivo dañado."
    )


def _backup_broken_config() -> None:
    """Copia un config.json ilegible antes de sobrescribirlo (los IDs pueden rescatarse)."""
    if config_problem() is None:
        return
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    try:
        shutil.copy2(CONFIG_PATH, CONFIG_PATH.with_name(f"{CONFIG_PATH.name}.bak-{stamp}"))
    except OSError as exc:
        raise ValueError(
            f"config.json está dañado y no se pudo copiar; no se ha guardado nada: {exc}"
        ) from exc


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
    # config.json se puede editar a mano: aplicar los mismos límites que al guardar
    try:
        cfg["auto_refresh_seconds"] = normalize_auto_refresh(int(cfg["auto_refresh_seconds"]))
    except (TypeError, ValueError, OverflowError):
        cfg["auto_refresh_seconds"] = 0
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

    _backup_broken_config()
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
        if isinstance(parsed.get("stats"), dict):
            stats = dict(parsed["stats"])
            if isinstance(stats.get("raw_stats"), str):
                stats["raw_stats"] = sanitize_raw_panel(stats["raw_stats"])
            parsed["stats"] = stats
        snapshot = {**snapshot, "parsed": parsed}
    return snapshot


PROVIDERS = ("antigravity", "claude", "elevenlabs")


def load_cache() -> dict[str, Any]:
    """Carga el último snapshot guardado en disco (saneado)."""
    if not CACHE_PATH.exists():
        return dict.fromkeys(PROVIDERS)
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {name: sanitize_snapshot(data.get(name)) for name in PROVIDERS}
    except Exception:
        pass
    return dict.fromkeys(PROVIDERS)


def save_cache(data: dict[str, Any]) -> None:
    """Guarda en disco el snapshot más reciente."""
    payload = {name: sanitize_snapshot(data.get(name)) for name in PROVIDERS}
    _atomic_write_json(CACHE_PATH, payload)


# ---- Historial de cuotas (.cache/history.jsonl) ----
# Una línea JSON por captura correcta, solo con números y claves fijas: nunca
# texto de la salida del CLI (así no puede filtrarse ningún dato personal).
HISTORY_PATH = CACHE_DIR / "history.jsonl"
HISTORY_MAX_AGE_DAYS = 30
HISTORY_MAX_LINES = 8000
_HISTORY_LOCK = threading.Lock()  # Antigravity y Claude pueden terminar a la vez


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "x"


def _week_model(label: str) -> str | None:
    """Modelo de un límite semanal: "Current week (Fable)" -> "Fable"; None si es el general."""
    m = re.search(r"\(([^)]+)\)", label or "")
    if not m or "week" not in label.lower() or "all models" in label.lower():
        return None
    return re.sub(r"\s+only$", "", m.group(1).strip(), flags=re.IGNORECASE) or None


def _history_kind(label: str) -> str:
    lower = (label or "").lower()
    if "extra usage" in lower:
        return "extra"
    if "five hour" in lower or "5-hour" in lower or "5 hour" in lower or "session" in lower:
        return "five_hour"
    if "week" in lower:
        model = _week_model(label)
        return f"weekly_{_slug(model).replace('-', '_')}" if model else "weekly"
    return _slug(label)


def history_series(snapshot: Any) -> list[dict[str, Any]]:
    """Convierte un snapshot en puntos {key, group, kind, remaining_pct}."""
    if not isinstance(snapshot, dict) or not snapshot.get("ok"):
        return []
    provider = snapshot.get("provider")
    parsed = snapshot.get("parsed") or {}
    out: list[dict[str, Any]] = []

    def _add(group: str, label: str, remaining: Any) -> None:
        if not isinstance(remaining, (int, float)):
            return
        kind = _history_kind(label)
        out.append(
            {
                "key": f"{provider}:{_slug(group)}:{kind}",
                "group": group,
                "kind": kind,
                "remaining_pct": round(float(remaining), 2),
            }
        )

    if provider == "antigravity":
        for grp in parsed.get("groups") or []:
            for lim in grp.get("limits") or []:
                _add(str(grp.get("name") or ""), str(lim.get("label") or ""), lim.get("remaining_pct"))
    elif provider == "claude":
        for lim in parsed.get("limits") or []:
            _add("CLAUDE CODE", str(lim.get("label") or ""), lim.get("remaining_pct"))
    return out


def append_history(snapshot: Any) -> bool:
    """Añade la captura al historial. Devuelve False si no había nada que guardar."""
    series = history_series(snapshot)
    if not series:
        return False
    record = {
        "t": snapshot.get("captured_at") or _now_iso(),
        "provider": snapshot.get("provider"),
        "series": series,
    }
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with _HISTORY_LOCK:
        with HISTORY_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        _prune_history()
    return True


def _read_history_records() -> list[dict[str, Any]]:
    if not HISTORY_PATH.is_file():
        return []
    records: list[dict[str, Any]] = []
    try:
        with HISTORY_PATH.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue  # línea a medias (p. ej. corte de luz): se ignora
                if isinstance(rec, dict) and isinstance(rec.get("series"), list):
                    records.append(rec)
    except OSError:
        return []
    return records


def _record_time(rec: dict[str, Any]) -> datetime | None:
    try:
        ts = datetime.fromisoformat(str(rec.get("t")))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _prune_history() -> None:
    """Recorta el archivo cuando crece: máximo 30 días y 8000 capturas."""
    try:
        size = HISTORY_PATH.stat().st_size
    except OSError:
        return
    if size < 256 * 1024:
        return
    cutoff = datetime.now(timezone.utc).timestamp() - HISTORY_MAX_AGE_DAYS * 86400
    kept = [
        r
        for r in _read_history_records()
        if (ts := _record_time(r)) is not None and ts.timestamp() >= cutoff
    ][-HISTORY_MAX_LINES:]
    fd, tmp = tempfile.mkstemp(dir=str(CACHE_DIR), prefix=".history.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for r in kept:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, HISTORY_PATH)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_history(hours: float = 24.0) -> list[dict[str, Any]]:
    """Capturas de las últimas `hours` horas, ordenadas por fecha."""
    cutoff = datetime.now(timezone.utc).timestamp() - max(0.0, hours) * 3600
    out = []
    for rec in _read_history_records():
        ts = _record_time(rec)
        if ts is not None and ts.timestamp() >= cutoff:
            out.append((ts.timestamp(), rec))
    out.sort(key=lambda pair: pair[0])
    return [rec for _, rec in out]


HISTORY_CSV_FIELDS = ("captura", "proveedor", "grupo", "limite", "disponible_pct")


def history_csv(hours: float) -> str:
    """Historial en CSV, una fila por límite y captura."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(HISTORY_CSV_FIELDS)
    for rec in load_history(hours):
        for s in rec["series"]:
            writer.writerow(
                [rec.get("t"), rec.get("provider"), s.get("group"), s.get("kind"), s.get("remaining_pct")]
            )
    return out.getvalue()


def seed_history_from_cache(cache: dict[str, Any]) -> None:
    """Si aún no hay historial, arranca con las capturas guardadas en caché."""
    if HISTORY_PATH.is_file() and HISTORY_PATH.stat().st_size > 0:
        return
    snaps = [s for s in (cache.get("antigravity"), cache.get("claude")) if isinstance(s, dict)]
    snaps.sort(key=lambda s: str(s.get("captured_at") or ""))
    for snap in snaps:
        append_history(snap)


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
    extra_capture_key: bytes | None = None,
    extra_done_check: Callable[[str, float], bool] | None = None,
    max_extra_wait: float = 5.0,
    extra_settle_seconds: float = 0.8,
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
            "extra_screen": "",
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
            "extra_screen": "",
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
    extra_screen = ""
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

        # Fase 4 (opcional): Navegar a una pestaña secundaria (ej. Stats con →)
        if not error_msg and extra_capture_key and extra_done_check and not eof:
            try:
                os.write(master, extra_capture_key)
                extra_start = time.monotonic()
                extra_deadline = extra_start + max_extra_wait
                extra_done_since: float | None = None
                extra_last_rendered = final_screen

                while time.monotonic() < extra_deadline and not eof:
                    _read_step(0.08)
                    current_rendered = screen.render()
                    elapsed_extra = time.monotonic() - extra_start

                    if current_rendered != extra_last_rendered:
                        extra_last_rendered = current_rendered
                        last_data_at = time.monotonic()

                    if extra_done_check(current_rendered, elapsed_extra):
                        if extra_done_since is None:
                            extra_done_since = time.monotonic()
                        if (
                            time.monotonic() - last_data_at >= extra_settle_seconds
                            and time.monotonic() - extra_done_since
                            >= min(0.4, extra_settle_seconds)
                        ):
                            break
                    else:
                        extra_done_since = None

                candidate_extra = screen.render()
                if extra_done_check(
                    candidate_extra, time.monotonic() - extra_start
                ):
                    extra_screen = candidate_extra
            except OSError:
                extra_screen = ""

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
        "extra_screen": extra_screen,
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


def _clean_group_name(line: str) -> str:
    """Título del grupo sin restos de la conversación pegados en la misma fila.

    El CLI redibuja el panel sobre el historial y a veces deja texto detrás
    ("GEMINI MODELStaron las..."). Ese texto no debe llegar al historial.
    """
    m = re.match(r"[A-Z0-9][A-Z0-9 ,&/+.\-]*?\bMODELS", line)
    if m:
        return m.group(0)
    # Título sin "MODELS": solo las primeras palabras en mayúsculas
    m = re.match(r"[A-Z0-9][A-Z0-9&/+.\-]*(?: [A-Z0-9&/+.\-]+)*(?=\s|$)", line)
    return m.group(0) if m else "OTHER MODELS"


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

    # Extraer panel limpio desde "Models & Quota" hasta la barra de navegación inferior.
    # Vale el último: los anteriores son paneles viejos en el historial.
    start_idx = 0
    end_idx = len(lines)
    for idx, line in enumerate(lines):
        if "Models & Quota" in line:
            start_idx = idx

    for idx in range(start_idx + 1, len(lines)):
        stripped = lines[idx].strip()
        if (
            "↑/↓ Scroll" in stripped
            or "esc Close" in stripped
            or re.fullmatch(r"\(\d+\s+of\s+\d+\s+lines\)", stripped)
        ):
            end_idx = idx
            break

    panel_lines = [
        l
        for l in lines[start_idx:end_idx]
        if l.strip() and not l.lstrip().lower().startswith("account:")
    ]
    raw_panel = sanitize_raw_panel("\n".join(panel_lines))
    note_parts = [
        l.strip().lstrip("│").strip()
        for l in panel_lines
        if l.strip().startswith("│")
    ]
    quota_note = " ".join(part for part in note_parts if part)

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
                "name": _clean_group_name(line),
                "models": models_list,
                "limits": [],
            }
            groups.append(current_group)
            i += 1
            continue

        if current_group is not None and "Limit Remaining" in line:
            # Cortar lo que venga pegado detrás (p. ej. el spinner "thinking"
            # del CLI redibujado en la misma fila: "...Limit Remainingthinking")
            label = line[: line.index("Limit Remaining") + len("Limit Remaining")]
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
        "quota_note": quota_note,
        "raw_panel": raw_panel,
    }


def antigravity_panel_ready(text: str) -> bool:
    """Indica si el último panel "Models & Quota" es el abierto y ya tiene cuotas.

    El panel abierto acaba en "... esc Close" y debajo solo queda la línea de
    estado del CLI. Un panel viejo del historial tiene más texto después.
    """
    start = text.rfind("Models & Quota")
    if start == -1:
        return False
    lines = [line for line in text[start:].splitlines() if line.strip()]
    return any("esc close" in line.lower() for line in lines[-2:]) and any(
        _PERCENT_RE.search(line) for line in lines
    )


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
        return antigravity_panel_ready(text)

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

    # Sin panel, la pantalla es solo conversación: no hay cuotas que leer en ella
    panel_text = cap["screen"] if antigravity_panel_ready(cap["screen"]) else ""
    parsed = parse_antigravity_usage(panel_text, cap["pre_screen"])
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


def _claude_footer_index(lines: list[str]) -> int | None:
    """Fila del pie ("esc to close") si está entre las últimas líneas visibles."""
    non_empty = [i for i, line in enumerate(lines) if line.strip()]
    return next(
        (i for i in reversed(non_empty[-3:]) if "esc to close" in lines[i].lower()),
        None,
    )


def claude_bottom_panel(text: str) -> str:
    """Devuelve el panel de Claude Code anclado al pie de la pantalla, o "".

    El panel real (/usage o Stats) siempre termina en una línea con
    "esc to close" entre las últimas líneas visibles. Si esa línea aparece más
    arriba, es historial de la conversación y se ignora. Sin la cabecera
    "Settings ..." no se sabe dónde empieza el panel: también devuelve "".
    """
    lines = [line.rstrip() for line in (text or "").splitlines()]
    footer = _claude_footer_index(lines)
    if footer is None:
        return ""
    for i in range(footer, -1, -1):
        if "Settings" in lines[i] and ("Usage" in lines[i] or "Stats" in lines[i]):
            return "\n".join(lines[i : footer + 1])
    return ""


def _translate_claude_limit(label: str) -> str:
    lower = label.lower()
    if "current session" in lower:
        return "Límite de 5 horas"
    if "all models" in lower:
        return "Límite semanal"
    if model := _week_model(label):
        return f"Límite semanal ({model})"
    if "extra usage" in lower:
        return "Uso extra"
    return label


def _parse_claude_elapsed(elapsed_text: str) -> float | None:
    """Calcula el porcentaje de ventana transcurrida desde '1h 10m of 5h' o 'day 3 of 7'."""
    text = (elapsed_text or "").strip()
    if not text:
        return None
    m_time = re.search(
        r"(?:(\d+)\s*d)?\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s+of\s+(\d+(?:\.\d+)?)\s*([hd])\b",
        text,
        re.IGNORECASE,
    )
    if m_time and (m_time.group(1) or m_time.group(2) or m_time.group(3)):
        days = int(m_time.group(1) or 0)
        hours = int(m_time.group(2) or 0)
        mins = int(m_time.group(3) or 0)
        elapsed_mins = (days * 24 + hours) * 60 + mins
        total_val = float(m_time.group(4))
        total_mins = total_val * (1440.0 if m_time.group(5).lower() == "d" else 60.0)
        if total_mins > 0:
            pct = max(0.0, min(100.0, (elapsed_mins / total_mins) * 100.0))
            return round(pct, 1)

    m_day = re.search(
        r"\bday\s+(\d+(?:\.\d+)?)\s+of\s+(\d+(?:\.\d+)?)\b",
        text,
        re.IGNORECASE,
    )
    if m_day:
        cur_day = float(m_day.group(1))
        total_days = float(m_day.group(2))
        if total_days > 0:
            pct = max(0.0, min(100.0, (cur_day / total_days) * 100.0))
            return round(pct, 1)
    return None


def parse_claude_usage(screen_text: str) -> dict[str, Any]:
    """Extrae cuotas, tiempos de reinicio, costo y desglose por modelo de Claude Code."""
    # Preferir el panel anclado al pie: lo de arriba es historial de la conversación
    screen_text = claude_bottom_panel(screen_text) or screen_text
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
        if "esc to close" in lines[idx].lower():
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
    # Tablas tipo "Skills                  % of usage" / "/dataviz       16%"
    table_head_re = re.compile(r"^(\S.*?)\s{2,}%\s+of\s+usage$", re.IGNORECASE)
    table_row_re = re.compile(r"^(\S.*?)\s{2,}(\d+(?:\.\d+)?%)$")

    session_info: dict[str, Any] = {
        "estimated_cost": None,
        "duration_api": None,
        "duration_wall": None,
        "code_changes": None,
        "models": [],
    }
    contributors: list[dict[str, str]] = []
    contributors_window = ""
    contributors_note = ""
    usage_tables: list[dict[str, Any]] = []
    current_table: dict[str, Any] | None = None
    last_contrib_indent: int | None = None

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

            elapsed_text = ""
            if "·" in reset_text:
                elapsed_text = reset_text.split("·", 1)[1].strip()
            window_elapsed_pct = _parse_claude_elapsed(elapsed_text)

            limits.append(
                {
                    "label": label,
                    "display_label": _translate_claude_limit(label),
                    "used_pct": used_pct,
                    "remaining_pct": remaining_pct,
                    "reset_text": reset_text,
                    "elapsed_text": elapsed_text,
                    "window_elapsed_pct": window_elapsed_pct,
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

        if s.lower().startswith("esc to close") or s.startswith("←/→"):
            in_contributing = False
            in_session = False
            in_models = False
            continue

        if in_contributing:
            indent = len(raw_line) - len(raw_line.lstrip())
            if s.lower().startswith("approximate"):
                last_contrib_indent = None
                continue
            if s.startswith(("Last ", "Past ")):
                contributors_window = s
                last_contrib_indent = None
                continue
            m_head = table_head_re.match(s)
            if m_head:
                current_table = {"title": m_head.group(1).strip(), "rows": []}
                usage_tables.append(current_table)
                last_contrib_indent = None
                continue
            m_row = table_row_re.match(s) if current_table is not None else None
            if m_row:
                current_table["rows"].append(
                    {"name": m_row.group(1).strip(), "pct": m_row.group(2)}
                )
                continue
            m_contrib = contrib_re.match(s)
            if m_contrib:
                current_table = None
                contributors.append(
                    {"pct": m_contrib.group(1), "tip": m_contrib.group(2).strip()}
                )
                last_contrib_indent = indent
            elif (
                contributors
                and last_contrib_indent is not None
                and indent > last_contrib_indent
            ):
                # Consejo partido en varias líneas por el ancho de la terminal
                contributors[-1]["tip"] = f"{contributors[-1]['tip']} {s}"
            elif s:
                last_contrib_indent = None
                contributors_note = (
                    f"{contributors_note} {s}".strip() if contributors_note else s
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
        "contributors_window": contributors_window,
        "contributors_note": contributors_note,
        "usage_tables": usage_tables,
        "raw_panel": raw_panel,
        "stats": None,
    }


_HEATMAP_LEVELS = {"·": 0, "░": 1, "▒": 2, "▓": 3, "█": 4}
_HEATMAP_ROW_RE = re.compile(
    r"^\s*(?:(Sun|Mon|Tue|Wed|Thu|Fri|Sat)\s+)?([·░▒▓█]{7,})\s*$"
)
_HEATMAP_MONTH_RE = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b"
)


def parse_claude_stats(screen_text: str) -> dict[str, Any] | None:
    """Extrae mapa de calor, rachas, sesiones y tokens de la pestaña Stats de Claude Code."""
    if not screen_text or not screen_text.strip():
        return None
    screen_text = claude_bottom_panel(screen_text) or screen_text
    lines = [line.rstrip() for line in screen_text.splitlines()]

    start_idx = 0
    end_idx = len(lines)
    header_idx = [
        i for i, l in enumerate(lines) if "Settings" in l and "Stats" in l
    ]
    if header_idx:
        start_idx = header_idx[-1]
    else:
        for idx, line in enumerate(lines):
            if any(
                marker in line
                for marker in ("Overview", "Favorite model:", "Less ░")
            ):
                start_idx = max(0, idx - 1)
                break

    for idx in range(start_idx + 1, len(lines)):
        low = lines[idx].strip().lower()
        if low.startswith("←/→") or "esc to close" in low:
            end_idx = idx + 1
            break

    section_lines = lines[start_idx:end_idx]
    panel_lines = [l for l in section_lines if l.strip()]
    raw_stats = sanitize_raw_panel("\n".join(panel_lines))

    # Mapa de calor
    hm_rows_raw: list[tuple[int, str, list[int]]] = []
    hm_start_col: int | None = None
    for idx, raw_line in enumerate(section_lines):
        m_hm = _HEATMAP_ROW_RE.match(raw_line)
        if m_hm:
            day_label = m_hm.group(1) or ""
            cells_str = m_hm.group(2)
            if hm_start_col is None:
                hm_start_col = m_hm.start(2)
            cells = [_HEATMAP_LEVELS[ch] for ch in cells_str]
            hm_rows_raw.append((idx, day_label, cells))

    heatmap: dict[str, Any] | None = None
    if hm_rows_raw and hm_start_col is not None:
        first_hm_idx = hm_rows_raw[0][0]
        months: list[dict[str, Any]] = []
        for back in (1, 2):
            cand_idx = first_hm_idx - back
            if cand_idx >= 0:
                cand_line = section_lines[cand_idx]
                found_months = list(_HEATMAP_MONTH_RE.finditer(cand_line))
                if found_months:
                    for mm in found_months:
                        months.append(
                            {
                                "label": mm.group(1),
                                "col": max(0, mm.start() - hm_start_col),
                            }
                        )
                    break

        max_cols = max(len(cells) for _, _, cells in hm_rows_raw)
        rows_norm: list[dict[str, Any]] = []
        for _, day_label, cells in hm_rows_raw:
            padded: list[int | None] = list(cells)
            if len(padded) < max_cols:
                padded.extend([None] * (max_cols - len(padded)))
            rows_norm.append({"day": day_label, "cells": padded})

        heatmap = {
            "cols": max_cols,
            "months": months,
            "rows": rows_norm,
        }

    # Métricas y metadatos de Stats
    period = ""
    favorite_model: str | None = None
    total_tokens: str | None = None
    sessions: str | None = None
    longest_session: str | None = None
    active_days: str | None = None
    longest_streak: str | None = None
    most_active_day: str | None = None
    current_streak: str | None = None
    token_breakdown: dict[str, str] | None = None
    fun_fact = ""

    def _extract_kv(line: str, key: str) -> str | None:
        m = re.search(rf"(?i)\b{re.escape(key)}:\s*(.+?)(?=\s{{2,}}|$)", line)
        return m.group(1).strip() if m else None

    tok_re = re.compile(
        r"Input\s+([\d.,]+[kKmMbB]?)\s*·\s*Output\s+([\d.,]+[kKmMbB]?)"
        r"(?:\s*·\s*Cache read\s+([\d.,]+[kKmMbB]?))?"
        r"(?:\s*·\s*Cache write\s+([\d.,]+[kKmMbB]?))?",
        re.IGNORECASE,
    )

    for raw_line in panel_lines:
        s = raw_line.strip()
        if not period and ("All time" in s or "Last 7 days" in s or "Last 30 days" in s):
            period = "All time" if "All time" in s else s

        if favorite_model is None:
            favorite_model = _extract_kv(s, "Favorite model")
        if total_tokens is None:
            total_tokens = _extract_kv(s, "Total tokens")
        if sessions is None:
            sessions = _extract_kv(s, "Sessions")
        if longest_session is None:
            longest_session = _extract_kv(s, "Longest session")
        if active_days is None:
            active_days = _extract_kv(s, "Active days")
        if longest_streak is None:
            longest_streak = _extract_kv(s, "Longest streak")
        if most_active_day is None:
            most_active_day = _extract_kv(s, "Most active day")
        if current_streak is None:
            current_streak = _extract_kv(s, "Current streak")

        m_tok = tok_re.search(s)
        if m_tok:
            token_breakdown = {
                "input": m_tok.group(1),
                "output": m_tok.group(2),
                "cache_read": m_tok.group(3) or "0",
                "cache_write": m_tok.group(4) or "0",
            }

        if not fun_fact and s.startswith("Your "):
            fun_fact = s

    if not heatmap and not any((total_tokens, sessions, favorite_model)):
        return None

    return {
        "period": period,
        "heatmap": heatmap,
        "favorite_model": favorite_model,
        "total_tokens": total_tokens,
        "sessions": sessions,
        "longest_session": longest_session,
        "active_days": active_days,
        "longest_streak": longest_streak,
        "most_active_day": most_active_day,
        "current_streak": current_streak,
        "token_breakdown": token_breakdown,
        "fun_fact": fun_fact,
        "raw_stats": raw_stats,
    }


def collect_claude(session_id: str, workdir: str) -> dict[str, Any]:
    """Captura y parsea el estado de /usage (y /stats) de Claude Code."""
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

    # Todas las comprobaciones miran SOLO el panel anclado al pie de la pantalla:
    # la conversación reanudada puede contener textos como "% used",
    # "Refreshing usage" o "Total tokens:" (p. ej. si en ella se habló del panel).
    def panel_open_check(text: str) -> bool:
        # Basta el pie: con el panel abierto no se debe reenviar Enter
        if _claude_footer_index(text.splitlines()) is not None:
            return True
        tail = "\n".join(text.rstrip().splitlines()[-12:]).lower()
        return "refreshing usage" in tail

    def done_check(text: str, elapsed: float) -> bool:
        panel = claude_bottom_panel(text)
        if "% used" not in panel.lower():
            return False
        if "Refreshing usage" in panel:
            return False
        if "Scanning local sessions" in panel:
            return elapsed >= 12.0 and (
                "Usage by model:" in panel
                or "Session" in panel
                or "Resets" in panel
            )
        return True

    def stats_done_check(text: str, _elapsed: float) -> bool:
        panel = claude_bottom_panel(text)
        return any(
            marker in panel
            for marker in (
                "Total tokens:",
                "Favorite model:",
                "Active days:",
                "Less ░",
            )
        )

    cap = capture_cli_usage(
        cmd=cmd,
        workdir=workdir,
        ready_check=ready_check,
        done_check=done_check,
        panel_open_check=panel_open_check,
        max_ready_wait=9.0,
        max_usage_wait=20.0,
        settle_seconds=1.3,
        extra_capture_key=b"\x1b[C",
        extra_done_check=stats_done_check,
        max_extra_wait=5.0,
        extra_settle_seconds=0.8,
    )

    # Sin panel al pie, la pantalla es solo conversación: leerla daría cuotas
    # falsas y guardaría texto privado en la caché
    parsed = parse_claude_usage(claude_bottom_panel(cap["screen"]))
    parsed["stats"] = parse_claude_stats(cap.get("extra_screen", ""))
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


def _has_claude_stats(stats: Any) -> bool:
    return isinstance(stats, dict) and any(
        stats.get(k) for k in ("total_tokens", "current_streak", "heatmap")
    )


def preserve_last_claude_stats(
    new_snapshot: dict[str, Any], prev_snapshot: dict[str, Any] | None
) -> dict[str, Any]:
    """Conserva el último bloque `stats` válido de Claude si la nueva captura viene vacía."""
    if not isinstance(new_snapshot, dict) or new_snapshot.get("provider") != "claude":
        return new_snapshot
    new_parsed = new_snapshot.get("parsed")
    if isinstance(new_parsed, dict) and _has_claude_stats(new_parsed.get("stats")):
        return new_snapshot
    if not isinstance(prev_snapshot, dict):
        return new_snapshot
    prev_parsed = prev_snapshot.get("parsed")
    prev_stats = prev_parsed.get("stats") if isinstance(prev_parsed, dict) else None
    if not _has_claude_stats(prev_stats):
        return new_snapshot

    carried = {
        **prev_stats,
        "cached": True,
        "cached_at": prev_stats.get("cached_at") or prev_snapshot.get("captured_at"),
    }
    merged_parsed = (
        dict(new_parsed)
        if isinstance(new_parsed, dict)
        else {"limits": [], "session": {}, "contributors": [], "raw_panel": ""}
    )
    merged_parsed["stats"] = carried
    return {**new_snapshot, "parsed": merged_parsed}


# ---- ElevenLabs (créditos mensuales) ----
ELEVENLABS_CMD = ("elevenlabs", "user", "subscription", "get", "--format", "json")
ELEVENLABS_TIMEOUT_SECONDS = 10.0  # lo normal son 3-4 s
# La cuota es mensual: las actualizaciones generales no la consultan cada vez
ELEVENLABS_MIN_INTERVAL_SECONDS = 3600
ELEVENLABS_RETRY_SECONDS = 600


def _run_json_command(cmd: list[str], timeout: float) -> Any:
    """Ejecuta un comando sin terminal y devuelve su JSON. Lanza ValueError si falla.

    El mensaje nunca incluye la salida del CLI: puede traer enlaces o tokens.
    """
    try:
        # Sesión propia: al agotar el tiempo se cierran también sus procesos hijos
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        raise ValueError(f"No se pudo iniciar el CLI: {exc.strerror}") from exc
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise ValueError("El CLI no respondió dentro del tiempo límite.") from exc
    if proc.returncode != 0:
        raise ValueError(
            f"El CLI terminó con código {proc.returncode}. "
            "Comprueba la sesión con «elevenlabs auth status»."
        )
    try:
        return json.loads(out)
    except ValueError as exc:
        raise ValueError("El CLI no devolvió JSON válido.") from exc


def parse_elevenlabs_subscription(data: Any) -> dict[str, Any]:
    """Créditos del periodo. Solo copia estos campos: el resto incluye facturación."""
    if isinstance(data, dict) and isinstance(data.get("subscription"), dict):
        data = data["subscription"]
    if not isinstance(data, dict):
        raise ValueError("Respuesta de ElevenLabs no reconocida.")
    try:
        used = int(data["character_count"])
        limit = int(data["character_limit"])
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("La respuesta de ElevenLabs no incluye los créditos.") from exc
    if limit <= 0 or used < 0:
        raise ValueError("ElevenLabs devolvió un límite de créditos no válido.")
    try:
        reset_at = datetime.fromtimestamp(
            int(data["next_character_count_reset_unix"]), timezone.utc
        ).isoformat()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        reset_at = None
    remaining_pct = round(max(0.0, 100.0 - used / limit * 100.0), 2)
    return {
        "tier": str(data.get("tier") or "")[:40],
        "used": used,
        "limit": limit,
        "remaining_pct": remaining_pct,
        "used_pct": round(100.0 - remaining_pct, 2),
        "reset_at": reset_at,
    }


def collect_elevenlabs() -> dict[str, Any] | None:
    """Créditos de ElevenLabs, o None si su CLI no está instalado (sin tarjeta)."""
    try:
        binary = resolve_binary(ELEVENLABS_CMD[0])
    except FileNotFoundError:
        return None
    started = time.monotonic()
    parsed, error = None, None
    try:
        parsed = parse_elevenlabs_subscription(
            _run_json_command([binary, *ELEVENLABS_CMD[1:]], ELEVENLABS_TIMEOUT_SECONDS)
        )
    except ValueError as exc:
        error = str(exc)
    return {
        "provider": "elevenlabs",
        "ok": error is None,
        "captured_at": _now_iso(),
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "command": " ".join(ELEVENLABS_CMD),
        "error": error,
        "parsed": parsed,
    }


def preserve_last_elevenlabs(
    new_snapshot: dict[str, Any] | None, prev_snapshot: Any
) -> dict[str, Any] | None:
    """Tras una consulta fallida conserva los últimos créditos leídos, con su fecha."""
    if not isinstance(new_snapshot, dict) or new_snapshot.get("ok"):
        return new_snapshot
    prev_parsed = prev_snapshot.get("parsed") if isinstance(prev_snapshot, dict) else None
    if not isinstance(prev_parsed, dict):
        return new_snapshot
    cached_at = prev_parsed.get("cached_at") or prev_snapshot.get("captured_at")
    return {**new_snapshot, "parsed": {**prev_parsed, "cached_at": cached_at}}


def elevenlabs_is_due(snapshot: Any, now: datetime | None = None) -> bool:
    """Indica si una actualización general debe volver a consultar ElevenLabs."""
    if not isinstance(snapshot, dict):
        return True
    now = now or datetime.now(timezone.utc)
    captured = _record_time({"t": snapshot.get("captured_at")})
    if captured is None:
        return True
    wait = ELEVENLABS_MIN_INTERVAL_SECONDS if snapshot.get("ok") else ELEVENLABS_RETRY_SECONDS
    age = (now - captured).total_seconds()
    if age < 0 or age >= wait:
        return True
    # El periodo se renovó después de la captura: el dato ya no vale
    reset = _record_time({"t": (snapshot.get("parsed") or {}).get("reset_at")})
    return reset is not None and captured < reset <= now
