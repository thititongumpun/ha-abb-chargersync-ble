// Run with: node --test tests/js/*.test.mjs
import assert from "node:assert/strict";
import { test } from "node:test";

import { model, render, resolve, TEXT } from "../../custom_components/abb_chargersync_ble/www/abb-charger-card.js";
import { fakeHass } from "./fixture.mjs";

test("finds the charger's entities without any configuration", () => {
  const { ids, name } = resolve(fakeHass(), {});
  assert.equal(ids.state, "sensor.abb_charger_state");
  assert.equal(ids.limit, "number.abb_charger_limit");
  assert.equal(name, "ABB charger");
});

test("idle: no live values, history and monthly summary shown", () => {
  const m = model(fakeHass(), {});
  assert.equal(m.kw, null);
  const html = render(m, "en");
  assert.match(html, /Idle/);
  assert.doesNotMatch(html, /class="big"/);
  assert.match(html, /This month/);
  assert.match(html, /5 sessions/);
  assert.match(html, /138\.9/);
  assert.match(html, /09:00–15:30 · 6 h 30 min/);
  assert.equal(html.match(/class="row"/g).length, 5);
  assert.match(html, /Show all 7/);
  assert.equal(html.match(/class="bar[ "]/g).length, 12);
  assert.equal(html.match(/class="bar none"[^>]*>\s*<span>0</g).length, 1); // the month without charging
  assert.equal(render(m, "en", true).match(/class="row"/g).length, 7);
});

test("charging: power in kW and the live row", () => {
  const html = render(model(fakeHass({ charging: true }), {}), "en");
  assert.match(html, /Charging/);
  assert.match(html, /class="big">7<small>kW/);
  assert.match(html, /18\.42/);
  assert.match(html, /2 h 39 min/);
});

test("Thai follows the same layout", () => {
  const html = render(model(fakeHass(), {}), "th");
  assert.match(html, /ว่าง/);
  assert.match(html, /เดือนนี้/);
  assert.match(html, /5 รอบ/);
  assert.match(html, /6 ชม\. 30 นาที/);
  assert.deepEqual(Object.keys(TEXT.th).sort(), Object.keys(TEXT.en).sort());
  assert.deepEqual(Object.keys(TEXT.th.states).sort(), Object.keys(TEXT.en.states).sort());
});

test("no charger, an unreachable charger and an empty history do not break the card", () => {
  assert.match(render(model({ states: {}, entities: {} }, {}), "en"), /No ABB ChargerSync Bluetooth charger found/);
  const hass = fakeHass();
  for (const state of Object.values(hass.states)) Object.assign(state, { state: "unavailable", attributes: {} });
  const html = render(model(hass, {}), "en");
  assert.match(html, /Off or out of reach/);
  assert.match(html, /No charging sessions yet/);
  assert.match(html, /disabled/);
});

test("a charger that is switched off still shows its history", () => {
  const hass = fakeHass();
  const log = ["last_session_energy", "month_energy", "last_month_energy", "last_session_cost", "month_cost", "last_month_cost"];
  for (const [id, entity] of Object.entries(hass.entities)) {
    if (entity.platform === "abb_chargersync_ble" && !log.includes(entity.translation_key)) {
      Object.assign(hass.states[id], { state: "unavailable", attributes: {} });
    }
  }
  const html = render(model(hass, {}), "en");
  assert.match(html, /Off or out of reach/);
  assert.match(html, /disabled/); // the limit slider
  assert.match(html, /138\.9/);
  assert.match(html, /5 sessions/);
  assert.equal(html.match(/class="bar[ "]/g).length, 12);
  assert.equal(html.match(/class="row"/g).length, 5);
});

test("text from Home Assistant is escaped", () => {
  const hass = fakeHass();
  hass.devices.dev1.name = '<img src=x onerror="1">';
  assert.doesNotMatch(render(model(hass, {}), "en"), /<img/);
});

test("units the user changed in Home Assistant are shown, not assumed", () => {
  const hass = fakeHass({ charging: true });
  const set = (key, state, unit) => Object.assign(hass.states[`sensor.abb_charger_${key}`], { state, attributes: { ...hass.states[`sensor.abb_charger_${key}`].attributes, unit_of_measurement: unit } });
  set("total_energy", "1.23456", "MWh");
  set("power", "6.953", "kW");
  set("duration", "2.65", "h");
  const html = render(model(hass, {}), "en");
  assert.match(html, /1\.23<small>MWh/);
  assert.match(html, /class="big">7<small>kW/);
  assert.match(html, /2 h 39 min/);
});

test("durations round to whole minutes before splitting into hours", () => {
  const hass = fakeHass({ charging: true });
  hass.states["sensor.abb_charger_duration"].state = "7185";
  assert.match(render(model(hass, {}), "en"), /2 h 0 min/);
});

test("a number that arrives as text cannot inject markup", () => {
  const hass = fakeHass();
  hass.states["sensor.abb_charger_last_session_energy"].attributes.sessions[0].energy = "<img src=x>";
  assert.doesNotMatch(render(model(hass, {}), "en"), /<img/);
});

test("the card still works when the status sensor is disabled, and hides the count when the charger is out of reach", () => {
  const hass = fakeHass();
  delete hass.entities["sensor.abb_charger_state"];
  assert.match(render(model(hass, {}), "en"), /This month/);
  const away = fakeHass();
  for (const state of Object.values(away.states)) Object.assign(state, { state: "unavailable", attributes: {} });
  assert.doesNotMatch(render(model(away, {}), "en"), /0 sessions/);
});

test("costs are shown in Home Assistant's currency, in both languages", () => {
  const en = render(model(fakeHass(), {}), "en");
  assert.match(en, /5 sessions · ฿583\.38/);
  assert.match(en, /class="sub">฿682\.08</); // last month
  assert.match(en, /6 h 30 min · ฿126\.00/); // last session
  assert.match(en, /class="kwh">30<small>kWh<\/small><span>฿126\.00<\/span>/); // a history row
  assert.match(en, /title="March 2026 · 5 sessions · ฿583\.38"/); // a bar
  assert.match(render(model(fakeHass(), {}), "th"), /5 รอบ · ฿583\.38/);
});

test("without a price the card says nothing about cost", () => {
  const html = render(model(fakeHass({ price: 0 }), {}), "en");
  assert.doesNotMatch(html, /THB|undefined|NaN|null/);
  assert.match(html, /class="sub">5 sessions</);
});

test("a unit that is no currency code is shown as it is, escaped", () => {
  const hass = fakeHass();
  for (const key of ["month_cost", "last_month_cost", "last_session_cost"]) hass.states[`sensor.abb_charger_${key}`].attributes.unit_of_measurement = "<b>Baht";
  const html = render(model(hass, {}), "en");
  assert.match(html, /583\.38 &#60;b&#62;Baht/);
  assert.doesNotMatch(html, /<b>Baht/);
});

test("costs still show when the 'cost this month' entity is disabled", () => {
  const hass = fakeHass();
  delete hass.states["sensor.abb_charger_month_cost"];
  const html = render(model(hass, {}), "en");
  assert.match(html, /<span>฿126\.00<\/span>/);
  assert.match(html, /class="sub">฿682\.08</);
});
