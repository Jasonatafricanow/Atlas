// The sole network boundary. Responses are never cached or retained here.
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
  } catch { /* sessionStorage may be unavailable */ }
}

export async function read(route, params = {}, signal) {
  const query = new URLSearchParams(params);
  const url = `/api/${route}?${query}`;
  const send = token => fetch(url, {
    signal, cache: 'no-store', credentials: 'same-origin',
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
  if (!response.ok) {
    const messages = {401: '需要有效的访问令牌 (Bearer Token) 才能读取数据。', 404: '记录不存在，或当前敏感设置下不可见。', 409: '记录或证据校验失败，未显示原文。', 503: '本地数据库暂不可读，请检查服务配置。'};
    throw new Error(messages[response.status] || '读取失败，请重试。');
  }
  return response.json();
}
