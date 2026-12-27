"""AWS Lambda entry point for the same skill as the Home Assistant app."""
import os

from notification_skill import build_handler

lambda_handler = build_handler(
    os.environ["ASK_SKILL_ID"], os.environ["HA_URL"],
    os.getenv("HA_DOMAIN", "alexa_actionable_notifications"),
)
