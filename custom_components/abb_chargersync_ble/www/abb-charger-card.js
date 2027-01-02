/* abb-charger-card: one card for a charger from the ABB ChargerSync Bluetooth integration.
   Plain JavaScript, no build step. English and Thai, picked from the Home Assistant user's language. */

const DOMAIN = "abb_chargersync_ble";

export const TEXT = {
  en: {
    limit: "Current limit", month: "This month", last_month: "Last month", last: "Last session", lifetime: "Lifetime",
    sessions: (n) => (n === 1 ? "1 session" : `${n} sessions`), monthly: "Monthly energy", history: "Charging history",
    none: "No charging sessions yet", energy: "This session", duration: "Time", current: "Current", voltage: "Voltage",
    not_found: "No ABB ChargerSync Bluetooth charger found", more: (n) => `Show all ${n}`, less: "Show fewer",
    hours: "h", minutes: "min",
    states: {
      idle: "Idle", connected: "Plugged in", waiting: "Waiting", reserved: "Reserved", suspended_evse: "Paused by charger",
      suspended_ev: "Paused by car", charging: "Charging", pausing: "Pausing", finished: "Finished",
      out_of_service: "Out of service", fault: "Fault", unavailable: "Off or out of reach", unknown: "Unknown",
    },
  },
  th: {
    limit: "จำกัดกระแส", month: "เดือนนี้", last_month: "เดือนที่แล้ว", last: "รอบล่าสุด", lifetime: "สะสมทั้งหมด",
    sessions: (n) => `${n} รอบ`, monthly: "พลังงานรายเดือน", history: "ประวัติการชาร์จ",
    none: "ยังไม่มีประวัติการชาร์จ", energy: "รอบนี้", duration: "เวลา", current: "กระแส", voltage: "แรงดัน",
    not_found: "ไม่พบตู้ชาร์จจาก ABB ChargerSync Bluetooth", more: (n) => `ดูทั้งหมด ${n} รอบ`, less: "ย่อ",
    hours: "ชม.", minutes: "นาที",
    states: {
      idle: "ว่าง", connected: "เสียบสายแล้ว", waiting: "รอ", reserved: "จองไว้", suspended_evse: "ตู้พักการชาร์จ",
      suspended_ev: "รถพักการชาร์จ", charging: "กำลังชาร์จ", pausing: "กำลังพัก", finished: "ชาร์จเสร็จ",
      out_of_service: "งดให้บริการ", fault: "ขัดข้อง", unavailable: "ปิดอยู่หรือติดต่อไม่ได้", unknown: "ไม่ทราบ",
    },
  },
};

const TONE = { charging: "go", fault: "bad", out_of_service: "bad", idle: "off", unavailable: "off", unknown: "off" };
const SHOWN = 5; // sessions listed before "show all"

const esc = (value) => String(value).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

/** The charger's entities by translation key, found through the entity registry: no entity ids to type. */
export function resolve(hass, config) {
  const mine = Object.values(hass.entities || {}).filter((e) => e.platform === DOMAIN);
  // A charger that was asked for but not found must not fall back to another one: the slider sets a limit.
  const device = config.device_id || config.entity
    ? config.device_id || (hass.entities || {})[config.entity]?.device_id : mine[0]?.device_id;
  const ids = {};
  for (const e of mine) if (device && e.device_id === device && e.translation_key) ids[e.translation_key] = e.entity_id;
  const info = (hass.devices || {})[device] || {};
  return { ids, name: info.name_by_user || info.name || "ABB charger" };
}

/** Everything the card shows, as plain values. */
export function model(hass, config) {
  const { ids, name } = resolve(hass, config);
  const st = (key) => hass.states[ids[key]];
  const num = (key) => {
    const value = st(key) ? Number(st(key).state) : NaN;
    return Number.isFinite(value) ? value : null;
  };
  // Home Assistant lets the user pick another unit per sensor: show the unit that comes with the value.
  const unit = (key, fallback) => st(key)?.attributes.unit_of_measurement || fallback;
  const scaled = (key, native, factors) => (num(key) === null ? null : num(key) * (factors[unit(key, native)] ?? 1));
  const list = (value) => (Array.isArray(value) ? value : []);
  return {
    found: Object.keys(ids).length > 0, name: config.title || name, state: st("state")?.state ?? "unavailable",
    limit: num("limit"), limitEntity: ids.limit, min: st("limit")?.attributes.min ?? 6, max: st("limit")?.attributes.max ?? 32,
    kw: scaled("power", "W", { W: 0.001, MW: 1000 }), minutes: scaled("duration", "s", { s: 1 / 60, h: 60, d: 1440 }),
    voltage: num("voltage"), current: num("current"), energy: num("energy"),
    total: num("total_energy"), last: num("last_session_energy"), month: num("month_energy"),
    monthSessions: st("month_energy")?.attributes.month_sessions ?? 0, lastMonth: num("last_month_energy"),
    monthly: list(st("month_energy")?.attributes.monthly), sessions: list(st("last_session_energy")?.attributes.sessions),
    // Costs exist when a price per kWh is set in the integration's options; the unit is Home Assistant's currency.
    monthCost: num("month_cost"), lastMonthCost: num("last_month_cost"), lastCost: num("last_session_cost"),
    currency: unit("month_cost", "") || unit("last_month_cost", "") || unit("last_session_cost", ""),
    units: { voltage: unit("voltage", "V"), current: unit("current", "A"), energy: unit("energy", "kWh"),
             total: unit("total_energy", "kWh"), last: unit("last_session_energy", "kWh"),
             month: unit("month_energy", "kWh"), lastMonth: unit("last_month_energy", "kWh") },
  };
}

function span(minutes, t) {
  const whole = Math.round(minutes), h = Math.floor(whole / 60);
  return h ? `${h} ${t.hours} ${whole % 60} ${t.minutes}` : `${whole} ${t.minutes}`;
}

/** The card body as HTML. `all` lists every session instead of the first few. */
export function render(m, lang, all = false) {
  const t = TEXT[lang] || TEXT.en;
  if (!m.found) return `<ha-card><div class="empty">${esc(t.not_found)}</div></ha-card>`;
  // Number() first: a value that is not a number must come out as a dash, never as markup.
  const n = (value, digits = 1) => (value === null || !Number.isFinite(Number(value)) ? "–"
    : Number(value).toLocaleString(lang, { maximumFractionDigits: digits }));
  // An amount in the currency, "" when there is none. A unit that is no currency code is put after the number.
  const money = (value) => {
    if (value === null || value === undefined || !Number.isFinite(Number(value)) || !m.currency) return "";
    try {
      return Number(value).toLocaleString(lang, { style: "currency", currency: m.currency, currencyDisplay: "narrowSymbol" });
    } catch {
      return `${n(value, 2)} ${m.currency}`;
    }
  };
  const both = (...parts) => parts.filter(Boolean).join(" · ");
  const tone = TONE[m.state] || "wait";
  const stat = (label, value, unit, sub = "") => `<div class="stat"><div class="label">${esc(label)}</div>
    <div class="value">${n(value, 2)}<small>${esc(unit)}</small></div><div class="sub">${esc(sub)}</div></div>`;
  const live = (label, value, unit) => `<div><div class="label">${esc(label)}</div><b>${esc(value)}</b> ${esc(unit)}</div>`;

  const months = [...m.monthly].reverse(), top = Math.max(1, ...months.map((x) => Number(x.energy) || 0));
  const bars = months.map((x) => {
    const [year, month] = String(x.month).split("-").map(Number), date = new Date(year, month - 1, 1);
    return `<div class="bar${Number(x.energy) > 0 ? "" : " none"}" title="${esc(both(date.toLocaleDateString(lang, { month: "long", year: "numeric" }), t.sessions(x.sessions), money(x.cost)))}">
      <span>${n(x.energy, 0)}</span><i style="--h:${Math.max(0.03, (Number(x.energy) || 0) / top).toFixed(3)}"></i>
      <em>${esc(date.toLocaleDateString(lang, { month: "short" }))}</em></div>`;
  }).join("");

  const rows = (all ? m.sessions : m.sessions.slice(0, SHOWN)).map((s) => {
    const start = String(s.start), end = String(s.end);
    const day = new Date(start.replace(" ", "T")).toLocaleDateString(lang, { day: "numeric", month: "short" });
    return `<div class="row"><div><b>${esc(day)}</b><span>${esc(start.slice(11))}–${esc(end.slice(11))} · ${esc(span(Number(s.minutes) || 0, t))}</span></div>
      <div class="kwh">${n(s.energy, 2)}<small>kWh</small>${money(s.cost) ? `<span>${esc(money(s.cost))}</span>` : ""}</div></div>`;
  }).join("");
  const toggle = m.sessions.length > SHOWN
    ? `<button class="more">${esc(all ? t.less : t.more(m.sessions.length))}</button>` : "";

  return `<ha-card>
    <div class="top">
      <div class="icon ${tone}"><ha-icon icon="mdi:ev-station"></ha-icon></div>
      <div class="head"><div class="name">${esc(m.name)}</div>
        <div class="status ${tone}"><span class="dot"></span>${esc(t.states[m.state] || m.state)}</div></div>
      ${m.kw === null ? "" : `<div class="big">${n(m.kw)}<small>kW</small></div>`}
    </div>
    ${m.kw === null ? "" : `<div class="live">
      ${live(t.energy, n(m.energy, 2), m.units.energy)}${live(t.duration, m.minutes === null ? "–" : span(m.minutes, t), "")}
      ${live(t.current, n(m.current), m.units.current)}${live(t.voltage, n(m.voltage, 0), m.units.voltage)}</div>`}
    ${m.limitEntity ? `<div class="limit"><div class="line"><span>${esc(t.limit)}</span><b><span class="amps">${n(m.limit, 0)}</span> A</b></div>
      <input type="range" min="${Number(m.min)}" max="${Number(m.max)}" step="1" value="${m.limit ?? m.max}"
        ${m.limit === null ? "disabled" : ""} aria-label="${esc(t.limit)}"></div>` : ""}
    <div class="stats">
      ${stat(t.month, m.month, m.units.month, both(m.month === null ? "" : t.sessions(Number(m.monthSessions) || 0), money(m.monthCost)))}
      ${stat(t.last_month, m.lastMonth, m.units.lastMonth, money(m.lastMonthCost))}
      ${stat(t.last, m.last, m.units.last, both(m.sessions[0] ? span(Number(m.sessions[0].minutes) || 0, t) : "", money(m.lastCost)))}
      ${stat(t.lifetime, m.total, m.units.total)}
    </div>
    ${bars ? `<div class="title">${esc(t.monthly)}</div><div class="bars">${bars}</div>` : ""}
    <div class="title">${esc(t.history)}</div>
    ${rows ? `<div class="list">${rows}</div>${toggle}` : `<div class="empty">${esc(t.none)}</div>`}
  </ha-card>`;
}

const STYLE = `
  ha-card { padding: 16px; display: grid; gap: 14px; }
  small { font-size: .55em; font-weight: 500; margin-left: 3px; color: var(--secondary-text-color); }
  .top { display: flex; align-items: center; gap: 12px; }
  .icon { width: 44px; height: 44px; border-radius: 50%; display: grid; place-items: center; flex: none;
          color: var(--tone); background: color-mix(in srgb, var(--tone) 18%, transparent); }
  .go { --tone: var(--success-color, #43a047); } .bad { --tone: var(--error-color, #db4437); }
  .wait { --tone: var(--warning-color, #ffa600); } .off { --tone: var(--secondary-text-color, #727272); }
  .head { flex: 1; min-width: 0; }
  .name { font-size: 1.15em; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .status { display: flex; align-items: center; gap: 6px; color: var(--tone); font-weight: 500; font-size: .92em; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--tone); }
  .go .dot { animation: pulse 1.6s ease-in-out infinite; }
  @keyframes pulse { 50% { opacity: .25; } }
  @media (prefers-reduced-motion: reduce) { .go .dot { animation: none; } }
  .big { font-size: 2em; font-weight: 600; line-height: 1; }
  .live { display: flex; justify-content: space-between; gap: 8px; font-size: .92em; white-space: nowrap; }
  .label, .sub { font-size: .78em; color: var(--secondary-text-color); }
  .limit .line { display: flex; justify-content: space-between; align-items: baseline; }
  .limit .line > span { color: var(--secondary-text-color); font-size: .9em; }
  input[type=range] { width: 100%; margin: 6px 0 0; accent-color: var(--primary-color); cursor: pointer; }
  .stats { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; }
  .stat { padding: 10px 12px; border-radius: 12px; background: var(--secondary-background-color); }
  .stat .value { font-size: 1.35em; font-weight: 600; line-height: 1.3; }
  .sub { min-height: 1.2em; }
  .title { font-size: .82em; font-weight: 600; letter-spacing: .04em; text-transform: uppercase;
           color: var(--secondary-text-color); margin-bottom: -6px; }
  .bars { display: flex; align-items: flex-end; gap: 6px; height: 110px; }
  .bar { flex: 1; max-width: 48px; height: 100%; display: flex; flex-direction: column; justify-content: flex-end;
         align-items: center; gap: 3px; font-size: .72em; color: var(--secondary-text-color); }
  .bar i { width: 100%; height: calc((100% - 36px) * var(--h)); border-radius: 6px 6px 2px 2px;
           background: var(--primary-color); opacity: .85; }
  .bar em { font-style: normal; } .bar.none i { opacity: .3; }
  .row { display: flex; justify-content: space-between; align-items: center; padding: 8px 0;
         border-top: 1px solid var(--divider-color); }
  .row:first-child { border-top: 0; padding-top: 0; }
  .row span { display: block; font-size: .82em; color: var(--secondary-text-color); }
  .kwh { font-weight: 600; white-space: nowrap; text-align: right; } .kwh span { font-weight: 400; }
  .more { background: none; border: 0; padding: 4px 0; color: var(--primary-color); font: inherit; font-weight: 500;
          cursor: pointer; justify-self: start; }
  .empty { color: var(--secondary-text-color); padding: 8px 0; }
`;

export class AbbChargerCard extends (globalThis.HTMLElement || Object) {
  setConfig(config) {
    this._config = config || {};
    this._shown = "";
    if (this._hass) this.hass = this._hass;
  }

  set hass(hass) {
    this._hass = hass;
    // Do not redraw under a finger, between arrow-key steps, or while a set is on its way to the charger:
    // the slider would jump back to the old value.
    if (this._held || this._timer || this._pending) return;
    const wanted = this._config.language || hass.language || "en";
    const lang = String(wanted).toLowerCase().startsWith("th") ? "th" : "en";
    const m = model(hass, this._config), shown = JSON.stringify([m, lang, this._all]);
    if (shown === this._shown) return;
    this._shown = shown;
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    const root = this.shadowRoot, focused = root.activeElement?.tagName === "INPUT";
    root.innerHTML = `<style>${STYLE}</style>${render(m, lang, this._all)}`;
    const redraw = () => {
      this._shown = "";
      this.hass = this._hass;
    };
    const slider = root.querySelector("input");
    if (slider) {
      if (focused) slider.focus();
      const release = () => setTimeout(() => { // after "change" had its turn; a press that changed nothing fires none
        this._held = false;
        redraw();
      }, 200);
      slider.addEventListener("pointerdown", () => { this._held = true; });
      slider.addEventListener("pointerup", release);
      slider.addEventListener("pointercancel", release); // a touch that turned into a scroll
      slider.addEventListener("input", () => { root.querySelector(".amps").textContent = slider.value; });
      slider.addEventListener("change", () => {
        clearTimeout(this._timer); // arrow keys fire one "change" per step: send the last one only
        this._timer = setTimeout(() => {
          this._timer = null;
          this._pending = true;
          this._hass.callService("number", "set_value", { entity_id: m.limitEntity, value: Number(slider.value) })
            .catch(() => {}) // Home Assistant shows the error; the redraw below shows the real value
            .finally(() => {
              this._pending = false;
              redraw();
            });
        }, 500);
      });
    }
    root.querySelector(".more")?.addEventListener("click", () => {
      this._all = !this._all;
      redraw();
    });
  }

  getCardSize() {
    return 12;
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6 };
  }

  static getStubConfig() {
    return {};
  }
}

if (globalThis.customElements && !customElements.get("abb-charger-card")) {
  customElements.define("abb-charger-card", AbbChargerCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "abb-charger-card", name: "ABB charger",
    description: "Status, current limit, monthly energy and charging history of an ABB ChargerSync Bluetooth charger.",
  });
}
