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

// The wording lives in its own file, and that file is fetched with the
// same version this one was. Home Assistant serves both with a year of
// Cache-Control, so a table fetched without the version is the table
// from whenever this browser first saw the panel: every key added
// since reads as undefined, and the interface draws itself with blank
// labels and no explanation. The version in our own address is the one
// thing guaranteed to move with a release.
const VERSION = new URL(import.meta.url).searchParams.get("v") || "";
const WORDING_URL =
  `./translations.js${VERSION ? `?v=${encodeURIComponent(VERSION)}` : ""}`;
const NAMES_URL =
  `./actions.js${VERSION ? `?v=${encodeURIComponent(VERSION)}` : ""}`;

// Fetched as an errand, and deliberately not waited for here.
//
// Home Assistant loads this file as <script type="module"> and builds
// the panel the moment that script reports itself loaded. A module
// that waits at its top level reports itself loaded *first* and
// finishes afterwards — measured at seven milliseconds against the
// rest. So the panel element gets created from a tag name nothing has
// defined yet, and `hass` is assigned to it as an ordinary property.
// The class arrives a moment later and the element is upgraded, but
// that plain property now sits in front of the setter that draws
// everything, and shadows it for the life of the page: no refresh, no
// render, an empty shadow root on the panel's own dark background.
//
// A black screen, in other words, and no error anywhere to say why.
// Hence: define the element straight away, read the wording after.
let table = null;
const WORDING = import(WORDING_URL).then(
  (module) => { table = module.translate; },
  // Left for the panel to say out loud rather than thrown into the
  // console: every label falls back to its own key below, which is
  // ugly, readable, and reportable.
  () => {},
);

// What the Shortcuts app calls its own actions: three hundred-odd
// names, in a file of their own so that this one stays readable.
// Fetched the same way and just as softly — without it an action
// shows the name worked out from its identifier, which is a little
// worse and not worth a blank page.
let catalogue = {};
import(NAMES_URL).then(
  (module) => { catalogue = module.ACTION_NAMES || {}; },
  () => {},
);

// And which settings each of the phone's own actions takes. The same
// file the server reads, so that a setting offered here is a setting
// that end will agree to write: anything else it refuses, which would
// be a save that fails for no visible reason.
const NATIVES_URL =
  `./natives.json${VERSION ? `?v=${encodeURIComponent(VERSION)}` : ""}`;
let phoneActions = {};
const NATIVES = fetch(NATIVES_URL)
  .then((answer) => (answer.ok ? answer.json() : null))
  .then((read) => {
    if (read && read.actions && typeof read.actions === "object") {
      phoneActions = read.actions;
    }
  }, () => {});

// Which part of a block each kind written here is: nought opens one,
// one divides it, two closes it — Apple's own numbering, and the same
// numbering a carried action states inside itself.
const BLOCK_PART = { if: 0, repeat: 0, otherwise: 1, endif: 2, endrepeat: 2 };

// And everything that goes in when one is added. An If without its
// End If is not half an If; it is a file the Shortcuts app reads to
// the bottom looking for the rest, so the parts are never offered
// one at a time.
const BLOCK_WHOLE = {
  if: ["if", "otherwise", "endif"],
  repeat: ["repeat", "endrepeat"],
};

// The comparisons that compare nothing: having a value at all, or
// none. Offering a box to type the value into would be a box with
// nothing to do.
const BARE_CONDITIONS = new Set([100, 101]);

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

// And the shortcut that asks the phone what it is carrying. Filed
// under a name of its own because it is built on demand rather than
// stored, so there is no identifier to file it under.
const INVENTORY = "inventory";

// And the one that brings a shortcut back off the phone, for the
// same reason.

// The two of them, wherever the difference does not matter: both are
// built on demand, and both are about one phone.
const PER_PHONE = new Set([INVENTORY]);

// The one that catches a phone up: it is not a stored recipe and
// not tied to a phone, so it travels under a name of its own.
const REPLACE = "replace";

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

// After the notification goes out, somebody has to pick the phone up
// and tap it. These two put a minute on that wait before the panel
// gives up watching -- the report lands whenever it lands, and shows
// on the next visit regardless.
const NUDGE_WAIT_MS = 5000;
const NUDGE_TRIES = 12;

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

// The wording, with a key the table does not carry made visible.
//
// Such a key used to render as nothing whatsoever: labels, titles and
// hints all blank, an interface nobody can read and nobody can report
// either, since there is nothing on screen to quote. Showing the key
// is ugly on purpose — it says where to look. The same goes for the
// table not having arrived at all: every label reads as its own key,
// which says "the wording did not load" far better than silence.
function wording(language) {
  return new Proxy(table ? table(language) : {}, {
    get: (words, key) => (typeof key !== "string" || key in words
      ? words[key]
      : `[${key}]`),
  });
}

// A question's name is not free-form: the payload refers to it
// between braces and the server checks the spelling, so whatever the
// field is called has to be filed down to an identifier first.
function safeName(text) {
  const cleaned = String(text).replace(/[^A-Za-z0-9_]/g, "_");
  return /^[A-Za-z_]/.test(cleaned) ? cleaned : `f_${cleaned}`;
}

// Two steps can both want a "position", and the payloads refer to
// their answers by name — so the second one has to be called
// something else. It is then asked for separately, which is the
// honest reading: two settings, two answers.
function freeName(base, taken) {
  let name = base;
  let number = 2;
  while (taken.has(name)) name = `${base}_${number++}`;
  taken.add(name);
  return name;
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
  /* The one-time setting that keeps the certificate inside the app:
     set apart from the steps around it, since it is done once and
     never again. */
  .aside { border-radius: 8px; padding: 2px 14px 10px;
           margin: 12px 0;
           background: var(--secondary-background-color, rgba(0,0,0,.04)); }
  .aside .path { font-weight: 600; overflow-wrap: anywhere; }
  /* What the phone reported. Long enough to be worth scrolling past
     on its own rather than pushing the rest of the page down. */
  ul.names { margin: 8px 0; padding-left: 22px; line-height: 1.6;
             max-height: 40vh; overflow-y: auto; }
  ul.names li { overflow-wrap: anywhere; }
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
             align-items: center; gap: 12px; flex-wrap: wrap; }
  label { display: block; margin: 12px 0 4px; font-size: .85rem;
          color: var(--secondary-text-color); }
  /* A checkbox and its words on one line, which the rule above and
     the one below would otherwise pull apart and stretch. */
  label.toggle { display: flex; align-items: center; gap: 8px;
          margin: 12px 0 0; cursor: pointer; }
  label.toggle input { width: auto; padding: 0; margin: 0; }
  /* The instructions for making the phone report by itself: folded
     away, because they are read once and then never again. */
  details.advice { margin-top: 12px; }
  details.advice summary { cursor: pointer; font-size: .9rem;
          color: var(--secondary-text-color); }
  details.advice p { margin: 8px 0 0; white-space: pre-wrap; }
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

  /* Each action is a card of its own inside the step that holds the
     list, so that what belongs to which is never in doubt. */
  .action { border: 1px solid var(--divider-color, #e0e0e0);
            border-radius: 14px; padding: 12px 14px; margin-bottom: 10px;
            background: var(--card-background-color, #fff);
            border-left: 4px solid var(--kind-colour, var(--primary-color));
            box-shadow: 0 1px 2px rgba(0, 0, 0, .06); }
  .action-title { font-weight: 600; overflow-wrap: anywhere;
            display: flex; align-items: center; gap: 8px; }
  .action .row button { padding: 6px 10px; }
  /* The sort of thing a block is, at a glance — the way the
     Shortcuts app colours its own. */
  .pill { display: inline-flex; align-items: center; justify-content: center;
          min-width: 26px; height: 26px; padding: 0 7px; border-radius: 8px;
          font-size: .78rem; font-weight: 700; color: #fff;
          background: var(--kind-colour, var(--primary-color)); }
  .block-call   { --kind-colour: #03a9f4; }
  .block-speak  { --kind-colour: #7e57c2; }
  .block-text   { --kind-colour: #43a047; }
  .block-wait   { --kind-colour: #fb8c00; }
  .block-notify { --kind-colour: #e53935; }
  .block-keep   { --kind-colour: #78909c; }
  /* The phone's own: its blocks in one colour, since If and End If
     are one thing split in two, and everything it does by itself in
     another. */
  .block-native { --kind-colour: #00897b; }
  .block-if, .block-otherwise, .block-endif,
  .block-repeat, .block-endrepeat { --kind-colour: #8d6e63; }
  .block-comment { --kind-colour: #9e9e9e; }
  .block-stop   { --kind-colour: #c62828; }
  /* What a part that only closes a block says where its buttons
     would be: it has none, and the reason is worth reading. */
  .action .row .muted { font-size: .8rem; align-self: center; }
  /* A setting of a carried action, laid out as a row so a long
     list of them stays readable. */
  .setting-row { display: grid; grid-template-columns: 1fr; gap: 4px;
          padding: 8px 0; border-top: 1px solid var(--divider-color, #eee); }
  .setting-row > label { font-size: .82rem; margin: 0;
          color: var(--secondary-text-color); }
  .fixed-value { font-size: .9rem; overflow-wrap: anywhere;
          color: var(--primary-text-color); opacity: .75; }
  /* An action inside a block. The line down its left says which
     block it is inside, which an indent alone does not. */
  .action.inside { position: relative; }
  .action.inside::before { content: ""; position: absolute;
          inset-block: -6px; inset-inline-start: -10px; width: 2px;
          border-radius: 2px;
          background: var(--divider-color, #e0e0e0); }

  /* Adding one. A row of chips, each the colour of the thing it
     adds, rather than five buttons that all look the same. */
  .adding { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 4px; }
  .chip { width: auto; margin: 0; padding: 7px 12px; border-radius: 999px;
          font-size: .85rem; font-weight: 600; border: 1px solid
          var(--kind-colour, var(--primary-color, #03a9f4));
          background: transparent;
          color: var(--kind-colour, var(--primary-color, #03a9f4)); }
  .chip:hover { background: var(--kind-colour, var(--primary-color));
          color: var(--text-primary-color, #fff); }

  .inline { display: flex; gap: 8px; align-items: flex-end; }
  .inline > div { flex: 1; }
  .inline > button { flex: 0 0 auto; }
`;

/* Apple writes a voice as an identifier, not a name:
   "com.apple.voice.compact.fr-FR.Thomas", or
   "com.apple.ttsbundle.gryphon-neural_marie_fr-FR_premium". Nobody
   should have to read one. These pull out the three things that
   matter — who, which language, and how good — so the list reads
   like the one in Settings. */
const QUALITY = ["premium", "enhanced", "neural", "compact", "default"];
const ENGINE = ["siri", "gryphon", "voice", "ttsbundle", "speech",
  "synthesis", "eloquence", "custom"];

function voiceParts(identifier) {
  const bare = String(identifier || "")
    .replace(/^com\.apple\./, "");
  const pieces = bare.split(/[._-]/).filter(Boolean);
  let locale = "";
  let quality = "";
  const name = [];
  for (const piece of pieces) {
    if (/^[a-z]{2}$/i.test(piece) && !locale) continue;
    if (/^[a-z]{2}-[A-Z]{2}$/.test(piece)) { locale = piece; continue; }
    if (QUALITY.includes(piece.toLowerCase())) {
      quality = piece.toLowerCase();
      continue;
    }
    // Names of the engine, not of the voice: "Siri Voice 4" and
    // "gryphon-neural_marie" are both just Marie to the person who
    // picked her.
    if (ENGINE.includes(piece.toLowerCase())) continue;
    name.push(piece);
  }
  // "fr-FR" also turns up split in two by the separators above.
  if (!locale) {
    const found = bare.match(/([a-z]{2})[._-]([A-Z]{2})/);
    if (found) locale = `${found[1]}-${found[2]}`;
  }
  const said = name
    .filter((one) => !/^[a-z]{2}$/i.test(one) || name.length === 1)
    .map((one) => one.charAt(0).toUpperCase() + one.slice(1))
    .join(" ");
  return { name: said || bare, locale, quality };
}

function voiceLabel(identifier, language = "") {
  const { name, locale, quality } = voiceParts(identifier);
  const where = locale && !language.startsWith(locale) ? ` · ${locale}` : "";
  // "compact" is the one every phone has; saying so on every line
  // would be noise. The better ones are worth naming.
  const plain = quality === "default" || quality === "compact";
  const how = quality && !plain ? ` · ${quality}` : "";
  return `${name}${where}${how}`;
}

/* The voices every iPhone is born with, by language.
 *
 * A shortcut can be written from a Mac or from this panel on any
 * computer, and the voice has to be named in a way the *phone* will
 * recognise — so a list read off whatever browser happens to be open
 * is not enough. These are the built-in ones, which are there on a
 * phone that has had nothing added to it. Anything else the browser
 * knows about is added to them when this is opened on an Apple
 * device, and a voice already named by a shortcut is always kept. */
const APPLE_VOICES = {
  "ar-SA": ["Maged"],
  "bg-BG": ["Daria"],
  "ca-ES": ["Montse"],
  "cs-CZ": ["Zuzana"],
  "da-DK": ["Sara"],
  "de-DE": ["Anna", "Markus", "Petra"],
  "el-GR": ["Melina"],
  "en-AU": ["Karen"],
  "en-GB": ["Daniel", "Kate", "Serena"],
  "en-IE": ["Moira"],
  "en-IN": ["Rishi"],
  "en-US": ["Samantha", "Alex", "Fred", "Nicky", "Aaron"],
  "en-ZA": ["Tessa"],
  "es-ES": ["Monica", "Jorge"],
  "es-MX": ["Paulina", "Juan"],
  "fi-FI": ["Satu"],
  "fr-CA": ["Amelie", "Nicolas"],
  "fr-FR": ["Thomas", "Marie", "Audrey", "Aurelie"],
  "he-IL": ["Carmit"],
  "hi-IN": ["Lekha"],
  "hr-HR": ["Lana"],
  "hu-HU": ["Mariska"],
  "id-ID": ["Damayanti"],
  "it-IT": ["Alice", "Luca"],
  "ja-JP": ["Kyoko", "Otoya"],
  "ko-KR": ["Yuna"],
  "ms-MY": ["Amira"],
  "nb-NO": ["Nora"],
  "nl-BE": ["Ellen"],
  "nl-NL": ["Xander", "Claire"],
  "pl-PL": ["Zosia"],
  "pt-BR": ["Luciana", "Felipe"],
  "pt-PT": ["Joana"],
  "ro-RO": ["Ioana"],
  "ru-RU": ["Milena", "Yuri"],
  "sk-SK": ["Laura"],
  "sv-SE": ["Alva"],
  "th-TH": ["Kanya"],
  "tr-TR": ["Yelda"],
  "uk-UA": ["Lesya"],
  "vi-VN": ["Linh"],
  "zh-CN": ["Tingting"],
  "zh-HK": ["Sinji"],
  "zh-TW": ["Meijia"],
};

const HA_APP = "io.robbie.HomeAssistant.";

/* The three parts of a block, by the action that makes it. A block is
 * an opening, sometimes a middle, and a close — and the Shortcuts app
 * names each part rather than repeating the action's name three
 * times over. */
const FLOW_PARTS = {
  "conditional": ["If", "Otherwise", "End If"],
  "repeat.count": ["Repeat", "", "End Repeat"],
  "repeat.each": ["Repeat with Each", "", "End Repeat"],
  "choosefrommenu": ["Choose from Menu", "Option", "End Menu"],
};


/** What to call an action at the top of its card. */
function actionName(label) {
  const raw = String(label || "").trim();
  if (!raw) return "";
  if (raw.startsWith(HA_APP)) {
    // "io.robbie.HomeAssistant.SwitchIntent" is the app's action for
    // a switch. The app's own name goes in front, because that is
    // where the action came from.
    const bare = raw.slice(HA_APP.length).replace(/Intent$/, "")
      .replace(/(?<=[a-z0-9])(?=[A-Z])/g, " ");
    return `Home Assistant · ${bare}`;
  }
  const bare = raw.replace(/^is\.workflow\.actions\./, "");
  // `hasOwnProperty`, not a plain lookup: the identifier comes off a
  // phone, and an action calling itself "constructor" would otherwise
  // be named after a function.
  const named = own(catalogue, bare);
  if (typeof named === "string") return named;
  // Not in the catalogue — a newer action, or one belonging to an app
  // this end has never met. Made readable rather than left as
  // machinery, which is all the catalogue does anyway.
  return bare
    .split(".")
    .map((piece) => piece.replace(/(?<=[a-z0-9])(?=[A-Z])/g, " "))
    .map((piece) => piece.charAt(0).toUpperCase() + piece.slice(1))
    .join(" · ");
}

/** What to call one part of a block: If, Otherwise, End If. */
function flowName(label, mode) {
  const bare = String(label || "").replace(/^is\.workflow\.actions\./, "");
  const named = actionName(label);
  const parts = own(FLOW_PARTS, bare)
    || [named, `${named} · otherwise`, `End ${named}`];
  return parts[mode] || named;
}

/* Which settings of an action hold a language or a voice, whoever
 * wrote that action. Apple's own are `WFSpeakTextLanguage` and
 * `WFSpeakTextVoice`; an app adding its own tends to call them the
 * same thing, and anything ending that way is treated as one. */
/** A table's own entry for a key, and nothing a prototype offers. */
function own(table, key) {
  return Object.prototype.hasOwnProperty.call(table, key)
    ? table[key] : undefined;
}

/** A name for a new block, shared by its parts and by nothing else.
 *
 *  It only has to be unique inside one file, so this is not a UUID
 *  for its own sake — and `crypto.randomUUID` is missing over plain
 *  HTTP, which is how a Home Assistant on a home network is reached
 *  more often than not. */
function newGroup() {
  const maker = globalThis.crypto;
  if (maker?.randomUUID) return maker.randomUUID();
  const bits = maker?.getRandomValues
    ? Array.from(maker.getRandomValues(new Uint8Array(16)))
    : Array.from({ length: 16 }, () => Math.floor(Math.random() * 256));
  return bits.map((one) => one.toString(16).padStart(2, "0")).join("");
}

function saysLanguage(key) {
  return /language$/i.test(String(key || ""));
}

function saysVoice(key) {
  return /voice$/i.test(String(key || ""));
}

/* How an If compares. Apple writes the comparison as a number, and
 * four of these are vouched for by shortcuts on phones here: 4 for
 * is, 2 for greater than, 99 for contains — which this integration
 * has been writing into its own reporting shortcut since the start —
 * and the rest from the published tables. An unknown number keeps
 * its number: a comparison picked wrongly is a shortcut that does
 * the opposite of what it says. */
const COMPARISONS = [
  [4, "Is"],
  [5, "Is not"],
  [99, "Contains"],
  [999, "Does not contain"],
  [8, "Begins with"],
  [9, "Ends with"],
  [2, "Is greater than"],
  [3, "Is greater than or equal to"],
  [0, "Is less than"],
  [1, "Is less than or equal to"],
  [1003, "Is between"],
  [100, "Has any value"],
  [101, "Has no value"],
];

function saysComparison(key) {
  return String(key || "") === "WFCondition";
}

/** The identifier Apple writes for one of the built-in voices. */
function appleVoiceId(locale, name) {
  return `com.apple.voice.compact.${locale}.${name}`;
}

/** The language part of a tag: "fr" out of "fr-CA". */
function baseTongue(tag) {
  return String(tag || "").replace("_", "-").split("-")[0].toLowerCase();
}

class IosShortcutsPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._words = wording("en");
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
    // A report has been asked for and not come back yet, and what to
    // say about it meanwhile.
    this._nudging = false;
    this._nudged = "";
    // "", "trusted" or "silent" — what the last knock came back with.
    this._checkResult = "";
    // What the last attempt to play a voice had to settle for, if it
    // could not use the one that was asked for.
    this._voiceNote = "";
    this._onVoices = null;
  }

  connectedCallback() {
    const speech = window.speechSynthesis;
    if (!speech || this._onVoices) return;
    // Chrome and Safari fill the voice list in their own time. Before
    // it arrives getVoices() answers with nothing, and a panel drawn
    // at that moment would offer an empty list; this redraws once the
    // voices turn up.
    this._onVoices = () => { if (this._draft) this._render(); };
    speech.addEventListener("voiceschanged", this._onVoices);
    speech.getVoices();
  }

  disconnectedCallback() {
    const speech = window.speechSynthesis;
    if (!speech) return;
    if (this._onVoices) {
      speech.removeEventListener("voiceschanged", this._onVoices);
      this._onVoices = null;
    }
    // Leaving the page part-way through a sample would otherwise
    // leave the computer talking to itself.
    speech.cancel();
  }

  set hass(hass) {
    const first = this._hass === null;
    this._hass = hass;
    // Only once there is a table to read: before that this would
    // replace the wording with a page of bracketed keys and leave it
    // there, since nothing redraws on a later update.
    if (table) this._words = wording(hass.language);
    if (first) this._refresh();
  }

  async _refresh() {
    this._error = "";
    // The wording is a separate file and may still be in flight. It
    // decides every label on the page, so it is worth the wait — and
    // it resolves either way, so this cannot hang.
    await WORDING;
    // The table of the phone's own actions comes the same way and is
    // waited for alongside it: a picker drawn before it lands is a
    // picker with nothing in it and no second chance to fill.
    await NATIVES;
    this._words = wording(this._hass.language);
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

  /** One setting of an action this end did not write.
   *
   *  What it was is shown; what can be changed is a box, and what
   *  cannot — an entity, a picture, another action's output — is
   *  named and left alone. Only the difference is kept, in `over`,
   *  so an action nobody touched goes back out byte for byte.
   *
   *  `around` is what the rest of the same action holds, which is
   *  how a voice knows which language to offer voices for and what
   *  words to try them on. */
  _settingOf(field, over, around = null) {
    const row = this._node("div", { className: "setting-row" });
    // A yes-or-no carries its own name beside the box; everything
    // else wants it above.
    if (field.type !== "switch") {
      row.append(this._node("label", { text: field.label || field.key }));
    }
    const had = field.value;
    const now = Object.prototype.hasOwnProperty.call(over, field.key)
      ? over[field.key] : had;
    // Back to how it came means no overlay at all, rather than an
    // overlay that happens to say the same thing.
    const lay = (value) => {
      if (value === had) delete over[field.key];
      else over[field.key] = value;
    };

    if (field.type === "switch") {
      const ask = this._node("label", { className: "ask" });
      const tick = this._node("input");
      tick.type = "checkbox";
      tick.checked = now === true;
      tick.addEventListener("change", () => lay(tick.checked));
      ask.append(tick);
      ask.append(this._node("span", { text: field.label || field.key }));
      row.append(ask);
      return row;
    }

    if (field.type === "number" && saysComparison(field.key)) {
      const known = COMPARISONS.some(([value]) => value === now);
      const choices = COMPARISONS.map(([value, shown]) => ({
        value: String(value), label: shown,
      }));
      if (!known) {
        choices.unshift({ value: String(now), label: `${now}` });
      }
      row.append(this._select(
        "", String(now), choices,
        (value) => { lay(Number(value)); this._render(); }));
      return row;
    }

    if (field.type === "number") {
      const input = this._node("input");
      input.type = "number";
      input.step = "any";
      input.value = now ?? "";
      input.addEventListener("input", () => {
        if (input.value === "") { lay(had); return; }
        const read = Number(input.value);
        lay(Number.isFinite(read) ? read : had);
      });
      row.append(input);
      return row;
    }

    if (field.type === "text") {
      const text = String(now ?? "");

      // A language and a voice are a language and a voice whoever
      // wrote the action. Carried through or written here, neither
      // is a string somebody should have to type: `fr-FR` and
      // `com.apple.ttsbundle.…` belong in the file, not on screen.
      if (saysLanguage(field.key)) {
        const empty = had === ""
          ? [{ value: "", label: this._words.speak_same_as_phone }] : [];
        row.append(this._select(
          "", text, empty.concat(this._tongues(text)),
          (value) => { lay(value); this._render(); }));
        return row;
      }

      if (saysVoice(field.key)) {
        const tongue = String(around?.language || "");
        const empty = had === ""
          ? [{ value: "", label: this._words.speak_same_as_phone }] : [];
        const line = this._node("div", { className: "inline" });
        line.append(this._select(
          "", text, empty.concat(this._voicesFor(tongue, text)),
          (value) => { lay(value); this._render(); }));
        if (window.speechSynthesis) {
          line.append(this._node("button", {
            className: "quiet", text: this._words.speak_try,
            onClick: () => this._sayOutLoud({
              text: around?.text, language: tongue, voice: text,
              rate: around?.rate, pitch: around?.pitch,
            }),
          }));
        }
        row.append(line);
        if (this._voiceNote) {
          row.append(this._node("div", {
            className: "muted", text: this._voiceNote,
          }));
        }
        return row;
      }

      const input = this._node(text.length > 60 ? "textarea" : "input");
      input.value = text;
      input.addEventListener("input", () => lay(input.value));
      row.append(input);
      return row;
    }

    row.append(this._node("div", {
      className: "fixed-value", text: String(field.value ?? ""),
    }));
    return row;
  }

  // --- voices ----------------------------------------------------------

  /** The voices this browser knows about, Apple's among them. */
  _browserVoices() {
    const speech = window.speechSynthesis;
    if (!speech) return [];
    try {
      return speech.getVoices() || [];
    } catch (error) {
      return [];
    }
  }

  /** What to call a language tag, in the reader's own language. */
  _tongueName(tag) {
    try {
      const names = new Intl.DisplayNames([this._hass?.language || "en"],
        { type: "language" });
      return names.of(tag.replace("_", "-")) || tag;
    } catch (error) {
      return tag;
    }
  }

  /** Every language a voice can be asked for, the current one kept
   *  even when nothing here has ever heard of it. */
  _tongues(current) {
    const tags = new Set(Object.keys(APPLE_VOICES));
    for (const voice of this._browserVoices()) {
      if (voice.lang) tags.add(voice.lang.replace("_", "-"));
    }
    if (current) tags.add(current);
    return [...tags]
      .map((tag) => ({ value: tag, label: `${this._tongueName(tag)} · ${tag}` }))
      .sort((a, b) => a.label.localeCompare(b.label));
  }

  /** The voices worth offering for a language.
   *
   *  A shortcut runs on a phone, so the list is of voices a phone
   *  has — the built-in ones, and the ones this browser reports when
   *  it is itself an Apple device. A voice the browser knows but
   *  Apple does not write ("Google français") would mean nothing to
   *  the phone and is left out; it is still used to play a sample. */
  _voicesFor(language, current) {
    const found = new Map();
    const add = (identifier) => {
      if (identifier && !found.has(identifier)) {
        found.set(identifier, voiceParts(identifier));
      }
    };
    for (const [locale, names] of Object.entries(APPLE_VOICES)) {
      for (const name of names) add(appleVoiceId(locale, name));
    }
    for (const voice of this._browserVoices()) {
      if (/^com\.apple\./.test(voice.voiceURI || "")) add(voice.voiceURI);
    }
    add(current);

    const wanted = baseTongue(language);
    const exact = String(language || "").toLowerCase();
    let list = [...found.entries()];
    if (wanted) {
      const fits = list.filter(([identifier, parts]) =>
        identifier === current || baseTongue(parts.locale) === wanted);
      // A language nothing here has a voice for still gets the whole
      // list rather than an empty one: better a choice than none.
      if (fits.length) list = fits;
    }
    return list
      .map(([identifier, parts]) => ({
        value: identifier,
        label: voiceLabel(identifier, language),
        near: parts.locale.toLowerCase() === exact ? 0 : 1,
      }))
      .sort((a, b) => a.near - b.near || a.label.localeCompare(b.label));
  }

  /** Play the line, here, so nobody has to send a shortcut to a phone
   *  to find out what it sounds like.
   *
   *  The exact voice is used when this device has it — an iPhone or a
   *  Mac will. Anywhere else the nearest voice in the same language
   *  stands in, and says so, because a sample in the wrong voice is
   *  still worth more than no sample. */
  _sayOutLoud(data) {
    const speech = window.speechSynthesis;
    if (!speech) return;
    speech.cancel();
    const words = this._words;
    const said = String(data.text || "")
      .replace(/\ufffc/g, " ").trim() || words.speak_sample;
    const line = new SpeechSynthesisUtterance(said);
    const language = String(data.language || "");
    if (language) line.lang = language;

    const wanted = String(data.voice || "");
    const named = wanted ? voiceParts(wanted).name.toLowerCase() : "";
    const here = this._browserVoices();
    let picked = wanted && here.find((one) => one.voiceURI === wanted);
    let exact = Boolean(picked);
    if (!picked && named) {
      picked = here.find((one) => (one.name || "").toLowerCase() === named);
      exact = Boolean(picked);
    }
    if (!picked && language) {
      // Only a voice that speaks on this machine. Several browsers
      // offer voices that are really a service somewhere else, and
      // playing a sample should not quietly send somebody's line —
      // which may name their house, their children, their habits —
      // off to be read aloud by a stranger's computer.
      const home = here.filter((one) => one.localService !== false);
      picked = home.find((one) =>
        (one.lang || "").replace("_", "-").toLowerCase()
          === language.toLowerCase())
        || home.find((one) => baseTongue(one.lang) === baseTongue(language));
    }
    if (!picked && !exact && here.length) {
      // Voices there are, but none of them speaks here. Saying
      // nothing and saying why beats handing the line to whatever
      // the browser would have reached for.
      this._voiceNote = words.speak_no_voice;
      this._render();
      return;
    }
    if (picked) {
      line.voice = picked;
      line.lang = picked.lang || line.lang;
    }

    // Both ends have their own idea of the range. Keeping inside the
    // browser's avoids a sample that refuses to play at all.
    const inside = (value, low, high) => Math.min(high, Math.max(low, value));
    const rate = Number(data.rate);
    if (Number.isFinite(rate) && rate > 0) line.rate = inside(rate, 0.1, 10);
    const pitch = Number(data.pitch);
    if (Number.isFinite(pitch) && pitch > 0) line.pitch = inside(pitch, 0, 2);

    this._voiceNote = (wanted && !exact) ? words.speak_stand_in : "";
    speech.speak(line);
    this._render();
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

  /** Ask the phone to report, and watch for the answer.
   *
   *  Nothing here runs anything on the phone. The server puts a
   *  notification on it; tapping that is what runs the shortcut. So
   *  this button sends, says it sent, and then keeps an eye out for
   *  the report for about a minute. */
  async _nudge(phone) {
    const words = this._words;
    if (this._nudging) return;

    this._nudging = true;
    this._nudged = "";
    this._error = "";
    this._render();

    const before = phone.reported_at || "";
    try {
      await this._hass.callApi(
        "POST", "ios_shortcuts/refresh", { device: phone.id });
    } catch (error) {
      this._error = this._message(error);
      this._nudging = false;
      this._render();
      return;
    }
    this._nudged = words.nudge_sent;
    this._render();

    for (let tries = 0; tries < NUDGE_TRIES; tries += 1) {
      await new Promise((done) => window.setTimeout(done, NUDGE_WAIT_MS));
      // The panel was closed while waiting; there is nothing left to
      // draw on and no reason to keep asking.
      if (!this.isConnected) return;
      await this._refresh();
      if ((this._phone()?.reported_at || "") !== before) {
        this._nudged = words.nudge_back;
        break;
      }
      this._nudged = words.nudge_sent;
    }
    this._nudging = false;
    this._render();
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

    // Said before the button rather than after it, because it decides
    // where the button leads.
    if (IN_COMPANION_APP) card.append(this._inAppSetting());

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

    if (ON_APPLE_MOBILE && !IN_COMPANION_APP) {
      // Outside the app this is the browser, and the only thing worth
      // saying is which browser installs a profile. Inside it, the
      // block above has already said considerably more.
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
      // The reporting shortcut needs to know which phone it reports
      // on, and _fetchLink is the one that knows which phone is being
      // looked at.
      const url = PER_PHONE.has(shortcutId)
        ? await this._fetchLink(shortcutId)
        : await this._signedLink(shortcutId);
      this._renderLink(holder, url, note);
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
    // The one that catches a phone up belongs to no phone and to no
    // stored recipe: it is built for this moment out of whatever is
    // waiting, and carries a link for each.
    if (shortcutId === REPLACE) {
      const made = await this._hass.callService(
        "ios_shortcuts", "replace_link",
        { language: this._hass?.language || "" }, undefined, false, true);
      const link = made?.response?.link;
      if (!link) throw new Error("No link was returned.");
      return link;
    }
    const [service, data] = PER_PHONE.has(shortcutId)
      // The phone it is meant to report on is written into the
      // shortcut itself, so the answer says which phone it came from
      // without this end having to take the phone's word for it.
      // The instructions written inside it are in the language this
      // page is being read in — the person's own, which is not
      // always the one the server was set up in.
      ? [`${shortcutId}_link`, { device, language: this._hass?.language || "" }]
      : shortcutId
        ? ["link", { shortcut: shortcutId }]
        // The device rides inside the signature, so the server can
        // note which phone was handed the profile without trusting
        // anything the phone says about itself.
        : ["certificate_link", device ? { device } : {}];
    const result = await this._hass.callService(
      "ios_shortcuts", service, data, undefined, false, true);
    const link = result?.response?.link;
    if (!link) throw new Error("No link was returned.");
    return link;
  }

  // --- handing the phone over ------------------------------------------

  /** The way out of the web view and back into the app itself.
   *
   *  Home Assistant's own settings list uses exactly this to offer the
   *  app's configuration screen, and gates it on exactly this flag —
   *  the Mac build has no such screen and says so. */
  _appBridge() {
    const bridge = this._hass?.auth?.external;
    if (!bridge || typeof bridge.fireMessage !== "function") return null;
    return bridge.config?.hasSettingsScreen ? bridge : null;
  }

  /** The one setting that decides whether any of this stays inside
   *  Home Assistant.
   *
   *  A configuration profile is installed by Safari and by nothing
   *  else — not by the app's web view, and not by whichever browser
   *  the phone happens to open links with, which is where the app
   *  sends them until it is told otherwise. Told otherwise, it opens
   *  them in a Safari of its own without leaving the app, and the
   *  profile installs. So the path is spelled out, and the screen it
   *  leads to is one tap away. */
  _inAppSetting() {
    const words = this._words;
    const block = this._node("div", { className: "aside" });
    block.append(this._node("p", { text: words.in_app_why }));
    block.append(this._node("p", { className: "path", text: words.in_app_path }));
    const bridge = this._appBridge();
    if (bridge) {
      block.append(this._node("div", {
        className: "row",
        children: [this._node("button", {
          className: "quiet",
          text: words.app_settings,
          onClick: () => this._openAppSettings(bridge),
        })],
      }));
    }
    return block;
  }

  _openAppSettings(bridge) {
    try {
      bridge.fireMessage({ type: "config_screen/show" });
    } catch (error) {
      // Nothing opened, so say so here rather than leave a dead
      // button: the path above still works typed out by hand.
      this._error = this._message(error);
      this._render();
    }
  }

  _cached(key) {
    const entry = this._links.get(key);
    return entry && Date.now() - entry.at < LINK_FRESH_MS ? entry : null;
  }

  async _fetchLink(key) {
    const url = key === CERTIFICATE || PER_PHONE.has(key)
      ? await this._signedLink(key === CERTIFICATE ? null : key, this._phoneId)
      : await this._signedLink(key);
    this._links.set(key, { url, at: Date.now() });
    return url;
  }

  /** The address goes on the element itself, so the tap is a tap on a
   *  link and nothing has to run first.
   *
   *  Inside the app the address stays an ordinary web one and only the
   *  new window is asked for, which is the one thing that makes the
   *  app hand it on at all rather than swallow it. Where it goes from
   *  there is the app's own business, and it reads that off a setting:
   *  its own Safari view when the setting says so, and otherwise
   *  whichever browser the phone opens links with. Only the first of
   *  those can install a configuration profile, which is why
   *  _inAppSetting() sits above the button and says how to pick it.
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

  /** The path alone, resolved against the page this panel came from.
   *
   *  A signed link is built on the server's external address, which
   *  need not be the address in use here -- at home the app often
   *  speaks to the local one. The signature covers the path and its
   *  query and says nothing about the host, so dropping the host
   *  keeps the link valid and keeps the request same-origin, which
   *  is what lets this page read the answer at all. */
  _samePath(url) {
    try {
      const parsed = new URL(url, window.location.href);
      return parsed.pathname + parsed.search;
    } catch {
      return url;
    }
  }

  /** Fetch the file here, and hand it to the app as a download.
   *
   *  A shortcut is only a file, and the app knows how to take
   *  delivery of one: it carries a download sheet of its own. So
   *  nothing is handed to the system, no browser opens, and which
   *  browser the phone prefers stops mattering.
   *
   *  Reading it here also steps around the reason this ever left the
   *  app: a navigation inside the app's web view picks up an extra
   *  parameter the link was never signed for, and is turned away. A
   *  fetch adds nothing to the address. */
  async _deliver(key) {
    const url = this._cached(key)?.url || await this._fetchLink(key);
    const response = await fetch(this._samePath(url));
    if (!response.ok) {
      throw new Error(`The server answered ${response.status}.`);
    }
    const blob = await response.blob();
    // The name travels in the header; a blob has none of its own. And
    // the name matters: iOS calls the shortcut it imports after the
    // file. The header says it twice — plainly for anything old, and
    // as the characters really are — so the second form is read
    // first, or every accent arrives as a dash.
    const said = response.headers.get("Content-Disposition") || "";
    const exact = /filename\*=UTF-8''([^;]+)/i.exec(said);
    const plain = /filename="([^"]+)"/.exec(said);
    let offered = "";
    if (exact) {
      try {
        offered = decodeURIComponent(exact[1].trim());
      } catch (error) {
        offered = "";
      }
    }
    if (!offered && plain) offered = plain[1];
    const href = URL.createObjectURL(blob);
    try {
      const anchor = this._node("a");
      anchor.href = href;
      anchor.download = offered || "shortcut.shortcut";
      // Never added to the document: the click is all that is needed,
      // and the panel's own markup stays as it was.
      anchor.click();
    } finally {
      // Long enough for the download to have been taken up, short
      // enough not to sit on the file.
      setTimeout(() => URL.revokeObjectURL(href), 60000);
    }
  }

  /** A link that installs something on this phone: dressed as soon as
   *  its address arrives, and still working if it is tapped first. */
  _opener(key, holder, label = "") {
    // Inside the app everything but the certificate is delivered
    // without leaving -- see _deliver. The certificate cannot be:
    // iOS installs a configuration profile from Safari and from
    // nowhere else, so that one alone still goes out the door.
    if (key !== CERTIFICATE && IN_COMPANION_APP) {
      const button = this._node("button", {
        text: label || this._words.install,
        onClick: async () => {
          button.disabled = true;
          try {
            await this._deliver(key);
          } catch (error) {
            // Nothing arrived. Say why, and put the address on screen:
            // it still opens from anywhere that can reach it.
            holder.replaceChildren(this._node("p", {
              className: "error", text: this._message(error),
            }));
            await this._showLink(holder, key);
          } finally {
            button.disabled = false;
          }
        },
      });
      return button;
    }

    const anchor = this._node("a", {
      className: "button", text: this._words.install_certificate,
    });
    if (key !== CERTIFICATE) anchor.textContent = label || this._words.install;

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
      // What it does, in order. A shortcut is a list of these, the
      // way one in Apple's app is: turning a lamp on and closing a
      // blind is one shortcut, not two.
      steps: [this._blankStep()],
      // Only used while a step's JSON is being written by hand: the
      // pickers produce their own questions and name them themselves.
      questions: [],
    };
  }

  _blankStep(kind = "call") {
    return {
      // What sort of thing this is. "call" asks Home Assistant to do
      // something; the rest are the iPhone's own actions, which run
      // on the phone and never reach this end. "keep" is one this
      // panel does not understand, carried through exactly as the
      // phone sent it.
      kind,
      // The identifier this step had on the phone, when it came from
      // there. Other actions may be reading it by that name.
      origin: "",
      // What a phone-side step is set to: the words, the seconds, the
      // voice. Each kind uses its own keys.
      data: {},
      label: "",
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
    };
  }

  _fieldsOf(domain, service) {
    if (!domain || !service) return {};
    return flatFields(this._hass?.services?.[domain]?.[service]?.fields);
  }

  /** What Home Assistant calls this, in the reader's language.
   *
   *  Names and descriptions of actions and their settings are not in
   *  the service list any more — they live in the frontend's
   *  translations, which is why an editor reading the list alone can
   *  only show `cover.set_cover_position` and `position`. The
   *  frontend hands every panel the same lookup it uses itself. */
  _say(key, fallback = "") {
    try {
      return this._hass?.localize?.(key) || fallback;
    } catch {
      // A panel is not worth breaking over a missing translation.
      return fallback;
    }
  }

  _domainName(domain) {
    return this._say(`component.${domain}.title`, domain);
  }

  _actionName(domain, service) {
    const known = this._hass?.services?.[domain]?.[service];
    return this._say(
      `component.${domain}.services.${service}.name`,
      known?.name || service);
  }

  _actionAbout(domain, service) {
    const known = this._hass?.services?.[domain]?.[service];
    return this._say(
      `component.${domain}.services.${service}.description`,
      known?.description || "");
  }

  _fieldName(domain, service, key, field) {
    return this._say(
      `component.${domain}.services.${service}.fields.${key}.name`,
      field?.name || key);
  }

  _fieldAbout(domain, service, key, field) {
    return this._say(
      `component.${domain}.services.${service}.fields.${key}.description`,
      field?.description || "");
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

  /** One step as the server wants it: an action, a payload carrying a
   *  placeholder wherever Siri has to ask, and the questions behind
   *  those placeholders.
   *
   *  Built from the choices — unless the JSON has been taken over by
   *  hand, in which case what was typed is what was meant.
   *
   *  `taken` is every question name already spoken for by an earlier
   *  step. Two steps can both want "position", and they cannot both
   *  be called that: the second becomes "position_2", asked and
   *  answered separately. */
  _composeStep(step, taken = new Set()) {
    if (step.kind && step.kind !== "call") {
      // The phone's own actions carry no service and no JSON: what
      // they are set to is all in `data`, and the server writes the
      // Shortcuts actions from that.
      const held = { ...step.data };
      // Nothing changed on a carried action: say nothing at all,
      // rather than send an empty overlay for the server to unpick.
      if (held.set && !Object.keys(held.set).length) delete held.set;
      if (held.values && !Object.keys(held.values).length) {
        delete held.values;
      }
      return {
        kind: step.kind,
        origin: step.origin || "",
        data: held,
        label: step.label || "",
        action: "",
        payload: "{}",
        questions: [],
      };
    }
    const action = step.domain && step.service
      ? `${step.domain}.${step.service}`
      : "";
    // What the Shortcuts app will show for this step, in the language
    // this panel is being read in.
    const label = action
      ? this._actionName(step.domain, step.service)
      : "";
    if (step.manual) {
      return {
        action, label, payload: step.payload, questions: [],
        kind: "call", origin: step.origin || "", data: {},
      };
    }

    const data = {};
    const questions = [];
    const asked = new Set();
    if (step.entity) data.entity_id = step.entity;

    for (const [key, field] of Object.entries(
      this._fieldsOf(step.domain, step.service))) {
      const shape = shapeOf(field);
      if (step.ask[key]) {
        const name = freeName(safeName(key), taken);
        asked.add(name);
        data[key] = `${ASK}${name}${ASK}`;
        questions.push({
          name,
          prompt: step.prompts[key]
            || this._fieldName(step.domain, step.service, key, field),
          type: shape === "number" ? "Number" : "Text",
        });
        continue;
      }
      const value = step.values[key];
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

    return {
      action, label, payload, questions,
      kind: "call", origin: step.origin || "", data: {},
    };
  }

  /** The whole recipe: every step, and every question behind them.
   *
   *  The hand-written questions come first and keep their names, so
   *  that a payload typed out by hand still matches what it refers
   *  to; the generated ones step around whatever is already taken. */
  _compose(draft) {
    const byHand = draft.steps.some((one) => one.manual);
    const questions = byHand
      ? draft.questions.map((one) => ({ ...one }))
      : [];
    const taken = new Set(questions.map((one) => one.name));
    const steps = [];
    for (const step of draft.steps) {
      const built = this._composeStep(step, taken);
      steps.push({
        kind: built.kind || "call",
        origin: built.origin || "",
        data: built.data || {},
        action: built.action, payload: built.payload, label: built.label,
      });
      questions.push(...built.questions);
    }
    return { steps, questions };
  }

  _settingRow(step, key, field) {
    const words = this._words;
    const box = this._node("div", { className: "setting" });
    const label = this._fieldName(step.domain, step.service, key, field);
    const asked = Boolean(step.ask[key]);

    box.append(asked
      ? this._field(
        `${label} — ${words.what_siri_asks}`,
        step.prompts[key] ?? label,
        (value) => { step.prompts[key] = value; })
      : this._settingInput(step, key, field, label));

    const toggle = this._node("label", { className: "ask" });
    const tick = this._node("input");
    tick.type = "checkbox";
    tick.checked = asked;
    tick.addEventListener("change", () => {
      step.ask[key] = tick.checked;
      this._render();
    });
    toggle.append(tick);
    toggle.append(this._node("span", { text: words.ask_each_time }));
    box.append(toggle);
    return box;
  }

  _settingInput(step, key, field, label) {
    const words = this._words;
    const shape = shapeOf(field);
    const value = step.values[key] ?? "";
    const hint = this._fieldAbout(step.domain, step.service, key, field);
    const keep = (chosen) => { step.values[key] = chosen; };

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

  _forgetChoices(step) {
    step.entity = "";
    step.values = {};
    step.ask = {};
    step.prompts = {};
  }

  _advanced(draft, step) {
    const words = this._words;
    const holder = this._node("div");

    const toggle = this._node("label", { className: "ask" });
    const tick = this._node("input");
    tick.type = "checkbox";
    tick.checked = step.advanced;
    tick.addEventListener("change", () => {
      step.advanced = tick.checked;
      this._render();
    });
    toggle.append(tick);
    toggle.append(this._node("span", { text: words.advanced_on }));
    holder.append(toggle);
    if (!step.advanced) return holder;

    // What this step alone will send. The names its questions get
    // depend on the steps before it, so it is composed in place.
    const taken = new Set(draft.questions.map((one) => one.name));
    for (const earlier of draft.steps) {
      if (earlier === step) break;
      for (const one of this._composeStep(earlier, taken).questions) {
        taken.add(one.name);
      }
    }
    const built = this._composeStep(step, taken);

    holder.append(this._field(
      words.will_send, built.payload,
      (value) => {
        if (!step.manual) {
          // Take over what the choices produced, questions included.
          // Without them the placeholders left behind would have
          // nothing to match, and the server would turn it all down.
          draft.questions = draft.questions.concat(built.questions);
          step.manual = true;
        }
        step.payload = value;
      },
      { multiline: true, hint: words.advanced_hint }));

    if (!step.manual && built.questions.length) {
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
        step.manual = false;
        step.payload = "{}";
        this._render();
      },
    }));
    return holder;
  }

  /** Whether a step is part of a block, and of which one.
   *
   *  A step written here says so by its kind; one carried off a
   *  phone says so inside the action, where the reader found it. Both
   *  have to answer, or half the blocks on screen would lay out flat
   *  and the other half would be editable in ways that break them. */
  _flow(step) {
    // Nought is a part like any other, so what is asked is whether
    // the kind is in the table at all — not whether what it says is
    // true, which for an opening it never is.
    const part = own(BLOCK_PART, step.kind);
    if (part !== undefined) {
      return { mode: part, group: String(step.data?.group || "") };
    }
    return step.flow || null;
  }

  /** Where a step's block begins and ends.
   *
   *  Everything between is inside it, nested blocks and all, so this
   *  is the run that has to travel together when one is moved. A step
   *  that is part of no block is its own span. */
  _blockSpan(steps, index) {
    const flow = this._flow(steps[index]);
    const group = flow && flow.group;
    if (!group) return { from: index, to: index };
    let from = index;
    let to = index;
    steps.forEach((one, at) => {
      const mine = this._flow(one);
      if (!mine || mine.group !== group) return;
      if (at < from) from = at;
      if (at > to) to = at;
    });
    return { from, to };
  }

  /** What a step is called at the top of its card. */
  _stepTitle(step) {
    const words = this._words;
    const chosen = this._hass?.services?.[step.domain]?.[step.service];
    if (step.kind === "keep") {
      // A block's parts are named the way the Shortcuts app names
      // them — If, Otherwise, End If — and saying "kept as it is"
      // in front of that would only be in the way.
      if (step.flow) return flowName(step.label, step.flow.mode);
      // Named as the Shortcuts app names it. That it is carried
      // rather than written here is said by its colour and by the
      // line under its settings, not by a prefix on every one.
      return actionName(step.label) || words.kind_keep;
    }
    if (step.kind === "native") {
      // Named as the Shortcuts app names it, once one has been
      // picked. "Phone action" on a card that says Lock Screen
      // underneath would be the panel talking about itself.
      const which = String(step.data?.identifier || "");
      return which ? actionName(which) : words.kind_native;
    }
    if (step.kind && step.kind !== "call") {
      return words[`kind_${step.kind}`] || step.kind;
    }
    return chosen
      ? `${this._domainName(step.domain)} · `
        + this._actionName(step.domain, step.service)
      : words.choose;
  }

  /** A step the iPhone runs by itself: say something, wait, show a
   *  notification, or something this end has never heard of.
   *
   *  These never reach Home Assistant. They are here because a
   *  shortcut is one thing somebody wrote, and having to leave the
   *  panel for the phone to add a pause in the middle of it would
   *  make this editor useless for anything real. */
  _phoneCard(step) {
    const words = this._words;
    const holder = this._node("div");
    const data = step.data || (step.data = {});
    const set = (key, value) => { data[key] = value; };

    if (step.kind === "keep") {
      // An action this end did not write is still an action somebody
      // set up, and the Shortcuts app shows them its settings. So
      // does this: whatever is a word, a number or a yes-or-no can
      // be changed, and what cannot — an entity, another action's
      // output — is named and left exactly as it came.
      const fields = step.fields || [];
      if (!fields.length) {
        holder.append(this._node("p", {
          className: "muted", text: words.keep_about,
        }));
      }
      const over = data.set || (data.set = {});
      // What the action holds as a whole, so that a setting which
      // needs another one — a voice needing to know the language,
      // and the words to try itself on — can reach it.
      const held = (test) => {
        const found = fields.find((one) => test(one.key));
        if (!found) return undefined;
        return Object.prototype.hasOwnProperty.call(over, found.key)
          ? over[found.key] : found.value;
      };
      const around = {
        language: held(saysLanguage),
        text: held((key) => /text$/i.test(key)),
        rate: held((key) => /rate$/i.test(key)),
        pitch: held((key) => /pitch$/i.test(key)),
      };
      for (const field of fields) {
        holder.append(this._settingOf(field, over, around));
      }
      return holder;
    }

    if (step.kind === "text" || step.kind === "speak") {
      holder.append(this._field(
        words.the_words, data.text || "", (value) => set("text", value),
        { multiline: true, hint: words.words_hint }));
    }

    if (step.kind === "speak") {
      // Left empty, the phone speaks in whatever it is set to, which
      // is nearly always what somebody wants. Naming a language is
      // for the one line in another tongue.
      holder.append(this._select(
        words.speak_language, data.language || "",
        [{ value: "", label: words.speak_same_as_phone }].concat(
          this._tongues(data.language)),
        (value) => { set("language", value); this._render(); },
        { hint: words.speak_language_hint }));

      // The voices are the ones this device actually has, read off
      // the browser rather than guessed, plus any already named by
      // a shortcut on the phone. Picked by name, not by identifier:
      // "com.apple.voice.compact.fr-FR.Thomas" is not a voice
      // anybody chose, it is how one is written down.
      const voices = this._voicesFor(data.language || "", data.voice || "");
      const picker = this._node("div", { className: "inline" });
      picker.append(this._select(
        words.speak_voice, data.voice || "",
        [{ value: "", label: words.speak_same_as_phone }].concat(voices),
        (value) => { set("voice", value); this._render(); },
        { hint: words.speak_voice_hint }));
      if (window.speechSynthesis) {
        picker.append(this._node("button", {
          className: "quiet", text: words.speak_try,
          onClick: () => this._sayOutLoud(data),
        }));
      }
      holder.append(picker);
      if (this._voiceNote) {
        holder.append(this._node("div", {
          className: "muted", text: this._voiceNote,
        }));
      }

      holder.append(this._field(
        words.speak_rate, data.rate ?? "",
        (value) => set("rate", value === "" ? "" : Number(value)),
        { hint: words.speak_rate_hint }));
      holder.append(this._field(
        words.speak_pitch, data.pitch ?? "",
        (value) => set("pitch", value === "" ? "" : Number(value)),
        { hint: words.speak_pitch_hint }));

      const waits = this._node("label", { className: "ask" });
      const tick = this._node("input");
      tick.type = "checkbox";
      tick.checked = data.wait !== false;
      tick.addEventListener("change", () => set("wait", tick.checked));
      waits.append(tick);
      waits.append(this._node("span", { text: words.speak_wait }));
      holder.append(waits);
    }

    if (step.kind === "wait") {
      holder.append(this._field(
        words.how_long, data.seconds ?? 1,
        (value) => set("seconds", Number(value)),
        { hint: words.how_long_hint }));
    }

    if (step.kind === "notify") {
      holder.append(this._field(
        words.notify_title, data.title || "",
        (value) => set("title", value)));
      holder.append(this._field(
        words.notify_body, data.body || "",
        (value) => set("body", value), { multiline: true }));
      const sounds = this._node("label", { className: "ask" });
      const tick = this._node("input");
      tick.type = "checkbox";
      tick.checked = data.sound !== false;
      tick.addEventListener("change", () => set("sound", tick.checked));
      sounds.append(tick);
      sounds.append(this._node("span", { text: words.notify_sound }));
      holder.append(sounds);
    }

    if (step.kind === "if") {
      // What is compared. An answer Siri asked for, a variable by
      // name, or nothing at all — which is how the Shortcuts app
      // leaves an If that takes whatever the action before produced.
      const asking = (this._draft?.questions || [])
        .map((one) => ({
          value: `ask:${one.name}`, label: one.prompt || one.name,
        }));
      const current = data.ask
        ? `ask:${data.ask}`
        : (data.variable !== undefined ? "var" : "");
      holder.append(this._select(
        words.if_input, current,
        [{ value: "", label: words.if_input_last }].concat(
          asking, [{ value: "var", label: words.if_input_variable }]),
        (value) => {
          if (value === "var") {
            delete data.ask;
            if (data.variable === undefined) data.variable = "";
          } else if (value.startsWith("ask:")) {
            data.ask = value.slice(4);
            delete data.variable;
          } else {
            delete data.ask;
            delete data.variable;
          }
          this._render();
        }));
      if (data.variable !== undefined) {
        holder.append(this._field(
          words.if_variable, data.variable || "",
          (value) => set("variable", value),
          { hint: words.if_variable_hint }));
      }
      const condition = Number(data.condition ?? 4);
      holder.append(this._select(
        words.if_condition, String(condition),
        COMPARISONS.map(([value, label]) => ({
          value: String(value), label,
        })),
        (value) => { set("condition", Number(value)); this._render(); }));
      if (!BARE_CONDITIONS.has(condition)) {
        holder.append(this._field(
          words.if_value, data.value ?? "",
          (value) => set("value", value)));
      }
    }

    if (step.kind === "repeat") {
      holder.append(this._field(
        words.repeat_times, data.times ?? 2,
        (value) => set("times", Number(value))));
    }

    if (step.kind === "comment") {
      holder.append(this._field(
        words.comment_text, data.text || "",
        (value) => set("text", value), { multiline: true }));
    }

    // The parts that only close what something else opened have
    // nothing to set, and saying so beats an empty card.
    const part = own(BLOCK_PART, step.kind);
    if (part === 1 || part === 2) {
      holder.append(this._node("p", {
        className: "muted", text: words.block_tail,
      }));
    }

    if (step.kind === "stop") {
      holder.append(this._node("p", {
        className: "muted", text: words.stop_about,
      }));
    }

    if (step.kind === "native") holder.append(this._nativeCard(step));

    return holder;
  }

  /** One of the phone's own actions: which, and what it is set to.
   *
   *  Three hundred of them, so the list is worth filtering — typing
   *  "lock" to find Lock Screen is how the Shortcuts app finds one
   *  too. What each takes comes from the shipped table, and nothing
   *  outside it can be picked: an action this end would refuse has no
   *  business being offered. */
  _nativeCard(step) {
    const words = this._words;
    const holder = this._node("div");
    const data = step.data || (step.data = {});
    const which = String(data.identifier || "");

    const named = Object.keys(phoneActions).map((one) => ({
      value: one, label: actionName(one),
    })).sort((a, b) => a.label.localeCompare(b.label));
    const looking = String(step.looking || "").trim().toLowerCase();
    const shown = looking
      ? named.filter((one) => one.label.toLowerCase().includes(looking)
        || one.value.toLowerCase().includes(looking))
      : named;
    // Whatever is already picked stays in the list even when the
    // filter excludes it: a select that cannot show its own value
    // silently reads as the first thing in it.
    if (which && !shown.some((one) => one.value === which)) {
      shown.unshift({ value: which, label: actionName(which) });
    }

    holder.append(this._field(
      words.native_search, step.looking || "",
      (value) => {
        step.looking = value;
        this._render();
      },
      { hint: words.native_search_hint }));
    holder.append(this._select(
      words.native_action, which,
      [{ value: "", label: words.choose }].concat(shown),
      (value) => {
        data.identifier = value;
        // The settings belonged to the action that was there before.
        data.values = {};
        this._render();
      },
      { hint: shown.length === named.length
        ? "" : `${shown.length} / ${named.length}` }));

    if (!which) return holder;
    const shape = own(phoneActions, which) || [];
    const values = data.values || (data.values = {});
    if (!Array.isArray(shape) || !shape.length) {
      holder.append(this._node("p", {
        className: "muted", text: words.native_nothing,
      }));
      return holder;
    }
    for (const one of shape) {
      if (!one || typeof one.k !== "string") continue;
      const key = one.k;
      const label = String(one.l || key);
      const at = own(values, key);
      if (one.t === "switch") {
        const box = this._node("label", { className: "ask" });
        const tick = this._node("input");
        tick.type = "checkbox";
        tick.checked = at === true;
        tick.addEventListener("change", () => {
          // Off is a setting too: the Shortcuts app writes a false
          // only when somebody turned it off on purpose, and so does
          // this — unticking one it never had leaves it unset.
          if (tick.checked) values[key] = true;
          else if (at !== undefined) values[key] = false;
          this._render();
        });
        box.append(tick);
        box.append(this._node("span", { text: label }));
        holder.append(box);
        continue;
      }
      if (one.t === "choice") {
        holder.append(this._select(
          label, at === undefined ? "" : String(values[key]),
          [{ value: "", label: words.choose }].concat(
            (one.c || []).map((each) => ({
              value: String(each), label: String(each),
            }))),
          (value) => {
            if (value === "") delete values[key];
            else values[key] = value;
          }));
        continue;
      }
      holder.append(this._field(
        label, at === undefined ? "" : values[key],
        (value) => {
          if (value === "") delete values[key];
          else if (one.t === "number") {
            const amount = Number(value);
            values[key] = Number.isFinite(amount) ? amount : value;
          } else values[key] = value;
        },
        { hint: one.t === "words" ? words.native_words_hint : "" }));
    }
    return holder;
  }

  /** One action in the list: what it is, what to point it at, what to
   *  set, and the way out to the JSON underneath. */
  _actionCard(draft, step, index, depth = 0) {
    const words = this._words;
    const services = this._hass?.services || {};
    const kind = step.kind || "call";
    const card = this._node("div", { className: `action block-${kind}` });
    if (depth) {
      card.style.marginInlineStart = `${Math.min(depth, 8) * 18}px`;
      card.classList.add("inside");
    }

    const head = this._node("div", { className: "between" });
    const chosen = services[step.domain]?.[step.service];
    // Numbered and coloured by what sort of block it is, the way the
    // Shortcuts app does, so a long run can be read at a glance.
    head.append(this._node("div", {
      className: "action-title",
      children: [
        this._node("span", { className: "pill", text: String(index + 1) }),
        this._node("span", { text: this._stepTitle(step) }),
      ],
    }));

    // Moving one up or down is how a list of things that happen in
    // order gets put right; it is not worth a drag-and-drop.
    //
    // A block moves whole. Its parts hold together by a shared name
    // and nothing else, so an End If that can be nudged one place up
    // is an End If that can be nudged past the thing it closes — and
    // the Shortcuts app would read the file as a block that never
    // ends. Hence: the opening carries the lot, and the parts that
    // only close it carry no buttons at all.
    const flow = this._flow(step);
    const span = this._blockSpan(draft.steps, index);
    const buttons = this._node("div", { className: "row" });
    const move = (up) => {
      const steps = draft.steps;
      // One row at a time, the whole block travelling together. One
      // row is always somewhere a step may legally sit: between the
      // If and the Otherwise is inside the block, after the End If is
      // outside it, and that is exactly how dragging one in the
      // Shortcuts app behaves. Stepping over a neighbouring block
      // whole would be fewer clicks and no way at all to put
      // something inside one.
      const target = up ? span.from - 1 : span.to + 2;
      const taken = steps.splice(span.from, span.to - span.from + 1);
      const at = target > span.from ? target - taken.length : target;
      steps.splice(Math.max(0, at), 0, ...taken);
      this._render();
    };
    if (!flow || flow.mode === 0) {
      if (span.from > 0) {
        buttons.append(this._node("button", {
          className: "quiet", text: "↑",
          attributes: { title: words.move_up, "aria-label": words.move_up },
          onClick: () => move(true),
        }));
      }
      if (span.to < draft.steps.length - 1) {
        buttons.append(this._node("button", {
          className: "quiet", text: "↓",
          attributes: { title: words.move_down, "aria-label": words.move_down },
          onClick: () => move(false),
        }));
      }
      // Removing an If removes the End If with it: half a block is
      // not an action, and leaving one behind would leave a shortcut
      // nothing here would agree to save.
      const group = flow ? flow.group : "";
      const going = group
        ? draft.steps.filter((one) => {
          const mine = this._flow(one);
          return mine && mine.group === group;
        }).length
        : 1;
      if (draft.steps.length > going) {
        buttons.append(this._node("button", {
          className: "danger",
          text: going > 1 ? `${words.remove} (${going})` : words.remove,
          onClick: () => {
            if (group) {
              draft.steps = draft.steps.filter((one) => {
                const mine = this._flow(one);
                return !mine || mine.group !== group;
              });
            } else {
              draft.steps.splice(index, 1);
            }
            this._render();
          },
        }));
      }
    } else {
      buttons.append(this._node("span", {
        className: "muted",
        text: words.block_held,
        attributes: { title: words.block_held_hint },
      }));
    }
    head.append(buttons);
    card.append(head);

    if (step.kind && step.kind !== "call") {
      card.append(this._phoneCard(step));
      return card;
    }

    // Both lists are sorted on what is shown, not on the identifier
    // underneath: "Volet roulant" belongs under V, whatever `cover`
    // would suggest.
    const byName = (a, b) => a.label.localeCompare(b.label);
    card.append(this._select(
      words.pick_domain, step.domain,
      [{ value: "", label: words.choose }].concat(
        Object.keys(services).map((one) => ({
          value: one, label: this._domainName(one),
        })).sort(byName)),
      (value) => {
        step.domain = value;
        step.service = "";
        this._forgetChoices(step);
        this._render();
      }));

    if (services[step.domain]) {
      card.append(this._select(
        words.pick_service, step.service,
        [{ value: "", label: words.choose }].concat(
          Object.keys(services[step.domain]).map((one) => ({
            value: one, label: this._actionName(step.domain, one),
          })).sort(byName)),
        (value) => {
          step.service = value;
          this._forgetChoices(step);
          this._render();
        }));
    }

    const about = chosen
      ? this._actionAbout(step.domain, step.service) : "";
    if (about) {
      // Home Assistant's own words for what this action does, in the
      // reader's language. Better than anything written here.
      card.append(this._node("p", { className: "muted", text: about }));
    }
    if (chosen) {
      // And the identifier itself, small, for whoever is looking for
      // exactly that.
      card.append(this._node("code", {
        text: `${step.domain}.${step.service}`,
      }));
    }

    if (chosen) {
      const targets = this._targetDomains(step.domain, step.service);
      if (targets) {
        card.append(this._select(
          words.pick_entity, step.entity,
          [{ value: "", label: words.no_entity }].concat(
            this._entitiesFor(targets)),
          (value) => { step.entity = value; this._render(); }));
      }

      const fields = this._fieldsOf(step.domain, step.service);
      const keys = Object.keys(fields);
      if (!keys.length) {
        card.append(this._node("p", {
          className: "muted", text: words.no_fields,
        }));
      }
      for (const key of keys) {
        card.append(this._settingRow(step, key, fields[key]));
      }
    }

    card.append(this._advanced(draft, step));
    return card;
  }

  _editor() {
    const words = this._words;
    const draft = this._draft;
    const card = this._node("div", { className: "card" });
    card.append(this._node("h2", {
      text: draft.id ? words.edit : words.new_shortcut,
    }));
    // What this thing is, before the first field: a shortcut on the
    // phone that asks its questions, then has the app carry out each
    // action in turn.
    card.append(this._node("p", {
      className: "muted", text: words.how_it_works,
    }));

    const flow = this._node("div", { className: "flow" });

    // 1 — what it is called, which is what Siri listens for.
    this._step(flow, 1, words.step_name, this._field(
      "", draft.name, (value) => { draft.name = value; },
      { hint: words.name_hint }));

    // 2 — what it does: as many actions as wanted, in order, each
    //     picked from what this server actually has.
    const list = this._node("div");
    // How deep in the blocks each action sits. A shortcut written on
    // the phone is full of them — an If is the commonest action there
    // is — and twenty cards in a flat column say nothing about which
    // of them run only sometimes. Indented, the shape is the shape
    // the Shortcuts app shows.
    let depth = 0;
    draft.steps.forEach((step, index) => {
      const flow = this._flow(step);
      const mode = flow ? flow.mode : null;
      if (mode === 2 || mode === 1) depth = Math.max(0, depth - 1);
      list.append(this._actionCard(draft, step, index, depth));
      if (mode === 0 || mode === 1) depth = Math.min(8, depth + 1);
    });
    // One button per sort of step. The phone's own actions are here
    // rather than behind a menu because a shortcut that only ever
    // calls Home Assistant is not a shortcut anybody writes: it says
    // something, it waits, then it asks the house to do a thing.
    const adding = this._node("div", { className: "adding" });
    const offer = (kind, text) => {
      const chip = this._node("button", {
        className: `chip block-${kind}`,
        text: `＋ ${text}`,
        onClick: () => {
          // A block arrives whole, under one name its parts share:
          // adding an If means adding the End If that closes it, or
          // the panel would be a way to write a file nothing reads.
          const whole = own(BLOCK_WHOLE, kind);
          if (whole) {
            const group = newGroup();
            for (const part of whole) {
              const made = this._blankStep(part);
              made.data.group = group;
              if (part === "if") made.data.condition = 4;
              if (part === "repeat") made.data.times = 2;
              draft.steps.push(made);
            }
          } else {
            draft.steps.push(
              this._blankStep(kind === "call" ? undefined : kind));
          }
          this._render();
        },
      });
      adding.append(chip);
    };
    offer("call", words.add_action);
    for (const kind of ["native", "text", "speak", "wait", "notify"]) {
      offer(kind, words[`add_${kind}`]);
    }
    // The phone's own blocks, last: they are the scaffolding a
    // shortcut is built on rather than things it does.
    for (const kind of ["if", "repeat", "comment", "stop"]) {
      offer(kind, words[`add_${kind}`]);
    }
    list.append(adding);
    this._step(flow, 2, words.step_actions, list);

    // 3 — the questions, which only need editing when a payload has
    //     been taken over by hand. The pickers write their own.
    if (draft.steps.some((one) => one.manual)) {
      this._step(flow, 3, words.step_questions, this._questionsEditor(draft));
    }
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
    const listed = item.steps?.length
      ? item.steps
      : [{ action: item.action, payload: item.payload }];
    this._draft = Object.assign(this._blankDraft(), {
      id: item.id,
      name: item.name || "",
      steps: listed.map((one) => {
        const kind = one.kind || "call";
        if (kind !== "call") {
          // Nothing to read back into pickers: what the phone does
          // here is already in `data`, field for field.
          return Object.assign(this._blankStep(kind), {
            origin: one.origin || "",
            label: one.label || "",
            // What the settings of a carried action are called and
            // what they hold. Read-only: it is the server's reading
            // of the action, and goes nowhere on the way back.
            fields: one.fields || [],
            // Whether this action opens, divides or closes a block.
            // Read-only, like the settings: it is the server's
            // reading of the action and goes nowhere on the way back.
            flow: one.flow || null,
            // Copied a level deeper than the rest: editing a setting
            // writes into `set`, and that must not reach back into
            // the list this was opened from.
            data: {
              ...(one.data || {}),
              ...(one.data?.set ? { set: { ...one.data.set } } : {}),
              ...(one.data?.values
                ? { values: { ...one.data.values } } : {}),
            },
          });
        }
        const [domain = "", service = ""] =
          String(one.action || "").split(".");
        return Object.assign(this._blankStep(), {
          domain,
          service,
          origin: one.origin || "",
          advanced: true,
          manual: true,
          payload: one.payload ?? "{}",
        });
      }),
      questions: (item.questions || []).map((one) => ({ ...one })),
    });
    this._render();
  }

  async _save() {
    const draft = this._draft;
    const built = this._compose(draft);
    const body = {
      name: draft.name,
      steps: built.steps,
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

  /** One recipe, with everything that can be done to it.
   *
   *  The same row serves the list of what this server offers and the
   *  list of what a phone is actually carrying. A shortcut on the
   *  phone is not a different kind of thing from the recipe behind
   *  it, and offering less there would be the whole complaint. */
  /** One line summarising a step, for the list of recipes. */
  _stepLine(step) {
    const words = this._words;
    const data = step.data || {};
    const kind = step.kind || "call";
    const shorten = (words_) => {
      const said = String(words_ || "").replace(/\s+/g, " ").trim();
      return said.length > 40 ? `${said.slice(0, 39)}…` : said;
    };
    if (kind === "call") return step.action || "";
    if (kind === "keep") {
      if (step.flow) return flowName(step.label, step.flow.mode);
      return actionName(step.label) || words.kind_keep;
    }
    if (kind === "wait") return `${words.kind_wait} · ${data.seconds ?? ""}s`;
    if (kind === "notify") {
      return `${words.kind_notify} · ${shorten(data.title || data.body)}`;
    }
    return `${words[`kind_${kind}`] || kind} · ${shorten(data.text)}`;
  }

  _itemRow(item, label = "") {
    const words = this._words;
    const row = this._node("div", { className: "item" });
    const head = this._node("div", { className: "between" });
    const left = this._node("div");
    left.append(this._node("div", { text: item.name }));
    // Every action it runs, in order: a shortcut is a list now, and
    // showing only the first would hide most of what it does. The
    // phone's own actions are in that list too — a pause or a
    // spoken line is part of what the thing does.
    for (const step of (item.steps?.length
      ? item.steps : [{ action: item.action }])) {
      left.append(this._node("code", { text: this._stepLine(step) }));
    }
    head.append(left);

    const holder = this._node("div");
    const buttons = this._node("div", { className: "row" });
    if (ON_APPLE_MOBILE) {
      // Same detour as the certificate: a file fetched inside the
      // app's web view arrives with a parameter the link was not
      // signed for, and is refused.
      buttons.append(this._opener(item.id, holder, label));
    } else {
      buttons.append(this._node("button", {
        text: label || words.install,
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
    return row;
  }

  /** The shortcuts changed here since the phone last said what it
   *  carries — which is exactly the set the server refuses to
   *  overwrite when the phone reports, and exactly the set somebody
   *  has to install for the two to agree again. */
  _behind() {
    const phone = (this._status?.devices || [])
      .find((one) => one.id === this._phoneId);
    const said = Date.parse(phone?.reported_at || "");
    // The ones handed over since this page was opened are not offered
    // again. The phone cannot say it took them until it next reports,
    // and offering the same fourteen a second time would read as
    // nothing having happened. A reload asks again from scratch.
    const sent = this._handed || new Set();
    return this._items.filter((one) => {
      if (sent.has(one.id)) return false;
      const touched = Date.parse(one.modified || one.created || "");
      if (!Number.isFinite(touched)) return false;
      // What the phone was last given beats what it last said: a
      // phone reports every half hour whatever it carries, so an
      // edit measured against its last report looks installed the
      // moment it reports again, having gone nowhere.
      const handed = Date.parse(one.handed_at || "");
      if (Number.isFinite(handed)) return touched > handed;
      return Number.isFinite(said) && touched > said;
    });
  }

  /** One button for the lot of them, taken one at a time.
   *
   *  iOS asks before it adds a shortcut, every single time: nothing
   *  here can put fourteen on a phone without fourteen taps, and a
   *  button claiming otherwise would be a lie. What it can do is
   *  remember the place in the queue — hand one over, and when the
   *  phone comes back from the Shortcuts app, offer the next. */
  _behindCard(waiting) {
    const words = this._words;
    const card = this._node("div", { className: "card aside" });
    const queue = this._sending;
    card.append(this._node("h2", { text: words.behind_title }));
    card.append(this._node("p", {
      className: "muted", text: words.behind_about,
    }));

    const holder = this._node("div");
    const hand = async (item, button) => {
      button.disabled = true;
      try {
        if (ON_APPLE_MOBILE && IN_COMPANION_APP) {
          await this._deliver(item.id);
        } else {
          await this._showLink(holder, item.id);
        }
        this._handed = this._handed || new Set();
        this._handed.add(item.id);
        this._sending = {
          ids: queue ? queue.ids : waiting.map((one) => one.id),
          at: (queue ? queue.at : 0) + 1,
        };
      } catch (error) {
        holder.replaceChildren(this._node("p", {
          className: "error", text: this._message(error),
        }));
      } finally {
        button.disabled = false;
        this._render();
      }
    };

    if (!queue) {
      // The whole job in one shortcut, where the phone allows it:
      // it deletes the old copies — which nothing outside the
      // Shortcuts app may do — opens each new one in turn, and
      // deletes itself. iOS still asks before adding each, but it
      // asks in one place instead of thirteen.
      if (ON_APPLE_MOBILE) {
        card.append(this._node("button", {
          text: `${words.behind_replace} (${waiting.length})`,
          onClick: async (event) => {
            const button = event.currentTarget;
            button.disabled = true;
            try {
              if (IN_COMPANION_APP) await this._deliver(REPLACE);
              else await this._showLink(holder, REPLACE);
              this._handed = new Set(
                [...(this._handed || []), ...waiting.map((one) => one.id)]);
            } catch (error) {
              holder.replaceChildren(this._node("p", {
                className: "error", text: this._message(error),
              }));
            } finally {
              button.disabled = false;
              this._render();
            }
          },
        }));
        card.append(this._node("p", {
          className: "muted", text: words.behind_replace_hint,
        }));
      }
      // And the same thing from across the house: a notification on
      // the phone whose tap opens that shortcut. No phone in hand
      // needed, which is the only way this works from a desk.
      if (this._phoneId) {
        card.append(this._node("button", {
          className: ON_APPLE_MOBILE ? "quiet" : "",
          text: words.behind_send,
          onClick: async (event) => {
            const button = event.currentTarget;
            button.disabled = true;
            try {
              await this._hass.callService("ios_shortcuts", "send_update", {
                device: this._phoneId,
                language: this._hass?.language || "",
              });
              holder.replaceChildren(this._node("p", {
                className: "muted", text: words.behind_sent,
              }));
            } catch (error) {
              holder.replaceChildren(this._node("p", {
                className: "error", text: this._message(error),
              }));
            } finally {
              button.disabled = false;
            }
          },
        }));
      }
      card.append(this._node("button", {
        className: ON_APPLE_MOBILE ? "quiet" : "",
        text: `${words.behind_all} (${waiting.length})`,
        onClick: (event) => hand(waiting[0], event.currentTarget),
      }));
      // The address that asks the phone to run a shortcut, for
      // whoever wants to start this from somewhere that is not Home
      // Assistant. It carries no account, so it is shown rather than
      // hidden: what it can do is put one notification on one phone.
      const address = this._status?.webhook;
      if (address) {
        const line = this._node("div", { className: "setting-row" });
        line.append(this._node("label", { text: words.behind_webhook }));
        line.append(this._node("code", { text: address }));
        card.append(line);
      }
      card.append(holder);
      return card;
    }

    // Named by what is left rather than by what was sent: a column of
    // ticks nobody needs, against the one name that matters next.
    const left = queue.ids
      .map((id) => this._items.find((one) => one.id === id))
      .filter(Boolean);
    const next = left[queue.at];
    card.append(this._node("p", {
      className: "progress",
      text: `${queue.at} / ${queue.ids.length}`
        + (next ? ` · ${next.name}` : ""),
    }));
    if (next) {
      card.append(this._node("button", {
        text: words.behind_next,
        onClick: (event) => hand(next, event.currentTarget),
      }));
    } else {
      card.append(this._node("p", {
        className: "muted", text: words.behind_done,
      }));
      card.append(this._node("button", {
        className: "quiet",
        text: words.behind_close,
        onClick: () => { this._sending = null; this._render(); },
      }));
    }
    card.append(holder);
    return card;
  }

  _list() {
    const words = this._words;
    const card = this._node("div", { className: "card" });

    if (!this._items.length) {
      card.append(this._node("p", { className: "muted", text: words.empty }));
      return card;
    }

    for (const item of this._items) {
      card.append(this._itemRow(item));
    }
    return card;
  }

  /** The one row of buttons: make one, put the reporting shortcut on
   *  the phone, ask it now.
   *
   *  There used to be a card above this listing what the phone was
   *  carrying. It said the same thing twice: everything on the phone
   *  that speaks to Home Assistant is in the list below, as a recipe
   *  somebody can open. */
  _actionsCard(phone) {
    const words = this._words;
    const card = this._node("div", { className: "card" });
    const holder = this._node("div");
    const row = this._node("div", { className: "row" });

    row.append(this._node("button", {
      text: words.new_shortcut,
      onClick: () => {
        this._draft = this._blankDraft();
        this._render();
      },
    }));

    if (phone) {
      if (ON_APPLE_MOBILE) {
        // Same detour as the certificate: a file fetched inside the
        // app's web view arrives with a parameter the link was not
        // signed for, and is refused.
        row.append(this._opener(INVENTORY, holder, words.report_button));
      } else {
        row.append(this._node("button", {
          className: "quiet",
          text: words.report_button,
          onClick: () => this._showLink(holder, INVENTORY, words.report_carry),
        }));
      }
      if (phone.reported_at) {
        const again = this._node("button", {
          className: "quiet",
          text: this._nudging ? words.nudge_waiting : words.nudge_button,
          onClick: () => this._nudge(phone),
        });
        again.disabled = this._nudging;
        row.append(again);
      }
    }

    card.append(row);
    card.append(holder);
    if (phone) card.append(this._howToAutomate());
    if (this._nudged) {
      card.append(this._node("p", { className: "muted", text: this._nudged }));
    }
    return card;
  }

  /** How to have the phone report by itself, written out here too.
   *
   *  Apple does not let an automation be installed: only a shortcut
   *  can be handed over, and the automation that runs it has to be
   *  made on the phone by the person holding it. The same words are
   *  the first thing inside the shortcut; they are here as well so
   *  that somebody setting this up at a desk can read them without
   *  having to open the phone first. */
  _howToAutomate() {
    const words = this._words;
    const box = this._node("details", { className: "advice" });
    box.append(this._node("summary", { text: words.automate_title }));
    for (const line of String(words.automate_how).split("\n\n")) {
      box.append(this._node("p", { className: "muted", text: line }));
    }
    return box;
  }

  /** The ones on the phone that could not be made into recipes.
   *
   *  Drawn with textContent, which matters more here than anywhere
   *  else on the page: these names were typed on the phone and
   *  arrived over an event bus, so they are the one thing on screen
   *  this end never chose. */
  _refusedCard(phone) {
    const words = this._words;
    const notes = Object.entries(phone?.refused || {});
    if (!notes.length) return null;

    const card = this._node("div", { className: "card" });
    card.append(this._node("p", { className: "muted", text: words.refused }));
    for (const [name, why] of notes) {
      const row = this._node("div", { className: "item" });
      row.append(this._node("div", { text: name }));
      row.append(this._node("div", { className: "muted", text: why }));
      card.append(row);
    }
    return card;
  }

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

  /** Draws, and says so if it cannot.
   *
   *  The page is emptied before it is rebuilt, so anything thrown
   *  halfway through would otherwise leave the panel showing nothing
   *  at all on its own dark background — a black screen with the
   *  reason hidden in a console the phone does not have. Here it goes
   *  on the page instead, where it can be read out loud. */
  _render() {
    try {
      this._draw();
    } catch (error) {
      this.shadowRoot.append(this._node("div", {
        className: "card",
        children: [this._node("p", {
          className: "error",
          text: `${this._words.render_failed} ${this._message(error)}`,
        })],
      }));
      // Said once more where a developer looks, and not thrown on:
      // the caller is a refresh or a button, and neither has anywhere
      // better to take it than the card just put on screen.
      console.error("iOS Shortcuts panel failed to draw", error);
    }
  }

  _draw() {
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
      root.append(this._actionsCard(phone));
    }

    // What the phone is missing, before the list it is missing it
    // from. One edited shortcut is a button on its own row; several
    // is a chore, and a chore is worth a button of its own.
    const waiting = this._draft ? [] : this._behind();
    if (waiting.length > 1 || this._sending) {
      root.append(this._behindCard(waiting));
    }

    root.append(this._list());

    // Last, and only when there is one: a complaint belongs after
    // the thing it is about, not in front of it.
    const refused = this._refusedCard(phone);
    if (refused) root.append(refused);
  }
}

// Home Assistant imports this module again every time the panel is
// opened afresh, and a second define() throws -- an uncaught error in
// the log on every visit. The first registration is the one that
// counts; the element is already there and still works.
if (!customElements.get("ios-shortcuts-panel")) {
  customElements.define("ios-shortcuts-panel", IosShortcutsPanel);
}
