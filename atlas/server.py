"""Loopback-first, read-only UI server. Runtime data is never served as a file."""
from __future__ import annotations

import hmac
import importlib.resources
import json
import os
import sqlite3
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .backends.atlas_sqlite import AtlasSqliteBackend
from .backends.base import dispatch


def web_root() -> Path:
    """Resolve frontend assets from source tree first, then packaged atlas/_web."""
    repo_web = Path(__file__).resolve().parent.parent / "web"
    if (repo_web / "app.html").is_file():
        return repo_web
    pkg_web = importlib.resources.files("atlas").joinpath("_web")
    return Path(str(pkg_web))


WEB = web_root()


def _parse_csv_env(name: str) -> set[str]:
    return {item.strip() for item in os.environ.get(name, "").split(",") if item.strip()}


class AtlasHTTPServer(ThreadingHTTPServer):
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *args):
        pass  # URLs can contain private search terms; never log requests.

    def reply(self, status, body, mime="application/json; charset=utf-8", extra_headers=None, allow_inline_style_attr=False):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        style_policy = (
            "style-src 'self'; style-src-elem 'self'; style-src-attr 'unsafe-inline'"
            if allow_inline_style_attr
            else "style-src 'self'"
        )
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; "
            + style_policy
            + "; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
        )
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def error(self, code):
        self.reply(code, json.dumps({"error": code}).encode())

    def _unauthorized(self):
        self.reply(
            401,
            json.dumps({"error": 401}).encode(),
            extra_headers={"WWW-Authenticate": 'Bearer realm="atlas"'},
        )

    def _check_auth(self) -> bool:
        token = getattr(self.server, "auth_token", None)
        if not token:
            return True
        header = self.headers.get("Authorization", "")
        scheme, _, provided = header.partition(" ")
        if scheme.lower() != "bearer" or not provided.strip():
            self._unauthorized()
            return False
        if not hmac.compare_digest(
            provided.strip().encode("utf-8"),
            token.encode("utf-8"),
        ):
            self._unauthorized()
            return False
        return True

    def _allowed_hosts(self) -> set[str]:
        port = self.server.server_port
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.server.allowed_hosts:
            for entry in self.server.allowed_hosts:
                allowed.add(entry)
                if ":" not in entry:
                    allowed.add(f"{entry}:{port}")
        return allowed

    def _allowed_origins(self) -> set[str]:
        origins = {"http://" + h for h in self._allowed_hosts()}
        if self.server.allowed_origins:
            origins |= set(self.server.allowed_origins)
        return origins

    def do_GET(self):
        host = self.headers.get("Host", "")
        allowed_hosts = self._allowed_hosts()
        if host not in allowed_hosts or self.headers.get("Sec-Fetch-Site") == "cross-site":
            return self.error(403)
        origin = self.headers.get("Origin")
        if origin and origin not in self._allowed_origins():
            return self.error(403)
        url = urlsplit(self.path)
        is_api = url.path.startswith("/api/")
        path = (
            ("original.html" if self.server.full_app else "app.html")
            if url.path == "/"
            else url.path.lstrip("/")
        )
        is_shell = (not is_api) and (path in self.server.assets)
        if not is_shell or self.headers.get("Authorization"):
            if not self._check_auth():
                return
        try:
            if is_api:
                params = {k: v[-1] for k, v in parse_qs(url.query).items()}
                if self.server.full_app:
                    allow_csrf = (not getattr(self.server, "allow_non_loopback", False)) or bool(
                        getattr(self.server, "auth_token", None)
                    )
                    result = self.server.full_app.get(url.path[5:], params, allow_csrf_token=allow_csrf)
                    return self.reply(200, json.dumps(result, ensure_ascii=False).encode())
                if self.server.mrmem_user:
                    from .backends.mrmem_full import MrMemFull
                    reader = MrMemFull(
                        self.server.mrmem_user,
                        self.server.mrmem_search,
                        data_dir=self.server.data_dir,
                    )
                    route = url.path[5:]
                    methods = {
                        "search": reader.search,
                        "detail": reader.detail,
                        "evidence": reader.evidence,
                        "toc": reader.overview,
                        "home": reader.overview,
                        "lines": reader.overview,
                        "line": reader.detail,
                        "entities": reader.unavailable,
                        "entity": reader.unavailable,
                    }
                    result = methods[route](params)
                    return self.reply(200, json.dumps(result, ensure_ascii=False).encode())
                backend = self.server.backend_factory(self.server.data_dir, params.get("sensitive") == "1")
                result = dispatch(backend, url.path[5:], params)
                return self.reply(200, json.dumps(result, ensure_ascii=False).encode())
            path = ("original.html" if self.server.full_app else "app.html") if url.path == "/" else url.path.lstrip("/")
            if path not in self.server.assets:
                return self.error(404)
            asset = self.server.web_dir / path
            mime = {".html": "text/html", ".css": "text/css", ".js": "text/javascript"}[asset.suffix]
            allow_inline_attr = bool(self.server.full_app) and path == "original.html"
            self.reply(200, asset.read_bytes(), mime + "; charset=utf-8", allow_inline_style_attr=allow_inline_attr)
        except KeyError:
            self.error(404)
        except (ValueError, TypeError, IndexError):
            self.error(409)
        except PermissionError:
            self.error(403)
        except (sqlite3.Error, OSError):
            self.error(503)

    def do_POST(self):
        host = self.headers.get("Host", "")
        if host not in self._allowed_hosts() or self.headers.get("Sec-Fetch-Site") == "cross-site":
            return self.error(403)
        if not self._check_auth():
            return
        full = self.server.full_app
        if not full:
            return self.error(405)
        provided_csrf = self.headers.get("X-Atlas-Token") or ""
        if (
            self.headers.get("Origin") not in self._allowed_origins()
            or not hmac.compare_digest(
                provided_csrf.encode("utf-8"),
                full.token.encode("utf-8"),
            )
        ):
            return self.error(403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16 * 1024 * 1024:
                return self.error(413)
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                return self.error(400)
            url = urlsplit(self.path)
            params = {k: v[-1] for k, v in parse_qs(url.query).items()}
            result = full.post(url.path.removeprefix("/api/"), body, params=params)
            return self.reply(200, json.dumps(result, ensure_ascii=False).encode())
        except PermissionError:
            self.error(403)
        except KeyError:
            self.error(404)
        except (ValueError, TypeError, IndexError):
            self.error(409)
        except (OSError, sqlite3.Error):
            self.error(503)

    def reject_write(self):
        if not self._check_auth():
            return
        self.error(405)

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = reject_write


def create_server(
    data_dir=None,
    host="127.0.0.1",
    port=8765,
    *,
    backend_factory=AtlasSqliteBackend,
    digest_dir=None,
    mrmem_user=None,
    mrmem_url=None,
    mrmem_token_env=None,
    mrmem_service=None,
    archive_file=None,
    folio_file=None,
    state_dir=None,
    runtime_writes=False,
    codex_reader=None,
    allow_non_loopback=False,
    allowed_origins=None,
    allowed_hosts=None,
    auth_token=None,
):
    if not allow_non_loopback and host not in ("127.0.0.1", "localhost"):
        raise ValueError("serve binds to loopback only (pass --allow-non-loopback to override)")
    resolved_token = (
        os.environ.get("ATLAS_AUTH_TOKEN", "") if auth_token is None else auth_token
    ).strip()
    if allow_non_loopback and not resolved_token:
        raise ValueError("--allow-non-loopback requires ATLAS_AUTH_TOKEN or --auth-token")

    from .backends.mrmem_search import MrMemService
    search_service = mrmem_service if mrmem_service is not None else (
        MrMemService(mrmem_url, mrmem_token_env) if mrmem_url else None
    )

    if archive_file:
        if not Path(archive_file).is_file():
            raise ValueError("archive file unavailable")
    elif mrmem_user:
        if search_service is None:
            raise ValueError("serve --backend mrmem requires --mrmem-url")
        if digest_dir:
            raise ValueError("MR-Mem reader does not consume ATLAS digest files")
        # Lightweight HTTP connectivity verification (replaces local SQLite checks).
        if hasattr(search_service, "health"):
            search_service.health()
        else:
            search_service.export_memories(mrmem_user, active_only=True, limit=1)
        from .backends.mrmem_full import MrMemFull
        MrMemFull(mrmem_user, search_service, data_dir=data_dir)
    elif not data_dir or not (Path(data_dir) / "graph.sqlite").is_file():
        raise ValueError("serve requires an existing graph.sqlite in an explicit data directory")

    full = None
    if archive_file:
        from .full_app import FullApp
        full = FullApp(
            archive_file,
            data_dir=data_dir,
            user_id=mrmem_user,
            service=search_service,
            folio_file=folio_file,
            state_dir=state_dir,
            runtime_writes=runtime_writes,
            codex_reader=codex_reader,
        )

    bind_host = host if allow_non_loopback else "127.0.0.1"
    server = AtlasHTTPServer((bind_host, port), Handler)
    server.data_dir = Path(data_dir).resolve() if data_dir else None
    server.full_app = full
    server.mrmem_user = mrmem_user
    server.mrmem_search = search_service
    server.backend_factory = partial(backend_factory, digest_dir=digest_dir) if digest_dir else backend_factory
    server.auth_token = resolved_token or None
    server.allow_non_loopback = bool(allow_non_loopback)

    hosts = _parse_csv_env("ATLAS_ALLOWED_HOSTS")
    if allowed_hosts:
        hosts |= {h.strip() for h in allowed_hosts if h and h.strip()}
    if allow_non_loopback and host not in ("127.0.0.1", "localhost", "0.0.0.0", "::"):
        hosts.add(host)
    server.allowed_hosts = hosts

    origins = _parse_csv_env("ATLAS_ALLOWED_ORIGINS")
    if allowed_origins:
        origins |= {o.strip() for o in allowed_origins if o and o.strip()}
    server.allowed_origins = origins

    current_web = web_root()
    server.web_dir = current_web
    server.assets = {
        "app.html",
        "mrmem.html",
        "mrmem.css",
        "theme.css",
        "original.html",
        "original.css",
        "folio.html",
        "folio.css",
    } | {
        p.relative_to(current_web).as_posix()
        for p in (current_web / "js").rglob("*.js")
        if p.resolve().is_relative_to(current_web.resolve())
    }
    return server


def serve(
    data_dir=None,
    host="127.0.0.1",
    port=8765,
    *,
    digest_dir=None,
    mrmem_user=None,
    mrmem_url=None,
    mrmem_token_env=None,
    archive_file=None,
    folio_file=None,
    state_dir=None,
    runtime_writes=False,
    codex_reader=None,
    allow_non_loopback=False,
    allowed_origins=None,
    allowed_hosts=None,
    auth_token=None,
):
    with create_server(
        data_dir,
        host,
        port,
        digest_dir=digest_dir,
        mrmem_user=mrmem_user,
        mrmem_url=mrmem_url,
        mrmem_token_env=mrmem_token_env,
        archive_file=archive_file,
        folio_file=folio_file,
        state_dir=state_dir,
        runtime_writes=runtime_writes,
        codex_reader=codex_reader,
        allow_non_loopback=allow_non_loopback,
        allowed_origins=allowed_origins,
        allowed_hosts=allowed_hosts,
        auth_token=auth_token,
    ) as server:
        display_host = host if allow_non_loopback else "127.0.0.1"
        print(f"ATLAS: http://{display_host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
