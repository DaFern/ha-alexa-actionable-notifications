# Alexa Actionable Notifications

Ask a question on an Echo and use the spoken answer in Home Assistant. Send a
yes/no, number or duration question, or wait for a choice from a list you supply
at runtime. Set `whisper: true` for a quiet conversation.

This repository contains the **Home Assistant integration**, **Home Assistant
app** and **English Alexa interaction model**. Host the skill on Home
Assistant OS, or use the same skill code on AWS Lambda. Each household creates
its own development skill in the Alexa Developer Console.

**App 0.1.19 and integration 0.1.7 preview:** The protocol, signed HTTP requests and Alexa SDK have offline
tests. Verify the model build and an Echo conversation for your locale.
Version 0.1.0 accepts UK English only. The five-locale guide and handler
must be used together for other English locales.

## Install

Use Home Assistant Core 2026.12 or newer. The **app** hosts the Alexa skill;
the **integration** supplies Home Assistant actions. Choose one skill host:

- **[Home Assistant OS app](alexa/DOCS.md)** (amd64 or aarch64): add
  `https://github.com/DaFern/ha-alexa-actionable-notifications` to the app
  store repositories. Install and start the app, then select **Open Web UI**.
  **Prepare** walks you through both integrations below. You need a public
  HTTPS reverse proxy you can configure. [Set up HTTPS without Nabu Casa](#https-without-nabu-casa).
- **[AWS Lambda](alexa/README.md)**: set up both integrations below, then
  follow the Lambda instructions instead of installing the app. Lambda still
  needs HTTPS access to Home Assistant.

### 1. Alexa Media Player

Install [Alexa Media Player](https://github.com/alandtse/alexa_media_player)
and sign in with the Amazon account registered to your Echo. Check that the
speaker is available and accepts `media_content_type: custom` commands.

[![Install Alexa Media Player in Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=alandtse&repository=alexa_media_player&category=integration)
[![Configure Alexa Media Player](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=alexa_media)

### 2. Alexa Actionable Notifications

<!-- ha-marketplace:exclude-start -->
[![Install Alexa Actionable Notifications in Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=DaFern&repository=ha-alexa-actionable-notifications&category=integration)

As an administrator, connect GitHub if prompted, add the repository and
confirm **Install**. If the button doesn't open your instance, use
**Settings → Marketplace → Add from link**, enter
`DaFern/ha-alexa-actionable-notifications` and select **Integration**.
Marketplace is the built-in successor to HACS. Adding the app repository
alone does not install the integration.
<!-- ha-marketplace:exclude-end -->

Finish setup when prompted. If Home Assistant requests a restart, follow
**Settings → System → Repairs** first. If setup didn't open, use the button
below or **Settings → Devices & services → Add integration → Alexa Actionable
Notifications**. Use `notification helper` or your preferred invocation name.
Keep the entry title the same as that name so the guide can match it.

[![Configure Alexa Actionable Notifications](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=alexa_actionable_notifications)

### 3. Create and test the skill

In Step 3 select **Connect to Amazon** in
the app to [enable model checks or opt into development updates](alexa/DOCS.md#optional-automatic-verification).
For a recognised starter, confirm **Back up and install** to install the model
before Apply. Matching models need no upload. Manual JSON setup is available
under **Set up manually instead**. After setup, expand the status bar to manage the connection.
Automatic is preselected for new connections. Review the permissions before
connecting or choose Ask before updating or Read only. Existing modes are preserved.
Six silent phrase checks test recognition separately from build verification.
See the [Amazon connection privacy notice](PRIVACY.md).
No ASK CLI is required.

Use the same invocation name in the model. Match your Echo's language:
English (Australia, Canada, India, UK or US). Select the Amazon account
region separately when linking. Both hosts require Alexa account linking.
In the app, follow step 7 to enable the skill, link your account, choose
an Echo and tap **Send test**.

## HTTPS without Nabu Casa

This walkthrough uses **Home Assistant OS, DuckDNS and the NGINX Home Assistant
SSL proxy app**. If your own HTTPS address already works, skip to step 5.
Nabu Casa remote access alone cannot forward the skill’s custom path to this app.

1. **Check your connection.** This method needs a public IP address and a router
   that can forward incoming TCP port 443. If your ISP uses carrier-grade NAT,
   ask about a public IP first. Reserve a fixed LAN address for the Home Assistant
   machine. Make a backup and keep a working local login while setting up the proxy.
2. **Get a name and certificate.** Register a name at [DuckDNS](https://www.duckdns.org/).
   In **Settings → Apps → Install app**, install [DuckDNS](https://github.com/home-assistant/addons/blob/master/duckdns/DOCS.md).
   In its Configuration, enter the full domain (for example `my-home.duckdns.org`)
   and your private DuckDNS token. Review and accept the Let's Encrypt terms,
   keep `fullchain.pem` and `privkey.pem`, then save, enable start on boot and
   start the app. Check its logs for successful certificate creation.
3. **Set up the proxy.** Install [NGINX Home Assistant SSL proxy](https://github.com/home-assistant/addons/blob/master/nginx_proxy/DOCS.md#how-to-use).
   Follow its **How to use** instructions for `use_x_forwarded_for` and
   `trusted_proxies` in Home Assistant's existing `http:` section. Trust only the
   proxy address or the documented app network. Validate the configuration and
   restart Home Assistant after changing it. In NGINX, enter your domain without
   `https://`, use the certificate files from step 2, and enable start on boot.
   Start NGINX and check its logs. For a new setup NGINX handles HTTPS; keep
   Home Assistant's own LAN connection on HTTP.
4. **Test remote access.** Forward **TCP 443** on the router to **443** on
   the Home Assistant machine. Do not forward 8123, 8590 or 8099. On your phone
   with Wi-Fi off, open `https://my-home.duckdns.org` in Chrome using your own
   name. Check that the login opens without a certificate warning. Repeat on
   Wi-Fi. If only mobile data works, configure local DNS to point that same
   name to your proxy's LAN address or enable NAT loopback on the router.
5. **Return to the wizard.** In step 2 enter only the HTTPS address, without
   a dashboard path or port. In step 4 expand **Set up the reverse proxy**,
   copy the generated block and follow the [Alexa route instructions](alexa/DOCS.md#https-route).
   This sends only `POST /alexa-notifications` to the skill. Test with the
   wizard in step 7, not by opening the endpoint in a browser.

For Amazon authorisation, sign in to Home Assistant at that HTTPS address in
Chrome, open **Settings → Apps → Alexa Actionable Notifications → Open Web UI**,
expand the status bar and choose **Connect to Amazon**. You can then return to
the Companion app for everyday checks.

## Ask a question in the visual editor

With integration 0.1.7, you can add a question anywhere in an automation
or script. No text helper, event ID, response variable or template is needed.

1. Open **Settings → Automations & scenes**. Open an automation or create
   one and choose when to ask, such as when a door opens.
2. Under **Then do**, select **Add action → Alexa Actionable Notifications**.
3. Choose **Ask a Yes or No question**. Select your **Alexa skill** and
   **Speaker**, then enter a **Question**, such as “Would you like the
   kitchen lights on?”
4. Tick **If they say Yes** and select **Add action → Light → Turn on**.
   Choose your lights. Add more actions here if needed. Leave **If they
   say No** empty to do nothing on a refusal.
5. Optionally set **If nobody answers**. Open **Advanced options** to
   whisper, skip the closing reply, change the 35-second wait or cancel
   when playback starts or a switch turns off.
6. Save. To test just the question, use its **Run action** menu. The
   selected actions really run; try a notification first.

For **Ask a multiple-choice question**, enter a question like “What would
you like to drink?” Under **Answers**, add a **Spoken answer** such as
“Tea” and choose actions under **If they choose this answer**. Save the
answer and repeat for “Coffee”. Alexa reads the list for you. Use one to
five distinct names; avoid numbers, positions like “first”, yes, no, stop
and cancel. The actions stay in Home Assistant.

Only the matching list runs, then the automation continues. **If nobody
answers** is for a timeout after the skill opens. A spoken “stop” or
“cancel”, an invalid reply, a cancelled question or a launch failure
doesn't select a list. Busy speakers and launch errors can fail the step.
Time to answer includes any wait for the speaker and skill startup; it
doesn't extend Alexa's own listening window.

For a custom closing message, select **Skip Alexa’s confirmation** and add
**Speak after a question** to the appropriate answer. For complex templates,
call a saved script from the answer: Home Assistant can render templates
inside action fields before the question is asked.

## Questions that return data

For the script examples below, in **Developer Tools → Actions**, select
**Alexa Actionable Notifications: Ask and wait for a choice**. Select the
integration and the speaker. Use YAML mode to copy the generated
`config_entry_id` and `alexa_device` into the examples. Replace both
example values throughout.

### Wait for a spoken choice

Run this in a script. Say “a cuppa” or “coffee”. Inspect the `drink` variable
in the trace. The action listens before launching the skill and waits for a
matching response.

```yaml
sequence:
  - action: alexa_actionable_notifications.ask_spoken_choice
    data:
      config_entry_id: "REPLACE_WITH_ENTRY_ID"
      alexa_device: media_player.example_echo
      text: "What would you like to drink?"
      whisper: true
      options:
        - id: "tea"
          label: "Tea"
          synonyms:
            - "a cuppa"
        - id: "coffee"
          label: "Coffee"
    response_variable: drink
  - condition: template
    value_template: "{{ drink.status == 'answered' and drink.option_id == 'tea' }}"
  - action: persistent_notification.create
    data:
      message: "Tea was selected."
```

`options` takes 1–5 unique IDs and labels and up to 20 synonyms per option.
Use lowercase IDs starting with a letter, followed by letters, digits or
underscores (64 characters maximum). Labels and aliases must be unambiguous.
Use `read_options: false` if the question already names the choices. `timeout`
defaults to 35 seconds (1–90). Check `status` first: only `answered` includes
`option_id` and `option_label`. Other outcomes include `busy`, `cancelled`,
`invalid_answer`, `timeout`, `error` and `launch_failed`.

### Speak or ask again after an answer

Integration 0.1.6 delivers answers and events immediately. Save or act on the
validated result first. A new question on the same Echo automatically waits
out the remainder of five seconds from the authenticated final reply. Other
Echoes can continue independently. Read-backs and clarifications within the
same conversation do not wait.

For a custom closing line, set `silent_acknowledgement: true` on the question,
then call `speak_follow_up` on the same Echo after the action succeeds:

```yaml
sequence:
  - action: alexa_actionable_notifications.ask_question
    data:
      config_entry_id: "REPLACE_WITH_ENTRY_ID"
      alexa_device: media_player.example_echo
      text: "Would you like the reading light on?"
      silent_acknowledgement: true
    response_variable: answer
  - condition: template
    value_template: "{{ answer.status == 'answered' and answer.event_response == 'ResponseYes' }}"
  - action: light.turn_on
    target:
      entity_id: light.example_reading_light
  - action: alexa_actionable_notifications.speak_follow_up
    data:
      config_entry_id: "REPLACE_WITH_ENTRY_ID"
      alexa_device: media_player.example_echo
      text: "Enjoy your book."
      whisper: true
```

All six question actions accept `silent_acknowledgement` (default `false`).
It needs app 0.1.8 or the corresponding Lambda code; older hosts still
acknowledge answers. It suppresses only the closing line after a delivered
answer, including a final yes or no. Quiet v3 dialogues stay quiet. The
cooldown works with older hosts too and still applies to silent replies.

`speak_follow_up` takes 1–250 characters of plain text. It waits only for
the remaining cooldown, submits speech once, then guards the Echo for another
five seconds. A competing dispatch or an open question makes speech fail
as busy. A waiting question's `timeout` includes any cooldown. For
`send_actionable_notification`, the offer's `ttl` starts at publication.

This timing reduces overlap while Alexa closes a session. It cannot confirm
session closure or playback. Direct `notify.alexa_media` and `play_media`
calls bypass the guard. Use `speak_follow_up` for protected speech; avoid
automatically retrying an uncertain submission.

### Ask a follow-up in the same turn

This uses the v3 dialogue rules. The question and custom
clarification replace the spoken menu and selection acknowledgement. The
caller decides what to do next.

```yaml
action: alexa_actionable_notifications.ask_spoken_choice
data:
  config_entry_id: "REPLACE_WITH_ENTRY_ID"
  alexa_device: media_player.example_echo
  text: "Which beacon should we light, blue or gold?"
  read_options: false
  options:
    - id: "blue"
      label: "Blue"
      synonyms:
        - "ocean light"
    - id: "gold"
      label: "Gold"
      synonyms:
        - "sunlight"
  dialogue:
    reprompt: "Should we light the golden one?"
    "yes": "gold"
    "no": "blue"
    unsure:
    retry_only: true
response_variable: beacon
```

`yes`, `no` and `unsure` each map to an offered ID or an empty value for
no decision. With `retry_only: true`, yes/no mappings apply only after
clarification. An initial refusal cannot become acceptance on retry. Two
unresolved answers end the exchange. For ordinary v2 menus, a pair of IDs
`accept_yes_intent` and `accept_no_intent` opts in to direct yes/no answers.

For adventures, send only the current turn. Keep branch destinations in Home
Assistant and advance only on `answered` with a current `option_id`. The v3
service waits for the bound offer's completion on the requested speaker;
replaying the public event cannot answer it. Leave silence, cancellation and
unresolved answers for a parent to retry, choose or stop. Silence is never No.
An explicit “maybe”, “perhaps” or “I'm not sure” uses `unsure`; leave it empty
to clarify. A fallback intent also gets the supplied clarification once.

Import and build the updated model once per locale to enable
`AMAZON.FallbackIntent`. Changing questions, labels, aliases, mappings or
reprompts needs no model rebuild. Dynamic Entities supply values for
`Selections` (for example “the woods” or “I choose the woods”), not new
utterance patterns. Add samples and rebuild for new sentence frames or
intents. Alexa may still mishear speech or route it to a different intent.

### Wait for yes or no, or a book title

Integration 0.1.4 works with the existing 0.1.3 skill. `ask_question` starts
listening before launch and accepts only the reply to its own offer.

```yaml
action: alexa_actionable_notifications.ask_question
data:
  config_entry_id: "REPLACE_WITH_ENTRY_ID"
  alexa_device: media_player.example_echo
  text: "Would you like a story?"
  require_on: input_boolean.story_time
  cancel_on_playback: media_player.example_music_player
  cancel_on_title_change: true
  timeout: 35
response_variable: answer
```

Only act on `status: answered`. Check `event_response` for `ResponseYes`
or `ResponseNo`. To ask for a book instead, supply `choices` with one to
five distinct titles. A valid selection returns `event_response_type:
ResponseSelect`, the original title in `event_response` and a zero-based
`choice_index`.

The three optional guards cancel if the required entity isn't on, the
other player is playing, or the Echo's title changes. Loss of the Echo,
a superseding offer or an explicit non-answer also cancels the question.
`cancelled`, `busy`, `timeout` and `launch_failed` are never a “no”.

### Receive events instead

In **Developer Tools → Events**, start listening to
`alexa_actionable_notification` **before** sending the following action.
Use a fresh `event_id` for each call. After any cooldown, this action returns
`status: submitted` and `offer_id` without waiting for an answer. Submission
does not confirm playback.

```yaml
action: alexa_actionable_notifications.send_actionable_notification
data:
  config_entry_id: "REPLACE_WITH_ENTRY_ID"
  alexa_device: media_player.example_echo
  event_id: "timer_{{ now().strftime('%Y%m%d%H%M%S%f') }}"
  text: "How many minutes should I wait?"
  ttl: 90
response_variable: submission
```

Match the `event_id` and check `event_response_type` before consuming
`event_response`. For example, saying “five minutes” can return
`ResponseDuration` with `300` seconds; “five” can return `ResponseNumeric`
as a string. Validate numbers and units in the calling automation. Yes and
no return `ResponseYes` and `ResponseNo`. `ResponseSelect` carries a resolved
label; `ResponseNone` is not a negative answer. Cancellation can set
`event_status: cancelled`. A missing answer can also produce **no event**,
so always bound the wait. Date/time input only reprompts.

The legacy `choices` field accepts 1–5 book titles and requires an event ID
of `cb` and 16 lowercase hexadecimal digits. For general choices use
`ask_spoken_choice`, which generates the ID, checks both IDs and returns
the result. Its underlying event uses `ResponseChoice`, the option ID and
`event_status: selected`; v3 also includes the speaker in `target`.

## Ask and confirm in one conversation

Update the app (or redeploy the Lambda code) and install integration 0.1.3 or later,
then restart Home Assistant. The English model is unchanged. Use the standalone
backend for `ask_confirmed_answer`:

```yaml
sequence:
  - action: alexa_actionable_notifications.ask_confirmed_answer
    data:
      config_entry_id: "YOUR_ENTRY_ID"
      alexa_device: media_player.kitchen_echo
      text: "How many minutes?"
      confirmation: "You said {answer} minutes. Is that correct?"
      timeout: 45
    response_variable: reply
  - condition: template
    value_template: "{{ reply.get('status') == 'confirmed' }}"
```

Use `{answer}` exactly once. The default input is a positive number with up
to four integer digits and one decimal place; `reply.number` is a decimal
string. For a choice, name the choices in `text` and pass `options` as for
`ask_spoken_choice`. Alexa reads back the label and returns `reply.option_id`.
Only an explicit Yes intent after the read-back yields `confirmed`. A “no”
returns `declined`. All other outcomes, including timeout, cancellation and
busy, also omit the value. Use the action result to decide whether to save.

The first deadline includes launch. A valid candidate starts a fresh deadline
(1–90 seconds per turn, default 45); Alexa may stop listening sooner. Set
`whisper: true` or pass `quiet_entities` as a list of entity IDs. Home Assistant
checks whether any is on at launch and again before the read-back.

## How it works

Home Assistant asks Alexa Media Player to open a short-lived offer by its
random 32-digit identifier. The skill claims it using the linked account
and sends one reply bound to that account and the Alexa application, user,
device and session. For a confirmed answer the skill first submits a candidate
on this binding; only the final response completes the offer. No speaker mapping or shared helper is required. New
offers on a speaker supersede earlier ones; a second simultaneous waiting
call on that speaker returns `busy`. Restarting clears all offers.

The actions require administrator privileges. Expose only the app's signed
callback route or restrict the Lambda trigger to your skill. Treat anyone near the Echo as a
possible respondent; spoken answers are not proof of identity. Amazon and
your skill host process the question and answer. Home Assistant events and traces
may include the spoken data and Alexa person ID. Keep them out of public logs.

Whispering is off by default. The skill escapes user text and applies the
effect to questions, spoken replies and reprompts. Silent responses stay
silent. For older integrations the skill also recognises a whole-question
`<amazon:effect name="whispered">…</amazon:effect>` wrapper, or a `whisper`
segment in an underscore-separated event ID when the backend supplies no flag.

## Development

Use Python 3.13 in an isolated environment. From the repository root:

```sh
python -m venv .venv
.venv/bin/python -m pip install -r alexa/requirements-app.txt
.venv/bin/python -m unittest discover -s tests -v
```

For [model monitoring and rebuild alerts](alexa/DOCS.md#interaction-model-updates),
the model release history is independent of the app version. Run
`python3 alexa/app/model_release.py` after changing the English model.
Append the reported digest to `alexa/app/model_releases.json` with the next
integer version and a `Rebuild required: …` explanation shown to users.
CI checks history against the base revision and the app image build checks
the bundled model against the latest entry. Require the `interaction-model`
check before merging a release.

The tests use in-memory offers and the ASK SDK, without AWS or a live home.
For the setup wizard, run `node --test tests/wizard.cjs` with Node 22+,
`puppeteer-core` and Chromium (`CHROMIUM` defaults to `/usr/bin/chromium`).
These browser tests intercept requests and simulate Home Assistant responses.

Keep the two `spoken_choice_contract.py` copies identical so each package
can be installed separately. Test on a development Home Assistant instance
before deployment: verify both actions, cancellation, speaker selection,
whispering and expiry. Alexa recognition varies by device and locale.

The one-use transport and choice handlers come from DaFern's Music Assistant
Chapters and Adventures projects. The event vocabulary is compatible with
[Alexa Actions](https://github.com/keatontaylor/alexa-actions). This project
ships its own skill implementation. [MIT licence](LICENSE); external packages
retain their own licences.
