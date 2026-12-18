"""Demo pitch emails: a template the artist edits, filled with each label's data.

The template is plain text; an optional first line ``Subject: ...`` gives the subject.
Variables use ``${name}`` and unknown ones are left as typed (nothing is lost):

* ``${label}``: the label's name;
* ``${example_release}``: one of its recent releases in the configured styles
  ("Artist - Title (2025)"), or the release its fans own most;
* ``${fans}``: how many of the artist's supporters buy the label;
* ``${artist}``, ``${city}``, ``${latest_release}``, ``${links}``: from ``config.yaml``.

Pure functions: the dashboard shows the result and a ``mailto:`` link.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from string import Template
from urllib.parse import quote

from label_scout.aggregate import LabelGroups, is_scene_release
from label_scout.config import Config
from label_scout.models import LabelSignals
from label_scout.normalize import clean_label_name

SUBJECT_PREFIX = "subject:"

DEFAULT_TEMPLATE = """Subject: Demo for ${label} - ${artist}
Hi ${label} team,

I'm ${artist}, a producer from ${city}. I've been following ${label} for a while, and \
${example_release} is very close to the sound I'm working on.

Here are a few unreleased tracks I think could fit the label:
[private link to the tracks]

My latest release: ${latest_release}
${links}

Thanks a lot for listening,
${artist}
"""


@dataclass(frozen=True)
class Pitch:
    """A rendered email."""

    subject: str
    body: str


def pitch_context(signals: LabelSignals, groups: LabelGroups, config: Config) -> dict[str, str]:
    """Values of the template variables for one label."""
    artist = config.artist
    return {
        "label": signals.display_name,
        "example_release": example_release(signals.key, groups, config),
        "fans": str(signals.fan_overlap),
        "artist": artist.name,
        "city": artist.city,
        "latest_release": artist.latest_release,
        "links": "\n".join(f"{name}: {url}" for name, url in artist.links.items()),
    }


def example_release(key: str, groups: LabelGroups, config: Config) -> str:
    """Most recent scene release on Discogs, else the label's most shared Bandcamp item."""
    scene = [r for r in groups.discogs.get(key, []) if is_scene_release(r, config.discogs)]
    if scene:
        latest = max(scene, key=lambda r: (r.year or 0, r.release_id))
        artist = clean_label_name(latest.artist) if latest.artist else None
        title = " - ".join(part for part in (artist, latest.title) if part)
        return f"{title} ({latest.year})" if latest.year else title
    owners: Counter[str] = Counter()
    names: dict[str, str] = {}
    for item in groups.bandcamp.get(key, []):
        owners[item.item_url] += 1
        names[item.item_url] = " - ".join(p for p in (item.band_name, item.item_title) if p)
    if not owners:
        return "your recent releases"
    url = sorted(owners, key=lambda u: (-owners[u], u))[0]
    return names[url] or "your recent releases"


def render_pitch(template: str, context: Mapping[str, str]) -> Pitch:
    """Fill the template; the first line becomes the subject if it starts with ``Subject:``.

    >>> render_pitch("Subject: Hi ${label}\\nDear ${label} (${unknown})", {"label": "Pirka"})
    Pitch(subject='Hi Pirka', body='Dear Pirka (${unknown})')
    """
    filled = Template(template).safe_substitute(context).strip("\n")
    first, _, rest = filled.partition("\n")
    if first.casefold().startswith(SUBJECT_PREFIX):
        return Pitch(first[len(SUBJECT_PREFIX) :].strip(), rest.strip("\n"))
    return Pitch("", filled)


def mailto_url(to: str, pitch: Pitch) -> str:
    """A ``mailto:`` link opening the email app with the pitch filled in.

    >>> mailto_url("demo@label.ro", Pitch("Demo", "Hi & bye"))
    'mailto:demo@label.ro?subject=Demo&body=Hi%20%26%20bye'
    """
    recipient = to.split(",")[0].strip()
    return (
        f"mailto:{quote(recipient, safe='@')}"
        f"?subject={quote(pitch.subject, safe='')}&body={quote(pitch.body, safe='')}"
    )
