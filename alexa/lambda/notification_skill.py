"""One ASK application for both hosting methods."""
from ask_sdk_core.skill_builder import SkillBuilder

import correlated
from skill_diagnostics import trace


def build_handler(skill_id, ha_url, domain, observe=None):
    if not skill_id.strip():
        raise ValueError("Configure the Alexa skill ID")

    def client(hi):
        return correlated.Client(hi, ha_url, domain, observe=observe)

    builder = SkillBuilder()
    builder.skill_id = skill_id
    builder.add_request_handler(correlated.RequestHandler(client))
    builder.add_exception_handler(correlated.ExceptionHandler())
    return trace(builder.lambda_handler())
