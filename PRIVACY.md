# Alexa Actionable Notifications — Amazon connection privacy notice

This notice covers the optional Login with Amazon connection in the
self-hosted Alexa Actionable Notifications app for Home Assistant. The
operator of your Home Assistant installation controls the app and its data.

## What you authorise

Sign in on Amazon’s site as the developer who owns the skill. Amazon handles
your password. The app uses your security profile’s client ID and secret,
a single-use authorisation code and Amazon tokens to access Alexa developer
services. It does not request your Amazon shopping history or address book.

- **Read only** requests skill and model read access. The app checks the
  configured development skill’s build status, revision and interaction model
  against the model bundled with the app.
- **Ask before updating** and **Automatic** request skill and model read/write
  permissions. Amazon’s grant is broader than one skill and can include
  certification operations. The app uses it to export, back up and re-import
  the configured development package with the selected language model
  replaced. It does not submit or publish skills. Ask mode requires approval
  for each update. Automatic mode can install new model versions without
  another prompt when the previously verified model still matches.

Automatic is preselected for new connections. All modes can send six fixed
English examples to Amazon's Utterance Profiler for the development skill.
They use no microphone, recordings, personal answers or adventure content.
The app stores the import job reference in private app data to resume
status checks after restarts.

## Where data goes

The setup browser sends the profile details and returned authorisation URL
to your Home Assistant app. Use HTTPS and keep the URL private; your browser
history or clipboard may retain it. The app exchanges credentials directly
with Amazon and sends skill identifiers and language information to Amazon’s
developer APIs. Updates transfer the full package, which may contain private
skill settings, through Amazon S3. Amazon processes this data under its own
privacy terms. Model checks do not send household conversations or Home
Assistant recordings to the project maintainer.

The app stores the connection, including the client secret and refresh token,
in private app data to perform background checks. It keeps verification
state and can send build notices to Home Assistant. Original package ZIPs
are retained locally after update attempts. Anyone with access to app data
or installation backups may have access to sensitive information. Protect
those backups. Opening this notice on GitHub is subject to
[GitHub’s privacy statement](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement).

## Your choices and deletion

Connecting is optional. You can download and build the model manually.
**Disconnect** removes the saved wizard credentials locally and stops future
checks using them. Revoke the profile’s authorisation separately in your
Amazon account under **Login with Amazon**. Disconnect does not cancel an
import already submitted, erase verification history, remove package copies
or clear legacy credentials in app configuration. Remove legacy settings
separately. Ask your installation administrator to remove retained app data
and backups when no longer needed.

This developer connection is separate from linking an Alexa voice skill
to Home Assistant. For questions about your data, contact your installation
administrator. For software questions, use the
[project issue tracker](https://github.com/DaFern/ha-alexa-actionable-notifications/issues)
without sharing credentials, returned URLs or private skill data.
