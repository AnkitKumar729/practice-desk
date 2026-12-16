import { useEffect, useRef, useState } from "react";
import { api, Link } from "./api.jsx";
import PageImage from "./PageImage.jsx";

const BUSY = ["queued", "processing"];

export default function Workspace({ ws }) {
  const [docs, setDocs] = useState([]);
  const [selected, setSelected] = useState(null); // evidence item shown on the right
  const load = () => api(`/api/ws/${ws.id}/documents`).then((d) => setDocs(d.documents));
  useEffect(() => { load(); }, [ws.id]);
  const busy = docs.filter((d) => BUSY.includes(d.status)).length;
  useEffect(() => { // poll only while something is still being processed
    if (!busy) return;
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  }, [busy, ws.id]);

  return (
    <div className="workspace">
      <Documents ws={ws} docs={docs} reload={load} />
      <Chat ws={ws} docs={docs} busy={busy} onCite={setSelected} />
      <Evidence ws={ws} item={selected} />
    </div>
  );
}

function Documents({ ws, docs, reload }) {
  const [results, setResults] = useState([]);
  const [limits, setLimits] = useState(null);
  const [fault, setFault] = useState("");
  const [dragging, setDragging] = useState(false);
  const input = useRef();
  useEffect(() => { api(`/api/ws/${ws.id}/limits`).then(setLimits); }, [ws.id]);

  const upload = async (files) => {
    if (!files.length) return;
    const body = new FormData();
    [...files].forEach((f) => body.append("files", f));
    if (fault) body.append("simulate_fault", fault);
    try {
      setResults((await api(`/api/ws/${ws.id}/documents`, { body })).documents);
    } catch (e) { setResults([{ filename: "Upload", error: { message: e.message } }]); }
    input.current.value = "";
    reload();
  };
  const retry = (id) => api(`/api/ws/${ws.id}/documents/${id}/retry`, { method: "POST" }).then(reload);

  return (
    <section className="col docs" aria-label="Documents">
      <h2>Documents</h2>
      <div
        className={`drop ${dragging ? "over" : ""}`}
        onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => { e.preventDefault(); setDragging(false); upload(e.dataTransfer.files); }}
      >
        <label>Drop PDF, PNG or JPEG files here, or choose
          <input ref={input} type="file" multiple accept=".pdf,.png,.jpg,.jpeg" onChange={(e) => upload(e.target.files)} />
        </label>
        {limits && <p className="small muted">Up to {limits.max_file_mb} MB a file, {limits.max_files_per_upload} files at once, {limits.max_pdfs_per_workspace} PDFs per client.</p>}
        {limits?.demo_faults && (
          <label className="small">Demo: simulate a temporary fault in
            <select value={fault} onChange={(e) => setFault(e.target.value)}>
              <option value="">no fault</option><option value="extract">reading</option><option value="index">indexing</option>
            </select>
          </label>
        )}
      </div>
      {results.length > 0 && (
        <ul className="results" aria-live="polite">
          {results.map((r, i) => (
            <li key={i} className={r.error ? "error" : ""}>
              {r.filename}: {r.error ? r.error.message : r.duplicate ? r.message : "accepted, queued"}
            </li>
          ))}
        </ul>
      )}
      <table className="doclist">
        <thead><tr><th>File</th><th>Status</th><th>Checks</th></tr></thead>
        <tbody>
          {docs.map((d) => (
            <tr key={d.id}>
              <td>
                {d.status === "ready" ? <Link to={`/ws/${ws.id}/d/${d.id}`}>{d.filename}</Link> : d.filename}
                <div className="small muted">{[d.doc_type, d.vendor, d.total && `${d.currency || ""} ${d.total}`].filter(Boolean).join(" · ")}</div>
              </td>
              <td>
                <span className={`status ${d.status}`}>{d.status}</span>
                {d.status !== "ready" && <div className="small muted">{d.stage === "extract" ? "reading" : "indexing"}{d.attempts > 0 && `, attempt ${d.attempts}`}</div>}
                {d.status === "failed" && (
                  <>
                    <div className="small error">{d.error_message}</div>
                    <button className="small" onClick={() => retry(d.id)}>Retry</button>
                  </>
                )}
              </td>
              <td className="small">
                {d.reconciliation && <span className={d.reconciliation === "ok" ? "ok" : "warn"}>totals {d.reconciliation.replace("_", " ")}</span>}
                {d.warning_count > 0 && <div className="warn">{d.warning_count} warning{d.warning_count > 1 ? "s" : ""}</div>}
              </td>
            </tr>
          ))}
          {docs.length === 0 && <tr><td colSpan="3" className="muted">No documents yet.</td></tr>}
        </tbody>
      </table>
    </section>
  );
}

function Chat({ ws, docs, busy, onCite }) {
  const [chats, setChats] = useState([]);
  const [chatId, setChatId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [question, setQuestion] = useState("");
  const [scope, setScope] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(null);
  const end = useRef();

  useEffect(() => {
    api(`/api/ws/${ws.id}/chats`).then((list) => { setChats(list); if (list[0]) open(list[0].id); });
  }, [ws.id]);
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [messages, pending]);

  const open = (id) => { setChatId(id); api(`/api/ws/${ws.id}/chats/${id}`).then((c) => setMessages(c.messages)); };
  const newChat = async () => {
    const c = await api(`/api/ws/${ws.id}/chats`, { method: "POST" });
    setChats([c, ...chats]); setChatId(c.id); setMessages([]);
    return c.id;
  };
  const ask = async (e) => {
    e.preventDefault();
    const q = question.trim();
    if (!q) return;
    setPending(true); setError(null);
    try {
      const id = chatId || await newChat();
      const result = await api(`/api/ws/${ws.id}/chats/${id}/ask`, { json: { question: q, document_id: scope || null } });
      setMessages((m) => [...m, { role: "user", content: { question: q } }, { role: "assistant", content: result }]);
      setChats((list) => list.map((c) => (c.id === id && !c.title ? { ...c, title: q.slice(0, 80) } : c)));
      setQuestion("");
    } catch (err) { setError(err.message); }
    setPending(false);
  };
  const ready = docs.filter((d) => d.status === "ready");

  return (
    <section className="col chat" aria-label="Questions">
      <div className="chat-head">
        <h2>Ask</h2>
        <label className="sr-only" htmlFor="chat-pick">Conversation</label>
        <select id="chat-pick" value={chatId || ""} onChange={(e) => open(e.target.value)}>
          {chats.length === 0 && <option value="">New conversation</option>}
          {chats.map((c) => <option key={c.id} value={c.id}>{c.title || "New conversation"}</option>)}
        </select>
        <button className="small" onClick={newChat}>New</button>
      </div>
      <div className="messages">
        {messages.length === 0 && <p className="muted">Ask about this client's documents. Answers cite the page they come from.</p>}
        {messages.map((m, i) => m.role === "user"
          ? <p key={i} className="q">{m.content.question}</p>
          : <Answer key={i} a={m.content} onCite={onCite} />)}
        {pending && <p className="muted">Searching and checking…</p>}
        <div ref={end} />
      </div>
      {busy > 0 && <p className="small warn">{busy} document{busy > 1 ? "s are" : " is"} still processing and {busy > 1 ? "are" : "is"} not included.</p>}
      <form className="ask" onSubmit={ask}>
        <label className="small">Search in
          <select value={scope} onChange={(e) => setScope(e.target.value)}>
            <option value="">all ready documents ({ready.length})</option>
            {ready.map((d) => <option key={d.id} value={d.id}>{d.filename}</option>)}
          </select>
        </label>
        <label className="sr-only" htmlFor="question">Question</label>
        <textarea id="question" rows="2" value={question} onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) ask(e); }}
          placeholder="e.g. Who supplied our steel, and who made it?" />
        {error && <p className="error" role="alert">{error}</p>}
        <button type="submit" disabled={pending}>Ask</button>
      </form>
    </section>
  );
}

function Answer({ a, onCite }) {
  const byId = Object.fromEntries((a.evidence || []).map((e) => [e.id, e]));
  const cite = (id) => byId[id] && (
    <button key={id} className="cite" onClick={() => onCite(byId[id])} title={`${byId[id].filename}, page ${byId[id].page}`}>
      {id.slice(1)}
    </button>
  );
  const when = a.cache?.computed_at ? new Date(a.cache.computed_at).toLocaleString() : "";
  return (
    <div className="answer">
      {a.mode === "evidence_only" && <p className="warn">{a.answer}</p>}
      {a.status === "not_found" && <p><strong>{a.answer}</strong></p>}
      {a.statements?.length > 0 && (
        <ul className="statements">
          {a.statements.map((s, i) => (
            <li key={i} className={s.kind}>
              {s.kind === "conflict" && <strong>Conflict: </strong>}
              {s.kind === "missing" && <strong>Not found: </strong>}
              {s.kind === "reference" && <strong>Referenced clause: </strong>}
              {s.text} {s.evidence.map(cite)}
            </li>
          ))}
        </ul>
      )}
      {(a.mode === "evidence_only" || a.status === "not_found") && a.evidence?.length > 0 && (
        <details open={a.mode === "evidence_only"}>
          <summary className="small">Closest passages ({a.evidence.length})</summary>
          <ol className="evidence-list">
            {a.evidence.map((e) => <li key={e.id}><button className="link" onClick={() => onCite(e)}>{e.filename}, p. {e.page}</button>: {e.text.slice(0, 160)}</li>)}
          </ol>
        </details>
      )}
      <p className="small muted meta">
        {a.mode === "evidence_only" ? "Evidence only, not stored for reuse" : a.cache?.hit ? `Reused answer from ${when} (index version ${a.cache.index_version})` : `Fresh answer (index version ${a.cache?.index_version})`}
        {a.model && ` · ${a.model}`}{a.dropped?.length > 0 && ` · ${a.dropped.length} unsupported statement${a.dropped.length > 1 ? "s" : ""} removed`}
        {a.latency_ms != null && ` · ${(a.latency_ms / 1000).toFixed(1)} s`}
      </p>
    </div>
  );
}

function Evidence({ ws, item }) {
  const [context, setContext] = useState(null);
  useEffect(() => {
    setContext(null);
    if (item?.chunk_id && item.kind !== "party") api(`/api/ws/${ws.id}/chunks/${item.chunk_id}`).then((c) => setContext(c.context));
  }, [item?.chunk_id]);
  if (!item) return <section className="col evidence" aria-label="Evidence"><h2>Evidence</h2><p className="muted">Click a citation number to see where it comes from.</p></section>;
  const link = `/ws/${ws.id}/d/${item.document_id}?page=${item.page}${item.chunk_id ? `&chunk=${item.chunk_id}` : ""}`;
  return (
    <section className="col evidence" aria-label="Evidence">
      <h2>Evidence {item.id}</h2>
      <p><strong>{item.filename}</strong>, page {item.page}{item.section && <><br /><span className="small">{item.section}</span></>}</p>
      {item.via && <p className="small muted">{item.via}</p>}
      <blockquote>{item.text}</blockquote>
      <Link to={link}>Open document at this place</Link>
      <PageImage ws={ws.id} docId={item.document_id} page={item.page} boxes={[{ bbox: item.bbox, active: true, label: item.text.slice(0, 80) }]} />
      {context?.length > 1 && (
        <details><summary className="small">Whole section</summary>{context.map((t, i) => <p key={i} className="small">{t}</p>)}</details>
      )}
    </section>
  );
}
