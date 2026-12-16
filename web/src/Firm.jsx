import { useEffect, useState } from "react";
import { api, Link, clientColour } from "./api.jsx";

export default function Firm({ firmId, me, onChange }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [newClient, setNewClient] = useState("");
  const [invite, setInvite] = useState({ email: "", role: "accountant", workspace_id: "" });
  const [link, setLink] = useState(null);
  const load = () => api(`/api/firms/${firmId}/members`).then(setData).catch((e) => setError(e.message));
  useEffect(() => { load(); }, [firmId]);
  if (error) return <p className="pad error">{error}</p>;
  if (!data) return <p className="pad">Loading…</p>;

  const firm = me.firms.find((f) => f.id === firmId);
  const accountants = data.people.filter((p) => p.role === "accountant");
  const assigned = (ws, user) => data.assignments.some((a) => a.workspace_id === ws && a.user_id === user);
  const toggle = (ws, user) => api(`/api/firms/${firmId}/assignments`, {
    method: assigned(ws, user) ? "DELETE" : "PUT", json: { workspace_id: ws, user_id: user } }).then(load).then(onChange);
  const addClient = async (e) => {
    e.preventDefault();
    await api(`/api/firms/${firmId}/workspaces`, { json: { name: newClient } }).catch((err) => setError(err.message));
    setNewClient(""); load(); onChange();
  };
  const sendInvite = async (e) => {
    e.preventDefault();
    try {
      const r = await api(`/api/firms/${firmId}/invites`, { json: { ...invite, workspace_id: invite.workspace_id || null } });
      setLink(`${location.origin}${r.path}`);
    } catch (err) { setLink(null); setError(err.message); }
  };

  return (
    <div className="pad narrow">
      <h1>{firm?.name}</h1>
      <h2>Client workspaces</h2>
      <ul className="clients">
        {data.workspaces.map((w) => <li key={w.id} style={{ borderLeftColor: clientColour(w.id) }}><Link to={`/ws/${w.id}`}>{w.name}</Link></li>)}
      </ul>
      <form className="inline" onSubmit={addClient}>
        <label>New client name <input value={newClient} onChange={(e) => setNewClient(e.target.value)} required /></label>
        <button type="submit">Add client</button>
      </form>

      <h2>Who can open which client</h2>
      <p className="small muted">Owners and admins see every client. Accountants see only the clients ticked here. Client users see only their own workspace.</p>
      <table>
        <thead><tr><th>Accountant</th>{data.workspaces.map((w) => <th key={w.id}>{w.name}</th>)}</tr></thead>
        <tbody>
          {accountants.map((p) => (
            <tr key={p.id}>
              <td>{p.name}<div className="small muted">{p.email}</div></td>
              {data.workspaces.map((w) => (
                <td key={w.id}><input type="checkbox" aria-label={`${p.name} can open ${w.name}`} checked={assigned(w.id, p.id)} onChange={() => toggle(w.id, p.id)} /></td>
              ))}
            </tr>
          ))}
          {accountants.length === 0 && <tr><td className="muted">No accountants yet. Invite one below.</td></tr>}
        </tbody>
      </table>

      <h2>People</h2>
      <table>
        <thead><tr><th>Name</th><th>Email</th><th>Role</th></tr></thead>
        <tbody>{data.people.map((p, i) => <tr key={i}><td>{p.name}</td><td>{p.email}</td><td>{p.role}</td></tr>)}</tbody>
      </table>

      <h2>Invite someone</h2>
      <form className="inline" onSubmit={sendInvite}>
        <label>Email <input type="email" value={invite.email} onChange={(e) => setInvite({ ...invite, email: e.target.value })} required /></label>
        <label>Role
          <select value={invite.role} onChange={(e) => setInvite({ ...invite, role: e.target.value })}>
            <option value="accountant">accountant</option><option value="admin">admin</option><option value="client">client user</option>
          </select>
        </label>
        <label>Client
          <select value={invite.workspace_id} onChange={(e) => setInvite({ ...invite, workspace_id: e.target.value })} required={invite.role === "client"}>
            <option value="">{invite.role === "client" ? "choose a client" : "none yet"}</option>
            {data.workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        </label>
        <button type="submit">Create invite link</button>
      </form>
      {link && <p>Send this link (valid 7 days, one use): <input className="copy" readOnly value={link} onFocus={(e) => e.target.select()} /></p>}
    </div>
  );
}
