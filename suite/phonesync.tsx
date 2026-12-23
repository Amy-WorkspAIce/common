/**
 * "Phone sync" in an app's settings (AMY-200, AMY-217): the address, username and app passwords
 * a phone or desktop app needs to sync over CalDAV or CardDAV. Talks to amy_common.dav's
 * /api/dav routes. Shared through ``@amy-workspaice/suite/phonesync``.
 */
import { useCallback, useEffect, useState } from "react";
import { confirmDialog } from "./dialog";

type Password = { id: string; label: string; created_at: number; last_used: number | null };
type Info = { kind: "caldav" | "carddav"; path: string; username: string; passwords: Password[] };
type Made = Password & { password: string; username: string };
type Client = { raw(path: string, init?: RequestInit): Promise<Response> };

const when = (t: number | null) => (t ? new Date(t * 1000).toLocaleDateString() : "never");

async function ok(r: Response): Promise<Response> {
  if (!r.ok) {
    let detail = r.statusText;
    try {
      detail = (await r.json()).detail ?? detail;
    } catch {}
    throw new Error(detail);
  }
  return r;
}

export function PhoneSync({ api, appName, onError }: {
  api: Client;
  appName: string;
  onError: (e: unknown) => void;
}) {
  const [info, setInfo] = useState<Info | null>(null);
  const [unavailable, setUnavailable] = useState("");
  const [label, setLabel] = useState("");
  const [made, setMade] = useState<Made | null>(null);
  const [copied, setCopied] = useState("");

  const load = useCallback(async () => {
    try {
      const r = await api.raw("/api/dav");
      if (r.status === 403 || r.status === 404) {
        setUnavailable((await r.json().catch(() => ({}))).detail ?? "Phone sync isn't available here.");
        return;
      }
      setInfo((await (await ok(r)).json()) as Info);
    } catch (e) {
      setUnavailable(e instanceof Error ? e.message : "Phone sync isn't available here.");
    }
  }, [api]);

  useEffect(() => {
    load();
  }, [load]);

  if (unavailable) return <p className="muted">{unavailable}</p>;
  if (!info) return null;

  const contacts = info.kind === "carddav";
  const server = `${window.location.origin}${info.path}`;
  const host = window.location.host;
  const https = window.location.protocol === "https:";

  const copy = async (text: string, what: string) => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const area = document.createElement("textarea");
      area.value = text;
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    setCopied(what);
    setTimeout(() => setCopied(""), 1500);
  };

  const make = async () => {
    try {
      const r = await ok(await api.raw("/api/dav/passwords", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ label: label.trim() || "Phone" }),
      }));
      setMade((await r.json()) as Made);
      setLabel("");
      load();
    } catch (e) {
      onError(e);
    }
  };

  const revoke = async (p: Password) => {
    const yes = await confirmDialog({
      title: `Revoke "${p.label}"?`,
      text: "Anything signed in with it stops syncing until you give it a new app password.",
      ok: "Revoke",
      danger: true,
    });
    if (!yes) return;
    try {
      await ok(await api.raw(`/api/dav/passwords/${encodeURIComponent(p.id)}`, { method: "DELETE" }));
      load();
    } catch (e) {
      onError(e);
    }
  };

  return (
    <div className="phone-sync">
      <p>
        Sync {contacts ? "your contacts" : "your calendars"} with a phone or a desktop app
        ({contacts ? "iPhone and Mac Contacts, DAVx5 on Android, Thunderbird" : "iPhone and Mac Calendar, DAVx5 on Android, Thunderbird"}),
        both ways. Sign in there with an <b>app password</b> made here, never your main password.
        {contacts
          ? " Your own contacts sync both ways; the public Directory comes as a second, read-only address book."
          : " Calendars you can change sync both ways; subscriptions, your Tasks and calendars shared with you to view are read-only."}
      </p>
      <dl className="phone-sync-details">
        <dt>Server</dt>
        <dd>
          <code>{server}</code>{" "}
          <button className="secondary small" onClick={() => copy(server, "server")}>{copied === "server" ? "Copied" : "Copy"}</button>
        </dd>
        <dt>Username</dt>
        <dd><code>{info.username}</code></dd>
      </dl>
      {made && (
        <div className="phone-sync-made" role="status">
          <p><b>App password for "{made.label}":</b></p>
          <p>
            <code className="phone-sync-password">{made.password}</code>{" "}
            <button className="secondary small" onClick={() => copy(made.password, "password")}>{copied === "password" ? "Copied" : "Copy"}</button>
          </p>
          <p className="muted">It's shown only now. Type it in your phone, then close this.</p>
          <button className="secondary small" onClick={() => setMade(null)}>Done</button>
        </div>
      )}
      <div className="phone-sync-new">
        <input
          value={label}
          maxLength={60}
          placeholder="Name it, e.g. My iPhone"
          aria-label="App password name"
          onChange={(e) => setLabel(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && make()}
        />
        <button onClick={make}>New app password</button>
      </div>
      {info.passwords.length > 0 && (
        <table className="phone-sync-list">
          <thead><tr><th>Name</th><th>Made</th><th>Last used</th><th /></tr></thead>
          <tbody>
            {info.passwords.map((p) => (
              <tr key={p.id}>
                <td>{p.label}</td>
                <td>{when(p.created_at)}</td>
                <td>{when(p.last_used)}</td>
                <td><button className="secondary small danger" onClick={() => revoke(p)}>Revoke</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <details className="phone-sync-help">
        <summary>How to set it up</summary>
        <ul>
          <li>
            <b>iPhone or iPad:</b> Settings, then {contacts ? "Contacts" : "Calendar"}, Accounts, Add Account, Other,
            {contacts ? " Add CardDAV Account" : " Add CalDAV Account"}. Server <code>{host}</code>, your username and the app password.
            {!https && " This address isn't HTTPS: after it fails to verify, open Advanced Settings and turn Use SSL off, with the port " + (window.location.port || "80") + "."}
          </li>
          <li><b>Mac:</b> System Settings, Internet Accounts, Add Other Account, {contacts ? "CardDAV" : "CalDAV"} account, Manual, with the server above.</li>
          <li><b>Android:</b> install DAVx5, add an account with "Login with URL and user name" and the server above. It syncs into the phone's own {contacts ? "Contacts" : "Calendar"} app.</li>
          <li><b>Thunderbird:</b> {contacts ? "Address Book, New Address Book, CardDAV" : "Calendar, New Calendar, On the Network"}, with the server above.</li>
        </ul>
        {!https && (
          <p className="muted">
            Over plain HTTP the app password travels unencrypted on your network, and iPhones warn about it. Turning on HTTPS for the suite fixes both.
          </p>
        )}
        <p className="muted">{appName} keeps your data; a phone only holds a copy. Revoke a password here when you lose or replace the device.</p>
      </details>
    </div>
  );
}
