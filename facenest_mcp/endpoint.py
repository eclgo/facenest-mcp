"""Find + parse FaceNest's `mcp_endpoint.json`.

Two discovery layers:

1. **Pointer** -- once the MCP service is turned on, the app writes
   ``<per-user config>/FaceNest/mcp_endpoint_pointer.json`` holding only the
   *path* of its endpoint file. The shipped Windows app is portable, so its real
   location (``<install>/data/mcp_endpoint.json``) cannot be guessed from the
   adapter side. The pointer never stores the token.
2. **Legacy guesses** -- environment variables, ``%LOCALAPPDATA%\\FaceNest\\
   data``, the current directory, ``~/FaceNest/data``.

Several installed copies can each register a pointer entry. Entries are tried
newest first; one whose port actually accepts a connection wins. If none
answers, the newest parseable entry is returned so the caller reports
"FaceNest is not reachable" instead of "endpoint file not found".
"""

from __future__ import annotations

import json
import os
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

POINTER_NAME = "mcp_endpoint_pointer.json"


class EndpointError(RuntimeError):
    """A one-line message meant for the user — never a traceback."""


@dataclass
class Endpoint:
    host: str
    port: int
    token: str
    api_version: str = "1"
    allow_write: bool = False

    @property
    def base_url(self) -> str:
        host = self.host or "127.0.0.1"
        return f"http://{host}:{int(self.port)}"


def _pointer_candidates() -> List[Path]:
    out: List[Path] = []
    override = os.environ.get("FACENEST_POINTER")
    if override:
        out.append(Path(override))
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            out.append(Path(base) / "FaceNest" / POINTER_NAME)
    elif sys.platform == "darwin":
        out.append(Path.home() / "Library" / "Application Support" / "FaceNest" / POINTER_NAME)
    else:
        out.append(Path.home() / ".local" / "share" / "FaceNest" / POINTER_NAME)
    return out


def _pointer_paths() -> List[Path]:
    """Endpoint files registered by running/installed app copies, newest first."""
    entries = []
    for ptr in _pointer_candidates():
        try:
            data = json.loads(ptr.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items = data.get("endpoints") if isinstance(data, dict) else None
        if not isinstance(items, list):
            continue
        for it in items:
            if not isinstance(it, dict) or not it.get("path"):
                continue
            try:
                updated = int(it.get("updated") or 0)
            except (TypeError, ValueError):
                updated = 0
            entries.append((updated, Path(str(it["path"]))))
    entries.sort(key=lambda e: e[0], reverse=True)
    return [p for _, p in entries]


def _candidate_paths() -> List[Path]:
    """Ordered most likely to least likely: explicit env vars, pointer, then guesses."""
    out: List[Path] = []
    env_file = os.environ.get("FACENEST_ENDPOINT")
    if env_file:
        out.append(Path(env_file))
    # Two names for the data folder: FACENEST_DATA_DIR is the adapter's own, FACE_DATA_DIR
    # is the one FaceNest itself uses - a user who set it for the app means the same folder.
    for var in ("FACENEST_DATA_DIR", "FACE_DATA_DIR"):
        data_dir = os.environ.get(var)
        if data_dir:
            out.append(Path(data_dir) / "mcp_endpoint.json")
    out.extend(_pointer_paths())

    home = Path.home()
    local = os.environ.get("LOCALAPPDATA")
    roaming = os.environ.get("APPDATA")
    for base in (local, roaming):
        if base:
            out.append(Path(base) / "FaceNest" / "data" / "mcp_endpoint.json")
    out += [
        Path.cwd() / "data" / "mcp_endpoint.json",
        Path.cwd() / "mcp_endpoint.json",
        home / "FaceNest" / "data" / "mcp_endpoint.json",
    ]
    return out


def _parse(cand: Path) -> Optional[Endpoint]:
    """Endpoint from one file, or None when the file lacks a port/token."""
    data = json.loads(cand.read_text(encoding="utf-8"))
    host = str(data.get("host") or "127.0.0.1")
    port = int(data.get("port") or 0)
    token = str(data.get("token") or "")
    if not port or not token:
        return None
    return Endpoint(host=host, port=port, token=token,
                    api_version=str(data.get("api_version") or "1"),
                    allow_write=bool(data.get("allow_write")))


def _alive(ep: Endpoint, timeout: float = 0.4) -> bool:
    """Cheap TCP reachability probe — picks the running copy when several exist."""
    try:
        with socket.create_connection((ep.host or "127.0.0.1", int(ep.port)),
                                      timeout=timeout):
            return True
    except OSError:
        return False


def _not_found(tried: List[str], pointer: Optional[Path] = None) -> EndpointError:
    shown = "\n  - ".join(tried[:8])
    hint = ""
    if pointer is not None:
        # A portable install's data folder cannot be guessed. When the pointer is
        # missing too, saying so is what tells the user "the app has not written
        # it yet / the service was never turned on" instead of "wrong folder".
        state = "found" if pointer.is_file() else "not found"
        hint = f"\nDiscovery pointer: {pointer} ({state})"
    return EndpointError(
        "FaceNest's mcp_endpoint.json was not found. Do one of these:\n"
        "  1) Open FaceNest → Settings → AI agent (MCP) → tick \"Expose the MCP service\";\n"
        "  2) Pass the file that page shows: --endpoint \"<path copied from it>\";\n"
        "  3) Or set the environment variable FACENEST_ENDPOINT=<full path to that file>."
        + hint + "\nLocations already tried:\n  - " + shown)


def load_endpoint(path: Optional[str] = None) -> Endpoint:
    """Read the endpoint file; on failure raise EndpointError with an actionable message."""
    if path:
        cand = Path(path)
        if not cand.is_file():
            raise _not_found([str(cand)])
        try:
            ep = _parse(cand)
        except (OSError, ValueError) as exc:
            raise EndpointError(f"Could not read {cand}: {exc}") from exc
        if ep is None:
            raise EndpointError(
                f"{cand} has no port/token — open FaceNest and turn the service on under "
                "Settings → AI agent (MCP), then try again.")
        return ep

    tried: List[str] = []
    fallback: Optional[Endpoint] = None
    for cand in _candidate_paths():
        tried.append(str(cand))
        try:
            if not cand.is_file():
                continue
            ep = _parse(cand)
        except (OSError, ValueError):
            continue
        if ep is None:
            continue
        if _alive(ep):
            return ep
        fallback = fallback or ep
    if fallback is not None:
        return fallback                 # let the HTTP client report "unreachable"

    raise _not_found(tried, _pointer_candidates()[0])
