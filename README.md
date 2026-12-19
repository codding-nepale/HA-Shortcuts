# iOS Shortcuts — Home Assistant integration

Build **signed iOS shortcuts** from Home Assistant, install them on
your iPhone, and run them by voice — including the ones that **ask
Siri for a value first**.

> "Hey Siri, lower the blind."
> — "By how much?"
> — "Thirty percent."

The shortcut then calls your Home Assistant action with that answer
slotted into the payload. No token on the phone, no webhook, no
copy-and-paste JSON.

## How it works, in one paragraph

A shortcut built here does not make an HTTP request. It calls the
**Home Assistant Companion app's own "Perform action" intent**, once
per action, so the app — already signed in on that phone — talks to
your server. Any value the shortcut needs is collected first by Apple's
"Ask for Input" action, which is what lets Siri ask the question out
loud. Home Assistant builds the file, **signs it with a certificate it
generated itself**, and hands it over through a link that expires in
minutes.

> **One server.** The app identifies a server by a value it generated
> on the phone, which this end has never seen. It does not need to: an
> identifier the app does not recognise resolves to the only server set
> up — the same rule that keeps a shortcut working when it syncs to
> another device. With several servers in the app, the action cannot
> tell which you meant and will ask.
>
> The *name* beside it is the one you gave this instance, read off the
> server as the shortcut is built, so the Shortcuts editor shows your
> house rather than the words "Home Assistant" on every single action.
> An instance that never took a name falls back to those words.

## What it does not do

Worth knowing before you install it:

- **It cannot reach into your iPhone.** iOS gives no API for reading
  what is installed, to anyone. A shortcut running on the phone can,
  and does — but only when somebody runs it, and it sends back only
  the shortcuts that speak to Home Assistant. Home Assistant can ask
  for that with a notification; it can never answer its own question.
- **It cannot delete a shortcut from the phone.** Removing a recipe here
  stops it being offered; the copy on the phone has to be deleted there.
  Installing an edited one adds a copy rather than replacing it.
- **It cannot finish the certificate install for you.** Two taps are
  Apple's, and no profile can skip them. See below.

## Installation

[![Open your Home Assistant instance and open this repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=codding-nepale&repository=HA-Shortcuts&category=integration)

The button opens this repository straight in HACS on your own instance
— click it, then **Download**.

<details>
<summary>By hand, if the button does not work</summary>

1. HACS → menu → *Custom repositories* → add
   `https://github.com/codding-nepale/HA-Shortcuts`, category
   *Integration*.
2. Download "iOS Shortcuts".

</details>

<details>
<summary>Without HACS at all</summary>

Copy `custom_components/ios_shortcuts/` into your
`config/custom_components/` directory. The signing binaries travel with
it: there is nothing to fetch and nothing to compile.

</details>

Then, in every case:

1. Restart Home Assistant.
2. *Settings → Devices & services → Add integration* → **iOS
   Shortcuts**. There is nothing to fill in.
3. Install the **Home Assistant companion app** on the iPhone and sign
   in, if it is not there already. It is what tells this integration
   which phone is which, under the name you gave it; without it the
   panel has nothing to work with and says so.
4. Open the **iOS Shortcuts** panel that appears in the sidebar, and go
   through the certificate once — next section.

Setting it up generates this server's signing identity — a private key
and two certificates — under `config/.ios_shortcuts/`. The key never
leaves the server. Only the certificate does, and a certificate is
public by nature.

## First run: the certificate

iOS refuses a shortcut whose signature it cannot check, so **nothing
else in the panel works until this is done**. The panel stays locked,
on purpose: every button it could offer would fail.

1. Open the **iOS Shortcuts** panel **on the iPhone**, from the Home
   Assistant app. The *Install the certificate* button only appears
   there; on a computer the panel shows a link and a QR code to carry
   it across instead, since a profile is no use to the machine.
2. Tap it. One tap, one page: the profile downloads — tap **Allow**
   when iOS asks.

   > A profile installs from Safari and from nowhere else. Until told
   > otherwise the app hands the link to whichever browser the phone
   > opens links with — and that one cannot install it. The card says
   > so, spells out **General › Open Links In › Apple Safari (in app)**
   > in the app's own wording, and offers a button that opens that
   > screen. Set once, the certificate never leaves Home Assistant.
   >
   > **This is the only thing that ever leaves.** A shortcut is just a
   > file, and the app takes delivery of files itself: tapping
   > *Install* fetches it inside the panel and hands it to the app's
   > own download sheet. No browser opens, and the setting above makes
   > no difference to it. A configuration profile is the one
   > exception, because iOS will not install one from a web view at
   > all.
3. **Settings → Profile Downloaded**, near the top → **Install**.
4. **Settings → General → About → Certificate Trust Settings** → switch
   it on.
5. Come back to the panel. It notices by itself and unlocks — see
   below.

The three steps are written on the card itself, so there is nothing to
remember while walking through Settings.

Steps 3 and 4 are Apple's, not ours, and cannot be automated by
anybody: iOS deliberately requires a human to grant full trust to a
root certificate that did not come from a device management server. One
tap on our side, two on theirs, once per phone. Nothing else is asked
of you.

### How it knows

iOS tells nobody which certificates a phone trusts, so the panel asks
the one question that answers itself. Home Assistant runs a small HTTPS
listener on port **8129**, presenting a certificate issued by the very
root your phone was asked to trust, under the name
`ios-shortcuts.local` published over mDNS. The panel fetches one word
from it. A phone that completes that handshake has installed the root
and switched trust on; a phone that has not, cannot — there is nothing
to interpret and nobody to ask.

It only works on the house network, where the name resolves. From
outside, nothing answers and the panel falls back to asking you: **I
installed and trusted it**.

> **Upgrading from 0.1.x with a certificate already trusted?** That
> installation has no check certificate, and minting one means minting
> a new root — which would silently kill the profile already on your
> phone. So it is not done behind your back: the panel keeps working
> exactly as before, by your word, and the automatic check stays off.
> To switch over, press *Mark as not installed*, restart Home
> Assistant, and install the new profile. Nothing forces you to.

### Which phone

Trust belongs to the phone: a certificate approved on one iPhone means
nothing on the next. So everything on the page — the install button,
the trust check, the state line — is about **one** phone, named in the
small picker at the top right. With a single iPhone in the house there
is nothing to choose and the picker is just its name; with more, pick
one and the page follows. A ✓ means that phone is ready, a • that it
is not.

The phones themselves are Home Assistant's, not ours: they are the
Apple devices the companion app registered, under the name you gave
them — *Dad's iPhone*, not *iPhone*. Nothing is invented here and
there is no list to curate. Rename one in Home Assistant and the picker
follows; remove the app from a phone and it leaves.

*No longer trusted* on the green banner says that this phone has lost
the certificate — after a reset, say — and sends you back through the
profile. On an installation with no registered phone at all, the same
button clears the whole-house answer instead.

## Building a shortcut

In the panel: **New shortcut**. A single column, the same on a phone as
on a desktop rather than a desktop layout squeezed onto one.

1. **What you say to Siri.** The name, which is also what the tile
   reads.
2. **What it does, in order.** A list of actions, as many as you like.
   Each one is a card: the kind of thing, then the action — both from
   what this server actually has, under the names Home Assistant uses
   everywhere else, with its own one-line description underneath. Then
   *which one*: your entities, by the names you gave them, narrowed to
   the ones that action can be pointed at. Then whatever settings the
   action takes, drawn from its own description — a number box with its
   range, a yes/no, a list of choices.
   Each setting has **Ask each time** beside it: tick it and the
   setting becomes a question Siri asks, with wording you can change.
   **↑ ↓** reorder the list, **Remove** drops one, **Add an action**
   adds the next.
3. **Questions.** Only when a payload has been written by hand — the
   pickers write their own.

### The phone's own actions

A shortcut that only ever calls Home Assistant is not a shortcut
anybody writes. Beside **Add an action** are the rest, which run on
the phone and never reach this end:

| Button | What the phone does | Settings |
| --- | --- | --- |
| **Add text** | Holds a line of text for whatever comes next | the words |
| **Add speech** | Says it out loud | the words, language, voice, speed, pitch, and whether to wait until it has finished |
| **Add a pause** | Waits | seconds |
| **Add a notification** | Puts a banner on the screen | title, message, sound |
| **Phone action** | Any of about three hundred others: lock the screen, open a page, shut down, set the volume, copy to the clipboard, take a screenshot | whatever that action takes |
| **If** | Runs one branch or the other | what to compare, how, and with what |
| **Repeat** | Runs the actions inside it again and again | how many times |
| **Comment** | Nothing. A note to whoever reads it next | the note |
| **Stop** | Ends the shortcut there | — |

**Phone action** opens the list the Shortcuts app calls its action
drawer. Type a word to narrow it — "lock" finds *Lock Screen*, *Lock
App* and *Set Orientation Lock* — and the settings for whichever is
picked appear underneath, each one a box, a tick, a number or a list.
What those settings are called, and which values a list offers, was
taken from real shortcut files: a key a phone wrote is a key a phone
reads. An action nobody listed cannot be picked here and would be
refused on the way in, because an identifier typed into a browser has
no business reaching a file somebody installs.

Settings left alone are left out of the file altogether, exactly as
the Shortcuts app does it. An action whose odder settings are missing
from the list — a photo album, a content filter — is still a working
action here; it simply offers fewer of them than the app would, and
the ones it offers are the ones that can be written without guessing.

Language and voice are both lists, not boxes to type an identifier
into. *Same as the phone* — the first entry in each — is nearly always
right; naming a language narrows the voices to the ones that speak it.
The names are the ones Apple shows in Settings: the file says
`com.apple.ttsbundle.gryphon-neural_marie_fr-FR_premium`, the list
says **Marie · premium**.

**Listen** plays the line then and there. On an iPhone or a Mac that
is the voice itself; on any other computer the browser has no Apple
voices, so the nearest one it does have stands in and the panel says
so — the phone still gets the voice that was chosen. Shortcuts are
written as often from a desk as from a phone, and a voice you cannot
hear until you have installed the shortcut is a voice you pick blind.

`{question_name}` in any of those puts the answer in, the same as in a
payload.

Anything else an iPhone can do — and that is most of it — can still
be in the shortcut: write that part on the phone. When the phone
reports back, an action this end does not recognise is kept exactly
as it arrived and written back untouched on the next install. Nothing
is dropped for being unfamiliar, because a recipe that dropped an
action would delete it from the phone.

Kept is not frozen, though. Such an action is named the way the
Shortcuts app names it — *Set Focus*, *Combine Text*, *Home Assistant ·
Switch*, from a table of better than three hundred — and its settings
are laid out underneath: a word is a box, a number is a number, a
yes-or-no is a tick, a language or a voice is a list. Anything that
points at something else — an entity, a picture, another action's
output — is shown and left alone, because this end has no sound way to
offer you a different one. Only what you actually change is recorded;
an action you do not touch goes back out byte for byte.

**Blocks read as blocks, and are written the same way.** An *If* is
three actions in the file — an opening, an *Otherwise*, an *End If* —
and a shortcut written on a phone is full of them. The editor draws
them the way the Shortcuts app does: named part by part, with
everything inside indented under its own line, however deep it goes. A
condition is a list of comparisons rather than the number Apple writes
for one, so *Is greater than* says so instead of saying `2`.

**If** adds all three parts at once, under one name they share. An If
without its End If is not half an If: it is a file the Shortcuts app
reads to the bottom looking for the rest. So the parts that only close
a block carry no buttons at all — nothing to move them, nothing to
delete them — and removing the *If* removes the *Otherwise* and the
*End If* with it. The button says how many it is about to take. The
same holds for a block carried off a phone: its *End Repeat* is as
fixed as one written here.

Everything else moves one row at a time, blocks and all. One row is
always somewhere an action may legally sit — between the *If* and the
*Otherwise* is inside the block, after the *End If* is outside it — so
nudging a step up twice puts it in the branch, and a block moved down
carries its whole contents with it. A shortcut whose blocks do not add
up is refused before it is saved, with the action number that does not
close.

The questions are asked **once, at the start**, before any action runs.
So one answer can feed several actions, and Siri holds a single
conversation instead of one per action.

Nothing above asks you to write JSON. A worked example — lowering a
blind by a chosen amount: *Lower the blind* → *Cover* → *Set position*
→ *Living room blind* → tick **Ask each time** on *Position*, and word
the question *By how much?*. That is the whole thing. Want the lamp off
at the same time? **Add an action** → *Light* → *Turn off* → *Living
room lamp*.

### When you do want the JSON

Every action card has **Write the JSON myself**, which shows exactly
what that action will send and lets you take it over:

```json
{
  "entity_id": "cover.living_room",
  "position": {amount}
}
```

The moment you type in that box that action is yours — the pickers stop
rewriting it, and a **Questions** step appears for the ones its
placeholders refer to. *Rebuild it from the choices above* hands it
back. One action can be written by hand while the rest stay on the
pickers. Editing a shortcut that already exists opens this way too:
reading a free-form payload back into pickers is guesswork, and
guessing wrong would quietly rewrite your work.

A placeholder goes in unquoted for a number and quoted for text, since
the server substitutes it as it stands. The payload is checked before
anything is built: it has to be valid JSON once the answers are
substituted, and every `{placeholder}` has to have a question. A
refusal you can read here beats a shortcut that fails silently on the
phone.

Press **Create**, then **Install on iPhone**. On the phone the link
opens the Shortcuts app directly; on a computer you get a QR code to
point the phone's camera at. The link is good for fifteen minutes.

## What is already on the phone

Every Home Assistant shortcut on the iPhone turns up in the list on
this page, as an ordinary recipe you can open, edit, remove and build
again — including ones this server never made.

It has to be asked for, and it cannot be taken. iOS shows the list of
installed shortcuts to nobody: not to this integration, not to any
app, by design. The one thing allowed to read it is a shortcut, from
inside the Shortcuts app. So nothing is fetched; it is reported.

There is **one** shortcut to install, and nothing to pick once it
runs. Tap **Install the reporting shortcut**, run it once, and it
walks everything on the phone with Apple's own *Get My Shortcuts*.
For each one it looks inside — a shortcut converts to its own source,
and that converts to text, both through Apple's own conversions — and:

- a shortcut that never mentions the Home Assistant app is read on the
  device, found to be none of our business, and left there unnamed. A
  shortcut about somebody's medication does not travel;
- one that does mention it is sent back whole, source and all, in an
  event of its own, and Home Assistant sorts it out at this end.

Everything arrives through events fired by the companion app — no HTTP
request, no token on the phone, the same route every other action here
uses — base64-encoded, because a shortcut may be called anything at
all and its source is a binary file.

```yaml
# one of these per shortcut, then the inventory event closing the run
trigger:
  - trigger: event
    event_type: ios_shortcuts_import
  - trigger: event
    event_type: ios_shortcuts_inventory
```

### Having it report by itself

**Ask for a fresh report** asks the phone now. That means putting a
notification on it whose tap opens the Shortcuts app on that one
shortcut — nothing here runs anything on an iPhone, because nothing
can. The panel then watches for the answer for about a minute before
leaving it to arrive whenever it arrives.

To have it happen without anyone asking, make an automation **on the
phone**. Apple does not let an automation be handed over the way a
shortcut can: only the person holding the phone can create one. So
the instructions are written where they are needed — as the first
thing inside the reporting shortcut, and folded away under *Have the
phone report by itself* in the panel.

Both are in **your** language, in all fifteen this speaks: the one
you read Home Assistant in, which is not always the one the house
was set up in. The panel says which when it asks for the link, and
the signature covers it, so it is your choice and not a stranger's.
A link made by `ios_shortcuts.inventory_link` from an automation has
nobody reading it, so it uses the server's language unless its
`language` field says otherwise.

On iOS 27 the automation travels inside the file: the reporting
shortcut arrives carrying a nightly one of its own, switched off.
Open it, tick the box, and that is the whole of it — Apple gives no
way to arrive switched on.

On anything older, make it by hand. In the Shortcuts app:
**Automation** → **+** → **Time of Day** → pick a time and *Daily* →
**Next** → **New Blank Automation** → **Run Shortcut**, and choose
the reporting one. Turn **Run Immediately** on and **Notify When
Run** off, or it will ask permission every morning.

An automation on **App → Shortcuts → Is Opened** looks like a way to
make an update run itself, since tapping Add brings that app to the
front. It is not: a run an automation starts has no screen, and the
card that offers to add a shortcut is one. It fails with *ToolKit
client implementation did not implement a ToolDialogHandler*. The
nightly automation is safe for the same reason it is useful — it
shows nothing, and is told nothing unless a button was pressed
minutes before.

The other way round works too — call the action from Home Assistant
on whatever rhythm you like:

```yaml
alias: Ask the iPhone at seven
triggers:
  - trigger: time
    at: "07:00:00"
actions:
  - action: ios_shortcuts.refresh
    data:
      device: 4f2c9a1be7304d6f8a2b1c9e5d730abc  # from Settings → Devices
```

It can also be run by hand on the phone, or by Siri.

### What the sorting does

A shortcut that comes back and reads becomes a recipe: a full row,
with **Install**, **Edit** and **Remove**, like every other. Almost
all of them do.

The few that do not are named at the bottom of the page with the
reason, because the shortcut on the phone has no way to report back
what this end made of what it sent. A name disappears from there as
soon as the shortcut is readable, or deleted from the phone.

Four rules worth stating plainly:

- **Only an administrator's phone is listened to.** The recipe list is
  shared, and installing one off it is done in good faith, so writing
  to it is an administrator's doing wherever it arrives from — the
  panel, or an event off a phone. A report of what is *on* a phone is
  that phone's own business and is kept either way.
- **An edit made here is not overwritten by the phone.** Every
  shortcut comes past on every report, so the copy on the phone would
  otherwise replace yours the next time it ran. Whichever was touched
  last wins; the other is named rather than lost, and installing puts
  them back in step.
- **No action is turned away for being unfamiliar.** Text, speech, a
  pause and a notification are read into something you can edit here;
  everything else an iPhone can do is kept as it arrived, with its own
  settings still editable and anything untouched written back byte for
  byte. Dropping an action this end did not
  recognise would delete it from the phone on the next install, which
  is a far worse answer than leaving it alone. That holds for the
  companion app's other actions too, and for one of its own that
  names something this end cannot place: the shortcut is still a
  recipe, with that action carried rather than understood. *Perform
  action* has been written two ways by two generations of the app;
  both are read, and each is written back the way it came, so an
  older phone is not handed a file it cannot open. Comments
  are kept as written. What is refused is a file that is not a
  shortcut at all, one that never mentions Home Assistant anywhere —
  somebody's medication reminder is not our business — and one past
  the caps below.
- **Nothing here deletes from the phone; the shortcut on the phone
  can.** *Remove* removes the recipe here, and no app may touch the
  Shortcuts library — but a shortcut, running inside that app, may.
  So installing by hand still leaves two copies, the second named
  "Evening 2" by iOS, while the reporting shortcut tidies that up on
  its next run. See *Keeping the phone up to date* below.

This is also the repair for a shortcut built before 0.5.0, which the
Shortcuts app shows as **Unknown Action**: it comes back in the old
shape, is written in the current one, and installing it again replaces
what the app could not read.

## Keeping the phone up to date

Edit a recipe here and the phone is now behind: the panel says so,
and says which ones. Getting them across is one tap on **Update the
shortcuts on this phone** — and then one tap on **Add Shortcut** per
shortcut, which Apple requires and nothing can spare anybody.

What happens between those taps is worth knowing, because it is
shaped entirely by one fact: **tapping Add ends the run that offered
it.** The Shortcuts app comes to the front to show what it has just
added, and whatever was running stops there. Three ways of handing a
file over were tried on a phone — opening its link, handing it to
the Shortcuts app, and the quick-look preview — and all three end
the same way. There is no fourth, and an automation cannot be the
one to offer it either: a run an automation starts has no screen,
and the card that offers to add a shortcut is a screen.

So a run installs one shortcut, and the design is built around that:

1. The phone asks this server what is waiting. It is told **one**,
   and told nothing at all unless somebody pressed the button in the
   last ten minutes.
2. The copy already on the phone is renamed with a mark on the end,
   which frees the real name. This matters more than it sounds: if
   the name is taken, iOS calls the new copy "Evening 2", the old one
   keeps the name the report describes, and the queue can never go
   down however many times anybody taps.
3. The file is fetched and shown. Somebody taps Add, and the run ends.
4. The **next** run finishes the job: the marked copy is deleted, the
   new one takes its folder and its name, and if the add was refused
   instead, the marked one gets its name back. Those deletions are
   gathered so that a run asks once rather than once per shortcut.
   The same pass clears up numbered copies left by any earlier
   version, or by installing one by hand from the panel.
5. Then it reports, which is what takes the installed one off the
   queue, and Home Assistant answers the report with a fresh
   notification while anything is still waiting. So carrying on is a
   tap on the notification and a tap on Add, until the notifications
   stop.

### Putting them back in a folder

A replacement lands where iOS puts any new import, which is not
where the one it replaced lived. Moving it back needs the folder
itself — iOS will not take a folder's name, and handed anything
else the Shortcuts app stops and asks which folder is meant, once
per shortcut.

The folder can only be picked by a person, in the app. So pick it
once, anywhere:

1. open any shortcut on the phone — one of your own will do;
2. add **Move Shortcut**, and choose the folder you want;
3. save it. There is no need to run it.

The next report carries that shortcut here like any other, and the
folder is taken out of it and remembered for that phone. Every
replacement after that goes into it without a question. Delete the
action again afterwards if you like: what was learned is kept.

Skip all of this and nothing breaks — replacements simply stay
wherever they land.

The button carries a **beta** label, and will until it has earned
otherwise. Installing one shortcut at a time from its own row works
without any of this machinery and is the thing to fall back on.

There is no bulk import on iOS, for anybody: Apple stopped letting a
`.shortcut` file be imported from the Files app in iOS 13, and the
`shortcuts://import-shortcut` scheme only accepts links it hosts
itself. A Mac can take thirty files at once and iCloud carries them
to the phone; that is the whole of it.

## From automations and scripts

Four actions return a link:

```yaml
action: ios_shortcuts.link
data:
  shortcut: Lower the blind
response_variable: result
```

`result.link` is a signed, short-lived URL to the built and signed
file. `ios_shortcuts.certificate_link` returns one for the certificate
page, and `ios_shortcuts.inventory_link` — which wants a `device` —
one for the reporting shortcut above. All three are handy for sending
to a phone by notification rather than reading a URL off a screen.

Two more return nothing and put a notification on the phone
themselves. `ios_shortcuts.refresh` sends the tap-to-report one,
which is what **Ask for a fresh report** does — for a rhythm of your
own. `ios_shortcuts.send_update`, which also wants a `device`, sends
the one that starts an update, and refuses if nothing is waiting.

The link-returning ones are useful with the companion app's
notification action:

```yaml
action: notify.mobile_app_iphone
data:
  message: "Tap to install"
  data:
    url: "{{ result.link }}"
```

## HTTP endpoints

All of them live under `/api/ios_shortcuts/` and want an administrator,
except where noted.

| Method | Path | What it does |
| --- | --- | --- |
| `GET` | `status` | Certificate state, identity state, the registered phones, which signer binary runs here |
| `POST` | `status` | Records whether the certificate is trusted, for the whole house |
| `GET` | `devices` | The Apple devices the companion app registered, with what is known about each |
| `PUT` | `devices/{id}` | Sets whether that phone trusts the root; refuses an id that is not one of them |
| `GET` | `definitions` | The stored recipes, each with its list of steps |
| `POST` | `definitions` | Creates one |
| `PUT` | `definitions/{id}` | Replaces one |
| `DELETE` | `definitions/{id}` | Removes one |
| `GET` | `preview/{id}` | The plist that would be sent, in the clear |
| `GET` | `inventory?device={id}` | The one signed reporting shortcut, with its instructions in the server's language |
| `POST` | `refresh` | Notifies that phone, so a tap there runs the reporting shortcut |
| `GET` | `file/{id}` | The signed `.shortcut` — reached by signed link |
| `GET` | `pending/{key}` | The one shortcut waiting for that phone: its name, a tab, a link to its file — reached with the phone's own secret |
| `GET` | `finish/{key}` | The names of the replacements that may be half done, for the tidy-up — same secret |
| `GET` | `install` | The page Safari opens, which fetches the profile — reached by signed link |
| `GET` | `profile` | The certificate profile itself — reached by signed link |

`file`, `install` and `profile` are what the phone opens. Safari
carries no Home Assistant token, so they are reached through a link
Home Assistant signed itself; the signature is checked before the
request ever arrives here. `install` mints the `profile` link it
points at, there and then, against the token the request came in
with.

`pending` and `finish` carry a secret of the phone's own instead —
thirty-two hexadecimal characters, made once, kept in this
integration's storage, never returned to the panel and never logged.
They have to: Home Assistant's signing secret is made in memory at
startup and never written down, so every restart invalidates every
link signed before it, and these two addresses are written into a
shortcut on a phone and expected to work for months. What the secret
buys whoever holds it is the names waiting for one phone and one
signed file link, in the ten minutes after somebody pressed the
button; installing still needs a person to tap Add. Turning that
phone's trust off in the panel throws the secret away.

## The signing binaries

**Nothing to compile, nothing to install.** The integration ships a
small static signer for every architecture Home Assistant runs on —
`amd64`, `aarch64`, `armv7`, `armhf`, `i386` — and picks the right one
at runtime by trying them: the machine name sets the order, each
candidate is asked for its version, and the first that answers is kept.
There is no setting for it, and nothing to tell it about your hardware.

If you would rather run binaries you built yourself — a reasonable
thing to want from a program that signs files on your behalf — the
whole chain is in this repository and the build is short:

```bash
./tools/build-signer/build-all.sh            # all five
./tools/build-signer/build-all.sh aarch64    # or just one
```

It needs Docker, and QEMU for the architectures that are not your own:

```bash
docker run --privileged --rm tonistiigi/binfmt --install all
```

The script writes straight into `custom_components/ios_shortcuts/bin/`,
named `shortcut-sign-<architecture>`. Replacing a binary is exactly
that — drop the file in under that name, make it executable, restart
Home Assistant. Nothing else refers to it.

`tools/build-signer/src/` holds the signer's source, exactly as
compiled: the Dockerfile copies it rather than fetching anything, so
what you read is what runs. `tools/build-signer/SOURCES.md` records
where every line of it came from, which commits are pinned, and the one
32-bit fix the build applies in the open.

That is what makes the check worth running: building here twice gives
**byte-identical binaries**. `custom_components/ios_shortcuts/bin/SHA256SUMS`
holds what this repository shipped, so:

```bash
cd custom_components/ios_shortcuts/bin && sha256sum -c SHA256SUMS
```

after your own rebuild says, in one line, whether the file you were
given came from the source beside it and nothing else.

There is **no CI in this repository**. The binaries are built here,
committed here, and documented here.

## Contributing

Pull requests and issues are welcome. The most useful help, in order:
a shortcut this end refused that it should have kept, wording in a
language you actually speak, and one of the phone's own actions whose
settings are missing or wrong.

This project is MIT licensed — see [LICENSE](LICENSE) — and what you
send is taken under the same terms, so there is nothing to sign and
nobody has to wonder what they gave away.

### Reporting something

Say what Home Assistant and iOS you are on, what you did, and what
happened instead. When the panel refuses something it says why in one
line — quote that line; it names the action and the reason.

**Do not attach a shortcut file.** One holds your entity ids, your
server identifier and often the names of rooms and people. Describe
the action instead, or paste the single plist action with the values
replaced. The same goes for logs: `ios_shortcuts` lines are safe, the
URLs around them are not.

### What is where

| File | What it does |
| --- | --- |
| `api.py` | Every HTTP endpoint, and the signed links |
| `store.py` | What a recipe is, and what is refused before it is stored |
| `builder.py` | A recipe turned into Shortcuts actions |
| `reader.py` | A shortcut off the phone turned back into a recipe |
| `natives.py` + `panel/natives.json` | Which settings each of the phone's own actions takes |
| `signing.py`, `identity.py`, `profile.py`, `prover.py` | The certificate, the signing, and the trust check |
| `page.py` + `page_strings.json` | The install page the phone opens |
| `panel/panel.js` | The whole editor |
| `panel/translations.js` | Its wording, in fifteen languages |
| `panel/actions.js` | What the Shortcuts app calls its own actions |
| `translations/*.json` | Home Assistant's own strings: the config flow, the services |
| `bin/` + `tools/build-signer/` | The signer, and the build that produced it |

### Running it from a clone

Copy or symlink `custom_components/ios_shortcuts` into your Home
Assistant's `config/custom_components/`, restart, and the panel is
served straight from `panel/`.

The panel's files are fetched with `?v=<version>` and Home Assistant
serves them with a year of caching, so **bump `version` in
`manifest.json`** whenever you touch one — otherwise your browser
keeps the old file and the new wording reads as blank labels. A hard
reload does for a quick look; a release needs the bump.

`python3 tools/try-signing.py` builds and signs one shortcut without
Home Assistant at all, which is the fastest way to tell a signing
problem from an integration problem.

### Before you open a pull request

There is no CI here, so run the checks yourself:

```bash
python3 -m py_compile custom_components/ios_shortcuts/*.py
node --check custom_components/ios_shortcuts/panel/panel.js
node --check custom_components/ios_shortcuts/panel/translations.js
node --check custom_components/ios_shortcuts/panel/actions.js
python3 -c "import json;json.load(open('custom_components/ios_shortcuts/panel/natives.json'))"
```

And keep two rules, which are what let this integration install
anywhere: **`requirements` in `manifest.json` stays empty** — nothing
here needs a package Home Assistant does not already have — and
nothing new reaches the Shortcuts file without being bounded in
`store.py` first. A value that comes from a browser and ends up in a
file somebody installs is checked before it gets there, every time.

### Wording

Three places hold it: `panel/translations.js` for the editor,
`translations/*.json` for Home Assistant's own dialogs,
`page_strings.json` for the install page. All three carry the same
fifteen languages, and a key that is missing in one of them falls back
to English — which is to say it looks finished and is not. If you add
a key, add it in all fifteen; if you only speak one of them, fix that
one and say so, and the rest can follow.

### Adding one of the phone's own actions

`panel/natives.json` is a table of `identifier → settings`:

```json
"is.workflow.actions.setvolume": [
  { "k": "WFVolume", "l": "Volume", "t": "number" },
  { "k": "WFVolumeSetting", "l": "Volume Setting", "t": "words" }
]
```

`k` is the key exactly as the Shortcuts app writes it, `l` the label
shown in the editor, and `t` one of `words` (text a variable may be
put inside), `text` (a plain string), `number` (add `"w": 1` for a
whole one), `switch`, or `choice` with its values in `c`.

**Take the key from a real shortcut, not from a guess.** Build the
action on a phone and let the phone report it — the editor then shows
that action carried through, with every setting named exactly as the
file names it. That is the shortest route and it needs nothing but
this integration.

With an unsigned plist in hand, this prints the same thing:

```bash
python3 -c "import plistlib,sys;[print(a['WFWorkflowActionIdentifier'], \
  dict(a['WFWorkflowActionParameters'])) \
  for a in plistlib.load(open(sys.argv[1],'rb'))['WFWorkflowActions']]" shortcut.plist
```

A `.shortcut` shared from an iPhone is a signed archive rather than a
plist, so that command will not read one directly.

A key that a phone wrote is a key a phone reads. A key that sounds
right writes an action that does nothing, and nothing on the phone
will say why. Settings that hold something this end cannot offer — an
album, a content filter, another action's output — are better left out
of the table than half-written: Shortcuts omits every default, so an
action with fewer settings here is still a working action.

### The signing binaries

Please do not commit one. They are built by
`tools/build-signer/build-all.sh` from the source in the same
directory, and `bin/SHA256SUMS` is what says the file in the
repository came from it. A binary without that chain is a binary
nobody can check.

## Credits and licences

- This integration is **MIT licensed**: [LICENSE](LICENSE).
- The signer is [shortcut-sign](https://github.com/0xilis/shortcut-sign)
  by Snoolie K / 0xilis, with libshortcutsign, libNeoAppleArchive, lzfse
  and libzbitmap — all MIT.
- [libplist](https://github.com/libimobiledevice/libplist), LGPL-2.1,
  built from a pinned commit.
- The names the editor shows for Apple's own actions were assembled
  against the public catalogue in
  [viticci/shortcuts-playground-plugin](https://github.com/viticci/shortcuts-playground-plugin),
  which lists the identifiers the Shortcuts app ships with. The names
  themselves are Apple's.
- Which settings each of the phone's own actions takes was assembled
  against the reference in
  [anupml/unqforge](https://github.com/anupml/unqforge), which records,
  action by action, the parameter keys observed in real shortcut files
  and the sort of value each held. The keys are Apple's.
- The idea of generating `.shortcut` files from a server comes from
  [johnpc/shortcuts](https://github.com/johnpc/shortcuts); none of its
  code is used here.
- Apple, iOS, iPhone, Siri and Shortcuts are trademarks of Apple Inc.
  This project is not affiliated with Apple, and is not endorsed by
  Apple. The icon is the Shortcuts app's own, shown to say which app
  this works with — Apple's artwork, not ours, used for that and
  nothing else.
