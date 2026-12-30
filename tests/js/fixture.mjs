// A fake `hass` object with invented values, shared by the card test and docs/card-demo.html.
const DEVICE = "dev1";
const KEYS = { state: "sensor", limit: "number", max_current: "sensor", voltage: "sensor", current: "sensor", power: "sensor",
  energy: "sensor", duration: "sensor", total_energy: "sensor", last_session_energy: "sensor", month_energy: "sensor",
  last_month_energy: "sensor", last_session_cost: "sensor", month_cost: "sensor", last_month_cost: "sensor" };

export const SESSIONS = [
  ["2026-03-20 09:00", "2026-03-20 15:30", 30.0, 390], ["2026-03-14 22:10", "2026-03-15 04:40", 41.2, 390],
  ["2026-03-10 00:15", "2026-03-10 08:45", 12.5, 510], ["2026-03-06 18:30", "2026-03-06 21:00", 16.8, 150],
  ["2026-03-01 23:00", "2026-03-02 05:10", 38.4, 370], ["2026-02-24 20:00", "2026-02-25 01:30", 35.1, 330],
  ["2026-02-17 21:15", "2026-02-18 03:00", 36.9, 345],
].map(([start, end, energy, minutes]) => ({ start, end, energy, minutes }));

export const MONTHLY = [["2026-03", 138.9, 5], ["2026-02", 162.4, 6], ["2026-01", 121.0, 4], ["2025-12", 187.3, 7],
  ["2025-11", 96.5, 3], ["2025-10", 143.2, 5], ["2025-09", 0, 0], ["2025-08", 58.1, 2], ["2025-07", 110.7, 4],
  ["2025-06", 131.5, 5], ["2025-05", 174.9, 6], ["2025-04", 89.3, 3],
].map(([month, energy, sessions]) => ({ month, energy, sessions }));

/** `price` 0 stands for an integration without a price: the cost sensors are unknown and the lists carry no cost. */
export function fakeHass({ language = "en", charging = false, price = 4.2 } = {}) {
  const cost = (energy) => (price ? Math.round(energy * price * 100) / 100 : "unknown");
  const priced = (items) => (price ? items.map((item) => ({ ...item, cost: cost(item.energy) })) : items);
  const values = {
    last_session_cost: cost(30.0), month_cost: cost(138.9), last_month_cost: cost(162.4),
    state: charging ? "charging" : "idle", limit: 32, max_current: 32, total_energy: 1234.56, last_session_energy: 30.0,
    month_energy: 138.9, last_month_energy: 162.4,
    voltage: charging ? 231 : "unknown", current: charging ? 30.1 : "unknown", power: charging ? 6953 : "unknown",
    energy: charging ? 18.42 : "unknown", duration: charging ? 9540 : "unknown",
  };
  const attributes = {
    limit: { min: 6, max: 32, step: 1 }, power: { unit_of_measurement: "W" },
    month_energy: { month_sessions: 5, monthly: priced(MONTHLY) }, last_session_energy: { sessions: priced(SESSIONS) },
    last_session_cost: { unit_of_measurement: "THB" }, month_cost: { unit_of_measurement: "THB" },
    last_month_cost: { unit_of_measurement: "THB" },
  };
  const hass = { language, entities: {}, states: {}, devices: { [DEVICE]: { name: "ABB charger" } }, calls: [] };
  for (const [key, domain] of Object.entries(KEYS)) {
    const entity_id = `${domain}.abb_charger_${key}`;
    hass.entities[entity_id] = { entity_id, device_id: DEVICE, platform: "abb_chargersync_ble", translation_key: key };
    hass.states[entity_id] = { state: String(values[key]), attributes: attributes[key] || {} };
  }
  hass.entities["sensor.other"] = { entity_id: "sensor.other", device_id: "x", platform: "other", translation_key: "state" };
  hass.callService = (...args) => { hass.calls.push(args); return Promise.resolve(); };
  return hass;
}
