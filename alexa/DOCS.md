# Host Alexa Actionable Notifications on Home Assistant OS

The app runs the skill backend on your Home Assistant machine. It needs no NAS
container or AWS Lambda. Amazon still handles speech recognition, the skill
registration and account linking. Use a private development skill.

## Before you start

- Home Assistant OS with Core 2026.12 or newer, on amd64 or aarch64.
- [Install the integration and Alexa Media Player](https://github.com/DaFern/ha-alexa-actionable-notifications#install).
  Installing the custom integration requires a Home Assistant restart.
- A public Home Assistant HTTPS address on port 443, with a trusted certificate
  and control of the reverse proxy. The app must also reach that address from
  inside your network. If necessary use split DNS. A remote access URL alone
  does not provide a route to the app.
- An Amazon Developer account associated with your Echo.
- Check **Alexa app → Devices → your Echo → Settings → Language**. Match the
  full device language, even if your address or browser language differs.
  The five-locale preview accepts English (Australia `en-AU`, Canada `en-CA`,
  India `en-IN`, UK `en-GB` or US `en-US`). Version 0.1.0 only accepts `en-GB`.

## Install and open the guide

1. Open **Settings → Apps → Install app**. From the store's **⋮ → Repositories**,
   add `https://github.com/DaFern/ha-alexa-actionable-notifications`.
2. Install **Alexa Actionable Notifications**. Supervisor builds the image on
   your machine; the first install needs internet access and can take a few minutes.
3. Start the app with its defaults. Choose **Open Web UI**. The guide works
   before setup; the Alexa route returns HTTP 503 until configured.
4. Follow the five steps. The guide generates an English model, endpoint,
   NGINX snippet, account linking URLs and app settings. You save the model
   and skill settings in the [Alexa Developer Console](https://developer.amazon.com/alexa/console/ask).
   Copy the generated app settings into **Configuration → Edit in YAML**,
   save and restart the app. In-progress edits are lost if you close the guide.
5. Reopen the guide to check the saved settings. Enable **Start on boot** and
   **Watchdog** if desired. The watchdog checks the local listeners, not Alexa.

## Create the skill and build the model

1. In **Skills → Create Skill**, enter `Alexa Actionable Notifications` as the
   display name. Choose the primary locale shown in the guide for your Echo.
2. Select **Other → Custom → Provision your own**, then **Start from Scratch**.
   Check the review page against the guide, click **Create Skill** and wait
   for the initial build. The app provides the hosting.
3. In **Skills → View Skill ID**, copy the new ID into the guide. Enter your
   public Home Assistant address, spoken invocation name and sending integration.
4. Download the JSON in step 2. In **Build**, select the matching locale,
   open **Interaction Model → JSON Editor**, upload, **Save Model**, then
   **Build Model**. Wait for success. Alexa uses the console locale, not the
   filename. All five locales share English phrases and slots. For another
   listed locale, add it to the skill, upload and build again. Verify each
   model with Amazon and a real Echo; offline tests cannot confirm recognition.

## Configuration

| Option | Meaning |
| --- | --- |
| `skill_id` | Exact `amzn1.ask.skill.…` ID from the Alexa Developer Console. |
| `ha_url` | Home Assistant HTTPS origin, e.g. `https://ha.example.org`. No path or credentials. |
| `invocation_name` | Must match the integration and built model. Default: `notification helper`. Rebuild the model if changed. |
| `backend` | `alexa_actionable_notifications` by default. Select `music_assistant_chapters` or `adventures` if that integration sends your questions. |

One app instance serves one skill and one backend. Keep the original invocation
name when moving a compatible skill from Lambda. There is no fallback to another
integration. The sending action controls whispering for each question.

## HTTPS route

Forward exactly `POST /alexa-notifications` to the app on **8590**, preserving
the raw body, `Content-Type`, `Signature-256` and `SignatureCertChainUrl`.
Keep `/auth/authorize`, `/auth/token` and `/api/` pointing at Home Assistant.
Never expose the guide on **8099**. No Supervisor API access is needed.

For NGINX on the Supervisor network, copy the guide's `location` block into
the existing Home Assistant HTTPS `server` block. It uses the app's internal
hostname. Leave the host port disabled. Check name resolution and validate
the NGINX configuration before reloading. If the proxy starts before the app
or caches an old address, check its DNS settings.

For a separate reverse proxy, map container port 8590 to a private host port
in the app's Network settings. Point the proxy at that host and port over a
trusted private network. Restrict access to the proxy and never expose the
plain HTTP port directly. Avoid request-body logging: signed requests can
include the linked user's access token. The app checks Amazon's certificate
chain, signature, timestamp and skill ID, and rejects repeated request IDs
in memory. It needs outbound HTTPS to Amazon S3 and Home Assistant.

## Link and verify

Use the [account linking instructions](https://github.com/DaFern/ha-alexa-actionable-notifications/blob/main/alexa/README.md#3-link-the-account)
with the guide's regional URLs. In step 4, select the region of the Amazon
account separately from the Echo language. Copy the complete Client ID,
including the final slash. The locale and region guide your console choices;
neither is an app configuration key. The linked account needs administrator rights
for these actions. Only link to a backend you control. No long-lived access
token or client secret belongs in the app configuration.

- **App configured** confirms only local settings. An unsigned JSON POST
  containing `{}` should return **400**. A **502** usually means the proxy
  cannot reach the app. A normal browser GET is not a valid skill request.
- Enable **Development** testing, then enable and link the skill in the Alexa
  mobile app. Start a [test question](https://github.com/DaFern/ha-alexa-actionable-notifications#try-a-question)
  from Home Assistant. Opening the skill by voice alone has no pending question.
  Check the answer, then repeat with `whisper: true`.
- If no question plays, check the invocation name, locale, model build, skill
  ID, clock and account link. If the question is unavailable, also check the
  backend and the app's ability to reach `ha_url`.

To switch back to an existing Lambda deployment, restore its verified ARN in
the skill's Endpoint settings, test it, then remove the proxy route and stop
the app.
