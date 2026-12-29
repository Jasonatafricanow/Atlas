"""Original Atlas composition: archive lenses, MR-Mem v0.2 runtime, sealed folio."""
from __future__ import annotations

import secrets
from .archive import Archive
from .folio_store import FolioStore, digest
from .backends.mrmem_full import MrMemFull


class FullApp:
    def __init__(self, archive_file, *, data_dir=None, user_id=None, service=None,
                 folio_file=None, state_dir=None, runtime_writes=False, codex_reader=None):
        self.archive = Archive(archive_file)
        if not self.archive.verify()['valid']:
            raise ValueError('archive integrity failed')
        self.native = MrMemFull(user_id, service, data_dir=data_dir) if user_id else None
        self.service = service
        self.user_id = user_id
        self.folio = FolioStore(folio_file, state_dir) if folio_file and state_dir else None
        self.token = secrets.token_urlsafe(32)
        self.runtime_writes = runtime_writes
        from .model_readout import ModelReadout
        self.model_reader = ModelReadout(self.native, codex_reader) if self.native and codex_reader else None

    def get(self, route, params, *, allow_csrf_token=True):
        if route == 'archive/data':
            return self.archive.projection(params.get('sensitive') == '1')
        if route == 'archive/verify':
            return self.archive.verify()
        if route == 'archive/evidence':
            return self.archive.evidence(params['id'], params.get('sensitive') == '1')
        if route == 'runtime/capabilities':
            return dict(
                storage=self.native is not None,
                service=self.service is not None,
                mutations=self.runtime_writes and self.service is not None,
                folio=self.folio is not None,
                model_read=self.model_reader is not None,
                model='gpt-6.1-terra' if self.model_reader else None,
                reasoning_effort='medium' if self.model_reader else None,
                token=self.token if allow_csrf_token else None,
                source_contract='MR-Mem v0.2 (/v1/export/*)',
            )
        if route == 'runtime/health':
            if not self.service:
                return dict(status='disconnected')
            if hasattr(self.service, 'health'):
                return self.service.health()
            return self.service.call('health')
        if route == 'folio':
            if not self.folio:
                raise KeyError('folio not configured')
            doc = self.folio.read()
            return dict(
                doc=doc,
                revision=digest(doc),
                scope=digest(str(self.folio.seed.resolve()))[:20],
                token=self.token if allow_csrf_token else None,
            )
        if route.startswith('runtime/'):
            if not self.native:
                raise KeyError('native store not configured')
            methods = {
                'catalog': self.native.catalog,
                'detail': self.native.detail,
                'segments': self.native.overview,
                'graph': self.native.graph,
                'products': self.native.products,
                'history': self.native.history,
                'sources': self.native.sources,
                'raw-evidence': self.native.raw_evidence,
                'evidence': self.native.evidence,
                'search': self.native.search,
            }
            return methods[route[8:]](params)
        raise KeyError('unknown full-app route')

    def post(self, route, payload, params=None):
        if route == 'folio':
            if not self.folio:
                raise KeyError('folio unavailable')
            return dict(revision=self.folio.save(payload['doc'], payload['revision']))
        if route == 'runtime/read':
            if not self.model_reader:
                raise PermissionError('model reader disabled')
            sensitive = bool(
                payload.get('sensitive') is True or (params or {}).get('sensitive') == '1'
            )
            return self.model_reader.read(payload.get('query'), sensitive=sensitive)
        if not self.runtime_writes or not self.service:
            raise PermissionError('runtime mutations disabled')
        if route == 'runtime/add':
            from .tasks.guard import redact, FilterCounter
            for message in payload.get('messages', []):
                text = message.get('content') if isinstance(message, dict) else None
                if isinstance(text, str) and redact(text, FilterCounter()) != text:
                    raise ValueError('message contains credentials')
            # The browser cannot switch the configured user scope.
            if hasattr(self.service, 'add'):
                opt_kwargs = {
                    k: payload[k]
                    for k in (
                        'inline_proposal',
                        'raw_compiler_output',
                        'compile_profile',
                        'source_kind',
                        'facets',
                        'contradicts',
                        'forgets',
                        'updates',
                        'after',
                        'standing',
                        'occurred_at_hint',
                        'defer_compile',
                    )
                    if k in payload and payload[k] is not None
                }
                return self.service.add(
                    user_id=self.user_id,
                    session_id=payload.get('session_id', 'default'),
                    messages=payload.get('messages', []),
                    request_id=payload.get('request_id'),
                    **opt_kwargs,
                )
            return self.service.call('add', dict(payload, user_id=self.user_id))
        if route == 'runtime/flush':
            scope = payload.get('scope')
            if scope == 'all_users':
                if hasattr(self.service, 'flush'):
                    return self.service.flush(user_id=None)
                return self.service.call('admin/flush', {})
            if self.user_id:
                if hasattr(self.service, 'flush'):
                    return self.service.flush(user_id=self.user_id)
                return self.service.call('admin/flush', {'user_id': self.user_id})
            raise ValueError('flush affects all pending users')
        raise KeyError('unknown write route')
