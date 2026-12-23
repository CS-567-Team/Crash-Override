"""The two public study links, so each app can send the participant to the other one.

`python -m src.backend.main host` writes runtime/links.json when its tunnels are up:
    {"2d": "https://....trycloudflare.com", "vr": "https://....trycloudflare.com"}
Both apps read it on every page load, so restarting the tunnels updates the hand-over
messages without restarting anything else. With no file (a local session), there are no links."""

import json
from pathlib import Path
from urllib.parse import quote

FILE = "links.json"


def read_links(runtime: Path) -> dict:
    try:
        data = json.loads((Path(runtime) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: str(data[key]).rstrip("/") for key in ("2d", "vr") if data.get(key)}


def write_links(runtime: Path, links: dict) -> Path:
    path = Path(runtime) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(links, indent=2) + "\n", encoding="utf-8")
    return path


def participant_link(base: str, participant: str) -> str:
    """The link a participant opens, with their ID already filled in."""
    return f"{base.rstrip('/')}/?pid={quote(participant)}"
