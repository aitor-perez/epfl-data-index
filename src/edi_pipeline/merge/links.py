"""What is known about who is who before the author disambiguation runs.

One CSV file per source of evidence. Together they give setmatch its hard
constraints: `must_link` (two profiles are one person) and `cannot_link`
(they are not). A missing file is an empty one.

What comes from elsewhere is in `config.LINKS_DIR` (`data/links`, not
versioned):

    orcid.csv                sciper, orcid
        EPFL's ORCID integration service, rewritten at every run
        (`fetch.orcid`). A sciper and an OpenAlex author with the same ORCID
        are one person.
    listeprof.csv            sciper, openalex_id
        The table listeprof used, checked by hand there. One person.

Our own findings, each with its `reason`, are in `config.FINDINGS_DIR`
(`data/findings`). They name people, so they are kept out of this repository,
in a private one of their own:

    infoscience.csv          profile_id_1, profile_id_2, same_person, reason
        Two Infoscience profiles.
    openalex.csv             profile_id_1, profile_id_2, same_person, reason
        Two OpenAlex profiles.
    infoscience_openalex.csv infoscience_id, openalex_id, same_person, reason
        An Infoscience profile and an OpenAlex profile.
    infoscience_authors.csv  handle, author, sciper, right_sciper, reason
        An author of an Infoscience record who is attached to the wrong
        person. On record `handle`, the author written `author` carries
        `sciper` in Infoscience (empty: none) and is in fact the person of
        `right_sciper` (empty: nobody with a sciper that we know). The
        pipeline reads the author that way. A row applies only while
        Infoscience still says `sciper`. This is the list to report to
        Infoscience; the pipeline does not wait for the correction.

`same_person` is `yes` or `no`. Profiles are named as the pipeline names them: an OpenAlex
author ID (`A5012345678`, or its URL); for Infoscience a sciper (`123456`
or `sciper_123456`), a person record (`uuid_<UUID>`) or a name with neither
(`ext_Doe_Jane`). Other columns are ignored.
"""
from __future__ import annotations

import csv
import logging
import os
from pathlib import Path
from typing import Any

from edi_pipeline import config

logger = logging.getLogger(__name__)

INFOSCIENCE, OPENALEX = "infoscience", "openalex"
Ref = tuple[str, str]  # (profile ID, source)
KnownPair = tuple[Ref, Ref, bool]  # two profiles, and whether they are one person


def _rows(folder: str | os.PathLike[str], name: str) -> list[dict[str, str]]:
    file = Path(folder) / name
    if not file.exists():
        return []
    with open(file, encoding="utf-8-sig", newline="") as lines:
        return [{key: (value or "").strip() for key, value in row.items() if key} for row in csv.DictReader(lines)]


def _infoscience(profile: str) -> Ref:
    return (f"sciper_{profile}" if profile.isdigit() else profile, INFOSCIENCE)


def _openalex(profile: str) -> Ref:
    return (profile.rstrip("/").rsplit("/", 1)[-1], OPENALEX)


def _same(row: dict[str, str], file: str) -> bool:
    answer = row.get("same_person", "").lower()
    if answer not in ("yes", "no"):
        raise ValueError(f"{file}: same_person must be yes or no, not {answer!r} ({row})")
    return answer == "yes"


def read_listeprof(folder: str | os.PathLike[str] | None = None) -> list[tuple[str, str]]:
    """(sciper, OpenAlex author ID) pairs of listeprof's table: one person each."""
    return sorted({
        (row["sciper"], _openalex(row["openalex_id"])[0])
        for row in _rows(folder or config.LINKS_DIR, "listeprof.csv") if row.get("sciper") and row.get("openalex_id")
    })


def read_known_pairs(folder: str | os.PathLike[str] | None = None) -> list[KnownPair]:
    """Our own findings: pairs of profiles known to be, or not to be, one person."""
    pairs: list[KnownPair] = []
    for file, first, second in (
        ("infoscience.csv", _infoscience, _infoscience),
        ("openalex.csv", _openalex, _openalex),
        ("infoscience_openalex.csv", _infoscience, _openalex),
    ):
        columns = ("infoscience_id", "openalex_id") if file == "infoscience_openalex.csv" else ("profile_id_1", "profile_id_2")
        for row in _rows(folder or config.FINDINGS_DIR, file):
            if row.get(columns[0]) and row.get(columns[1]):
                pairs.append((first(row[columns[0]]), second(row[columns[1]]), _same(row, file)))
    return pairs


def read_author_corrections(folder: str | os.PathLike[str] | None = None) -> dict[tuple[str, str], tuple[str | None, str | None]]:
    """{(record handle, author as written): (sciper in Infoscience, right sciper)}, None for none."""
    return {
        (row["handle"].rstrip("/").rsplit("/", 1)[-1], row["author"]): (row.get("sciper") or None, row.get("right_sciper") or None)
        for row in _rows(folder or config.FINDINGS_DIR, "infoscience_authors.csv")
        if row.get("handle") and row.get("author")
    }


def correct_authors(
    publication: dict[str, Any], corrections: dict[tuple[str, str], tuple[str | None, str | None]],
) -> dict[str, Any]:
    """The publication (of `parse_publication`) with its wrongly attached authors given their right sciper, or none."""
    if not corrections:
        return publication
    handle = (publication.get("url") or "").rstrip("/").rsplit("/", 1)[-1]
    for author in publication.get("authors", []):
        found = corrections.get((handle, author.get("name")))
        if found and found[0] == (author.get("sciper") or None):
            logger.info("Infoscience record %s: %r is sciper %s, not %s (infoscience_authors.csv)",
                        handle, author["name"], found[1] or "unknown", found[0] or "nobody")
            author["sciper"] = found[1]
            author["authority"] = None  # the person record it had is the wrong person's
    return publication
