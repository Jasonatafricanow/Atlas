"""Run the original Atlas UI against an MR-Mem v0.2 HTTP service.

Supports either connecting to an already running remote/local MR-Mem service
(--mrmem-url) or launching an embedded local MR-Mem HTTP host when --mrmem-data-dir
is provided. Atlas never opens MR-Mem SQLite files directly.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
import secrets
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive-file", type=Path, required=True)
    parser.add_argument("--folio-file", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, help="Optional Atlas local directory containing atlas_precision.sqlite")
    parser.add_argument("--mrmem-data-dir", type=Path, help="Optional local MR-Mem data dir to boot an embedded MR-Mem HTTP server")
    parser.add_argument("--mrmem-url", help="Existing MR-Mem v0.2 HTTP(S) service root")
    parser.add_argument("--mrmem-token-env", help="Env var holding the MR-Mem bearer token")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--port", type=int, default=8794)
    parser.add_argument("--native-port", type=int, default=0)
    parser.add_argument("--ready-file", type=Path)
    parser.add_argument("--runtime-config", type=Path)
    parser.add_argument("--runtime-writes", action="store_true")
    parser.add_argument("--codex-read", action="store_true", help="enable explicit Terra medium query reading")
    args = parser.parse_args()

    from atlas.codex_cli import CodexCli
    from atlas.server import create_server

    codex_reader = CodexCli(args.state_dir / "codex-read-cache") if args.codex_read else None

    if args.mrmem_url:
        ui = create_server(
            args.data_dir,
            port=args.port,
            mrmem_user=args.user_id,
            mrmem_url=args.mrmem_url,
            mrmem_token_env=args.mrmem_token_env,
            archive_file=args.archive_file,
            folio_file=args.folio_file,
            state_dir=args.state_dir,
            runtime_writes=args.runtime_writes,
            codex_reader=codex_reader,
        )
        ready = dict(
            ui=f"http://127.0.0.1:{ui.server_port}",
            native=args.mrmem_url,
            mode="remote-http",
            mutations=args.runtime_writes,
            codex_read=args.codex_read,
        )
        if args.ready_file:
            args.ready_file.parent.mkdir(parents=True, exist_ok=True)
            args.ready_file.write_text(json.dumps(ready), encoding="utf-8")
        print(json.dumps(ready), flush=True)
        try:
            ui.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            ui.server_close()
        return

    if not args.mrmem_data_dir:
        parser.error("specify --mrmem-url for an active MR-Mem service, or --mrmem-data-dir to launch one locally")
    if args.runtime_writes and not args.runtime_config:
        parser.error("--runtime-writes requires an explicit compiler configuration")

    from mr_mem_aml.config import RuntimeConfig
    from mr_mem_aml.runtime import MemoryRuntime
    from mr_mem_aml.server import RuntimeHost, build_server

    token_env = "ATLAS_LOCAL_RUNTIME_TOKEN"
    os.environ[token_env] = secrets.token_urlsafe(32)
    if args.runtime_config:
        cfg = replace(
            RuntimeConfig.load(args.runtime_config),
            data_dir=args.mrmem_data_dir,
            host="127.0.0.1",
            port=args.native_port,
            auth_token_env=token_env,
        )
    else:
        cfg = RuntimeConfig(
            data_dir=args.mrmem_data_dir,
            host="127.0.0.1",
            port=args.native_port,
            auth_token_env=token_env,
            compiler={
                "type": "command",
                "argv": [sys.executable, "-c", "raise RuntimeError('Preservation mode has no compiler configured')"],
            },
            path_a_engine="tree",
            placement="points",
            raw_base=True,
            compile_before_search=False,
            embedding=None,
            hyde="off",
            decision=None,
            line_read={"raw_fill": 0, "hit_anchors": True},
        )
    host = RuntimeHost(lambda: MemoryRuntime(cfg))
    native = build_server(cfg, host)
    worker = threading.Thread(target=native.serve_forever, daemon=True)
    worker.start()
    try:
        ui = create_server(
            args.data_dir,
            port=args.port,
            mrmem_user=args.user_id,
            mrmem_url=f"http://127.0.0.1:{native.server_port}",
            mrmem_token_env=token_env,
            archive_file=args.archive_file,
            folio_file=args.folio_file,
            state_dir=args.state_dir,
            runtime_writes=args.runtime_writes,
            codex_reader=codex_reader,
        )
        ready = dict(
            ui=f"http://127.0.0.1:{ui.server_port}",
            native=f"http://127.0.0.1:{native.server_port}",
            mode="configured" if args.runtime_config else "preserved-no-model",
            mutations=args.runtime_writes,
            codex_read=args.codex_read,
        )
        if args.ready_file:
            args.ready_file.parent.mkdir(parents=True, exist_ok=True)
            args.ready_file.write_text(json.dumps(ready), encoding="utf-8")
        print(json.dumps(ready), flush=True)
        try:
            ui.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            ui.server_close()
    finally:
        native.shutdown()
        native.server_close()
        host.close()
        worker.join()


if __name__ == "__main__":
    main()
