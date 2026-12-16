// Every write carries this header; the server refuses writes without it (cross-site protection).
const HEADERS = { "X-Requested-With": "practice-desk" };

export async function api(path, { json, body, method, ...rest } = {}) {
  const res = await fetch(path, {
    method: method || (json || body ? "POST" : "GET"),
    credentials: "same-origin",
    headers: json ? { ...HEADERS, "Content-Type": "application/json" } : HEADERS,
    body: json ? JSON.stringify(json) : body,
    ...rest,
  });
  const data = (res.headers.get("content-type") || "").includes("json") ? await res.json() : null;
  if (!res.ok) {
    const err = new Error(data?.error?.message || `Request failed (${res.status})`);
    err.status = res.status;
    throw err;
  }
  return data;
}

// Tiny router: the address bar is the state, so every view (and every citation) is a real link.
export function navigate(to) {
  history.pushState(null, "", to);
  dispatchEvent(new PopStateEvent("popstate"));
}

export function Link({ to, children, ...rest }) {
  return (
    <a href={to} onClick={(e) => { if (!e.metaKey && !e.ctrlKey) { e.preventDefault(); navigate(to); } }} {...rest}>
      {children}
    </a>
  );
}

// A fixed colour per client, so working in the wrong client is noticeable at a glance.
export function clientColour(id) {
  let n = 0;
  for (const ch of String(id)) n = (n * 31 + ch.charCodeAt(0)) >>> 0;
  return `hsl(${n % 360}, 55%, 38%)`;
}
