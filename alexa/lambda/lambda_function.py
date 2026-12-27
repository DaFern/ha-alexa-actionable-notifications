"""Standalone private ASK entry point. Use account linking, never a shared credential."""
import os

from ask_sdk_core.skill_builder import SkillBuilder

import correlated


def client(hi):
    return correlated.Client(hi, os.environ["HA_URL"], os.getenv(
        "HA_DOMAIN", "alexa_actionable_notifications"))


builder = SkillBuilder()
builder.skill_id = os.environ["ASK_SKILL_ID"]
if not builder.skill_id.strip():
    raise ValueError("Configure ASK_SKILL_ID")
builder.add_request_handler(correlated.RequestHandler(client))
builder.add_exception_handler(correlated.ExceptionHandler())
lambda_handler = builder.lambda_handler()
