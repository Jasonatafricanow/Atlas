"""Run the original Atlas UI against an MR-Mem TrueSpan HTTP service.

Supports either connecting to an already running remote/local MR-Mem service
(--mrmem-url) or launching an embedded local MR-Mem TrueSpan HTTP host when
--mrmem-data-dir is provided. Atlas never opens MR-Mem SQLite files directly.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import threading
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive-file", type=Path, required=True)
    parser.add_argument("--folio-file", type=Path, required=True)
    parser.add_argument(
        "--data-dir",
        type=Path,
        help="Optional Atlas local directory containing atlas_precision.sqlite",
    )
    parser.add_argument(
        "--mrmem-data-dir",
        type=Path,
        help="Optional local MR-Mem data dir to boot an embedded MR-Mem HTTP server",
    )
    parser.add_argument("--mrmem-url", help="Existing MR-Mem HTTP(S) service root")
    parser.add_argument("--mrmem-token-env", help="Env var holding the MR-Mem bearer token")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--port", type=int, default=8794)
    parser.add_argument("--native-port", type=int, default=0)
    parser.add_argument("--ready-file", type=Path)
    parser.add_argument("--runtime-config", type=Path)
    parser.add_argument("--runtime-writes", action="store_true")
    parser.add_argument(
        "--codex-read", action="store_true", help="enable explicit Terra medium query reading"
    )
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
        parser.error(
            "specify --mrmem-url for an active MR-Mem service, or --mrmem-data-dir to launch one locally"
        )

    from mr_mem_aml.config import RuntimeConfig
    from mr_mem_aml.server import build_server
    from mr_mem_aml.truespan.runtime_modes import local_ngram_encode
    from mr_mem_aml.truespan.tenant_pool import TenantTrueSpanPool

    token_env = "ATLAS_LOCAL_RUNTIME_TOKEN"
    os.environ[token_env] = secrets.token_urlsafe(32)
    if args.runtime_config:
        cfg = replace(
            RuntimeConfig.load(args.runtime_config),
            data_dir=args.mrmem_data_dir,
            host="127.0.0.1",
            port=args.native_port,
            auth_token_env=token_env,
            admin_token_env=token_env,
        )
    else:
        cfg = RuntimeConfig(
            data_dir=args.mrmem_data_dir,
            compiler={"type": "command", "argv": ["unused"]},
            host="127.0.0.1",
            port=args.native_port,
            auth_token_env=token_env,
            admin_token_env=token_env,
            tenant_isolation="per_user",
        )
    truespan_pool = TenantTrueSpanPool(
        data_dir=cfg.data_dir,
        tenant_isolation=cfg.tenant_isolation,
        compile_profile=cfg.compile_profile,
        encode_fn=local_ngram_encode,
        encoder_id="local-char-word-ngram-v1",
        vector_dim=512,
        add_fallback_mode="deterministic" if not args.runtime_config else None,
        sleep_llm_fn=None,
        decision_filter=None,
    )
    native = build_server(cfg, truespan_service=truespan_pool)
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
        truespan_pool.close()
        worker.join()


if __name__ == "__main__":
    main()
