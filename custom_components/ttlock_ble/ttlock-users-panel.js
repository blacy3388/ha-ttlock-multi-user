class TTLockUserManagerCard extends HTMLElement {
  constructor() {
    super();
    // Form values live outside the DOM: HA pushes a new `hass` object on
    // every state change, and re-rendering used to wipe typed input.
    this._form = { name: "", pin: "", type: "permanent", start: "", end: "" };
    this._showPin = false;
    this._showExpiredFolder = false;
    this._lastStateKey = null;
    this._selectedMac = null;
  }
  setConfig(config) {
    this.config = config || {};
    this._message = "";
    this._lastStateKey = null;
  }
  set hass(hass) {
    this._hass = hass;
    const resolved = this._resolveEntity();
    const state = resolved ? resolved[1] : null;
    const candKey = this._candidates().map(([id, s]) => `${id}:${s.attributes?.lock_mac || ""}:${s.attributes?.lock_name || ""}`).join(",");
    const key = state
      ? `${resolved[0]}|${state.state}|${state.last_updated}|${JSON.stringify(state.attributes || {})}|${candKey}`
      : "missing";
    if (key === this._lastStateKey) return;
    this._lastStateKey = key;
    this._render();
  }
  _captureForm() {
    const get = (id) => this.querySelector(id)?.value;
    for (const [id, field] of [["#um-name","name"],["#um-pin","pin"],["#um-type","type"],["#um-start","start"],["#um-end","end"]]) {
      const v = get(id);
      if (v !== undefined) this._form[field] = v;
    }
  }
  getCardSize() { return 7; }
  _esc(v) { return String(v ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;").replaceAll("'","&#039;"); }

  _candidates() {
    if (!this._hass) return [];
    return Object.entries(this._hass.states)
      .filter(([id, s]) => id.startsWith("sensor.") && s?.attributes?.ttlock_user_manager === true)
      .sort((a, b) => String(a[1].attributes?.lock_name || a[0]).localeCompare(String(b[1].attributes?.lock_name || b[0])));
  }
  _resolveEntity() {
    if (!this._hass) return null;
    const configured = this.config?.entity;
    if (configured) {
      const s = this._hass.states[configured];
      if (s?.attributes?.ttlock_user_manager === true) return [configured, s];
    }
    const candidates = this._candidates();
    const wantedMac = String(this._selectedMac || this.config?.lock_mac || "").toLowerCase();
    if (wantedMac) {
      const exact = candidates.find(([, s]) => String(s.attributes?.lock_mac || "").toLowerCase() === wantedMac);
      if (exact) return exact;
    }
    return candidates[0] || null;
  }

  _render() {
    if (!this.config || !this._hass) return;
    this._captureForm();
    const active = this.querySelector(":focus");
    const activeId = active?.id || null;
    const selStart = active && "selectionStart" in active ? active.selectionStart : null;
    const selEnd = active && "selectionEnd" in active ? active.selectionEnd : null;
    const resolved = this._resolveEntity();
    if (!resolved) {
      this.innerHTML = `<ha-card header="TTLock Users &amp; Locks"><div class="pad">No TTLock lock with user management found yet. Check the TTLock BLE+USERS+MULTILOCK integration is loaded (Settings → Devices &amp; services), then reopen this page.</div></ha-card>`;
      return;
    }
    const [entityId, state] = resolved;
    const a = state.attributes || {};
    const users = Array.isArray(a.users) ? a.users : [];
    const ready = a.admin_ready === true;
    const loaded = a.connection_loaded === true;
    const lockMac = a.lock_mac || "";
    const lockName = a.lock_name || "TTLock";
    const version = a.manager_version || "?";
    const lastError = a.last_error || "";
    const prefix = entityId.replace(/^sensor\./, "").replace(/_managed_users$/, "");
    const bt = this._hass.states[`binary_sensor.${prefix}_bluetooth_connection`]?.state;
    const sig = this._hass.states[`sensor.${prefix}_signal_strength`]?.state;
    const batt = this._hass.states[`sensor.${prefix}_battery`]?.state;
    const statusBits = [
      bt ? `Bluetooth: ${bt === "on" ? "connected" : "not connected"}` : null,
      sig && sig !== "unknown" && sig !== "unavailable" ? `Signal: ${sig} dBm` : null,
      batt && batt !== "unknown" && batt !== "unavailable" ? `Battery: ${batt}%` : null,
    ].filter(Boolean).join(" · ");

    // Status comes from the manager; also derive expiry locally so a
    // just-expired PIN shows inactive before the next cleanup pass.
    const nowMs = Date.now();
    const statusOf = (u) => {
      if (u.status && u.status !== "active") return u.status;
      if (u.access_type === "temporary" && u.end && Date.parse(u.end) <= nowMs) return "expired";
      return "active";
    };
    const statusLabel = (u) => {
      const st = statusOf(u);
      if (st === "randomized") return u.access_type === "temporary" ? "Expired — dummy/inactive (dummy PIN set), slot reusable" : "Dummy/inactive (dummy PIN set), slot reusable";
      if (st === "pending_cleanup") return "Pending cleanup · Not active — will retry automatically";
      if (st === "expired") return "Expired · Not active";
      return "Active";
    };
    // Folder logic (3.19.0): active + pending cleanup (red, until
    // cleaned) + expired TODAY (red "Expired · Not active") stay in
    // the main list. From the next day, expired users move into the
    // collapsed "Expired / Overstayed" folder with dummy/inactive
    // users, hidden from the main list.
    const todayKey = new Date(nowMs).toDateString();
    const endDayKey = (u) => {
      const t = Date.parse(u.end || u.expired_date || "");
      return Number.isNaN(t) ? null : new Date(t).toDateString();
    };
    const inFolder = (u) => {
      const st = statusOf(u);
      if (st === "randomized") return true;
      if (st === "expired") {
        const day = endDayKey(u);
        return day !== null && day !== todayKey && Date.parse(u.end || u.expired_date) < nowMs;
      }
      return false;
    };
    const mainUsers = users.filter(u => !inFolder(u));
    const folderUsers = users.filter(inFolder);
    const pendingCount = users.filter(u => ["expired","pending_cleanup"].includes(statusOf(u)) && !inFolder(u)).length;
    const slotPool = Number.isFinite(a.slot_pool) ? a.slot_pool : 20;
    const slotsUsedCount = Number.isFinite(a.slots_used_count) ? a.slots_used_count : (Array.isArray(a.slots_used) ? a.slots_used.length : users.length);
    const slotsFree = Number.isFinite(a.slots_free) ? a.slots_free : Math.max(0, slotPool - slotsUsedCount);
    const capacityNote = a.capacity_note || "Model dependent, commonly 150-250 passcodes; exact model capacity not confirmed";
    const rotation = a.dummy_rotation || {};
    const rowFor = (u) => {
      const st = statusOf(u);
      const period = u.access_type === "temporary"
        ? `<div class="small">${this._esc(u.start || "")} → ${this._esc(u.end || "")}</div>`
        : `<div class="small">Permanent</div>`;
      const verified = st === "randomized" ? "dummy PIN set (unknown, not stored)" : (u.verified === true ? "✓ verified" : (u.verified === false ? "⚠ not found" : "not checked"));
      const pinBit = st === "active" && u.pin_masked ? `${this._esc(u.pin_masked)} · ` : "";
      const slotBit = u.slot ? `Slot ${this._esc(u.slot)} · ` : "";
      const delLabel = st === "randomized" ? "Forget dummy" : (st === "active" ? "Delete" : "Delete now");
      const alert = st === "expired" || st === "pending_cleanup";
      const rotationBit = st === "randomized" && u.rotation_due ? `<div class="small">Weekly dummy rotation due — dummy PIN cannot be rotated in place (discarded, never stored); slot is reusable for the next user.</div>` : "";
      return `<div class="user-row${alert ? " alert-row" : ""}"><div class="grow"><div class="name${alert ? " alert-text" : ""}">${this._esc(u.name)}</div><div class="small${alert ? " alert-text" : ""}">${slotBit}${this._esc(statusLabel(u))}</div><div class="small">${pinBit}${this._esc(verified)}</div>${period}${rotationBit}</div><button class="danger del" data-id="${this._esc(u.id)}" data-name="${this._esc(u.name)}">${delLabel}</button></div>`;
    };
    const rows = mainUsers.map(rowFor).join("");
    const folderRows = folderUsers.map(rowFor).join("");

    this.innerHTML = `<ha-card><style>
      .wrap{padding:16px}.title{font-size:22px;font-weight:600;margin-bottom:4px}.sub{opacity:.7;margin-bottom:14px}.ok,.warning,.error{padding:10px 12px;border-radius:10px;margin:10px 0}.ok{background:rgba(76,175,80,.15)}.warning{background:rgba(255,152,0,.15)}.error{background:rgba(244,67,54,.15)}
      .grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}.full{grid-column:1/-1}label{display:block;font-size:12px;opacity:.75;margin:4px 0}input,select{box-sizing:border-box;width:100%;padding:10px;border-radius:9px;border:1px solid var(--divider-color);background:var(--card-background-color);color:var(--primary-text-color)}button{border:0;border-radius:9px;padding:10px 14px;cursor:pointer;background:var(--primary-color);color:var(--text-primary-color,#fff)}button:disabled{opacity:.45;cursor:not-allowed}button.secondary{background:var(--secondary-background-color);color:var(--primary-text-color)}button.danger{background:var(--error-color,#db4437);color:#fff}.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}.user-row{display:flex;align-items:center;gap:12px;padding:12px 0;border-top:1px solid var(--divider-color)}.grow{flex:1;min-width:0}.name{font-weight:600}.small{font-size:12px;opacity:.72;margin-top:3px}.section{font-size:16px;font-weight:600;margin-top:18px;margin-bottom:6px}.msg{margin-top:10px;font-size:13px}.hidden{display:none}.pad{padding:16px}.alert-text{color:var(--error-color,#db4437);font-weight:600}.alert-row{border-left:3px solid var(--error-color,#db4437);padding-left:10px}
    </style><div class="wrap">
      <div class="title">${this._esc(this.config.title || "TTLock Users & Locks")}</div>
      <div class="sub">${this._esc(lockName)} · ${this._esc(lockMac)} · v${this._esc(version)} · ${mainUsers.filter(u=>statusOf(u)==="active").length} active user${mainUsers.filter(u=>statusOf(u)==="active").length===1?"":"s"} · ${slotsUsedCount} of ${slotPool} slots used · ${slotsFree} free${folderUsers.length ? ` · ${folderUsers.length} expired/inactive` : ""}</div>
      ${this._candidates().length > 1 && !this.config?.entity ? `<div><label>Lock</label><select id="um-lock">${this._candidates().map(([, s]) => `<option value="${this._esc(s.attributes?.lock_mac || "")}" ${String(s.attributes?.lock_mac || "").toLowerCase() === String(lockMac).toLowerCase() ? "selected" : ""}>${this._esc(s.attributes?.lock_name || s.attributes?.lock_mac || "TTLock")} (${this._esc(s.attributes?.lock_mac || "")})</option>`).join("")}</select></div>` : ""}
      ${!loaded ? `<div class="warning">Lock connection not loaded yet. Press “Verify connection” — it will try again.</div>` : ""}
      ${ready ? `<div class="ok">Admin ready — no passcode to enter. The PIN field below is the <b>new user's</b> PIN. If adding a user fails, press “Verify connection” first (usually Bluetooth range).</div>` : `<div class="warning">Admin is not ready for this lock, so users cannot be added. This lock needs an admin key from the TTLock account.</div>`}
      ${statusBits ? `<div class="small">${this._esc(statusBits)}</div>` : ""}
      ${lastError ? `<div class="error">Last error: ${this._esc(lastError)}</div>` : ""}
      ${pendingCount ? `<div class="warning">${pendingCount} expired PIN${pendingCount===1?"":"s"} pending cleanup. Deleting/randomising is retried automatically every 15 minutes, on refresh, and before adding a user — usually it just needs the lock in Bluetooth range.</div>` : ""}
      <div class="actions"><button id="um-test" ${ready?"":"disabled"}>Verify connection</button><button class="secondary" id="um-refresh" ${ready?"":"disabled"}>Refresh users</button></div>
      <div class="section">Add a new user</div><div class="small">Creates a keypad PIN on the selected lock. Permanent = always works. Temporary = only between the start and end times; expired temporary PINs are deleted automatically (or overwritten with a random 9-digit dummy PIN if the lock refuses the delete — a dummy/inactive user stays in the same slot; the dummy PIN is discarded (never stored/shown) and the next user reuses the slot number with a new PIN).</div><div class="grid">
        <div><label>User name</label><input id="um-name" placeholder="Guest Room 1" value="${this._esc(this._form.name)}"></div>
        <div><label>New user's PIN (4–9 digits)</label><div style="display:flex;gap:6px"><input id="um-pin" type="${this._showPin ? "text" : "password"}" inputmode="numeric" autocomplete="new-password" maxlength="9" placeholder="••••••" value="${this._esc(this._form.pin)}" style="flex:1"><button type="button" class="secondary" id="um-show-pin" aria-label="${this._showPin ? "Hide PIN" : "Show PIN"}" aria-pressed="${this._showPin}">${this._showPin ? "Hide" : "Show"}</button></div></div>
        <div><label>Access</label><select id="um-type"><option value="permanent" ${this._form.type==="permanent"?"selected":""}>Permanent</option><option value="temporary" ${this._form.type==="temporary"?"selected":""}>Temporary</option></select></div>
        <div class="actions" style="align-items:end;margin:0"><button class="secondary" id="um-generate">Generate 6-digit PIN</button></div>
        <div id="um-start-wrap" class="hidden"><label>Start</label><input id="um-start" type="datetime-local" value="${this._esc(this._form.start)}"></div>
        <div id="um-end-wrap" class="hidden"><label>End</label><input id="um-end" type="datetime-local" value="${this._esc(this._form.end)}"></div>
      </div>
      <div class="actions"><button id="um-add" ${ready?"":"disabled"}>Add user to lock</button></div>
      <div class="msg">${this._esc(this._message || "")}</div>
      <div class="section">Users on this lock</div>${rows || `<div class="small">No active users. PINs created in the TTLock app are not shown.</div>`}
      ${folderUsers.length ? `<div class="section">Expired / Overstayed (${folderUsers.length})</div><div class="small">Expired before today and dummy/inactive users, hidden from the main list.</div><div class="actions"><button class="secondary" id="um-toggle-expired">${this._showExpiredFolder ? "Hide" : "Show"} expired/overstayed</button></div>${this._showExpiredFolder ? folderRows : ""}` : ""}
      <div class="section">Details</div>
      <div class="small">Slots: ${slotsUsedCount} used · ${slotsFree} free · pool ${slotPool} (admin setting, 10–50, in Configure → Settings). New users fill the lowest free slot; a full pool must be increased before adding more.</div>
      <div class="small">Lock passcode capacity: ${this._esc(capacityNote)}.</div>
      ${Number.isFinite(a.dummy_count) && a.dummy_count ? `<div class="small">Dummy/inactive: ${a.dummy_count}. Weekly dummy rotation is tracked${rotation.rotation_due_count ? ` — ${rotation.rotation_due_count} due` : ""}; dummy PINs cannot be rotated in place (discarded, never stored; the lock modify call needs the old code), so due dummies are reported here instead of adding new entries that would fill the lock.</div>` : ""}
    </div></ha-card>`;

    this.querySelector("#um-lock")?.addEventListener("change", (ev) => { this._captureForm(); this._selectedMac = ev.target.value; this._message = ""; this._lastStateKey = null; this._render(); });
    const type = this.querySelector("#um-type");
    const toggleDates = () => { const temp = type?.value === "temporary"; this.querySelector("#um-start-wrap")?.classList.toggle("hidden", !temp); this.querySelector("#um-end-wrap")?.classList.toggle("hidden", !temp); };
    type?.addEventListener("change", toggleDates); toggleDates();
    for (const [id, field] of [["#um-name","name"],["#um-pin","pin"],["#um-type","type"],["#um-start","start"],["#um-end","end"]]) {
      this.querySelector(id)?.addEventListener("input", (ev) => { this._form[field] = ev.target.value; });
      this.querySelector(id)?.addEventListener("change", (ev) => { this._form[field] = ev.target.value; });
    }
    if (activeId) {
      const el = this.querySelector(`#${activeId}`);
      if (el) {
        el.focus();
        if (selStart !== null && "setSelectionRange" in el) {
          try { el.setSelectionRange(selStart, selEnd); } catch (_) { /* datetime inputs */ }
        }
      }
    }
    this.querySelector("#um-show-pin")?.addEventListener("click", () => { this._captureForm(); this._showPin = !this._showPin; this._render(); this.querySelector("#um-pin")?.focus(); });
    this.querySelector("#um-generate")?.addEventListener("click", () => { const r=new Uint32Array(1); crypto.getRandomValues(r); this._form.pin=String(100000+(r[0]%900000)); const el=this.querySelector("#um-pin"); if(el) el.value=this._form.pin; });
    this.querySelector("#um-test")?.addEventListener("click", async()=>{ await this._call("test_admin", {lock_mac:lockMac}, "Connection verified: Bluetooth and admin OK."); });
    this.querySelector("#um-refresh")?.addEventListener("click", async()=>{ await this._call("refresh_users", {lock_mac:lockMac}, "Users refreshed from the lock (expired PINs cleaned up)."); });
    this.querySelector("#um-add")?.addEventListener("click", async()=>{
      const name=this.querySelector("#um-name")?.value?.trim()||""; const pin=this.querySelector("#um-pin")?.value?.trim()||""; const access=this.querySelector("#um-type")?.value||"permanent"; const start=this.querySelector("#um-start")?.value||""; const end=this.querySelector("#um-end")?.value||"";
      if(!name||!/^[0-9]{4,9}$/.test(pin)){this._message="Enter a name and a 4–9 digit PIN.";this._render();return;} if(access==="temporary"&&(!start||!end)){this._message="Temporary users require both start and end.";this._render();return;}
      await this._call("add_user",{lock_mac:lockMac,name,pin,access_type:access,...(access==="temporary"?{start,end}:{})},"User added.");
    });
    this.querySelector("#um-toggle-expired")?.addEventListener("click", () => { this._captureForm(); this._showExpiredFolder = !this._showExpiredFolder; this._render(); });
    this.querySelectorAll(".del").forEach(btn=>btn.addEventListener("click",async()=>{if(!confirm(`Delete ${btn.dataset.name||"this user"} from the lock?`))return;await this._call("delete_user",{lock_mac:lockMac,user_id:btn.dataset.id},"User deleted.");}));
  }

  async _call(service,data,success){try{this._message="Working…";this._render();const res=await this._hass.callService("ttlock_ble",service,data,{},true,true);this._message=res?.response?.message||success;if(service==="add_user"){this._form.name="";this._form.pin="";}}catch(err){this._message=`Error: ${err?.message||err}`;}this._render();}
}
if(!customElements.get("ttlock-user-manager-card"))customElements.define("ttlock-user-manager-card",TTLockUserManagerCard);
window.customCards=window.customCards||[];window.customCards.push({type:"ttlock-user-manager-card",name:"TTLock Users & Locks",description:"Add, verify and delete keypad PIN users on your TTLock locks."});

// Sidebar panel page ("TTLock Users"): same manager UI, full page.
class TTLockUsersPanel extends HTMLElement {
  set hass(hass) { this._hass = hass; this._ensure(); if (this._card) this._card.hass = hass; }
  set panel(panel) { this._panel = panel; }
  set narrow(narrow) { this._narrow = narrow; }
  set route(route) { this._route = route; }
  connectedCallback() { this._ensure(); if (this._hass && this._card) this._card.hass = this._hass; }
  _ensure() {
    if (this._card) return;
    this.innerHTML = `<style>
      :host{display:block} .page{max-width:760px;margin:0 auto;padding:16px}
      .head{font-size:24px;font-weight:600;color:var(--primary-text-color)}
      .intro{color:var(--secondary-text-color);margin:6px 0 14px;line-height:1.45}
    </style><div class="page">
      <div class="head">TTLock Users</div>
      <div class="intro">Add and manage keypad PIN users on your locks. Pick a lock (when you have more than one), verify the connection if Bluetooth is weak, then add the user. No admin passcode to enter — the PIN you type is the new user's PIN.</div>
      <div id="ttlock-panel-card"></div>
    </div>`;
    this._card = document.createElement("ttlock-user-manager-card");
    this._card.setConfig({});
    this.querySelector("#ttlock-panel-card").appendChild(this._card);
  }
}
if(!customElements.get("ttlock-users-panel"))customElements.define("ttlock-users-panel",TTLockUsersPanel);
