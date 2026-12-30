# Host Alexa Actionable Notifications on Home Assistant OS

The app runs the skill backend on your Home Assistant machine. It needs no NAS
container or AWS Lambda. Amazon still handles speech recognition, the skill
registration and account linking. Use a private development skill.

## Before you start

- Home Assistant OS with Core 2026.12 or newer, on amd64 or aarch64.
- Home Assistant administrator access. Marketplace may ask you to connect
  GitHub to add a custom repository.
- A public Home Assistant HTTPS address on port 443, with a trusted certificate
  and control of the reverse proxy. The app must also reach that address from
  inside your network. If necessary use split DNS. A remote access URL alone
  does not provide a route to the app. [Set up HTTPS without Nabu Casa](https://github.com/DaFern/ha-alexa-actionable-notifications/blob/main/README.md#https-without-nabu-casa).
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
4. In **1 · Prepare**, set up [Alexa Media Player and the companion integration](https://github.com/DaFern/ha-alexa-actionable-notifications#install).
   The guide opens Marketplace for missing integrations and offers **Configure**
   for ones already installed. Confirm each installation in Home Assistant.
   Sign in to Alexa Media Player with the account registered to your Echo.
   Use `notification helper` or your chosen invocation name for the companion.
   If a restart is requested, follow **Settings → System → Repairs** and
   reopen the guide. Checks refresh when you return; you can also select
   **Check again**. New standalone setups need both integrations loaded and
   at least one available Echo. The check reads Home Assistant's account
   and speaker status; the actual voice test comes in step 7.
5. Keep the guide open while saving the model, endpoint
   and account linking settings in the [Alexa Developer Console](https://developer.amazon.com/alexa/console/ask).
   Closing the guide discards unsaved edits. On local HTTP the browser may
   block automatic copying. If prompted, use Ctrl+C, ⌘C or the touch Copy menu.
6. Review the settings in step 6, then click **Save configuration & restart
   app**. This interrupts active questions, not Home Assistant Core. Keep the
   guide open. It checks for a new app process with the same settings and
   a running listener before moving to step 7. If confirmation fails, inspect
   **Settings → Apps → Alexa Actionable Notifications → Configuration** before
   retrying. If necessary use **Advanced** to copy the settings into **Edit in
   YAML**, save, restart the app and reopen the guide.
7. Follow the linking and testing steps below. Enable **Start on boot** and
   **Watchdog** if desired. The watchdog checks the local listeners, not Alexa.

## Create the skill and build the model

1. In **Skills → Create Skill**, enter `Alexa Actionable Notifications` as the
   display name. Choose the primary locale shown in the guide for your Echo.
2. Select **Other → Custom → Provision your own**, then **Start from Scratch**.
   Check the review page against the guide, click **Create Skill** and wait
   for the initial build. The app provides the hosting.
3. In **Skills → View Skill ID**, copy the new ID into the guide. Enter your
   public Home Assistant address. Check the spoken invocation name against
   your integration. The guide uses the integration entry title for new setups.
4. In Step 3 [connect to Amazon](#optional-automatic-verification) over HTTPS.
   If the model matches, continue. For a recognised empty or Hello World
   starter, review the skill ID, language and invocation name and confirm
   **Back up and install**. This changes the development skill immediately,
   before Step 6 activates the endpoint. Wait for the import and checks.
   Both write modes require this confirmation. If Amazon omits build status,
   a readable starter with a strong revision can still be installed; this
   does not establish a baseline for unattended updates.
5. For Read only, missing locales or unrecognised models, review existing
   edits first. Add the locale in Amazon if needed. Expand **Set up manually
   instead** and download the JSON. In **Build**, select the matching locale,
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
| `backend` | The guide uses `alexa_actionable_notifications` automatically on new installations and preserves the existing value on upgrades. |
| `model_locale` | English locale to monitor. Set in step 2 and save in step 6, or select it in Configuration. |
| `smapi_client_id`, `smapi_client_secret`, `smapi_refresh_token` | Legacy manual credentials. New connections use the wizard instead. |

One app instance serves one skill and one backend. Keep the original invocation
name when moving a compatible skill from Lambda. There is no fallback to another
integration. The sending action controls whispering for each question.

## Interaction model updates

The model has its own version. Version 1 is the model with `AMAZON.FallbackIntent`
already supplied by app 0.1.9. If you built that JSON successfully, confirm it
once in the guide. Existing installations need to select their language first.
Only the selected locale is checked; repeat the console build for any others you use.

New model versions raise a banner and a persistent Home Assistant notification.
Open the app web UI, expand **Model download and rebuild instructions**, review
any custom edits and follow the steps for your existing development skill.
Downloading does not confirm a build. Without automatic checks, confirm only
after **Full Build Successful**. Confirmation is local to the active skill,
invocation name, language and model version. App-only updates keep it.
No publishing is required.

### Optional automatic verification

1. Open Home Assistant over HTTPS in a browser. In Step 3, or in the
   expandable status bar after setup, select **Connect to Amazon**.
   The bar stays collapsed until you open it. **Healthy** means the model
   matches, the sample phrases passed and the build was verified by Amazon or
   confirmed manually for that revision. Expand it to see which.
2. In the [Login with Amazon console](https://developer.amazon.com/loginwithamazon/console/site/lwa/overview.html)
   create a separate security profile. In **General**, enter the URL of your
   privacy notice. If the [project notice](https://github.com/DaFern/ha-alexa-actionable-notifications/blob/main/PRIVACY.md)
   describes your installation, copy its URL from **Amazon security profile · Both URLs**.
   This section stays available after connection. In **Web Settings → Edit**, add the
   wizard's exact **Allowed Return URL** (not Allowed Origins). Save. If Edit
   is off-screen in Chrome, switch to Desktop site and scroll right. Use
   this profile's Client ID and Client Secret, not the step 5 values.
3. Enter the Client ID, review the update mode (below), choose **Prepare Amazon sign-in**,
   then **Sign in with Amazon**. Sign in as the developer who owns the skill.
4. On Amazon's ask-cli page, copy the **entire address bar URL**, not just the
   displayed code. Ignore the terminal prompt. Paste the URL and the profile's Client Secret into the same
   wizard tab within ten minutes. Check the mode on the final Connect button
   (for example **Connect and enable automatic updates**). The URL is
   sensitive and single-use. No CLI, new public route or app restart is needed.
   If the page expired or you declined consent, start a fresh sign-in.

The app exchanges the code with Amazon using PKCE, saves the profile and
refresh token in private app data, and obtains fresh access tokens on demand.
Protect backups accordingly. Checks run on startup and every six hours, every minute
   during builds, and after 15 minutes if unverified. **Check now** requests
   a background check. The button shows progress and counts down the 30 seconds
   after completion. The result includes the check time and, on failure, the
   affected step, HTTP status and recognised error code when available.
   A language or model error does not require a new sign-in. Allow outbound HTTPS to
   `api.amazon.com` and `api.amazonalexa.com`.

If Amazon omits usable model status from the filtered response, the app
requests full skill status. If build evidence is unavailable, an independent
download can show whether the contents match, but cannot verify the build
or authorise an update. The wizard shows connection, model match and build
evidence separately. It retries missing build status every 15 minutes.
For matching content with a usable revision, a previous Amazon confirmation
for that revision is labelled as historical. Alternatively, after checking
Full Build Successful for the latest edit in Amazon Build History, you can
confirm manually while connected. This records only your own confirmation
for that exact revision. It never creates an automatic update baseline.
Amazon confirmation takes over automatically when build evidence returns.
Diagnostics report only known fields and types.

When the model matches, **Alexa skill health** shows six silent
[Utterance Profiler](https://developer.amazon.com/en-US/docs/alexa/smapi/utterance-profiler-api.html)
checks. These test Yes, No, a number, a duration and two audiobook commands.
They do not invoke the skill or use an Echo. **Check now** repeats the tests;
background checks reuse results for the same revision for up to six hours.
If Amazon refuses profiling, the app shows it separately without changing
permissions. Passing the examples does not prove a particular revision built
or enable automatic writes. See **Advanced diagnostics** for missing build status.

The app reads the development model and checks its revision against the
successful build for that locale, then compares the contents including your
invocation name. A different model can also mean custom edits. Missing evidence
or a connection error leaves the status unverified and keeps outstanding warnings.
**Manage connection → Disconnect** removes the wizard credentials locally and restores manual
checks. Revoke access separately at Amazon if no longer needed. Existing
0.1.10 credentials work until disconnected. A wizard connection or disconnect
takes precedence over legacy settings, even after restart; remove old `smapi_`
values separately from Configuration.

### Development model updates (preview)

New connections preselect **Automatic**. Existing permissions and saved modes
are unchanged. Legacy connections without a chosen mode stay read-only.

- **Read only** requests
  `alexa::ask:skills:read` and `alexa::ask:models:read`. It checks and alerts only.
- **Ask before updating** offers **Update Amazon model** when a successfully
  built model differs. Review the development model in Amazon first. Confirming
  replaces that locale's model, including any custom edits.
- **Automatic** updates only when the bundled model version increases and
  Amazon still matches the last verified version for this skill, locale and
  invocation. Connect while the current model matches to establish that baseline.
  Unknown or customised versions require approval. An invocation mismatch
  blocks replacement. Failed builds need attention in Amazon Build History.

Both write modes request `alexa::ask:skills:readwrite` and
`alexa::ask:models:readwrite`. These permissions extend beyond one skill and
include certification operations. The app only updates the configured
development skill. It never submits or publishes. Disconnect and reconnect
to change modes. Use HTTPS for sign-in and approval; viewing status and
requesting checks still work from the local Companion app. In Automatic
mode any check can start an eligible update.

The app exports the development package, checks the model again, saves the
original ZIP privately in `/data/model-monitor/before-<locale>-*.zip`, then
uploads via Amazon S3 and imports the package with the export's `If-Match`
revision. Allow outbound HTTPS to Amazon S3. Other files are copied unchanged.
Backups may contain sensitive skill settings; keep app backups private.
Once Amazon returns an import job reference, the app saves it privately
and resumes polling after restarts. Package success, selected language
success and build verification are separate. Missing language results
are shown explicitly. Uncertain imports are never automatically replayed.
Only a matching model and successful build revision confirm completion.
If an import times out, inspect Build History and use **Check now** before
approving another attempt. Disconnect cannot undo an import already sent.
Use the manual download instructions if Amazon refuses package access.

## HTTPS route

Forward exactly `POST /alexa-notifications` to the app on **8590**, preserving
the raw body, `Content-Type`, `Signature-256` and `SignatureCertChainUrl`.
Keep `/auth/authorize`, `/auth/token` and `/api/` pointing at Home Assistant.
Never expose the guide on **8099**. Only administrator ingress accepts setup
writes. The app uses Supervisor's self API to check, save and read back its
own settings and request its own restart. It needs no manager role. The check
for pending edits is best effort; avoid editing Configuration simultaneously.

For NGINX on the Supervisor network, copy the guide's `location` block into
the existing Home Assistant HTTPS `server` block. It uses the app's internal
hostname. Leave the host port disabled. Check name resolution and validate
the NGINX configuration before reloading. If the proxy starts before the app
or caches an old address, check its DNS settings.

For the NGINX Home Assistant SSL proxy app, enable `customize.active`. With
the default `customize.default` pattern, put the block in
`/share/nginx_proxy_default_alexa_notifications.conf` on the **share** volume,
not a subfolder of the Home Assistant configuration directory.

In Amazon's **Build → Endpoint → HTTPS**, paste the generated URL into
**Default Region**. For a trusted certificate issued to the exact hostname
(such as a typical Duck DNS / Let's Encrypt installation), choose the first
trusted certificate authority option. Choose wildcard only for a wildcard
certificate. Leave optional regions blank and click **Save**.

For a separate reverse proxy, map container port 8590 to a private host port
in the app's Network settings. Point the proxy at that host and port over a
trusted private network. Restrict access to the proxy and never expose the
plain HTTP port directly. Avoid request-body logging: signed requests can
include the linked user's access token. The app checks Amazon's certificate
chain, signature, timestamp and skill ID, and rejects repeated request IDs
in memory. It needs outbound HTTPS to Amazon S3 and Home Assistant.

## Link and verify

Use the [account linking instructions](https://github.com/DaFern/ha-alexa-actionable-notifications/blob/main/alexa/README.md#3-link-the-account)
with the guide's regional URLs. In step 5, select the region of the Amazon
account separately from the Echo language. Copy the complete Client ID,
including the final slash. The region is a console-only choice. The linked
account needs administrator rights for these actions. Only link to a backend
you control. Keep account-linking secrets out of app configuration.

Amazon requires a Client Secret but Home Assistant doesn't validate it. Generate
one in step 5 and copy it to Amazon before leaving the step. It is generated
locally, never submitted to the app and not needed again once saved in Amazon.
Select **Auth Code Grant**, **Credentials in request body**, and scope `intent`.
Leave Domain List and Default Access Token Expiration Time blank. Save.

In step 7:

1. In the Alexa Developer Console, open **Test** and set skill testing to
   **Development**. In the Alexa mobile app, open **More → Skills & Games →
   Your Skills → Dev**, choose **Alexa Actionable Notifications** and tap
   **Enable to Use** (or **Settings → Link Account** if already enabled).
2. Check the sign-in address, sign in to Home Assistant as an administrator
   and wait for Alexa to confirm the link.
3. Choose an Echo and tap **Send test**. Answer “tea” or “coffee” and check
   the result in the guide. The browser remembers the Echo. To test a quieter
   question, turn on **Whisper** and send another test.
4. Review the connection checks. They refresh after each test and show the
   first signed request, question claim and delivered answer since startup.
   A green check can reflect an earlier test. Use the result above the checks
   for the latest answer.

### Troubleshooting

App 0.1.9 and the corresponding Lambda code accept numbers from `value` or
`slotValue` of type `Simple`. Two different values or a list are not a
single answer. Check the app's **Log** tab or Lambda's CloudWatch logs for
`notification_skill` summaries around the time of the question:

- `turn=open ha=claimed` (with other fields in between) means the skill
  obtained the question. Look for a separate `turn=number` or `turn=fallback`.
  No second summary means there is no evidence of a completed second request.
- `number=legacy`, `nested` or `both` identifies the input format. `missing`,
  `invalid`, `unsupported` or `conflict` means no number was submitted.
- `ha=confirming` means a read-back is pending. `action=reply ha=delivered`
  means Home Assistant accepted the answer. It does not verify that a
  downstream script saved anything or that the Echo closed its session.
- `ha=transport_error` leaves delivery uncertain. Check Home Assistant before
  repeating the action. `result=verification_failed` means the app rejected
  a callback before dispatch; these warnings are limited to one per minute.

`session` describes what the skill asked Alexa to do; `ms` measures handler
time. These summaries omit questions, answers, identifiers and credentials.

- **Prepare** checks for a loaded Alexa Media Player account and available
  individual Echo speakers, excluding groups and Fire TV devices. Check
  **Settings → Devices & services** for account or setup errors. If you
  renamed the companion entry, restore its original invocation name as its
  title. If the checks are unavailable, wait for Core to finish starting
  and select **Check again**.
- **App configured** confirms only local settings. An unsigned JSON POST
  containing `{}` should return **400**. A **502** usually means the proxy
  cannot reach the app. A normal browser GET is not a valid skill request.
- If the picker is unavailable, open **Try a question manually in Developer
  Tools** in step 7. Opening the skill by voice alone has no pending question.
- If no question plays, check the invocation name, locale, model build, skill
  ID, clock and account link. If the question is unavailable, also check the
  backend and the app's ability to reach `ha_url`.

To switch back to an existing Lambda deployment, restore its verified ARN in
the skill's Endpoint settings, test it, then remove the proxy route and stop
the app.
