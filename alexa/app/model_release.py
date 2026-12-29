"""Build gate and runtime identity for the shared English interaction model."""
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODEL = HERE.parent / "interactionModels/custom/en-GB.json"
RELEASES = HERE / "model_releases.json"


def digest(model):
    return hashlib.sha256(json.dumps(model, sort_keys=True).encode()).hexdigest()


def validate(model, releases, previous=()):
    if not releases or releases[:len(previous)] != list(previous):
        raise ValueError("Model release history is append-only")
    for version, entry in enumerate(releases, 1):
        if entry["version"] != version or not entry["notice"].strip():
            raise ValueError("Increment the model version and document the change")
        if version > 1 and (not entry["notice"].startswith("Rebuild required: ")
                            or not entry["notice"].split(":", 1)[1].strip()
                            or entry["sha256"] == releases[version - 2]["sha256"]):
            raise ValueError("Document why the new model requires an Amazon rebuild")
    if releases[-1]["sha256"] != digest(model):
        raise ValueError(f"Append a model release with sha256 {digest(model)} and rebuild notice")


if __name__ == "__main__":
    import sys

    previous = json.loads(Path(sys.argv[1]).read_text()) if len(sys.argv) > 1 else []
    validate(json.loads(MODEL.read_text()), json.loads(RELEASES.read_text()), previous)
