'use strict';
const byId = id => document.getElementById(id);
let version = 0;
let evidenceVersion = 0;
let sessionBearer = '';
function getBearer() {
  try { return globalThis.sessionStorage?.getItem('atlas-bearer-token') || sessionBearer; }
  catch { return sessionBearer; }
}
function setBearer(value) {
  sessionBearer = value || '';
  try {
    if (sessionBearer) globalThis.sessionStorage?.setItem('atlas-bearer-token', sessionBearer);
    else globalThis.sessionStorage?.removeItem('atlas-bearer-token');
  } catch { /* sessionStorage unavailable */ }
}
function clearEvidence() {
  evidenceVersion++;
  byId('drawer').close();
  byId('quote').textContent = '';
}
async function api(route, params) {
  const url = `/api/${route}?${new URLSearchParams(params)}`;
  const send = token => fetch(url, {
    cache: 'no-store',
    ...(token ? {headers: {Authorization: `Bearer ${token}`}} : {}),
  });
  let token = getBearer();
  let response = await send(token);
  if (response.status === 401 && typeof globalThis.prompt === 'function') {
    if (token) setBearer('');
    const entered = (globalThis.prompt('请输入 Atlas 访问令牌 (Bearer Token)：') || '').trim();
    if (entered) {
      setBearer(entered);
      response = await send(entered);
      if (response.status === 401) setBearer('');
    }
  }
  if (!response.ok) throw new Error(response.status === 401 ? '需要有效的访问令牌 (Bearer Token)' : `读取失败 (${response.status})`);
  return response.json();
}
function text(parent, tag, value) {
  const element = document.createElement(tag);
  element.textContent = value;
  parent.append(element);
  return element;
}
function error(e) { byId('status').textContent = e.message; }
async function detail(id, selectedVersion) {
  clearEvidence();
  const root = byId('detail');
  globalThis.AtlasMotion?.cancel(root);
  root.replaceChildren();
  root.setAttribute?.('aria-busy', 'true');
  byId('status').textContent = '正在读取 SB…';
  let data;
  try { data = await api('detail', {id}); }
  catch (e) { if (selectedVersion === version) error(e); return; }
  finally { if (selectedVersion === version) root.setAttribute?.('aria-busy', 'false'); }
  if (selectedVersion !== version) return;
  byId('status').textContent = 'SB 已更新';
  root.replaceChildren();
  text(root, 'h2', 'SB');
  text(root, 'p', data.text);
  text(root, 'p', data.ts || '时间未知');
  text(root, 'h3', '关联成熟段（保留版本）');
  if (!data.segments.length) text(root, 'p', '暂无关联成熟段');
  for (const segment of data.segments) {
    text(root, 'p', segment.summary);
    text(root, 'small', `段版本顺序 ${segment.last_seq}`);
    for (const member of segment.member_ids) {
      const button = text(root, 'button', member === id ? '当前 SB' : '查看关联 SB');
      button.disabled = member === id;
      button.onclick = () => { const selection = ++version; detail(member, selection).catch(error); };
    }
  }
  data.evidence.forEach((ref, index) => {
    const button = text(root, 'button', `原文证据 ${index + 1}`);
    button.onclick = async () => {
      clearEvidence();
      const token = evidenceVersion;
      byId('status').textContent = '正在读取证据…';
      try {
        const source = await api('evidence', {id,index,fingerprint:ref.fingerprint});
        if (token !== evidenceVersion || selectedVersion !== version) return;
        byId('quote').textContent = `${source.ts || '时间未知'} · ${source.role}\n${source.quote}`;
        byId('drawer').showModal();
        byId('status').textContent = '证据已打开';
      } catch (e) { if (token === evidenceVersion && selectedVersion === version) error(e); }
    };
  });
  globalThis.AtlasMotion?.enter(root, 'detail');
}
byId('find').onsubmit = async event => {
  event.preventDefault();
  const token = ++version;
  clearEvidence();
  globalThis.AtlasMotion?.cancel(byId('detail'));
  globalThis.AtlasMotion?.cancel(byId('results'));
  byId('detail').replaceChildren();
  byId('results').replaceChildren();
  byId('results').setAttribute?.('aria-busy', 'true');
  byId('detail').setAttribute?.('aria-busy', 'false');
  byId('status').textContent = '正在检索记忆…';
  try {
    const data = await api('search', {q:byId('query').value});
    if (token !== version) return;
    byId('status').textContent = `显示 ${data.items.length} 项`;
    for (const item of data.items) {
      if (data.search_mode === 'mrmem_runtime') {
        const article = document.createElement('article');
        byId('results').append(article);
        text(article, 'p', item.text);
        if (!item.memory_ids.length) text(article, 'small', '原生读出 · 暂无可验证 SB 跳转');
        for (const id of item.memory_ids) {
          const button = text(article, 'button', '查看 SB 与证据');
          button.onclick = () => { const selection = ++version; detail(id, selection).catch(error); };
        }
      } else {
        const button = text(byId('results'), 'button', item.text);
        button.onclick = () => { const selection = ++version; detail(item.id, selection).catch(error); };
      }
    }
    globalThis.AtlasMotion?.enter(byId('results'));
  } catch (e) { if (token === version) error(e); }
  finally { if (token === version) byId('results').setAttribute?.('aria-busy', 'false'); }
};
byId('close').onclick = clearEvidence;
byId('drawer').addEventListener('close', () => {
  if (!byId('drawer').open) { evidenceVersion++; byId('quote').textContent = ''; }
});
document.addEventListener('visibilitychange', () => { if (document.hidden) clearEvidence(); });
