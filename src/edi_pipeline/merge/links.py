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
(`edi_pipeline/links`, versioned with the code):

    infoscience.csv          profile_id_1, profile_id_2, same_person, reason
        Two Infoscience profiles.
    openalex.csv             profile_id_1, profile_id_2, same_person, reason
        Two OpenAlex profiles.
    infoscience_openalex.csv infoscience_id, openalex_id, same_person, reason
        An Infoscience profile and an OpenAlex profile.
    infoscience_authors.csv  handle, author, sciper, reason
        An author of an Infoscience record who is attached to the wrong
        person: on record `handle`, the author written `author` is not the
        person of that `sciper`. The pipeline reads that author as somebody
        with no sciper. This is the list to report to Infoscience; the
        pipeline does not wait for the correction.

`same_person` is `yes` or `no`. Profiles are named as the pipeline names them: an OpenAlex
author ID (`A5065125027`, or its URL); for Infoscience a sciper (`270859`
or `sciper_270859`), a person record (`uuid_<UUID>`) or a name with neither
(`ext_Li_Ching-Hua`). Other columns are ignored.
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


def read_wrong_authors(folder: str | os.PathLike[str] | None = None) -> set[tuple[str, str, str]]:
    """(record handle, author as written, sciper): authors Infoscience attaches to the wrong person."""
    return {
        (row["handle"].rstrip("/").rsplit("/", 1)[-1], row["author"], row["sciper"])
        for row in _rows(folder or config.FINDINGS_DIR, "infoscience_authors.csv")
        if row.get("handle") and row.get("author") and row.get("sciper")
    }


def detach_wrong_authors(publication: dict[str, Any], wrong: set[tuple[str, str, str]]) -> dict[str, Any]:
    """The publication (of `parse_publication`) with its wrongly attached authors left with their name only."""
    if not wrong:
        return publication
    handle = (publication.get("url") or "").rstrip("/").rsplit("/", 1)[-1]
    for author in publication.get("authors", []):
        if (handle, author.get("name"), author.get("sciper")) in wrong:
            logger.info("Infoscience record %s: %r is not sciper %s (infoscience_authors.csv)",
                        handle, author["name"], author["sciper"])
            author["sciper"] = None
            author["authority"] = None
    return publication
