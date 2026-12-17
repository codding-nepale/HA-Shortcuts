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

// x-safari-https: is how a page leaves someone else's web view for
// Safari itself. Anything that is not an ordinary web address is left
// alone rather than mangled.
function throughSafari(url) {
  return url
    .replace(/^https:\/\//i, "x-safari-https://")
    .replace(/^http:\/\//i, "x-safari-http://");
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
  }

  set hass(hass) {
    const first = this._hass === null;
    this._hass = hass;
    this._words = translate(hass.language);
    if (first) this._refresh();
  }

  async _refresh() {
    try {
      this._status = await this._hass.callApi("GET", "ios_shortcuts/status");
      const list = await this._hass.callApi(
        "GET", "ios_shortcuts/definitions");
      this._items = list.shortcuts || [];
      this._error = "";
    } catch (error) {
      this._error = this._message(error);
    }
    this._loaded = true;
    this._render();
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
    wrapper.append(this._node("label", { text: labelText }));
    const input = this._node(multiline ? "textarea" : "input");
    input.value = value ?? "";
    input.addEventListener("input", () => onInput(input.value));
    wrapper.append(input);
    if (hint) {
      wrapper.append(this._node("div", { className: "muted", text: hint }));
    }
    return wrapper;
  }

  // --- the certificate gate --------------------------------------------

  _certificateCard() {
    const words = this._words;
    const card = this._node("div", { className: "card locked" });
    card.append(this._node("h2", { text: words.locked_title }));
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

    // Confirming is the only way to know: iOS tells nobody what it
    // trusts, so the user's word is the measurement.
    row.append(this._node("button", {
      className: "quiet",
      text: words.confirm_installed,
      onClick: () => this._setCertificate(true),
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

  async _signedLink(shortcutId) {
    const [service, data] = shortcutId
      ? ["link", { shortcut: shortcutId }]
      : ["certificate_link", {}];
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
    const url = await this._signedLink(key === CERTIFICATE ? null : key);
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
    return { name: "", action: "", payload: "{}", questions: [] };
  }

  _editor() {
    const words = this._words;
    const draft = this._draft;
    const card = this._node("div", { className: "card" });
    card.append(this._node("h2", { text: words.new_shortcut }));

    card.append(this._field(
      words.name, draft.name, (v) => { draft.name = v; }));
    card.append(this._field(
      words.action, draft.action, (v) => { draft.action = v; },
      { hint: words.hint_action }));
    card.append(this._field(
      words.payload, draft.payload, (v) => { draft.payload = v; },
      { multiline: true, hint: words.hint_payload }));

    card.append(this._node("label", { text: words.questions }));
    draft.questions.forEach((question, index) => {
      const box = this._node("div", { className: "question" });
      const grid = this._node("div", { className: "grid3" });

      grid.append(this._field(
        words.question_name, question.name, (v) => { question.name = v; }));
      grid.append(this._field(
        words.question_prompt, question.prompt,
        (v) => { question.prompt = v; }));

      const typeWrapper = this._node("div");
      typeWrapper.append(this._node("label", { text: words.type_text }));
      const select = this._node("select");
      for (const [value, label] of [["Number", words.type_number],
                                    ["Text", words.type_text]]) {
        const option = this._node("option", { text: label });
        option.value = value;
        if (question.type === value) option.selected = true;
        select.append(option);
      }
      select.addEventListener(
        "change", () => { question.type = select.value; });
      typeWrapper.append(select);
      grid.append(typeWrapper);

      box.append(grid);
      box.append(this._node("button", {
        className: "danger",
        text: words.remove,
        onClick: () => {
          draft.questions.splice(index, 1);
          this._render();
        },
      }));
      card.append(box);
    });

    const row = this._node("div", { className: "row" });
    row.append(this._node("button", {
      className: "quiet",
      text: words.add_question,
      onClick: () => {
        draft.questions.push({ name: "", prompt: "", type: "Number" });
        this._render();
      },
    }));
    row.append(this._node("button", {
      text: words.create,
      onClick: () => this._create(),
    }));
    row.append(this._node("button", {
      className: "quiet",
      text: words.cancel,
      onClick: () => { this._draft = null; this._render(); },
    }));
    card.append(row);
    return card;
  }

  async _create() {
    try {
      await this._hass.callApi(
        "POST", "ios_shortcuts/definitions", this._draft);
      this._draft = null;
      this._error = "";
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
      // Locked means locked: the list is not shown, so nothing invites
      // a click that could only fail.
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
