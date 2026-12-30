// The custom element itself, with a stand-in DOM. Run with: node --test tests/js/*.test.mjs
import assert from "node:assert/strict";
import { test } from "node:test";

import { fakeHass } from "./fixture.mjs";

class FakeElement {
  constructor() { this.handlers = {}; this.value = "32"; this.textContent = ""; this.focused = 0; }
  addEventListener(type, handler) { this.handlers[type] = handler; }
  focus() { this.focused += 1; }
  fire(type) { this.handlers[type](); }
}
const MARK = { input: "<input", ".more": 'class="more"', ".amps": 'class="amps"' };
globalThis.HTMLElement = class {
  attachShadow() {
    const root = { innerHTML: "", activeElement: null, renders: 0 };
    root.querySelector = (selector) => (root.innerHTML.includes(MARK[selector]) ? (root[selector] ||= new FakeElement()) : null);
    this.shadowRoot = new Proxy(root, { set(target, key, value) { if (key === "innerHTML") target.renders += 1; target[key] = value; return true; } });
    return this.shadowRoot;
  }
};
const { AbbChargerCard } = await import("../../custom_components/abb_chargersync_ble/www/abb-charger-card.js");

function mount(hass, config = {}) {
  const card = new AbbChargerCard();
  card.setConfig(config);
  card.hass = hass;
  return { card, root: card.shadowRoot, slider: card.shadowRoot.querySelector("input") };
}
const settle = () => new Promise((resolve) => setImmediate(resolve));

test("a change sets the limit once, after the last step, and the card holds still until the charger answered", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const hass = fakeHass();
  let answer;
  hass.callService = (...args) => { hass.calls.push(args); return new Promise((resolve) => { answer = resolve; }); };
  const { card, root, slider } = mount(hass);
  for (const value of ["31", "30", "17"]) { slider.value = value; slider.fire("input"); slider.fire("change"); } // arrow keys
  assert.equal(root.querySelector(".amps").textContent, "17");
  assert.deepEqual(hass.calls, []);
  t.mock.timers.tick(600);
  assert.deepEqual(hass.calls, [["number", "set_value", { entity_id: "number.abb_charger_limit", value: 17 }]]);
  const before = root.renders;
  card.hass = fakeHass({ charging: true }); // any state push while the write is on its way
  assert.equal(root.renders, before, "redrawn during a pending set: the slider would jump back");
  answer();
  await settle();
  assert.equal(root.renders, before + 1);
});

test("a failed set redraws the charger's real value", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const hass = fakeHass();
  hass.callService = () => Promise.reject(new Error("charger refused"));
  const { root, slider } = mount(hass);
  slider.value = "10"; slider.fire("input"); slider.fire("change");
  t.mock.timers.tick(600);
  const before = root.renders;
  await settle();
  assert.equal(root.renders, before + 1);
  assert.match(root.innerHTML, /class="amps">32</);
});

for (const end of ["pointerup", "pointercancel"]) {
  test(`a press that changes nothing (${end}) lets the card update again`, (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const { card, root, slider } = mount(fakeHass());
    slider.fire("pointerdown");
    card.hass = fakeHass({ charging: true });
    assert.doesNotMatch(root.innerHTML, /class="big"/); // held while the finger is down
    slider.fire(end);
    t.mock.timers.tick(300);
    assert.match(root.innerHTML, /class="big"/);
  });
}

test("a wrong entity or device shows 'not found' instead of another charger", () => {
  assert.match(mount(fakeHass(), { entity: "sensor.typo" }).root.innerHTML, /No ABB ChargerSync Bluetooth charger found/);
  assert.match(mount(fakeHass(), { device_id: "gone" }).root.innerHTML, /No ABB ChargerSync Bluetooth charger found/);
  assert.match(mount(fakeHass(), { entity: "sensor.abb_charger_power" }).root.innerHTML, /Idle/);
});

test("language: fixed by the option, otherwise the user's, and never an invalid locale", () => {
  assert.match(mount(fakeHass(), { language: "th" }).root.innerHTML, /ว่าง/);
  assert.match(mount(fakeHass({ language: "th" }), { language: "en" }).root.innerHTML, /Idle/);
  assert.match(mount(fakeHass({ language: "th-TH" })).root.innerHTML, /ว่าง/);
  assert.match(mount(fakeHass(), { language: "en_US" }).root.innerHTML, /Idle/);
});

test("'show all' lists every session, and a config change redraws", () => {
  const { card, root } = mount(fakeHass());
  root.querySelector(".more").fire("click");
  assert.equal(root.innerHTML.match(/class="row"/g).length, 7);
  card.setConfig({ title: "Garage" });
  assert.match(root.innerHTML, /Garage/);
});
