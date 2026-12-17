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
//
// One door, and only one. Offering a second route as well is how the
// phone ends up asking which browser to use, two or three times over,
// for what is a single tap's worth of work.
const NEW_WINDOW = "_blank";

// What the certificate's own link is cached under, where the others
// use the shortcut's identifier.
const CERTIFICATE = "certificate";

// How long a fetched link is treated as still good. They last fifteen
// minutes; ten leaves room for the trip through Safari.
const LINK_FRESH_MS = 10 * 60 * 1000;

// Where this browser keeps which phone was chosen in the picker, so
// that the choice survives a reload.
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

function isTrusted(phone) {
  return Boolean(phone && phone.trusted);
}

const STYLE = `
  :host { display: block; padding: 16px; max-width: 980px; margin: 0 auto;
          color: var(--primary-text-color);
          font-family: var(--paper-font-body1_-_font-family, sans-serif); }
  h1 { font-size: 1.5rem; margin: 0; }
  h2 { font-size: 1.1rem; margin: 0 0 8px; }
  .header { margin: 8px 0 20px; flex-wrap: wrap; }
  /* Wide enough to read a phone's name, never wide enough to push
     the title off a narrow screen. */
  .picker select { width: auto; max-width: 55vw; padding: 6px 8px;
                   font-size: .9rem; }
  ol { margin: 10px 0; padding-left: 22px; line-height: 1.5; }
  ol li { margin: 6px 0; }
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
    // Which phone the picker is on.
    this._phoneId = null;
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
    this._choosePhone();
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

  /** Which phone was chosen here last time, "" if none, and null if
   *  this browser cannot remember anything — private browsing refuses
   *  storage, and the picker then simply starts from its default on
   *  every visit. */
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
      // Refused. The choice holds for this visit and no longer.
    }
  }

  _phones() {
    return this._status?.devices || [];
  }

  _phone() {
    return this._phones().find((one) => one.id === this._phoneId) || null;
  }

  /** Settle on a phone to work with.
   *
   *  The one chosen here before, if it is still registered. Failing
   *  that the first ready one, which the server already sorted to the
   *  front — with a single phone in the house, which is the ordinary
   *  case, nobody is ever asked to choose anything. */
  _choosePhone() {
    const phones = this._phones();
    if (!phones.length) {
      this._phoneId = null;
      return;
    }
    const remembered = this._remembered();
    const known = phones.some((one) => one.id === remembered);
    this._phoneId = known ? remembered : phones[0].id;
  }

  _pickPhone(ident) {
    this._phoneId = ident;
    this._remember(ident);
    // A different phone is a different answer to every question on
    // this page, including whether it needs asking at all.
    this._checkResult = "";
    this._checkedAt = 0;
    this._render();
    this._autoCheck();
  }

  /** The picker itself: small, in the corner, and reduced to a line
   *  of text when there is only one phone to pick. */
  _phonePicker() {
    const words = this._words;
    const phones = this._phones();
    const holder = this._node("div", { className: "picker" });
    const mark = (phone) => `${isTrusted(phone) ? "✓" : "•"} ${phone.name}`;

    if (phones.length < 2) {
      holder.append(this._node("span", {
        className: "muted", text: mark(phones[0]),
      }));
      return holder;
    }

    const select = this._node("select");
    select.title = words.phone;
    select.setAttribute("aria-label", words.phone);
    for (const phone of phones) {
      const option = this._node("option", { text: mark(phone) });
      option.value = phone.id;
      if (phone.id === this._phoneId) option.selected = true;
      select.append(option);
    }
    select.addEventListener("change", () => this._pickPhone(select.value));
    holder.append(select);
    return holder;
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
    const phone = this._phone();
    // Only from a phone. The handshake says what *this* device
    // trusts, so running it on a desktop would prove nothing about
    // the iPhone named in the picker.
    if (!check || !phone || !ON_APPLE_MOBILE) return;
    if (isTrusted(phone) && !force) return;
    if (!force && Date.now() - this._checkedAt < CHECK_AGAIN_MS) return;

    this._checkedAt = Date.now();
    this._checking = true;
    this._render();

    const trusted = await this._knock(check);
    this._checking = false;
    this._checkResult = trusted ? "trusted" : "silent";

    if (trusted && !isTrusted(phone)) {
      // _refresh draws the panel again, with the lock gone.
      await this._try(() => this._setTrusted(phone.id, true, CHECKED));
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

  async _setTrusted(ident, trusted, how) {
    await this._hass.callApi(
      "PUT", `ios_shortcuts/devices/${encodeURIComponent(ident)}`,
      { trusted, how });
    await this._refresh();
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

  /** Where a phone stands, in one line. */
  _phoneState(phone) {
    const words = this._words;
    const marks = [];
    if (isTrusted(phone)) {
      marks.push(words.device_trusted);
      marks.push(phone.how === CHECKED ? words.by_check : words.by_hand);
      if (phone.trusted_at) marks.push(this._when(phone.trusted_at));
    } else {
      marks.push(words.device_waiting);
      if (phone.profile_at) {
        marks.push(`${words.profile_sent} ${this._when(phone.profile_at)}`);
      }
    }
    return marks.join(" · ");
  }

  /** Nothing here works without the Home Assistant app: it is what
   *  tells this integration which phone is which, under the name its
   *  owner gave it. Said plainly, rather than left to be found out. */
  _needAppCard() {
    const words = this._words;
    const card = this._node("div", { className: "card locked" });
    card.append(this._node("h2", { text: words.need_app_title }));
    card.append(this._node("p", { text: words.need_app_body }));
    return card;
  }

  // --- the certificate gate --------------------------------------------

  _certificateCard({ here = false } = {}) {
    const words = this._words;
    const phone = this._phone();
    const card = this._node("div", { className: "card locked" });
    card.append(this._node("h2", {
      text: here && phone
        ? `${phone.name} — ${words.not_trusted_here}`
        : words.locked_title,
    }));
    card.append(this._node("p", { text: words.locked_body }));
    if (!ON_APPLE_MOBILE) {
      // Said before the steps, not after: they are steps for a phone,
      // and reading them on a computer is otherwise confusing.
      card.append(this._node("p", { text: words.iphone_only }));
    }

    // The three taps, written out here rather than on a page the
    // phone has to go and find. Two of them are Apple's and happen in
    // Settings, where nothing of ours can put a label.
    const steps = this._node("ol");
    for (const line of [
      words.profile_step_1, words.profile_step_2, words.profile_step_3,
    ]) {
      steps.append(this._node("li", { text: line }));
    }
    card.append(steps);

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
      row.append(this._opener(CERTIFICATE, holder));
    } else {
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

    if (ON_APPLE_MOBILE) {
      card.append(this._node("p", {
        className: "muted", text: words.pick_safari,
      }));
    }
    card.append(this._node("p", {
      className: "muted",
      // What the check last had to say, and otherwise the promise
      // that it will have something to say without being asked.
      text: this._checking ? words.checking
        : this._checkResult === "silent" ? words.check_silent
          : words.will_notice,
    }));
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
    holder.append(this._node("div", { className: "row", children: [copy] }));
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
      ? await this._signedLink(null, this._phoneId)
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
   *  add the parameter that breaks the signature.
   *
   *  One route and no other. Adding a second — a window.open as well,
   *  or a spare link in another scheme — is how a single tap turns
   *  into iOS asking which browser to use, two or three times over. */
  _dress(anchor, url) {
    anchor.href = url;
    if (IN_COMPANION_APP) {
      anchor.target = NEW_WINDOW;
      anchor.rel = "noopener";
    }
  }

  /** A link that installs something on this phone: dressed as soon as
   *  its address arrives, and still working if it is tapped first. */
  _opener(key, holder) {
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
      // Already dressed: let the browser follow it, and do nothing
      // else at all.
      if (anchor.href) return;
      event.preventDefault();
      this._fetchLink(key).then(
        (url) => {
          this._dress(anchor, url);
          // The tap is spent by now, so the address cannot be handed
          // to the system without being treated as a pop-up. Showing
          // it asks for one more tap and opens exactly one thing.
          this._renderLink(holder, url);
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

  /** The user's word, recorded against the phone in the picker — and
   *  against the house when there is no phone at all, so that an
   *  installation older than any of this is not left stuck. */
  _confirmHere() {
    return this._try(async () => {
      if (this._phoneId) {
        await this._setTrusted(this._phoneId, true, CONFIRMED);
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

  /** The green line: which phone is ready, how that was established,
   *  and the way to take it back.
   *
   *  Taking it back is a quiet button and not a red one. It undoes a
   *  statement; it destroys nothing, and dressing it as a danger only
   *  makes people afraid to correct a mistake. */
  _banner(phone) {
    const words = this._words;
    const card = this._node("div", { className: "card ok" });
    const line = this._node("div", { className: "between" });

    const left = this._node("div");
    left.append(this._node("div", {
      text: phone ? phone.name : words.certificate_ok,
    }));
    if (phone) {
      left.append(this._node("div", {
        className: "muted", text: this._phoneState(phone),
      }));
    }
    line.append(left);

    const buttons = this._node("div", { className: "row" });
    if (phone && this._status?.check && ON_APPLE_MOBILE) {
      buttons.append(this._node("button", {
        className: "quiet",
        text: words.check_again,
        onClick: () => this._autoCheck(true),
      }));
    }
    buttons.append(this._node("button", {
      className: "quiet",
      text: phone ? words.untrust : words.forget_certificate,
      onClick: () => (phone
        ? this._try(() => this._setTrusted(phone.id, false, CONFIRMED))
        : this._setCertificate(false)),
    }));
    line.append(buttons);

    card.append(line);
    if (this._checking) {
      card.append(this._node("p", {
        className: "muted", text: words.checking,
      }));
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

    // Title on the left, the phone being worked on in the corner. It
    // decides which phone every button on this page is talking about,
    // so it belongs where it can be seen without scrolling.
    const header = this._node("div", { className: "between header" });
    header.append(this._node("h1", { text: words.title }));
    if (this._loaded && this._phones().length) {
      header.append(this._phonePicker());
    }
    root.append(header);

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

    const phone = this._phone();
    // No app, no phone to speak of — and nothing here can be made to
    // work until that is put right.
    if (!phone) {
      root.append(this._needAppCard());
      if (!this._status?.certificate_installed) return;
    } else if (ON_APPLE_MOBILE && !IN_COMPANION_APP) {
      // A browser on the phone can install the profile, but it cannot
      // say which phone it is. Worth knowing before trusting what the
      // picker claims.
      root.append(this._needAppCard());
    }

    if (!this._status?.certificate_installed) {
      root.append(this._certificateCard());
      // Locked means locked: the list is not drawn, so nothing
      // invites a click that could only fail.
      return;
    }

    if (phone && !isTrusted(phone)) {
      // Another phone trusts the root, so the panel is open — but a
      // shortcut installed on this one would still be refused, and
      // being told beforehand beats finding out at the import screen.
      root.append(this._certificateCard({ here: true }));
    } else {
      root.append(this._banner(phone));
    }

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
