const CARD = "neptune-away-mode-card";
const EDITOR = `${CARD}-editor`;
const MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
const MONEY = new Intl.NumberFormat("en-AU", {
  style: "currency", currency: "AUD", trailingZeroDisplay: "stripIfInteger",
});
const switchId = (id) => typeof id === "string" && /^switch\.[a-z0-9_]+$/.test(id);

function displayDate(value) {
  const parts = typeof value === "string" && /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!parts) return "";
  const [, year, month, day] = parts;
  const name = MONTHS[Number(month) - 1];
  return name && Number(day) > 0 && Number(day) <= 31 ? `${Number(day)} ${name} ${year}` : "";
}

const BLOCKERS = {
  data_unavailable: "Plan change eligibility is temporarily unavailable.",
  preferred_plan_not_configured: "Set a preferred normal plan in the integration options.",
  target_not_qualified: "The requested plan is not currently offered.",
  provider_plan_hold: "Neptune is holding plan changes for this service.",
  provider_equipment_hold: "Neptune is holding changes for a connection-box upgrade.",
  provider_service_not_ready: "Neptune reports this service is not ready for a plan change.",
  provider_restriction_unknown: "Neptune’s restrictions could not be verified.",
  local_manual_review_required: "This plan or service requires manual review.",
  local_normal_form_unverified: "The normal plan requirements could not be verified.",
  local_storage_unavailable: "Home Assistant’s plan-change journal is unavailable.",
  live_writes_disabled: "Plan changes are disabled for this session.",
};

export function cardView(config, state, busy = false, failed = false) {
  const attributes = state?.attributes ?? {};
  const native = attributes.neptune_away_mode === true;
  const known = native && (state.state === "on" || state.state === "off");
  const title = config?.name || (native && attributes.service_name) || attributes.friendly_name || "Neptune Away Mode";
  if (!known) {
    const missing = !config?.entity || (state && !native && (state.state === "on" || state.state === "off"));
    return { title, on: null, enabled: false, summary: "", price: "",
      detail: missing ? "Select a Neptune Away Mode switch." : "Subscription state unavailable.", notice: "" };
  }
  const name = attributes.current_plan || "";
  const cost = Number.isFinite(attributes.monthly_cost) ? `${MONEY.format(attributes.monthly_cost)}/mo` : "";
  const summary = name ? `Active: ${name}` : "";
  const price = cost ? `${name ? " · " : "Active: "}${cost}` : "";
  const on = state.state === "on";
  const reason = attributes.plan_change_reason;
  const progress = attributes.plan_change_in_progress === true;
  const enabled = !busy && !progress && !reason && !attributes.provider_restriction_reason
    && attributes.plan_change_allowed === true;
  let detail = "";
  let notice = "";
  if (reason === "local_submission_unconfirmed") {
    detail = "Change not confirmed";
    notice = "Check Neptune before trying again.";
  } else if (progress || busy) {
    detail = attributes.pending_plan ? `Changing to ${attributes.pending_plan}…` : "Changing plan…";
  } else if (!enabled) {
    const date = displayDate(attributes.next_change_date);
    detail = date ? `Next change: ${date}`
      : attributes.provider_restriction_reason || BLOCKERS[reason] || "Plan changes are not currently available.";
  }
  if (failed && enabled) notice = "Home Assistant did not confirm the action. Check Neptune or Home Assistant.";
  return { title, on, enabled, summary, price, detail, notice };
}

export function switchChoices(hass, entries = []) {
  const choices = new Map();
  for (const entry of entries) {
    const id = entry.entity_id;
    if (entry.platform === "neptune" && switchId(id) && !entry.disabled_by) {
      choices.set(id, hass?.states?.[id]?.attributes?.friendly_name || entry.name || entry.original_name || "Neptune Away Mode");
    }
  }
  for (const [id, state] of Object.entries(hass?.states ?? {})) {
    if (switchId(id) && state.attributes?.neptune_away_mode === true) {
      choices.set(id, state.attributes.service_name || state.attributes.friendly_name || "Neptune Away Mode");
    }
  }
  return [...choices].sort(([, a], [, b]) => a.localeCompare(b));
}

class NeptuneAwayModeCard extends HTMLElement {
  constructor() {
    super();
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>
        :host { display: block; container-type: inline-size; }
        ha-card { padding: 10px 16px; color: var(--primary-text-color); }
        .header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
        .details { min-width: 0; }
        #title { font-weight: 600; line-height: 1.35; overflow-wrap: anywhere; }
        .control { display: grid; flex: none; grid-template-rows: auto 26px; justify-items: center; gap: 4px; min-width: 64px; }
        #toggle-label { font-size: .78em; font-weight: 500; line-height: 1.2; white-space: nowrap; }
        p { margin: 0; color: var(--secondary-text-color); overflow-wrap: anywhere; }
        .summary, #context { font-size: .9em; line-height: 1.4; }
        .summary { margin-top: 2px; min-block-size: 1lh; }
        #price { white-space: nowrap; }
        @container (width < 300px) { #price { display: none; } }
        #context { min-block-size: 1lh; margin-top: 4px; }
        #context p:not([hidden]) + p { margin-top: 2px; }
        #detail { color: var(--primary-text-color); }
        button { width: 44px; height: 26px; padding: 3px; border: 0; border-radius: 16px;
          background: var(--switch-unchecked-track-color, var(--disabled-text-color)); cursor: pointer; }
        button[aria-checked="true"] { background: var(--switch-checked-track-color, var(--primary-color)); }
        button::after { display: block; content: ""; height: 20px; width: 20px; border-radius: 50%;
          background: var(--switch-unchecked-button-color, var(--card-background-color)); }
        button[aria-checked="true"]::after { transform: translateX(18px);
          background: var(--switch-checked-button-color, var(--card-background-color)); }
        button:disabled { cursor: not-allowed; opacity: .55; }
        button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 3px; }
      </style>
      <ha-card>
        <div class="header">
          <div class="details"><div id="title"></div><p class="summary"><span id="summary"></span><wbr><span id="price"></span></p></div>
          <div class="control"><span id="toggle-label">Away Mode</span>
          <button type="button" id="toggle" role="switch" aria-labelledby="toggle-label"></button></div>
        </div>
        <div id="context" aria-live="polite"><p id="detail"></p><p id="notice"></p></div>
      </ha-card>`;
    this._button = root.getElementById("toggle");
    this._button.addEventListener("click", () => this._toggle());
    this._render();
  }

  connectedCallback() {
    this._connected = true;
    this._requestOnOpen();
  }

  disconnectedCallback() {
    this._connected = false;
    this._openedEntity = undefined;
  }

  static getConfigElement() { return document.createElement(EDITOR); }
  static getStubConfig(hass) { return { entity: switchChoices(hass)[0]?.[0] ?? "" }; }
  getCardSize() { return 2; }
  getGridOptions() { return { columns: 12, min_columns: 6, rows: "auto", min_rows: 2 }; }
  setConfig(config) {
    this._config = { ...config };
    this._failed = false;
    this._render();
    this._requestOnOpen();
  }
  set hass(hass) {
    const id = this._config?.entity;
    const previous = this._hass?.states?.[id];
    const current = hass.states?.[id];
    if (previous?.state !== current?.state || previous?.attributes?.plan_change_reason !== current?.attributes?.plan_change_reason) {
      this._failed = false;
    }
    this._hass = hass;
    this._render();
    this._requestOnOpen();
  }

  _requestOnOpen() {
    const id = this._config?.entity;
    const state = this._hass?.states?.[id];
    if (!this._connected || !switchId(id) || this._openedEntity === id || !this._hass?.callService || !state) return;
    // HA hides integration attributes when the configured entity is unavailable.
    if (state.attributes?.neptune_away_mode !== true && state.state !== "unavailable") return;
    this._openedEntity = id;
    Promise.resolve(this._hass.callService("homeassistant", "update_entity", { entity_id: id })).catch(() => {});
  }

  _view() {
    return cardView(this._config, this._hass?.states?.[this._config?.entity], this._busy, this._failed);
  }

  _render() {
    const view = this._view();
    for (const name of ["title", "summary", "price", "detail", "notice"]) {
      const node = this.shadowRoot.getElementById(name);
      node.textContent = view[name];
      node.hidden = !view[name];
    }
    this._button.hidden = view.on === null;
    this._button.setAttribute("aria-checked", String(view.on === true));
    this._button.disabled = !view.enabled;
  }

  async _toggle() {
    const id = this._config?.entity;
    const view = this._view();
    if (!view.enabled || !switchId(id)) return;
    this._busy = true;
    this._failed = false;
    this._render();
    try {
      await this._hass.callService("switch", view.on ? "turn_off" : "turn_on", { entity_id: id });
    } catch {
      this._failed = this._config?.entity === id && this._view().on === view.on;
    } finally {
      this._busy = false;
      this._render();
    }
  }
}

class NeptuneAwayModeEditor extends HTMLElement {
  constructor() {
    super();
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>
        label { display: grid; gap: 5px; margin-bottom: 12px; color: var(--primary-text-color); }
        select, input { font: inherit; padding: 8px; color: var(--primary-text-color);
          background: var(--card-background-color); border: 1px solid var(--divider-color); border-radius: 4px; }
      </style>
      <label>Neptune Away Mode switch<select id="entity"></select></label>
      <label>Display name (optional)<input id="name" type="text" maxlength="100"></label>`;
    this._entity = root.getElementById("entity");
    this._name = root.getElementById("name");
    this._entity.addEventListener("change", () => this._emit({ entity: this._entity.value }));
    this._name.addEventListener("input", () => this._emit({ name: this._name.value }));
  }

  setConfig(config) {
    this._config = { ...config };
    if (this._name.value !== (config.name ?? "")) this._name.value = config.name ?? "";
    this._renderOptions();
  }

  set hass(hass) {
    this._hass = hass;
    // Registry entries keep the picker useful even when HA suppresses unavailable entity attributes.
    if (!this._registryLoaded && hass.callWS) {
      this._registryLoaded = true;
      hass.callWS({ type: "config/entity_registry/list" }).then((entries) => {
        this._entries = entries;
        this._renderOptions();
      }).catch(() => {}); // State markers still identify available switches without registry access.
    }
    this._renderOptions();
  }

  _renderOptions() {
    const id = this._config?.entity ?? "";
    const options = switchChoices(this._hass, this._entries);
    if (switchId(id) && !options.some(([value]) => value === id)) options.push([id, "Previously selected switch"]);
    const signature = JSON.stringify(options);
    if (signature !== this._signature) {
      this._signature = signature;
      this._entity.replaceChildren(...[["", "Select a switch"], ...options].map(([value, label]) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        return option;
      }));
    }
    this._entity.value = id;
  }

  _emit(changes) {
    const config = { ...this._config, ...changes };
    if (!config.name) delete config.name;
    this._config = config;
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config }, bubbles: true, composed: true }));
  }
}

if (!customElements.get(CARD)) {
  customElements.define(EDITOR, NeptuneAwayModeEditor);
  customElements.define(CARD, NeptuneAwayModeCard);
  (window.customCards ||= []).push({ type: CARD, name: "Neptune Away Mode",
    description: "Control Away Mode and see the confirmed Neptune subscription.", preview: false });
}
