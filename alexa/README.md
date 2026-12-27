# Set up the English skill on AWS Lambda

For Home Assistant OS, see the [guided Home Assistant app setup](DOCS.md)
instead. The app and Lambda use the same skill handlers and model.

Use the Amazon account associated with the Echo. You need an Amazon Developer
account, AWS Lambda, and a Home Assistant HTTPS origin reachable from Lambda
and Amazon on port 443 with a publicly trusted certificate. This is a private,
self-hosted development skill. AWS charges may apply.

## 1. Create the skill

In the [Alexa Developer Console](https://developer.amazon.com/alexa/console/ask),
choose the Echo's language: English (Australia, Canada, India, UK or US).
Choose **Other → Custom → Provision your own → Start from Scratch**.
Review the settings and create the skill. In **Build**, select the same
locale and open **Interaction Model → JSON Editor**. Import the
[shared English model](interactionModels/custom/en-GB.json). The console
locale determines the language, not the filename. If you change
`invocationName`, use the same value in the integration. Save and build
for each selected locale and verify on an Echo. Use the matching handler
from this checkout; version 0.1.0 only accepts `en-GB`. Copy the skill ID.

## 2. Package and deploy

From the repository root on Linux with Python 3.13 and `zip`, use a fresh
build directory. The Python files and packages must be at the archive root.

```sh
mkdir -p build
mkdir build/lambda
python3.13 -m pip install --target build/lambda -r alexa/lambda/requirements.txt
cp alexa/lambda/*.py build/lambda/
cd build/lambda
zip -qr ../notification-helper.zip .
```

Create a Python 3.13 Lambda function in an Alexa-supported region (for
English UK, **EU (Ireland)**). Use a basic execution role, set the handler
to `lambda_function.lambda_handler`, and upload `build/notification-helper.zip`.
Use an 8-second timeout. In **Configuration → Environment variables** set:

| Variable | Value |
| --- | --- |
| `HA_URL` | Your HTTPS origin, e.g. `https://ha.example.org`, without a path |
| `ASK_SKILL_ID` | The exact ID from the developer console |
| `HA_DOMAIN` | Leave unset for `alexa_actionable_notifications` |

Add an **Alexa Skills Kit** trigger with **Skill ID verification** enabled
and the same skill ID. In the Alexa console choose **Endpoint → AWS Lambda
ARN**, enter the ARN for your function, and save. Keep request logging off.

For an existing installation still sending through Music Assistant Chapters
or Adventures, set `HA_DOMAIN` to `music_assistant_chapters` or `adventures`
respectively and keep that skill's invocation name. Each Lambda deployment
talks to **one** backend. Deploy separately for different backends; the skill
never retries against another domain. A v3 dialogue requires a v3 backend.

## 3. Link the account

Under **Account Linking**, use the authorization code grant. Follow the
[Home Assistant custom skill account linking instructions](https://www.home-assistant.io/integrations/alexa.intent/)
for regional settings. Configure:

- Authorization URI: your `HA_URL` followed by `/auth/authorize`.
- Access token URI: your `HA_URL` followed by `/auth/token`.
- Client ID by Amazon account region (independent of the Echo language):
  North America `https://pitangui.amazon.com/`, Europe / India
  `https://layla.amazon.com/`, Far East including Australia
  `https://alexa.amazon.co.jp/`. Keep the trailing slash.
- Use credentials in the request body and the `intent` scope. Complete the
  client secret field in the console as described in the linked instructions.

Enable **Development** testing in the skill console. In the Alexa app find
the skill under **Your Skills → Dev**, enable it and sign in to Home
Assistant with an administrator account. This gives the skill access as that
user; deploy only to a Lambda you control. The skill calls Home Assistant's
authenticated services directly. No `intent_script` or static access token
is needed.

## 4. Verify

Use the [choice example](../README.md#try-a-question) first. Opening the
skill by voice alone has no pending offer and ends the session. If a question
doesn't arrive, check the speaker, locale, skill invocation name and account
linking. If the offer is unavailable, verify the model's `OpenOffer` slot,
the backend domain and expiry; a changed or reused identifier is rejected.
If the normal turn works, compare `whisper: true` and `whisper: false`,
then try the dialogue example with “I'm not sure” followed by “yes”.
