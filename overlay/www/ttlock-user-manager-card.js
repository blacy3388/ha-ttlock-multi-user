class TTLockUserManagerCard extends HTMLElement {
  constructor() {
    super();
    // Form values live outside the DOM: HA pushes a new `hass` object on
    // every state change, and re-rendering used to wipe typed input.
    this._form = { name: "", pin: "", type: "permanent", start: "", end: "" };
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
      this.innerHTML = `<ha-card header="TTLock User Manager"><div class="pad">No live TTLock User Manager entity found yet. Confirm TTLock BLE is loaded, then reload it once.</div></ha-card>`;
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

    const rows = users.map(u => {
      const period = u.access_type === "temporary"
        ? `<div class="small">${this._esc(u.start || "")} → ${this._esc(u.end || "")}</div>`
        : `<div class="small">Permanent</div>`;
      const verified = u.verified === true ? "✓ verified" : (u.verified === false ? "⚠ not found" : "not checked");
      return `<div class="user-row"><div class="grow"><div class="name">${this._esc(u.name)}</div><div class="small">${this._esc(u.pin_masked)} · ${this._esc(verified)}</div>${period}</div><button class="danger del" data-id="${this._esc(u.id)}" data-name="${this._esc(u.name)}">Delete</button></div>`;
    }).join("");

    this.innerHTML = `<ha-card><style>
      .wrap{padding:16px}.title{font-size:22px;font-weight:600;margin-bottom:4px}.sub{opacity:.7;margin-bottom:14px}.ok,.warning,.error{padding:10px 12px;border-radius:10px;margin:10px 0}.ok{background:rgba(76,175,80,.15)}.warning{background:rgba(255,152,0,.15)}.error{background:rgba(244,67,54,.15)}
      .grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}.full{grid-column:1/-1}label{display:block;font-size:12px;opacity:.75;margin:4px 0}input,select{box-sizing:border-box;width:100%;padding:10px;border-radius:9px;border:1px solid var(--divider-color);background:var(--card-background-color);color:var(--primary-text-color)}button{border:0;border-radius:9px;padding:10px 14px;cursor:pointer;background:var(--primary-color);color:var(--text-primary-color,#fff)}button:disabled{opacity:.45;cursor:not-allowed}button.secondary{background:var(--secondary-background-color);color:var(--primary-text-color)}button.danger{background:var(--error-color,#db4437);color:#fff}.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}.user-row{display:flex;align-items:center;gap:12px;padding:12px 0;border-top:1px solid var(--divider-color)}.grow{flex:1;min-width:0}.name{font-weight:600}.small{font-size:12px;opacity:.72;margin-top:3px}.section{font-size:16px;font-weight:600;margin-top:18px;margin-bottom:6px}.msg{margin-top:10px;font-size:13px}.hidden{display:none}.pad{padding:16px}
    </style><div class="wrap">
      <div class="title">${this._esc(this.config.title || "TTLock User Manager")}</div>
      <div class="sub">${this._esc(lockName)} · ${this._esc(lockMac)} · v${this._esc(version)} · ${users.length} managed user${users.length===1?"":"s"}</div>
      <div class="small">Entity: ${this._esc(entityId)}</div>
      ${this._candidates().length > 1 && !this.config?.entity ? `<div><label>Lock</label><select id="um-lock">${this._candidates().map(([, s]) => `<option value="${this._esc(s.attributes?.lock_mac || "")}" ${String(s.attributes?.lock_mac || "").toLowerCase() === String(lockMac).toLowerCase() ? "selected" : ""}>${this._esc(s.attributes?.lock_name || s.attributes?.lock_mac || "TTLock")} (${this._esc(s.attributes?.lock_mac || "")})</option>`).join("")}</select></div>` : ""}
      ${!loaded ? `<div class="warning">TTLock BLE runtime connection is not visible yet. You can still press “Test BLE + admin”; the manager will look it up again at command time.</div>` : ""}
      ${ready ? `<div class="ok">Admin Passcode configured. Use “Test BLE + admin” before creating the first user.</div>` : `<div class="warning">Admin Passcode is missing. Reconfigure TTLock User Manager.</div>`}
      ${lastError ? `<div class="error">Last error: ${this._esc(lastError)}</div>` : ""}
      <div class="actions"><button id="um-test" ${ready?"":"disabled"}>Test BLE + admin</button><button class="secondary" id="um-refresh" ${ready?"":"disabled"}>Refresh / verify</button></div>
      <div class="section">Add user</div><div class="grid">
        <div><label>Name</label><input id="um-name" placeholder="Guest Room 1" value="${this._esc(this._form.name)}"></div>
        <div><label>PIN (4–9 digits)</label><input id="um-pin" type="password" inputmode="numeric" autocomplete="new-password" maxlength="9" placeholder="••••••" value="${this._esc(this._form.pin)}"></div>
        <div><label>Access</label><select id="um-type"><option value="permanent" ${this._form.type==="permanent"?"selected":""}>Permanent</option><option value="temporary" ${this._form.type==="temporary"?"selected":""}>Temporary</option></select></div>
        <div class="actions" style="align-items:end;margin:0"><button class="secondary" id="um-generate">Generate 6-digit PIN</button></div>
        <div id="um-start-wrap" class="hidden"><label>Start</label><input id="um-start" type="datetime-local" value="${this._esc(this._form.start)}"></div>
        <div id="um-end-wrap" class="hidden"><label>End</label><input id="um-end" type="datetime-local" value="${this._esc(this._form.end)}"></div>
      </div>
      <div class="actions"><button id="um-add" ${ready?"":"disabled"}>Add user to lock</button></div>
      <div class="msg">${this._esc(this._message || "")}</div>
      <div class="section">Managed users</div>${rows || `<div class="small">No users have been created by this manager yet.</div>`}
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
    this.querySelector("#um-generate")?.addEventListener("click", () => { const r=new Uint32Array(1); crypto.getRandomValues(r); this._form.pin=String(100000+(r[0]%900000)); const el=this.querySelector("#um-pin"); if(el) el.value=this._form.pin; });
    this.querySelector("#um-test")?.addEventListener("click", async()=>{ await this._call("test_admin", {lock_mac:lockMac}, "BLE connection and admin authorization succeeded."); });
    this.querySelector("#um-refresh")?.addEventListener("click", async()=>{ await this._call("refresh_users", {lock_mac:lockMac}, "Refresh complete."); });
    this.querySelector("#um-add")?.addEventListener("click", async()=>{
      const name=this.querySelector("#um-name")?.value?.trim()||""; const pin=this.querySelector("#um-pin")?.value?.trim()||""; const access=this.querySelector("#um-type")?.value||"permanent"; const start=this.querySelector("#um-start")?.value||""; const end=this.querySelector("#um-end")?.value||"";
      if(!name||!/^[0-9]{4,9}$/.test(pin)){this._message="Enter a name and a 4–9 digit PIN.";this._render();return;} if(access==="temporary"&&(!start||!end)){this._message="Temporary users require both start and end.";this._render();return;}
      await this._call("add_user",{lock_mac:lockMac,name,pin,access_type:access,...(access==="temporary"?{start,end}:{})},"User added.");
    });
    this.querySelectorAll(".del").forEach(btn=>btn.addEventListener("click",async()=>{if(!confirm(`Delete ${btn.dataset.name||"this user"} from the lock?`))return;await this._call("delete_user",{lock_mac:lockMac,user_id:btn.dataset.id},"User deleted.");}));
  }

  async _call(service,data,success){try{this._message="Working…";this._render();await this._hass.callService("ttlock_ble",service,data);this._message=success;if(service==="add_user"){this._form.name="";this._form.pin="";}}catch(err){this._message=`Error: ${err?.message||err}`;}this._render();}
}
customElements.define("ttlock-user-manager-card",TTLockUserManagerCard);
window.customCards=window.customCards||[];window.customCards.push({type:"ttlock-user-manager-card",name:"TTLock User Manager",description:"Create and revoke local TTLock BLE keypad users."});
