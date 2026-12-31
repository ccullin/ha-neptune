import assert from "node:assert/strict";
import test from "node:test";

// Exercise the real card and editor without loading HA's browser or any dependencies.
class Element extends EventTarget {
  constructor() {
    super();
    this.value = "";
    this.props = new Map();
  }
  attachShadow() {
    const nodes = new Map();
    this.shadowRoot = new Element();
    this.shadowRoot.getElementById = (id) => {
      if (!nodes.has(id)) nodes.set(id, new Element());
      return nodes.get(id);
    };
    return this.shadowRoot;
  }
  setAttribute(name, value) { this.props.set(name, value); }
  replaceChildren(...children) { this.children = children; }
}
globalThis.HTMLElement = Element;
const custom = new Map();
globalThis.customElements = { get: (name) => custom.get(name), define: (name, cls) => custom.set(name, cls) };
globalThis.window = {};
globalThis.document = { createElement: (name) => new (custom.get(name) || Element)() };
const { cardView, switchChoices } = await import("../custom_components/neptune/www/neptune-away-mode-card.js");

const entity = "switch.example_house";
const second = "switch.another_house";
const config = { entity };
const normal = { state: "off", attributes: {
  neptune_away_mode: true, service_name: "Example Home", current_plan: "NBN 500/50", monthly_cost: 90,
  download_mbps: 500, upload_mbps: 50, plan_change_allowed: true, plan_change_in_progress: false,
} };
const update = (attributes, state = normal.state) => ({ state, attributes: { ...normal.attributes, ...attributes } });

test("renders confirmed plans and compact prices without separate speed or on/off text", () => {
  const away = update({ current_plan: "Away Mode", monthly_cost: 44.50, download_mbps: 5, upload_mbps: 5 }, "on");
  assert.deepEqual(cardView(config, normal), { title: "Example Home", on: false, enabled: true,
    summary: "Active: NBN 500/50", price: " · $90/mo", detail: "", notice: "" });
  const view = cardView({ ...config, name: "My place" }, away);
  assert.equal(view.title, "My place");
  assert.equal(view.summary, "Active: Away Mode");
  assert.equal(view.price, " · $44.50/mo");
  assert.equal(cardView(config, update({ current_plan: "Home Standard" })).summary, "Active: Home Standard");
  assert.equal(cardView(config, update({ monthly_cost: null })).price, "");
  assert.equal(cardView(config, update({ current_plan: null })).price, "Active: $90/mo");
  assert.equal(view.on, true);
  assert.equal(view.enabled, true);
});

test("shows one pending message while retaining the confirmed position and disabling the toggle", () => {
  const pending = update({ current_plan: "Away Mode", pending_plan: "NBN 500/50", plan_change_in_progress: true,
    plan_change_reason: "provider_change_pending", plan_change_allowed: false }, "on");
  const view = cardView(config, pending);
  assert.equal(view.on, true);
  assert.equal(view.enabled, false);
  assert.equal(view.summary, "Active: Away Mode");
  assert.equal(view.price, " · $90/mo");
  assert.equal(view.detail, "Changing to NBN 500/50…");
  assert.equal(view.notice, "");
  assert.equal(cardView(config, normal, true).detail, "Changing plan…");
});

test("renders restriction dates without time arithmetic and uses the original message as fallback", () => {
  const provider = { plan_change_allowed: false, plan_change_reason: "provider_plan_hold",
    provider_restriction_reason: "Provider change temporarily suspended." };
  const dated = cardView(config, update({ ...provider, next_change_date: "2027-01-02" }));
  assert.equal(dated.detail, "Next change: 2 Jan 2027");
  assert.equal(dated.enabled, false);
  assert.equal(dated.on, false);
  assert.equal(cardView(config, update(provider)).detail, provider.provider_restriction_reason);
});

test("distinguishes unresolved, qualification failure, genuine unavailability and unrelated switches", () => {
  const uncertain = cardView(config, update({ plan_change_reason: "local_submission_unconfirmed",
    plan_change_in_progress: true, plan_change_allowed: false }));
  assert.equal(uncertain.detail, "Change not confirmed");
  assert.match(uncertain.notice, /Check Neptune/);
  assert.equal(uncertain.enabled, false);
  const qualification = cardView(config, update({ plan_change_reason: "data_unavailable", plan_change_allowed: false }));
  assert.match(qualification.detail, /eligibility/);
  assert.equal(qualification.summary, "Active: NBN 500/50");
  assert.equal(qualification.price, " · $90/mo");
  const unavailable = cardView(config, { state: "unavailable", attributes: {} });
  assert.equal(unavailable.on, null);
  assert.equal(unavailable.detail, "Subscription state unavailable.");
  const foreign = cardView(config, { state: "off", attributes: { plan_change_allowed: true } });
  assert.equal(foreign.enabled, false);
  assert.match(foreign.detail, /Select a Neptune/);
});

test("keeps a fixed, visible Away Mode label above the toggle in every state", () => {
  const Card = custom.get("neptune-away-mode-card");
  const card = new Card();
  card.setConfig({ ...config, name: "Holiday home" });
  const markup = card.shadowRoot.innerHTML;
  assert.match(markup, /<div class="control"><span id="toggle-label">Away Mode<\/span>\s*<button [^>]*role="switch" aria-labelledby="toggle-label">/);
  assert.match(markup, /<div class="header">\s*<div class="details"><div id="title"><\/div><p class="summary"><span id="summary"><\/span><wbr><span id="price"><\/span><\/p><\/div>\s*<div class="control">/);
  assert.match(markup, /<\/button><\/div>\s*<\/div>\s*<div id="context" aria-live="polite">/);

  for (const state of [
    normal,
    update({ current_plan: "Away Mode" }, "on"),
    update({ plan_change_in_progress: true, plan_change_reason: "provider_change_pending", plan_change_allowed: false }),
    update({ plan_change_reason: "provider_plan_hold", plan_change_allowed: false, next_change_date: "2026-12-31" }),
    { state: "unavailable", attributes: {} },
  ]) {
    card.hass = { states: { [entity]: state } };
    assert.equal(card.shadowRoot.innerHTML, markup);
    assert.equal(card.shadowRoot.getElementById("title").textContent, "Holiday home");
    assert.equal(card._button.hidden, state.state === "unavailable");
    assert.equal(card._button.disabled, state.attributes.plan_change_allowed !== true);
    assert.equal(card._button.props.get("aria-checked"), String(state.state === "on"));
    assert.equal(card.shadowRoot.getElementById("detail").hidden, state.attributes.plan_change_allowed === true);
    assert.equal(card.shadowRoot.getElementById("notice").hidden, true);
    const summary = card.shadowRoot.getElementById("summary");
    const price = card.shadowRoot.getElementById("price");
    assert.equal(summary.hidden, state.state === "unavailable");
    assert.equal(price.hidden, state.state === "unavailable");
    if (state.state === "off") {
      assert.equal(summary.textContent, "Active: NBN 500/50");
      assert.equal(price.textContent, " · $90/mo");
    }
  }
});

test("advertises resizable Sections width with content-fit height and retains masonry sizing", () => {
  const Card = custom.get("neptune-away-mode-card");
  const card = new Card();
  assert.deepEqual(card.getGridOptions(), { columns: 12, min_columns: 6, rows: "auto", min_rows: 2 });
  assert.equal(card.getCardSize(), 2);
});

test("dispatches one standard HA switch action for the configured entity without optimistic state", async () => {
  const Card = custom.get("neptune-away-mode-card");
  const card = new Card();
  card.setConfig({ entity: second });
  let finish;
  const calls = [];
  card.hass = { states: { [entity]: normal, [second]: normal }, callService(...args) {
    calls.push(args);
    return new Promise((resolve) => { finish = resolve; });
  } };
  const operation = card._toggle();
  await card._toggle(); // A double click while busy must not send twice.
  assert.deepEqual(calls, [["switch", "turn_on", { entity_id: second }]]);
  assert.equal(card._button.props.get("aria-checked"), "false");
  assert.equal(card._button.disabled, true);
  finish();
  await operation;
  card.hass = { states: { [second]: update({}, "on") }, callService(...args) { calls.push(args); } };
  await card._toggle();
  assert.deepEqual(calls[1], ["switch", "turn_off", { entity_id: second }]);
  assert.equal(card._button.props.get("aria-checked"), "true");
});

test("opens or reloads with one read-only refresh, never refreshes on state updates or renders", () => {
  const Card = custom.get("neptune-away-mode-card");
  const calls = [];
  const hass = { states: { [entity]: normal }, callService(...args) { calls.push(args); } };
  const card = new Card();
  card.connectedCallback();
  card.setConfig(config);
  assert.equal(calls.length, 0); // The mount can happen before HA supplies state.
  card.hass = hass;
  card.hass = { ...hass, states: { [entity]: update({ plan_change_allowed: false }) } };
  card.setConfig({ ...config, name: "Renamed" });
  card._render();
  assert.deepEqual(calls, [["homeassistant", "update_entity", { entity_id: entity }]]);

  card.disconnectedCallback();
  card.connectedCallback(); // Navigate away and back.
  const reloaded = new Card(); // A new browser document gets a new instance.
  reloaded.setConfig(config);
  reloaded.hass = { ...hass, states: { [entity]: { state: "unavailable", attributes: {} } } };
  assert.equal(calls.length, 2);
  reloaded.connectedCallback();
  assert.deepEqual(calls, Array.from({ length: 3 }, () => ["homeassistant", "update_entity", { entity_id: entity }]));
});

test("editor lists only native switches and emits entity and optional name changes", async () => {
  const registry = [
    { entity_id: second, platform: "neptune", original_name: "Other Neptune" },
    { entity_id: "switch.bridge", platform: "rest", name: "Bridge" },
    { entity_id: "binary_sensor.retired", platform: "neptune", name: "Retired" },
    { entity_id: "switch.disabled", platform: "neptune", disabled_by: "user" },
  ];
  const hass = { states: { [entity]: normal }, callWS: async (message) => {
    assert.equal(message.type, "config/entity_registry/list"); return registry;
  } };
  assert.deepEqual(switchChoices(hass, registry), [[entity, "Example Home"], [second, "Other Neptune"]]);
  const editor = custom.get("neptune-away-mode-card").getConfigElement();
  editor.setConfig(config);
  editor.hass = hass;
  await Promise.resolve();
  assert.deepEqual(editor._entity.children.map((option) => option.value), ["", entity, second]);
  assert.deepEqual(editor._entity.children.map((option) => option.textContent), ["Select a switch", "Example Home", "Other Neptune"]);
  const events = [];
  editor.addEventListener("config-changed", (event) => events.push(event.detail.config));
  editor._entity.value = second;
  editor._entity.dispatchEvent(new Event("change"));
  editor._name.value = "Preferred label";
  editor._name.dispatchEvent(new Event("input"));
  assert.deepEqual(events, [{ entity: second }, { entity: second, name: "Preferred label" }]);
});
