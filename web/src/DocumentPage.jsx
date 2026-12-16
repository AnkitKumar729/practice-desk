import { useEffect, useState } from "react";
import { api, Link } from "./api.jsx";
import PageImage from "./PageImage.jsx";

const TABS = ["Transcription", "Data", "Warnings", "History", "JSON"];

export default function DocumentPage({ ws, docId, query }) {
  const [doc, setDoc] = useState(null);
  const [error, setError] = useState(null);
  const [tab, setTab] = useState("Data");
  const [page, setPage] = useState(Number(query.get("page")) || 1);
  const [active, setActive] = useState(null); // {page, bbox, label}
  const show = (src) => { if (!src) return; setPage(src.page); setActive(src); };

  useEffect(() => { api(`/api/ws/${ws.id}/documents/${docId}`).then(setDoc).catch((e) => setError(e.message)); }, [docId]);
  useEffect(() => { // a citation link: highlight the cited passage
    const chunk = query.get("chunk");
    if (chunk) api(`/api/ws/${ws.id}/chunks/${chunk}`).then((c) => show({ page: c.page_no, bbox: c.bbox, label: c.text }));
  }, [docId]);

  if (error) return <p className="pad error">{error}</p>;
  if (!doc) return <p className="pad">Loading…</p>;
  const x = doc.extraction;
  const blocks = x?.pages.find((p) => p.page === page)?.blocks || [];
  const boxes = blocks.map((b) => ({ ...b.source, kind: b.kind, label: b.text || b.header?.join(" | ") }))
    .concat(active && active.page === page ? [{ ...active, active: true }] : []);

  return (
    <div className="document">
      <div className="viewer">
        <p><Link to={`/ws/${ws.id}`}>← {ws.name}</Link></p>
        <h1>{doc.filename}</h1>
        <p className="small muted">{[x?.doc_type, x?.title, `${doc.page_count || 0} page(s)`, doc.status].filter(Boolean).join(" · ")}
          {" · "}<a href={`/api/ws/${ws.id}/documents/${docId}/original`}>Download original</a></p>
        <div className="pager">
          <button disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>
          <span>Page {page} of {doc.page_count || 1}{doc.pages[page - 1] && ` · ${doc.pages[page - 1].source === "ocr" ? `read by OCR, confidence ${Number(doc.pages[page - 1].mean_conf).toFixed(2)}` : "text layer"}${doc.pages[page - 1]?.rotation ? `, turned ${doc.pages[page - 1].rotation}°` : ""}`}</span>
          <button disabled={page >= (doc.page_count || 1)} onClick={() => setPage(page + 1)}>Next</button>
        </div>
        <PageImage ws={ws.id} docId={docId} page={page} boxes={boxes} onBoxClick={(b) => setActive({ ...b, page })} />
        {active?.label && <p className="small active-text">{active.label}</p>}
      </div>
      <div className="panel">
        <div role="tablist" className="tabs">
          {TABS.map((t) => <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}>{t}{t === "Warnings" && x ? ` (${x.warnings.length})` : ""}</button>)}
        </div>
        {!x && <p className="muted">No extracted data: {doc.error_message || doc.status}.</p>}
        {x && tab === "Data" && <Data x={x} show={show} />}
        {x && tab === "Transcription" && <Transcription x={x} show={show} />}
        {x && tab === "Warnings" && <Warnings x={x} show={show} />}
        {tab === "History" && <History events={doc.events} />}
        {x && tab === "JSON" && <>
          <p><a href={`/api/ws/${ws.id}/documents/${docId}/export.json`} download>Download export.json</a></p>
          <pre className="json">{JSON.stringify(x, null, 2).slice(0, 20000)}</pre>
        </>}
      </div>
    </div>
  );
}

function Src({ src, show, children }) {
  return src ? <button className="link" onClick={() => show(src)} title={`Page ${src.page}`}>{children}</button> : children;
}

function Data({ x, show }) {
  const rec = x.reconciliation;
  return (
    <>
      <h3>Fields</h3>
      <table>
        <tbody>
          {Object.entries(x.fields).map(([k, f]) => (
            <tr key={k}>
              <th>{k.replace("_", " ")}</th>
              <td>{f.value == null ? <span className="warn">missing</span> : <Src src={f.source} show={show}>{f.value}</Src>}</td>
              <td className="small muted">{f.source ? `p. ${f.source.page}` : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {x.parties.length > 0 && <>
        <h3>Parties</h3>
        <table>
          <thead><tr><th>Role</th><th>Name</th><th>GSTIN</th></tr></thead>
          <tbody>
            {x.parties.slice(0, 40).map((p, i) => (
              <tr key={i}><td>{p.role.replace("_", " ")}{p.alias_of && " (trade name)"}</td><td><Src src={p.source} show={show}>{p.name}</Src></td>
                <td>{p.gstin || <span className="muted">not printed</span>}{p.gstin && p.gstin_format_valid === false && <span className="warn"> (not a valid GSTIN format)</span>}</td></tr>
            ))}
          </tbody>
        </table>
        {x.parties.length > 40 && <p className="small muted">{x.parties.length - 40} more in the JSON export.</p>}
      </>}
      {rec && <>
        <h3>Totals check</h3>
        <table>
          <tbody>
            <tr><th>Rows add up to</th><td>{rec.rows_sum}</td></tr>
            {rec.net_printed && <tr><th>Printed net</th><td>{rec.net_printed}</td></tr>}
            {rec.charges?.map((c, i) => <tr key={i}><th>{c.label}</th><td>{c.amount}</td></tr>)}
            <tr><th>Computed total</th><td>{rec.total_computed ?? "—"}</td></tr>
            <tr><th>Printed total</th><td>{rec.total_printed ?? <span className="warn">missing</span>}</td></tr>
            <tr><th>Result</th><td className={rec.status === "ok" ? "ok" : "warn"}>{rec.status.replace("_", " ")}{rec.difference && rec.difference !== "0.00" && `, difference ${rec.difference}`}</td></tr>
          </tbody>
        </table>
      </>}
      {x.line_items.length > 0 && <>
        <h3>Line items ({x.line_items.length})</h3>
        <table className="items">
          <thead><tr><th>#</th><th>Description</th><th>Qty</th><th>Rate</th><th>Amount</th></tr></thead>
          <tbody>
            {x.line_items.map((it, i) => (
              <tr key={i} className={it.missing.length ? "warn" : ""}>
                <td>{it.row}</td><td><Src src={it.source} show={show}>{it.description ?? "—"}</Src></td>
                <td>{it.quantity ?? "—"}{it.unit ? ` ${it.unit}` : ""}</td><td>{it.unit_price ?? "—"}</td><td>{it.amount ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </>}
      {x.tables.filter((t) => !x.line_items.length).map((t, i) => (
        <div key={i}>
          <h3>Table on page {t.page} ({t.rows.length} rows)</h3>
          <table className="items"><thead><tr>{t.header.map((h, j) => <th key={j}>{h}</th>)}</tr></thead>
            <tbody>{t.rows.slice(0, 60).map((r, j) => <tr key={j}>{r.map((c, k) => <td key={k}>{c}</td>)}</tr>)}</tbody></table>
          {t.rows.length > 60 && <p className="small muted">{t.rows.length - 60} more rows in the JSON export.</p>}
        </div>
      ))}
    </>
  );
}

function Transcription({ x, show }) {
  return x.pages.map((p) => (
    <section key={p.page}>
      <h3>Page {p.page} <span className="small muted">({p.source}{p.rotation ? `, turned ${p.rotation}°` : ""})</span></h3>
      {p.blocks.map((b, i) => (
        <div key={i} className={`block ${b.kind}`} onClick={() => show(b.source)}>
          {b.kind === "table"
            ? <table className="items"><thead><tr>{b.header.map((h, j) => <th key={j}>{h}</th>)}</tr></thead>
              <tbody>{b.rows.map((r, j) => <tr key={j}>{r.map((c, k) => <td key={k}>{c}</td>)}</tr>)}</tbody></table>
            : b.kind === "unreadable" ? <em className="warn">[{b.text}]</em> : b.text}
        </div>
      ))}
    </section>
  ));
}

function Warnings({ x, show }) {
  if (!x.warnings.length) return <p className="ok">No warnings.</p>;
  return (
    <ul className="warnings">
      {x.warnings.map((w, i) => (
        <li key={i}><strong>{w.code.replaceAll("_", " ")}</strong>: {w.message} {w.source && <Src src={w.source} show={show}>(page {w.source.page})</Src>}</li>
      ))}
    </ul>
  );
}

function History({ events }) {
  return (
    <table>
      <thead><tr><th>Time</th><th>Event</th><th>Stage</th><th>Attempt</th><th>Detail</th></tr></thead>
      <tbody>{events.map((e, i) => <tr key={i}><td className="small">{new Date(e.at).toLocaleTimeString()}</td><td>{e.event.replaceAll("_", " ")}</td><td>{e.stage}</td><td>{e.attempt}</td><td className="small">{e.detail}</td></tr>)}</tbody>
    </table>
  );
}
