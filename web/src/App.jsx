import { useEffect, useState } from "react";
import { api, navigate, Link, clientColour } from "./api.jsx";
import Workspace from "./Workspace.jsx";
import DocumentPage from "./DocumentPage.jsx";
import Firm from "./Firm.jsx";

function usePath() {
  const [path, setPath] = useState(location.pathname + location.search);
  useEffect(() => {
    const update = () => setPath(location.pathname + location.search);
    addEventListener("popstate", update);
    return () => removeEventListener("popstate", update);
  }, []);
  return path;
}

export default function App() {
  const path = usePath();
  const [me, setMe] = useState(undefined);
  const reload = () => api("/api/me").then(setMe).catch(() => setMe(null));
  useEffect(() => { reload(); }, []);

  if (me === undefined) return <p className="pad">Loading…</p>;
  const [pathname, search] = path.split("?");
  const parts = pathname.split("/").filter(Boolean);
  const query = new URLSearchParams(search || "");

  if (parts[0] === "invite") return <Invite token={parts[1]} me={me} onDone={reload} />;
  if (!me) return <Login onDone={reload} />;

  const ws = parts[0] === "ws" ? me.workspaces.find((w) => w.id === parts[1]) : null;
  let page;
  if (parts[0] === "ws" && !ws) page = <p className="pad">Client workspace not found.</p>;
  else if (parts[0] === "ws" && parts[2] === "d") page = <DocumentPage key={parts[3]} ws={ws} docId={parts[3]} query={query} />;
  else if (parts[0] === "ws") page = <Workspace key={ws.id} ws={ws} />;
  else if (parts[0] === "firm") page = <Firm key={parts[1]} firmId={parts[1]} me={me} onChange={reload} />;
  else page = <Home me={me} />;

  return (
    <>
      <TopBar me={me} ws={ws} onLogout={() => api("/api/logout", { method: "POST" }).then(() => { setMe(null); navigate("/"); })} />
      <main>{page}</main>
    </>
  );
}

function TopBar({ me, ws, onLogout }) {
  return (
    <header className="topbar" style={ws ? { borderTopColor: clientColour(ws.id) } : undefined}>
      <Link to="/" className="brand">Practice Desk</Link>
      {ws && (
        <nav className="crumbs" aria-label="Current client">
          <span>{ws.firm_name}</span>
          <span aria-hidden="true">›</span>
          <label className="sr-only" htmlFor="client-switch">Client</label>
          <select id="client-switch" value={ws.id} onChange={(e) => navigate(`/ws/${e.target.value}`)}>
            {me.workspaces.filter((w) => w.firm_id === ws.firm_id).map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
          <span className="muted">({ws.role === "admin" ? "firm admin" : ws.role})</span>
        </nav>
      )}
      <span className="spacer" />
      <span className="muted">{me.user.name}</span>
      <button className="link" onClick={onLogout}>Log out</button>
    </header>
  );
}

function Home({ me }) {
  const firms = [...new Map([...me.firms.map((f) => [f.id, f.name]), ...me.workspaces.map((w) => [w.firm_id, w.firm_name])])];
  return (
    <div className="pad narrow">
      <h1>Your clients</h1>
      {firms.length === 0 && <p>You are not a member of any firm yet. Ask your firm for an invite link.</p>}
      {firms.map(([id, name]) => {
        const role = me.firms.find((f) => f.id === id)?.role;
        const spaces = me.workspaces.filter((w) => w.firm_id === id);
        return (
          <section key={id}>
            <h2>{name} {["owner", "admin"].includes(role) && <Link to={`/firm/${id}`} className="small">Manage firm</Link>}</h2>
            {spaces.length === 0 && <p className="muted">No client workspaces assigned to you.</p>}
            <ul className="clients">
              {spaces.map((w) => (
                <li key={w.id} style={{ borderLeftColor: clientColour(w.id) }}><Link to={`/ws/${w.id}`}>{w.name}</Link></li>
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}

function Login({ onDone, invite }) {
  const [mode, setMode] = useState(invite ? "signup" : "login");
  const [form, setForm] = useState({ name: "", email: invite?.email || "", password: "", firm_name: "" });
  const [error, setError] = useState(null);
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
  const submit = async (e) => {
    e.preventDefault();
    setError(null);
    try {
      if (mode === "login") await api("/api/login", { json: { email: form.email, password: form.password } });
      else await api("/api/signup", { json: { ...form, invite: invite?.token, firm_name: invite ? null : form.firm_name } });
      onDone();
    } catch (err) { setError(err.message); }
  };
  return (
    <div className="pad auth">
      <h1>Practice Desk</h1>
      <p className="muted">Client documents, extracted and searchable, with every answer cited.</p>
      <form onSubmit={submit}>
        {mode === "signup" && <label>Your name<input value={form.name} onChange={set("name")} required /></label>}
        <label>Email<input type="email" value={form.email} onChange={set("email")} required readOnly={!!invite} /></label>
        <label>Password<input type="password" value={form.password} onChange={set("password")} required minLength={mode === "signup" ? 8 : 1} /></label>
        {mode === "signup" && !invite && <label>Practice name<input value={form.firm_name} onChange={set("firm_name")} required /></label>}
        {error && <p className="error" role="alert">{error}</p>}
        <button type="submit">{mode === "login" ? "Log in" : "Create account"}</button>
      </form>
      <button className="link" onClick={() => setMode(mode === "login" ? "signup" : "login")}>
        {mode === "login" ? (invite ? "New here? Create an account" : "New practice? Create an account") : "Have an account? Log in"}
      </button>
    </div>
  );
}

function Invite({ token, me, onDone }) {
  const [invite, setInvite] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => { api(`/api/invites/${token}`).then(setInvite).catch((e) => setError(e.message)); }, [token]);
  if (error) return <p className="pad error">{error}</p>;
  if (!invite) return <p className="pad">Loading…</p>;
  const what = `${invite.firm_name}${invite.workspace_name ? ` (${invite.workspace_name})` : ""} as ${invite.role}`;
  if (!me) {
    return <div><p className="pad narrow">You are invited to join {what}.</p>
      <Login invite={{ ...invite, token }} onDone={() => onDone().then(() => navigate("/"))} /></div>;
  }
  const accept = () => api(`/api/invites/${token}`, { method: "POST" }).then(onDone).then(() => navigate("/")).catch((e) => setError(e.message));
  return (
    <div className="pad narrow">
      <p>You are invited to join {what}.</p>
      {me.user.email !== invite.email && <p className="error">This invite is for {invite.email}; you are logged in as {me.user.email}.</p>}
      <button onClick={accept}>Accept invite</button>
    </div>
  );
}
