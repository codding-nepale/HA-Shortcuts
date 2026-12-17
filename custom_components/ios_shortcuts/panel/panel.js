// The iOS Shortcuts panel: list, create and remove shortcuts, and
// hand them to the phone.
//
// Everything is built with createElement and textContent rather than
// innerHTML. Shortcut names and error messages come from outside this
// file, and a name is allowed to contain anything; building the DOM
// node by node means none of it can ever be read as markup.
//
// The whole interface stays locked until the signing certificate is
// trusted on a phone, because a shortcut signed by an unknown root is
// refused on import with no useful message — offering the buttons
// would only waste the user's time.

import { translate } from "./translations.js";

// iPhone and iPad report themselves plainly. Recent iPads claim to be
// a Mac, so a Mac with a touch screen is counted too — Apple ships no
// such thing otherwise.
const ON_APPLE_MOBILE =
  /iPhone|iPad|iPod/.test(navigator.userAgent) ||
  (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

// Inside the Home Assistant app, two separate things go wrong, and
// both are fatal. The app adds a parameter of its own to whatever it
// loads, which is not part of what the link was signed for, so the
// server rejects the request and the web view reports a lost session.
// And iOS installs a configuration profile from Safari only — never
// from an app's web view. So in here the phone is sent out to Safari
// rather than asked to follow the link where it stands.
const IN_COMPANION_APP =
  /HomeAssistant|Home ?Assistant\//i.test(navigator.userAgent);

// And it has to leave by the one door the app watches. The app hands
// an address to the system only when the page asks for a *new
// window*: a link with target="_blank", or window.open. An ordinary
// navigation to a scheme it does not recognise is dropped without a
// word — which is what happened on the first attempt: nothing opened,
// and the server never saw a request.
const NEW_WINDOW = "_blank";

// What the certificate's own link is cached under, where the others
// use the shortcut's identifier.
const CERTIFICATE = "certificate";

// How long a fetched link is treated as still good. They last fifteen
// minutes; ten leaves room for the trip through Safari.
const LINK_FRESH_MS = 10 * 60 * 1000;

// Long enough for Safari to take over, short enough that someone left
// staring at an unchanged screen is not left there for long.
const FALLBACK_DELAY_MS = 1800;

// Where this browser keeps the identifier of its own record. The
// server mints it; this only holds on to it, so that the second visit
// is recognised as the same phone rather than counted as a new one.
const DEVICE_KEY = "ios_shortcuts_device";

// The trust check answers in milliseconds on the house network, and
// never at all from outside it. Four seconds is generous for the
// first case and brief enough not to feel like a hang in the second.
const CHECK_TIMEOUT_MS = 4000;

// And it is asked once a minute at most. The answer changes when
// somebody installs a profile, which is not something that happens
// twice a second.
const CHECK_AGAIN_MS = 60 * 1000;

// How the trust check reports itself when it was the one that
// answered. The server knows the same word.
const CHECKED = "checked";
const CONFIRMED = "confirmed";

// x-safari-https: is how a page leaves someone else's web view for
// Safari itself. Anything that is not an ordinary web address is left
// alone rather than mangled.
function throughSafari(url) {
  return url
    .replace(/^https:\/\//i, "x-safari-https://")
    .replace(/^http:\/\//i, "x-safari-http://");
}

// How an answer-to-be is parked inside the payload while it is still
// a JavaScript object. It comes back out as {name} — unquoted for a
// number, quoted for text — once the object has been written as JSON.
// Two at signs, because JSON leaves them alone where it would escape
// a control character.
const ASK = "@@";

// A question's name is not free-form: the payload refers to it
// between braces and the server checks the spelling, so whatever the
// field is called has to be filed down to an identifier first.
function safeName(text) {
  const cleaned = String(text).replace(/[^A-Za-z0-9_]/g, "_");
  return /^[A-Za-z_]/.test(cleaned) ? cleaned : `f_${cleaned}`;
}

// Home Assistant groups some of a service's fields into collapsible
// sections. Only the leaves are settings; the sections are furniture.
function flatFields(fields, into = {}) {
  for (const [key, field] of Object.entries(fields || {})) {
    if (!field || typeof field !== "object") continue;
    if (field.fields) flatFields(field.fields, into);
    else into[key] = field;
  }
  return into;
}

// A field's selector, reduced to the handful of shapes this editor
// knows how to draw. Anything unfamiliar becomes a text box, which is
// never wrong — only plainer than it could be.
function shapeOf(field) {
  const selector = field?.selector || {};
  if ("number" in selector) return "number";
  if ("boolean" in selector) return "boolean";
  if ("select" in selector) return "select";
  if ("entity" in selector) return "entity";
  return "text";
}

// What the server sends is the moment trust was recorded, and nothing
// else: whether a phone is trusted is read off that. Working it out
// here rather than storing the conclusion keeps a value that could go
// stale out of the file on disk.
function isTrusted(device) {
  return Boolean(device && device.trusted_at);
}

// What this phone is called, for want of anything better: iOS tells a
// web page the model and nothing else. Two phones of the same model
// arrive here with the same name, which the server counts up rather
// than merging.
function deviceName() {
  const model = /iPad|iPhone|iPod/.exec(navigator.userAgent);
  if (model) return model[0];
  return navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1
    ? "iPad"
    : "This browser";
}

const STYLE = `
  :host { display: block; padding: 16px; max-width: 980px; margin: 0 auto;
          color: var(--primary-text-color);
          font-family: var(--paper-font-body1_-_font-family, sans-serif); }
  h1 { font-size: 1.5rem; margin: 8px 0 20px; }
  h2 { font-size: 1.1rem; margin: 0 0 8px; }
  .card { background: var(--card-background-color, #fff);
          border-radius: var(--ha-card-border-radius, 12px);
          box-shadow: var(--ha-card-box-shadow, 0 2px 4px rgba(0,0,0,.12));
          padding: 16px; margin-bottom: 16px; }
  .locked { border-left: 4px solid var(--warning-color, #ffa726); }
  .ok { border-left: 4px solid var(--success-color, #43a047); }
  .muted { color: var(--secondary-text-color); font-size: .9rem; }
  p { margin: 8px 0; line-height: 1.5; }
  button { font: inherit; cursor: pointer; border: none; border-radius: 8px;
           padding: 10px 16px; background: var(--primary-color, #03a9f4);
           color: var(--text-primary-color, #fff); }
  a.button { font: inherit; cursor: pointer; border-radius: 8px;
             padding: 10px 16px; display: inline-block;
             text-decoration: none;
             background: var(--primary-color, #03a9f4);
             color: var(--text-primary-color, #fff); }
  button.quiet, a.button.quiet { background: transparent;
                 color: var(--primary-color, #03a9f4); }
  button.danger { background: transparent;
                  color: var(--error-color, #db4437); }
  button[disabled] { opacity: .5; cursor: not-allowed; }
  .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .between { display: flex; justify-content: space-between;
             align-items: center; gap: 12px; }
  label { display: block; margin: 12px 0 4px; font-size: .85rem;
          color: var(--secondary-text-color); }
  input, textarea, select { width: 100%; box-sizing: border-box; font: inherit;
          padding: 10px; border-radius: 8px; color: var(--primary-text-color);
          background: var(--secondary-background-color, #f5f5f5);
          border: 1px solid var(--divider-color, #e0e0e0); }
  textarea { min-height: 70px; font-family: ui-monospace, monospace; }
  .question { border: 1px solid var(--divider-color, #e0e0e0);
              border-radius: 8px; padding: 10px; margin-top: 8px; }
  .grid3 { display: grid; grid-template-columns: 1fr 2fr 1fr; gap: 8px; }
  @media (max-width: 600px) { .grid3 { grid-template-columns: 1fr; } }
  .item { border-top: 1px solid var(--divider-color, #e0e0e0);
          padding: 12px 0; }
  .item:first-of-type { border-top: none; }
  code { background: var(--secondary-background-color, #f5f5f5);
         padding: 2px 6px; border-radius: 4px; font-size: .85rem;
         overflow-wrap: anywhere; }
  .error { color: var(--error-color, #db4437); }
  .link { overflow-wrap: anywhere; font-size: .85rem; }

  /* The editor reads as a run of steps, one under the next, joined by
     a short wire. One column at any width, so a phone gets the same
     thing a desktop does rather than a squeezed version of it. */
  .flow { display: flex; flex-direction: column; }
  .step { border: 1px solid var(--divider-color, #e0e0e0);
          border-radius: 12px; padding: 12px 14px; }
  .stephead { display: flex; align-items: center; gap: 10px; }
  .stephead h3 { font-size: 1rem; margin: 0; font-weight: 600; }
  .badge { display: inline-flex; align-items: center;
           justify-content: center; width: 26px; height: 26px;
           flex: 0 0 26px; border-radius: 50%; font-size: .8rem;
           background: var(--primary-color, #03a9f4);
           color: var(--text-primary-color, #fff); }
  .wire { width: 2px; height: 18px; margin-left: 26px;
          background: var(--divider-color, #e0e0e0); }
  .setting { border-top: 1px solid var(--divider-color, #e0e0e0);
             padding: 10px 0; }
  .setting:first-of-type { border-top: none; }
  .ask { display: flex; align-items: center; gap: 8px; margin: 8px 0 0;
         font-size: .85rem; color: var(--secondary-text-color); }
  .ask input[type="checkbox"] { width: auto; flex: 0 0 auto;
                                margin: 0; padding: 0; }
`;

class IosShortcutsPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._words = translate("en");
    this._status = null;
    this._items = [];
    this._error = "";
    this._loaded = false;
    this._draft = null;
    // Links already fetched, by shortcut identifier (or CERTIFICATE),
    // each with the moment it arrived.
    this._links = new Map();
    // Which of the recorded phones this one is, when it is one at all.
    this._deviceId = null;
    this._noAdopt = false;
    this._checkedAt = 0;
    this._checking = false;
    // "", "trusted" or "silent" — what the last knock came back with.
    this._checkResult = "";
  }

  set hass(hass) {
    const first = this._hass === null;
    this._hass = hass;
    this._words = translate(hass.language);
    if (first) this._refresh();
  }

  async _refresh() {
    this._error = "";
    try {
      this._status = await this._hass.callApi("GET", "ios_shortcuts/status");
      const list = await this._hass.callApi(
        "GET", "ios_shortcuts/definitions");
      this._items = list.shortcuts || [];
    } catch (error) {
      this._error = this._message(error);
    }
    await this._adopt();
    this._loaded = true;
    this._render();
    // Asking the phone costs a round trip and a timeout. The panel is
    // not held back for it; it draws itself again once it knows.
    this._autoCheck();
  }

  async _try(work) {
    try {
      await work();
    } catch (error) {
      this._error = this._message(error);
      this._render();
    }
  }

  _message(error) {
    if (!error) return "";
    if (typeof error === "string") return error;
    // callApi rejects with the parsed body when there is one.
    return error.body?.error || error.error || error.message || String(error);
  }

  // --- building blocks -------------------------------------------------

  _node(tag, options = {}) {
    const element = document.createElement(tag);
    if (options.text !== undefined) element.textContent = options.text;
    if (options.className) element.className = options.className;
    if (options.onClick) element.addEventListener("click", options.onClick);
    for (const [key, value] of Object.entries(options.attributes || {})) {
      element.setAttribute(key, value);
    }
    for (const child of options.children || []) element.append(child);
    return element;
  }

  _field(labelText, value, onInput, { multiline = false, hint = "" } = {}) {
    const wrapper = this._node("div");
    if (labelText) wrapper.append(this._node("label", { text: labelText }));
    const input = this._node(multiline ? "textarea" : "input");
    input.value = value ?? "";
    input.addEventListener("input", () => onInput(input.value));
    wrapper.append(input);
    if (hint) {
      wrapper.append(this._node("div", { className: "muted", text: hint }));
    }
    return wrapper;
  }

  _select(labelText, value, options, onChange, { hint = "" } = {}) {
    const wrapper = this._node("div");
    if (labelText) wrapper.append(this._node("label", { text: labelText }));
    const select = this._node("select");
    for (const option of options) {
      const node = this._node("option", { text: option.label });
      node.value = option.value;
      if (option.value === value) node.selected = true;
      select.append(node);
    }
    select.addEventListener("change", () => onChange(select.value));
    wrapper.append(select);
    if (hint) {
      wrapper.append(this._node("div", { className: "muted", text: hint }));
    }
    return wrapper;
  }

  /** One box in the run, numbered, with a wire drawn above it for all
   *  but the first. */
  _step(flow, number, title, body) {
    if (number > 1) flow.append(this._node("div", { className: "wire" }));
    const step = this._node("div", { className: "step" });
    const head = this._node("div", { className: "stephead" });
    head.append(this._node("span", {
      className: "badge", text: String(number),
    }));
    head.append(this._node("h3", { text: title }));
    step.append(head);
    step.append(body);
    flow.append(step);
  }

  // --- the phones -------------------------------------------------------

  /** The identifier this browser is holding: "" when it holds none,
   *  and null when it cannot hold one at all. Private browsing
   *  refuses storage, and a phone unable to remember its own record
   *  would make a new one on every visit until the list was full — so
   *  there, nothing is recorded automatically. */
  _remembered() {
    try {
      return window.localStorage.getItem(DEVICE_KEY) || "";
    } catch {
      return null;
    }
  }

  _remember(ident) {
    try {
      if (ident) window.localStorage.setItem(DEVICE_KEY, ident);
      else window.localStorage.removeItem(DEVICE_KEY);
    } catch {
      // Storage was refused. The record still exists on the server;
      // this phone simply will not recognise itself next time.
    }
  }

  /** Give this phone a record of its own, and tell the panel which
   *  one it is.
   *
   *  Phones only. Nothing else can hold a configuration profile, so
   *  recording a desktop browser would fill the list with rows that
   *  could never become trusted. */
  async _adopt() {
    if (!ON_APPLE_MOBILE || this._noAdopt || !this._status) return;

    const known = this._status.devices || [];
    const remembered = this._remembered();
    if (remembered && known.some((device) => device.id === remembered)) {
      this._deviceId = remembered;
      return;
    }
    if (remembered === null) return;

    try {
      const device = await this._hass.callApi(
        "POST", "ios_shortcuts/devices", { name: deviceName() });
      this._deviceId = device.id;
      this._remember(device.id);
      this._status.devices = [...known, device];
    } catch (error) {
      // Not fatal: everything else on this page works without it, and
      // the certificate can still be confirmed by hand.
      this._error = this._message(error);
    }
  }

  _device() {
    return (this._status?.devices || []).find(
      (device) => device.id === this._deviceId) || null;
  }

  /** Ask this phone the one question that answers itself.
   *
   *  The server keeps a small HTTPS listener whose certificate was
   *  issued by the very root the phone is being asked to trust. A
   *  phone that completes the handshake has installed that root and
   *  switched trust on; a phone that has not, cannot. There is
   *  nothing left to interpret and nobody to ask.
   *
   *  It only works on the house network, where the name resolves. A
   *  silence means "not proven", never "not trusted". */
  async _autoCheck(force = false) {
    const check = this._status?.check;
    const device = this._device();
    if (!check || !device) return;
    if (isTrusted(device) && !force) return;
    if (!force && Date.now() - this._checkedAt < CHECK_AGAIN_MS) return;

    this._checkedAt = Date.now();
    this._checking = true;
    this._render();

    const trusted = await this._knock(check);
    this._checking = false;
    this._checkResult = trusted ? "trusted" : "silent";

    if (trusted && !isTrusted(device)) {
      // _refresh draws the panel again, with the lock gone.
      await this._try(() => this._setDeviceTrusted(device.id, true, CHECKED));
      return;
    }
    this._render();
  }

  async _knock(check) {
    const url = `https://${check.host}:${check.port}${check.path}`;
    const stop = new AbortController();
    const timer = window.setTimeout(() => stop.abort(), CHECK_TIMEOUT_MS);
    try {
      const answer = await fetch(url, {
        signal: stop.signal, cache: "no-store", credentials: "omit",
      });
      const body = await answer.json();
      return body?.trusted === true;
    } catch {
      // A refused handshake, a name that does not resolve, a phone
      // somewhere else entirely: one answer covers all three, and it
      // is "not proven".
      return false;
    } finally {
      window.clearTimeout(timer);
    }
  }

  async _setDeviceTrusted(ident, trusted, how) {
    await this._hass.callApi(
      "PUT", `ios_shortcuts/devices/${encodeURIComponent(ident)}`,
      { trusted, how });
    await this._refresh();
  }

  _forget(device) {
    return this._try(async () => {
      await this._hass.callApi(
        "DELETE", `ios_shortcuts/devices/${encodeURIComponent(device.id)}`);
      if (device.id === this._deviceId) {
        // Without this the next refresh records it again and the
        // button looks like it did nothing at all.
        this._deviceId = null;
        this._noAdopt = true;
        this._remember("");
      }
      await this._refresh();
    });
  }

  _when(iso) {
    const moment = new Date(iso);
    if (Number.isNaN(moment.getTime())) return iso;
    try {
      return moment.toLocaleString(this._hass?.language || undefined, {
        dateStyle: "medium", timeStyle: "short",
      });
    } catch {
      return moment.toLocaleString();
    }
  }

  _deviceRow(device) {
    const words = this._words;
    const row = this._node("div", { className: "item" });
    const head = this._node("div", { className: "between" });

    const left = this._node("div");
    left.append(this._node("div", {
      text: device.id === this._deviceId
        ? `${device.name} (${words.this_device})`
        : device.name,
    }));

    const trusted = isTrusted(device);
    const marks = [];
    if (trusted) {
      marks.push(device.how === CHECKED ? words.by_check : words.by_hand);
      marks.push(this._when(device.trusted_at));
    } else if (device.profile_at) {
      marks.push(`${words.profile_sent} ${this._when(device.profile_at)}`);
    }
    left.append(this._node("div", {
      className: "muted",
      text: [trusted ? words.device_trusted : words.device_waiting]
        .concat(marks).join(" · "),
    }));
    head.append(left);

    const buttons = this._node("div", { className: "row" });
    buttons.append(this._node("button", {
      className: "quiet",
      text: trusted ? words.untrust : words.confirm_installed,
      onClick: () => this._try(
        () => this._setDeviceTrusted(device.id, !trusted, CONFIRMED)),
    }));
    buttons.append(this._node("button", {
      className: "danger",
      text: words.forget_device,
      onClick: () => this._forget(device),
    }));
    head.append(buttons);

    row.append(head);
    return row;
  }

  /** The way onto a second phone: the same install link, laid out to
   *  be carried across the room rather than tapped here. */
  _invite(holder) {
    return this._try(async () => {
      this._renderLink(
        holder, await this._signedLink(null), this._words.scan_to_install);
    });
  }

  _devicesCard() {
    const words = this._words;
    const card = this._node("div", { className: "card" });
    card.append(this._node("h2", { text: words.devices_title }));
    card.append(this._node("p", {
      className: "muted", text: words.devices_body,
    }));

    const devices = this._status?.devices || [];
    if (!devices.length) {
      card.append(this._node("p", {
        className: "muted", text: words.devices_empty,
      }));
    }
    for (const device of devices) card.append(this._deviceRow(device));

    if (this._checking) {
      card.append(this._node("p", {
        className: "muted", text: words.checking,
      }));
    } else if (this._checkResult === "trusted") {
      card.append(this._node("p", {
        className: "muted", text: words.check_passed,
      }));
    } else if (this._checkResult === "silent") {
      card.append(this._node("p", {
        className: "muted", text: words.check_silent,
      }));
    }

    const holder = this._node("div");
    const row = this._node("div", { className: "row" });
    row.append(this._node("button", {
      className: "quiet",
      text: words.add_device,
      onClick: () => this._invite(holder),
    }));
    if (this._status?.check && this._deviceId) {
      row.append(this._node("button", {
        className: "quiet",
        text: words.check_again,
        onClick: () => this._autoCheck(true),
      }));
    }
    card.append(row);
    card.append(holder);
    return card;
  }

  // --- the certificate gate --------------------------------------------

  _certificateCard({ here = false } = {}) {
    const words = this._words;
    const card = this._node("div", { className: "card locked" });
    card.append(this._node("h2", {
      text: here ? words.not_trusted_here : words.locked_title,
    }));
    card.append(this._node("p", { text: words.locked_body }));
    card.append(this._node("p", {
      className: "muted", text: words.trust_steps,
    }));

    const row = this._node("div", { className: "row" });
    const holder = this._node("div");

    if (ON_APPLE_MOBILE) {
      // Only here: on anything else the button would download a
      // profile the machine cannot use.
      //
      // A real link, not a button, and its address is fetched while
      // the card is being drawn. Both of those matter. A tap that has
      // to wait for a round trip is no longer a user gesture by the
      // time the answer arrives, and only a link opening a new window
      // makes the app hand the address to the system at all.
      row.append(this._opener(CERTIFICATE, holder, words.in_app));
    } else {
      card.append(this._node("p", { text: words.iphone_only }));
      row.append(this._node("button", {
        className: "quiet",
        text: words.install_certificate,
        onClick: () => this._showLink(holder, null),
      }));
    }

    // The check settles it by itself on the house network. Away from
    // home the name does not resolve, nothing answers, and the user's
    // word is the only measurement there is.
    row.append(this._node("button", {
      className: "quiet",
      text: words.confirm_installed,
      onClick: () => this._confirmHere(),
    }));

    card.append(row);
    card.append(holder);
    return card;
  }

  async _showLink(holder, shortcutId, note = "") {
    try {
      this._renderLink(holder, await this._signedLink(shortcutId), note);
    } catch (error) {
      holder.replaceChildren(this._node("p", {
        className: "error", text: this._message(error),
      }));
    }
  }

  _renderLink(holder, url, note = "") {
    const words = this._words;
    holder.replaceChildren();
    if (note) holder.append(this._node("p", { text: note }));
    holder.append(this._node("p", { text: words.link_ready }));
    holder.append(this._node("code", { text: url, className: "link" }));

    const copy = this._node("button", {
      className: "quiet",
      text: words.copy,
      onClick: async () => {
        try {
          await navigator.clipboard.writeText(url);
          copy.textContent = words.copied;
        } catch {
          // Clipboard access can be refused; the text is on screen
          // either way, which is what matters.
        }
      },
    });
    const row = this._node("div", { className: "row", children: [copy] });

    // The way out, for the phone the app's own browser lets down.
    // x-safari-https: is how a page leaves someone else's browser for
    // Safari, and the app passes it to the system untouched.
    if (IN_COMPANION_APP) {
      const safari = this._node("a", {
        className: "button quiet", text: words.open_in_safari,
      });
      safari.href = throughSafari(url);
      safari.target = NEW_WINDOW;
      safari.rel = "noopener";
      row.append(safari);
    }

    holder.append(row);
    holder.append(this._qrCode(url));
  }

  _qrCode(url) {
    // Home Assistant's own element when the frontend has it; nothing
    // otherwise, since the link is already readable above.
    if (!customElements.get("ha-qr-code")) return this._node("span");
    const code = document.createElement("ha-qr-code");
    code.data = url;
    code.scale = 5;
    return code;
  }

  async _signedLink(shortcutId, device = null) {
    const [service, data] = shortcutId
      ? ["link", { shortcut: shortcutId }]
      // The device rides inside the signature, so the server can note
      // which phone was handed the profile without trusting anything
      // the phone says about itself.
      : ["certificate_link", device ? { device } : {}];
    const result = await this._hass.callService(
      "ios_shortcuts", service, data, undefined, false, true);
    const link = result?.response?.link;
    if (!link) throw new Error("No link was returned.");
    return link;
  }

  // --- handing the phone over ------------------------------------------

  _cached(key) {
    const entry = this._links.get(key);
    return entry && Date.now() - entry.at < LINK_FRESH_MS ? entry : null;
  }

  async _fetchLink(key) {
    const url = key === CERTIFICATE
      ? await this._signedLink(null, this._deviceId)
      : await this._signedLink(key);
    this._links.set(key, { url, at: Date.now() });
    return url;
  }

  /** The address goes on the element itself, so the tap is a tap on a
   *  link and nothing has to run first.
   *
   *  Inside the app the address stays an ordinary web one, and only
   *  the new window is asked for. That hands it to the app's own
   *  browser, which is a real Safari view rather than the app's web
   *  view: it can install a configuration profile, and it does not
   *  add the parameter that breaks the signature. The phone never
   *  leaves the app. Safari itself is kept in reserve, on the link
   *  shown underneath. */
  _dress(anchor, url) {
    anchor.href = url;
    if (IN_COMPANION_APP) {
      anchor.target = NEW_WINDOW;
      anchor.rel = "noopener";
    }
  }

  /** A link that installs something on this phone: dressed as soon as
   *  its address arrives, and still working if it is tapped first. */
  _opener(key, holder, note = "") {
    const anchor = this._node("a", {
      className: "button", text: this._words.install_certificate,
    });
    if (key !== CERTIFICATE) anchor.textContent = this._words.install;

    const ready = this._cached(key);
    if (ready) {
      this._dress(anchor, ready.url);
    } else {
      this._fetchLink(key).then(
        (url) => this._dress(anchor, url),
        () => {
          // Whatever went wrong will go wrong again on the tap, and
          // that is where there is somewhere to say so.
        },
      );
    }

    anchor.addEventListener("click", (event) => {
      if (anchor.href) {
        // The browser is already following it; this only leaves a
        // trail behind.
        this._trail(holder, this._cached(key)?.url ?? "", note);
        return;
      }
      event.preventDefault();
      this._fetchLink(key).then(
        (url) => {
          this._dress(anchor, url);
          this._handOver(url, holder, note);
        },
        (error) => {
          holder.replaceChildren(this._node("p", {
            className: "error", text: this._message(error),
          }));
        },
      );
    });
    return anchor;
  }

  /** Nothing reports whether the handover worked — the app either
   *  left for Safari or quietly ignored the address. So the link is
   *  laid out in the open a moment later: no cost when Safari did
   *  open, and the whole rescue when it did not. */
  _trail(holder, url, note) {
    if (!IN_COMPANION_APP || !url) return;
    holder.replaceChildren(
      this._node("p", { text: this._words.opening_safari }));
    window.setTimeout(
      () => this._renderLink(holder, url, note), FALLBACK_DELAY_MS);
  }

  _handOver(url, holder, note = "") {
    // Outside the app, following the link is all it takes: navigating
    // is what makes iOS offer to install the profile, where a download
    // attribute would save it as a file instead.
    if (!IN_COMPANION_APP) {
      window.location.href = url;
      return;
    }
    // A new window, never a plain navigation: that is the only form
    // the app acts on at all.
    window.open(url, NEW_WINDOW, "noopener");
    this._trail(holder, url, note);
  }

  /** The user's word, recorded against this phone where there is one
   *  to record it against, and against the house otherwise — a
   *  desktop browser has no record, and someone setting this up from
   *  a laptop still has to be able to say that the iPhone is ready. */
  _confirmHere() {
    return this._try(async () => {
      if (this._deviceId) {
        await this._setDeviceTrusted(this._deviceId, true, CONFIRMED);
        return;
      }
      await this._setCertificate(true);
    });
  }

  async _setCertificate(installed) {
    try {
      await this._hass.callApi("POST", "ios_shortcuts/status", {
        certificate_installed: installed,
      });
      await this._refresh();
    } catch (error) {
      this._error = this._message(error);
      this._render();
    }
  }

  // --- the editor -------------------------------------------------------

  _blankDraft() {
    return {
      id: "",
      name: "",
      domain: "",
      service: "",
      entity: "",
      // What each setting is set to, which ones Siri should ask about
      // instead, and how it should word the question.
      values: {},
      ask: {},
      prompts: {},
      advanced: false,
      // True once the JSON has been taken over by hand; from then on
      // the choices above stop rewriting it.
      manual: false,
      payload: "{}",
      questions: [],
    };
  }

  _fieldsOf(domain, service) {
    if (!domain || !service) return {};
    return flatFields(this._hass?.services?.[domain]?.[service]?.fields);
  }

  /** Which domains an action can be pointed at, or null when it takes
   *  no target at all and the question would only be noise. */
  _targetDomains(domain, service) {
    const target = this._hass?.services?.[domain]?.[service]?.target;
    if (!target) return null;
    const domains = [];
    for (const rule of [].concat(target.entity || [])) {
      for (const one of [].concat(rule?.domain || [])) domains.push(one);
    }
    return domains.length ? domains : [domain];
  }

  _entitiesFor(domains) {
    const states = this._hass?.states || {};
    const wanted = new Set(domains || []);
    const rows = [];
    for (const [id, state] of Object.entries(states)) {
      if (wanted.size && !wanted.has(id.split(".")[0])) continue;
      rows.push({ value: id, label: state.attributes?.friendly_name || id });
    }
    rows.sort((a, b) => a.label.localeCompare(b.label));
    return rows;
  }

  /** The recipe the server is given: an action, a payload carrying a
   *  placeholder wherever Siri has to ask, and the matching questions.
   *
   *  Built from the choices — unless the JSON has been taken over by
   *  hand, in which case what was typed is what was meant. */
  _compose(draft) {
    const action = draft.domain && draft.service
      ? `${draft.domain}.${draft.service}`
      : "";
    if (draft.manual) {
      return { action, payload: draft.payload, questions: draft.questions };
    }

    const data = {};
    const questions = [];
    const asked = new Set();
    if (draft.entity) data.entity_id = draft.entity;

    for (const [key, field] of Object.entries(
      this._fieldsOf(draft.domain, draft.service))) {
      const shape = shapeOf(field);
      if (draft.ask[key]) {
        const name = safeName(key);
        asked.add(name);
        data[key] = `${ASK}${name}${ASK}`;
        questions.push({
          name,
          prompt: draft.prompts[key] || field.name || key,
          type: shape === "number" ? "Number" : "Text",
        });
        continue;
      }
      const value = draft.values[key];
      if (value === undefined || value === "") continue;
      if (shape === "number") {
        const number = Number(value);
        data[key] = Number.isFinite(number) ? number : value;
      } else if (shape === "boolean") {
        data[key] = value === "true";
      } else {
        data[key] = value;
      }
    }

    // An answer goes in unquoted when it is a number and quoted when
    // it is text: the server substitutes it raw, and the result has to
    // still be JSON either way. Anything that merely looks like a
    // marker, with no question behind it, is left exactly as typed.
    const payload = JSON.stringify(data, null, 2).replace(
      new RegExp(`"${ASK}([A-Za-z_][A-Za-z_0-9]*)${ASK}"`, "g"),
      (whole, name) => {
        if (!asked.has(name)) return whole;
        const question = questions.find((one) => one.name === name);
        return question.type === "Number" ? `{${name}}` : `"{${name}}"`;
      });

    return { action, payload, questions };
  }

  _settingRow(draft, key, field) {
    const words = this._words;
    const box = this._node("div", { className: "setting" });
    const label = field.name || key;
    const asked = Boolean(draft.ask[key]);

    box.append(asked
      ? this._field(
        `${label} — ${words.what_siri_asks}`,
        draft.prompts[key] ?? (field.description || label),
        (value) => { draft.prompts[key] = value; })
      : this._settingInput(draft, key, field, label));

    const toggle = this._node("label", { className: "ask" });
    const tick = this._node("input");
    tick.type = "checkbox";
    tick.checked = asked;
    tick.addEventListener("change", () => {
      draft.ask[key] = tick.checked;
      this._render();
    });
    toggle.append(tick);
    toggle.append(this._node("span", { text: words.ask_each_time }));
    box.append(toggle);
    return box;
  }

  _settingInput(draft, key, field, label) {
    const words = this._words;
    const shape = shapeOf(field);
    const value = draft.values[key] ?? "";
    const hint = field.description || "";
    const keep = (chosen) => { draft.values[key] = chosen; };

    if (shape === "boolean") {
      return this._select(label, value, [
        { value: "", label: words.choose },
        { value: "true", label: words.yes },
        { value: "false", label: words.no },
      ], keep, { hint });
    }
    if (shape === "select") {
      const options = [].concat(field.selector.select?.options || []).map(
        (option) => (typeof option === "string"
          ? { value: option, label: option }
          : { value: String(option.value),
              label: option.label ?? String(option.value) }));
      return this._select(
        label, value, [{ value: "", label: words.choose }].concat(options),
        keep, { hint });
    }
    if (shape === "entity") {
      const rows = this._entitiesFor(
        [].concat(field.selector.entity?.domain || []));
      return this._select(
        label, value, [{ value: "", label: words.choose }].concat(rows),
        keep, { hint });
    }

    const wrapper = this._field(label, value, keep, { hint });
    if (shape === "number") {
      const input = wrapper.querySelector("input");
      const spec = field.selector.number || {};
      input.type = "number";
      // The difference between a keyboard and a keypad, on a phone.
      input.inputMode = "decimal";
      if (spec.min !== undefined) input.min = spec.min;
      if (spec.max !== undefined) input.max = spec.max;
      if (spec.step !== undefined) input.step = spec.step;
    }
    return wrapper;
  }

  _questionsEditor(draft) {
    const words = this._words;
    const holder = this._node("div");
    holder.append(this._node("label", { text: words.questions }));

    draft.questions.forEach((question, index) => {
      const box = this._node("div", { className: "question" });
      const grid = this._node("div", { className: "grid3" });
      grid.append(this._field(
        words.question_name, question.name, (v) => { question.name = v; }));
      grid.append(this._field(
        words.question_prompt, question.prompt,
        (v) => { question.prompt = v; }));
      grid.append(this._select(
        words.type_text, question.type,
        [{ value: "Number", label: words.type_number },
         { value: "Text", label: words.type_text }],
        (v) => { question.type = v; }));
      box.append(grid);
      box.append(this._node("button", {
        className: "danger",
        text: words.remove,
        onClick: () => { draft.questions.splice(index, 1); this._render(); },
      }));
      holder.append(box);
    });

    holder.append(this._node("button", {
      className: "quiet",
      text: words.add_question,
      onClick: () => {
        draft.questions.push({ name: "", prompt: "", type: "Number" });
        this._render();
      },
    }));
    return holder;
  }

  _forgetChoices(draft) {
    draft.entity = "";
    draft.values = {};
    draft.ask = {};
    draft.prompts = {};
  }

  _advanced(draft) {
    const words = this._words;
    const holder = this._node("div");

    const toggle = this._node("label", { className: "ask" });
    const tick = this._node("input");
    tick.type = "checkbox";
    tick.checked = draft.advanced;
    tick.addEventListener("change", () => {
      draft.advanced = tick.checked;
      this._render();
    });
    toggle.append(tick);
    toggle.append(this._node("span", { text: words.advanced_on }));
    holder.append(toggle);
    if (!draft.advanced) return holder;

    const built = this._compose(draft);
    holder.append(this._field(
      words.will_send, built.payload,
      (value) => {
        if (!draft.manual) {
          // Take over what the choices produced, questions included.
          // Without them the placeholders left behind would have
          // nothing to match, and the server would turn it all down.
          draft.questions = built.questions;
          draft.manual = true;
        }
        draft.payload = value;
      },
      { multiline: true, hint: words.advanced_hint }));

    if (draft.manual) {
      holder.append(this._questionsEditor(draft));
    } else if (built.questions.length) {
      holder.append(this._node("div", {
        className: "muted",
        text: `${words.questions} · `
          + built.questions.map((one) => one.prompt).join(" · "),
      }));
    }

    holder.append(this._node("button", {
      className: "quiet",
      text: words.rebuild,
      onClick: () => {
        draft.manual = false;
        draft.payload = "{}";
        draft.questions = [];
        this._render();
      },
    }));
    return holder;
  }

  _editor() {
    const words = this._words;
    const draft = this._draft;
    const card = this._node("div", { className: "card" });
    card.append(this._node("h2", {
      text: draft.id ? words.edit : words.new_shortcut,
    }));

    const flow = this._node("div", { className: "flow" });

    // 1 — what it is called, which is what Siri listens for.
    this._step(flow, 1, words.step_name, this._field(
      "", draft.name, (value) => { draft.name = value; }));

    // 2 — what it does, picked from what this server actually has,
    //     rather than typed out and hoped for.
    const services = this._hass?.services || {};
    const what = this._node("div");
    what.append(this._select(
      words.pick_domain, draft.domain,
      [{ value: "", label: words.choose }].concat(
        Object.keys(services).sort().map((one) => ({
          value: one, label: one,
        }))),
      (value) => {
        draft.domain = value;
        draft.service = "";
        this._forgetChoices(draft);
        this._render();
      }));

    if (services[draft.domain]) {
      what.append(this._select(
        words.pick_service, draft.service,
        [{ value: "", label: words.choose }].concat(
          Object.keys(services[draft.domain]).sort().map((one) => ({
            value: one,
            label: services[draft.domain][one]?.name || one,
          }))),
        (value) => {
          draft.service = value;
          this._forgetChoices(draft);
          this._render();
        }));

      const targets = this._targetDomains(draft.domain, draft.service);
      if (targets) {
        what.append(this._select(
          words.pick_entity, draft.entity,
          [{ value: "", label: words.no_entity }].concat(
            this._entitiesFor(targets)),
          (value) => { draft.entity = value; this._render(); }));
      }
    }
    this._step(flow, 2, words.step_action, what);

    // 3 — the settings that action takes, each either fixed here or
    //     handed over to Siri to ask about.
    const settings = this._node("div");
    const fields = this._fieldsOf(draft.domain, draft.service);
    const keys = Object.keys(fields);
    if (!draft.service) {
      settings.append(this._node("p", {
        className: "muted", text: words.choose,
      }));
    } else if (!keys.length) {
      settings.append(this._node("p", {
        className: "muted", text: words.no_fields,
      }));
    }
    for (const key of keys) {
      settings.append(this._settingRow(draft, key, fields[key]));
    }
    this._step(flow, 3, words.step_fields, settings);

    // 4 — and the way out, for whatever the pickers cannot say.
    this._step(flow, 4, words.step_advanced, this._advanced(draft));
    card.append(flow);

    const row = this._node("div", { className: "row" });
    row.append(this._node("button", {
      text: draft.id ? words.save : words.create,
      onClick: () => this._save(),
    }));
    row.append(this._node("button", {
      className: "quiet",
      text: words.cancel,
      onClick: () => { this._draft = null; this._render(); },
    }));
    card.append(row);
    return card;
  }

  _edit(item) {
    // Reading a free-form payload back into pickers is guesswork, and
    // guessing wrong would quietly rewrite somebody's shortcut. So one
    // that already exists opens where it can be edited exactly.
    const [domain = "", service = ""] = String(item.action || "").split(".");
    this._draft = Object.assign(this._blankDraft(), {
      id: item.id,
      name: item.name || "",
      domain,
      service,
      advanced: true,
      manual: true,
      payload: item.payload ?? "{}",
      questions: (item.questions || []).map((one) => ({ ...one })),
    });
    this._render();
  }

  async _save() {
    const draft = this._draft;
    const built = this._compose(draft);
    const body = {
      name: draft.name,
      action: built.action,
      payload: built.payload,
      questions: built.questions,
    };
    try {
      if (draft.id) {
        await this._hass.callApi(
          "PUT", `ios_shortcuts/definitions/${encodeURIComponent(draft.id)}`,
          body);
      } else {
        await this._hass.callApi("POST", "ios_shortcuts/definitions", body);
      }
      this._draft = null;
      await this._refresh();
    } catch (error) {
      this._error = this._message(error);
      this._render();
    }
  }

  async _remove(item) {
    if (!window.confirm(this._words.confirm_remove)) return;
    try {
      await this._hass.callApi(
        "DELETE", `ios_shortcuts/definitions/${encodeURIComponent(item.id)}`);
      await this._refresh();
    } catch (error) {
      this._error = this._message(error);
      this._render();
    }
  }

  _list() {
    const words = this._words;
    const card = this._node("div", { className: "card" });

    if (!this._items.length) {
      card.append(this._node("p", { className: "muted", text: words.empty }));
      return card;
    }

    for (const item of this._items) {
      const row = this._node("div", { className: "item" });
      const head = this._node("div", { className: "between" });
      const left = this._node("div");
      left.append(this._node("div", { text: item.name }));
      left.append(this._node("code", { text: item.action }));
      head.append(left);

      const holder = this._node("div");
      const buttons = this._node("div", { className: "row" });
      if (ON_APPLE_MOBILE) {
        // Same detour as the certificate: a file fetched inside the
        // app's web view arrives with a parameter the link was not
        // signed for, and is refused.
        buttons.append(this._opener(item.id, holder));
      } else {
        buttons.append(this._node("button", {
          text: words.install,
          onClick: () => this._showLink(holder, item.id),
        }));
      }
      buttons.append(this._node("button", {
        className: "quiet",
        text: words.edit,
        onClick: () => this._edit(item),
      }));
      buttons.append(this._node("button", {
        className: "danger",
        text: words.remove,
        onClick: () => this._remove(item),
      }));
      head.append(buttons);
      row.append(head);

      if (item.questions?.length) {
        row.append(this._node("div", {
          className: "muted",
          text: item.questions.map((q) => q.prompt).join(" · "),
        }));
      }
      row.append(holder);
      card.append(row);
    }
    return card;
  }

  // --- rendering --------------------------------------------------------

  _render() {
    const words = this._words;
    const root = this.shadowRoot;
    root.replaceChildren();

    const style = document.createElement("style");
    style.textContent = STYLE;
    root.append(style);
    root.append(this._node("h1", { text: words.title }));

    if (this._error) {
      root.append(this._node("div", {
        className: "card",
        children: [this._node("p", { className: "error", text: this._error })],
      }));
    }

    if (!this._loaded) return;

    if (this._status && !this._status.signer) {
      root.append(this._node("div", {
        className: "card locked",
        children: [this._node("p", {
          className: "error", text: words.signer_missing,
        })],
      }));
    }

    if (!this._status?.certificate_installed) {
      root.append(this._certificateCard());
      // Which phone is waiting for what — the one thing still worth
      // showing. Locked means locked for the rest: the list is not
      // drawn, so nothing invites a click that could only fail.
      root.append(this._devicesCard());
      return;
    }

    const banner = this._node("div", { className: "card ok" });
    const line = this._node("div", { className: "between" });
    line.append(this._node("span", { text: words.certificate_ok }));
    line.append(this._node("button", {
      className: "quiet",
      text: words.forget_certificate,
      onClick: () => this._setCertificate(false),
    }));
    banner.append(line);
    root.append(banner);

    // Another phone trusts the root, so the panel is open — but a
    // shortcut installed on *this* one would still be refused, and
    // being told beforehand beats finding out at the import screen.
    if (this._deviceId && !isTrusted(this._device())) {
      root.append(this._certificateCard({ here: true }));
    }

    root.append(this._devicesCard());

    if (this._draft) {
      root.append(this._editor());
    } else {
      root.append(this._node("div", {
        className: "card",
        children: [this._node("button", {
          text: words.new_shortcut,
          onClick: () => {
            this._draft = this._blankDraft();
            this._render();
          },
        })],
      }));
    }

    root.append(this._list());
  }
}

customElements.define("ios-shortcuts-panel", IosShortcutsPanel);
