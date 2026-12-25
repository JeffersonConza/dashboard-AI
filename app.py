"""Servidor FastAPI para el panel de monitoreo de cuotas y tokens (/usage)."""

from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from collectors import (
    PROVIDERS,
    append_history,
    collect_antigravity,
    collect_claude,
    collect_elevenlabs,
    config_problem,
    elevenlabs_is_due,
    history_csv,
    load_cache,
    load_config,
    load_history,
    preserve_last_claude_stats,
    preserve_last_elevenlabs,
    save_cache,
    save_config,
    seed_history_from_cache,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="Dashboard Uso de Tokens AI")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Hosts aceptados en la cabecera Host (protección contra DNS rebinding). Se
# amplía con --host o con DASHBOARD_ALLOWED_HOSTS="host1,host2"; "*" desactiva.
_ALLOWED_HOSTS: set[str] = {"localhost", "127.0.0.1", "::1", "testserver"}
_ALLOWED_HOSTS.update(
    h.strip().lower()
    for h in os.environ.get("DASHBOARD_ALLOWED_HOSTS", "").split(",")
    if h.strip()
)


def _hostname(value: str) -> str:
    try:
        return (urlsplit(f"//{value}").hostname or "").lower()
    except ValueError:
        return ""


@app.middleware("http")
async def _local_only_guard(request: Request, call_next):
    """Bloquea DNS rebinding (Host ajeno) y CSRF (POST desde otro origen).

    Los endpoints POST lanzan procesos (`agy`, `claude`) y modifican config.json,
    así que una página web cualquiera no debe poder invocarlos.
    """
    host = _hostname(request.headers.get("host", ""))
    if "*" not in _ALLOWED_HOSTS and host not in _ALLOWED_HOSTS:
        return JSONResponse({"detail": "Host no permitido."}, status_code=403)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin is not None and _hostname(urlsplit(origin).netloc) != host:
            return JSONResponse({"detail": "Origen no permitido."}, status_code=403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "Origen no permitido."}, status_code=403)
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


_LOCKS: dict[str, asyncio.Lock] = {name: asyncio.Lock() for name in PROVIDERS}
_CACHE: dict[str, Any] = load_cache()
try:
    seed_history_from_cache(_CACHE)
except OSError:
    pass  # sin historial inicial: se irá llenando con cada captura


class ConfigUpdate(BaseModel):
    antigravity_conversation_id: str | None = Field(default=None, max_length=128)
    claude_session_id: str | None = Field(default=None, max_length=128)
    workdir: str | None = Field(default=None, max_length=4096)
    auto_refresh_seconds: int | None = Field(default=None, ge=0, le=86400)


def _status_payload() -> dict[str, Any]:
    return {
        "config": load_config(),
        "config_problem": config_problem(),
        "snapshots": {name: _CACHE.get(name) for name in PROVIDERS},
        "refreshing": {name: _LOCKS[name].locked() for name in PROVIDERS},
    }


async def _refresh_provider(name: str, cfg: dict[str, Any]) -> dict[str, Any] | None:
    lock = _LOCKS[name]
    if lock.locked():
        # Ya hay una captura en curso: esperar su resultado en vez de lanzar
        # otra instancia del CLI justo después (evita colas de capturas).
        async with lock:
            return _CACHE.get(name)
    async with lock:
        workdir = str(cfg.get("workdir") or BASE_DIR)
        if name == "antigravity":
            result = await asyncio.to_thread(
                collect_antigravity,
                str(cfg.get("antigravity_conversation_id") or ""),
                workdir,
            )
        elif name == "elevenlabs":
            result = await asyncio.to_thread(collect_elevenlabs)
            result = preserve_last_elevenlabs(result, _CACHE.get("elevenlabs"))
        else:
            result = await asyncio.to_thread(
                collect_claude,
                str(cfg.get("claude_session_id") or ""),
                workdir,
            )
            result = preserve_last_claude_stats(result, _CACHE.get("claude"))
        _CACHE[name] = result
        try:
            await asyncio.to_thread(save_cache, dict(_CACHE))
        except OSError:
            pass  # la caché en memoria sigue siendo válida
        try:
            await asyncio.to_thread(append_history, result)
        except OSError:
            pass  # el historial es opcional: nunca debe romper la actualización
        return result


@app.get("/")
async def index() -> FileResponse:
    """Sirve la interfaz web principal."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> FileResponse:
    """Icono inicial; app.js lo sustituye por el que muestra el % disponible."""
    return FileResponse(STATIC_DIR / "favicon.svg", media_type="image/svg+xml")


@app.get("/api/status")
async def get_status() -> dict[str, Any]:
    """Devuelve la configuración actual y el último snapshot almacenado."""
    return _status_payload()


@app.post("/api/refresh")
async def refresh_usage(
    provider: str = Query("all", pattern="^(all|antigravity|claude|elevenlabs)$")
) -> dict[str, Any]:
    """Ejecuta /usage en vivo para uno o ambos asistentes y actualiza la caché.

    ElevenLabs se suma a "all" como mucho una vez por hora; pedido por su nombre,
    se consulta siempre.
    """
    cfg = load_config()
    targets = ["antigravity", "claude"] if provider == "all" else [provider]
    if provider == "all" and elevenlabs_is_due(_CACHE.get("elevenlabs")):
        targets.append("elevenlabs")
    await asyncio.gather(*(_refresh_provider(t, cfg) for t in targets))
    return _status_payload()


@app.get("/api/history")
async def get_history(
    hours: float = Query(24, gt=0, le=24 * 30)
) -> dict[str, Any]:
    """Devuelve el % disponible de cada límite en las últimas `hours` horas."""
    points = await asyncio.to_thread(load_history, hours)
    return {"hours": hours, "points": points}


@app.get("/api/history.csv")
async def get_history_csv(hours: float = Query(24 * 30, gt=0, le=24 * 30)) -> Response:
    """Descarga el historial de cuotas en CSV."""
    text = await asyncio.to_thread(history_csv, hours)
    return Response(
        "\ufeff" + text,  # BOM: Excel reconoce así UTF-8
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="historial-cuotas.csv"'},
    )


@app.get("/api/config")
async def get_config() -> dict[str, Any]:
    """Devuelve la configuración persistida en config.json."""
    return load_config()


@app.post("/api/config")
async def update_config(payload: ConfigUpdate) -> dict[str, Any]:
    """Actualiza la configuración persistida en config.json."""
    updates = payload.model_dump(exclude_none=True)
    try:
        return save_config(updates)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Panel local de uso de tokens y cuotas (/usage) para Antigravity CLI y Claude Code."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host de escucha")
    parser.add_argument("--port", type=int, default=8080, help="Puerto HTTP")
    args = parser.parse_args()
    host = args.host.strip().lower()
    if host in ("0.0.0.0", "::", ""):
        print(
            "AVISO: escuchando en todas las interfaces. El panel no tiene autenticación "
            "y permite lanzar los CLIs; úsalo solo en redes de confianza."
        )
        _ALLOWED_HOSTS.add("*")
    else:
        _ALLOWED_HOSTS.add(_hostname(host) or host)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
