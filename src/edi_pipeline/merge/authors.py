"""Author disambiguation with setmatch: which author profiles are the same person.

Builds setmatch's inputs from the pipeline's records, runs `setmatch.resolve`
and keeps the clusters anchored on a sciper (see edi_pipeline/AGENTS.md, *The
pipeline's plan*, steps 3 and 4).

Profiles, one per source:

- Infoscience: `sciper_<sciper>` for an author with a sciper, `uuid_<uuid>`
  for a linked profile without one, `ext_<name>` for an author with no
  profile (a name is then the only identity there is);
- OpenAlex: the author ID (`A...`), or `ext_<name>` for an authorship that
  OpenAlex attached to no author.

Publication matches come from `merge.publications`. Their confidence is not
passed on as a reliability: for title matches it is an author-overlap score,
not a probability that the match is right, and setmatch reads a reliability
below 0.5 as evidence against.

ORCID gives hard `must_link` pairs: a researcher whose ORCID, from EPFL's
ORCID integration, is also the ORCID of an OpenAlex author is that author. A
hard pair is never revised by inference, and OpenAlex assigns part of its
ORCIDs by its own matching, so by default an OpenAlex ORCID only counts when
a publisher supplied it on at least one authorship (`raw_orcid`).
"""
from __future__ import annotations

import csv
import logging
import os
import re
from pathlib import Path
from typing import Any, Iterable

import pandas as pd
import setmatch

from edi_pipeline import config

logger = logging.getLogger(__name__)

INFOSCIENCE = "infoscience"
OPENALEX = "openalex"

_ORCID = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]")
PAIR_COLUMNS = ["profile_id_1", "source_1", "profile_id_2", "source_2"]


def _orcid(value: Any) -> str | None:
    """Bare ORCID out of a bare one or a URL; None when there is none."""
    found = _ORCID.search(value) if isinstance(value, str) else None
    return found.group(0) if found else None


def _name_id(name: str) -> str:
    return "ext_" + name.strip().replace(",", "").replace(" ", "_")


def infoscience_profile_id(author: dict[str, Any]) -> str:
    """Profile ID of one author of `fetch.infoscience.parse_publication`."""
    if author.get("sciper"):
        return f"sciper_{author['sciper']}"
    if author.get("authority"):
        return f"uuid_{author['authority']}"
    return _name_id(author.get("name") or "unknown")


def _openalex_author(authorship: dict[str, Any]) -> tuple[str | None, str | None]:
    """(profile ID, name as printed) of one raw OpenAlex authorship; ID None when it is empty."""
    author = authorship.get("author") or {}
    name = authorship.get("raw_author_name") or author.get("display_name")
    if author.get("id"):
        return author["id"].rstrip("/").rsplit("/", 1)[-1], name
    return (_name_id(name), name) if name else (None, None)


def setmatch_frames(
    publications: Iterable[dict[str, Any]],
    works: Iterable[dict[str, Any]],
    matches: Iterable[tuple[str, str]],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """The three frames `setmatch.resolve` takes: publications, authorships, publication matches.

    `publications` are Infoscience publications from `parse_publication`,
    `works` raw OpenAlex works, `matches` pairs (Infoscience uuid, OpenAlex
    work ID). A match naming a record that is not given is left out.
    """
    pub_rows, auth_rows = [], []
    for publication in publications:
        pub_rows.append((publication["uuid"], INFOSCIENCE, publication.get("doi")))
        for author in publication["authors"]:
            auth_rows.append((publication["uuid"], infoscience_profile_id(author), INFOSCIENCE, author["name"]))
    for work in works:
        pub_rows.append((work["id"], OPENALEX, work.get("doi")))
        for authorship in work.get("authorships") or []:
            profile_id, name = _openalex_author(authorship)
            if profile_id:
                auth_rows.append((work["id"], profile_id, OPENALEX, name))
    publications_frame = pd.DataFrame(pub_rows, columns=["publication_id", "source", "doi"]).drop_duplicates(
        ["publication_id", "source"])
    authorships_frame = pd.DataFrame(auth_rows, columns=["publication_id", "profile_id", "source", "name"])
    known = set(zip(publications_frame["publication_id"], publications_frame["source"]))
    match_rows = [
        (uuid, INFOSCIENCE, work_id, OPENALEX)
        for uuid, work_id in matches
        if (uuid, INFOSCIENCE) in known and (work_id, OPENALEX) in known
    ]
    matches_frame = pd.DataFrame(
        match_rows, columns=["publication_id_1", "source_1", "publication_id_2", "source_2"])
    return publications_frame, authorships_frame, matches_frame


def orcid_must_links(
    works: Iterable[dict[str, Any]],
    orcid_by_sciper: dict[str, str],
    scipers: Iterable[str],
    confirmed_only: bool = True,
) -> pd.DataFrame:
    """`must_link` pairs (sciper profile, OpenAlex author) that share an ORCID.

    `orcid_by_sciper` is `fetch.orcid.fetch_orcid_map()`; `scipers` are the
    researchers present in the Infoscience authorships, the only ones a pair
    can name. With `confirmed_only`, an OpenAlex author's ORCID counts only
    if a publisher supplied it on one of the given works. An ORCID claimed by
    several scipers is ignored.
    """
    present = {str(sciper) for sciper in scipers}
    by_orcid: dict[str, set[str]] = {}
    for sciper, orcid in orcid_by_sciper.items():
        if _orcid(orcid):
            by_orcid.setdefault(_orcid(orcid), set()).add(str(sciper))
    sciper_of = {orcid: next(iter(owners)) for orcid, owners in by_orcid.items() if len(owners) == 1}

    author_orcid: dict[str, str] = {}
    confirmed: set[str] = set()
    for work in works:
        for authorship in work.get("authorships") or []:
            author = authorship.get("author") or {}
            orcid = _orcid(author.get("orcid"))
            if not author.get("id") or not orcid:
                continue
            profile_id, _ = _openalex_author(authorship)
            author_orcid[profile_id] = orcid
            if _orcid(authorship.get("raw_orcid")) == orcid:
                confirmed.add(profile_id)

    rows = [
        (f"sciper_{sciper_of[orcid]}", INFOSCIENCE, profile_id, OPENALEX)
        for profile_id, orcid in sorted(author_orcid.items())
        if orcid in sciper_of and sciper_of[orcid] in present
        and (profile_id in confirmed or not confirmed_only)
    ]
    return pd.DataFrame(rows, columns=PAIR_COLUMNS)


def rcp_judge(cache_path: str | None = None) -> setmatch.OpenAICompatibleJudge | None:
    """The LLM judge on EPFL's RCP service, or None when no endpoint is configured.

    Pass it to `resolve_authors(..., judge=rcp_judge(...))`: with None the
    run is plain, so the judge is asked exactly when `RCP_BASE_URL` is set.
    `cache_path` keeps the answers on disk, so a pair is never asked twice.
    """
    if not config.RCP_BASE_URL:
        return None
    from openai import OpenAI  # imported here: plain runs never need it

    client = OpenAI(
        base_url=config.RCP_BASE_URL, api_key=config.RCP_API_KEY or "EMPTY", timeout=120.0, max_retries=2)
    return setmatch.OpenAICompatibleJudge(
        client, config.JUDGE_MODEL,
        request_options={"reasoning_effort": config.JUDGE_REASONING_EFFORT}, cache_path=cache_path,
        parallel=config.JUDGE_PARALLEL_REQUESTS)


def read_verified_links(path: str | os.PathLike[str] | None = None) -> list[tuple[str, str]]:
    """(sciper, OpenAlex author ID) pairs of the table of verified links, or none when there is no file.

    The table (`config.VERIFIED_LINKS_FILE`) has a `sciper` and an
    `openalex_id` column, the latter as an ID or as its URL.
    """
    return _read_links(Path(path or config.VERIFIED_LINKS_FILE))


def read_refused_links(path: str | os.PathLike[str] | None = None) -> list[tuple[str, str]]:
    """(sciper, OpenAlex author ID) pairs that are not one person, or none when there is no file.

    Same columns as the verified table, in `config.REFUSED_LINKS_FILE`: the
    corrections made by hand when a profile went to the wrong researcher.
    """
    return _read_links(Path(path or config.REFUSED_LINKS_FILE))


def _read_links(file: Path) -> list[tuple[str, str]]:
    if not file.exists():
        return []
    with open(file, encoding="utf-8-sig", newline="") as lines:
        return sorted({
            (row["sciper"].strip(), row["openalex_id"].strip().rsplit("/", 1)[-1])
            for row in csv.DictReader(lines)
            if row.get("sciper") and row.get("openalex_id")
        })


def must_links(
    works: Iterable[dict[str, Any]],
    scipers: Iterable[str],
    orcid_by_sciper: dict[str, str] | None = None,
    verified_links: Iterable[tuple[str, str]] = (),
    confirmed_orcids_only: bool = True,
    refused_links: Iterable[tuple[str, str]] = (),
) -> pd.DataFrame:
    """Every `must_link` pair (sciper profile, OpenAlex author) of a run.

    Two sources of certainty: a shared ORCID (`orcid_must_links`) and the
    table of verified links (`read_verified_links`). A pair is kept when both
    its ends are profiles of the run. An OpenAlex author that the two sources
    together give to two scipers is left out with a warning, and its pairs
    with it: two scipers are two people, so one of the links is wrong, and
    setmatch would refuse the contradiction. A pair of `refused_links` (the
    corrections made by hand, see `cannot_links`) is never a must-link,
    whatever the table or the ORCIDs say.
    """
    works = list(works)
    present = {str(sciper) for sciper in scipers}
    authors_present = {
        profile for work in works for authorship in work.get("authorships") or []
        if (profile := _openalex_author(authorship)[0])
    }
    pairs = {
        (sciper, author) for sciper, author in verified_links
        if sciper in present and author in authors_present
    }
    verified = len(pairs)
    if orcid_by_sciper:
        by_orcid = orcid_must_links(works, orcid_by_sciper, present, confirmed_orcids_only)
        pairs.update(
            (sciper.removeprefix("sciper_"), author)
            for sciper, author in zip(by_orcid["profile_id_1"], by_orcid["profile_id_2"])
        )
    for sciper, author in sorted(pairs & set(refused_links)):
        logger.warning("sciper %s and OpenAlex author %s are linked by the table or an ORCID, "
                       "and refused by hand: not linked", sciper, author)
    pairs -= set(refused_links)
    owners: dict[str, set[str]] = {}
    for sciper, author in pairs:
        owners.setdefault(author, set()).add(sciper)
    contested = {author: sorted(found) for author, found in owners.items() if len(found) > 1}
    for author, found in sorted(contested.items()):
        logger.warning("OpenAlex author %s is linked to scipers %s: none of these links is used", author, ", ".join(found))
    logger.info(
        "must-link pairs: %d (%d from the table of verified links), %d OpenAlex authors left out as contested",
        sum(author not in contested for _, author in pairs), verified, len(contested),
    )
    rows = [
        (f"sciper_{sciper}", INFOSCIENCE, author, OPENALEX)
        for sciper, author in sorted(pairs) if author not in contested
    ]
    return pd.DataFrame(rows, columns=PAIR_COLUMNS)


def cannot_links(
    works: Iterable[dict[str, Any]], scipers: Iterable[str], refused_links: Iterable[tuple[str, str]],
) -> pd.DataFrame:
    """The `cannot_link` pairs of a run: the refused links whose two ends are profiles of the run.

    setmatch then never puts that OpenAlex author in that sciper's cluster,
    directly or through other profiles.
    """
    present = {str(sciper) for sciper in scipers}
    authors_present = {
        profile for work in works for authorship in work.get("authorships") or []
        if (profile := _openalex_author(authorship)[0])
    }
    rows = [
        (f"sciper_{sciper}", INFOSCIENCE, author, OPENALEX)
        for sciper, author in sorted(set(refused_links)) if sciper in present and author in authors_present
    ]
    return pd.DataFrame(rows, columns=PAIR_COLUMNS)


def resolve_authors(
    publications: list[dict[str, Any]],
    works: list[dict[str, Any]],
    matches: Iterable[tuple[str, str]],
    orcid_by_sciper: dict[str, str] | None = None,
    confirmed_orcids_only: bool = True,
    verified_links: Iterable[tuple[str, str]] = (),
    refused_links: Iterable[tuple[str, str]] = (),
    **resolve_options: Any,
) -> setmatch.ResolveResult:
    """Run setmatch on the given records; `resolve_options` go to `setmatch.resolve` as they are.

    The profiles with a sciper are passed as `distinct`: one sciper is one
    person, so no two of them are ever grouped. Where Infoscience looks wrong
    (one person under two scipers), setmatch does not merge them: it lists the
    pair in its `review_distinct` frame. Shared ORCIDs (`orcid_by_sciper`) and
    the verified links (`verified_links`, from `read_verified_links`) become
    `must_link` pairs (see `must_links`), and the links refused by hand
    (`refused_links`, from `read_refused_links`) `cannot_link` pairs. Publications of
    `config.LARGE_PUBLICATION_AUTHORS` authors or more count only for their
    authors who also appear in a smaller publication, and for the scipers
    (setmatch's `large_publication_authors`). Without a `judge` option it is
    a plain run, with no LLM step.
    """
    publications_frame, authorships_frame, matches_frame = setmatch_frames(publications, works, matches)
    scipers = sorted({a["sciper"] for p in publications for a in p["authors"] if a.get("sciper")})
    distinct = pd.DataFrame({"profile_id": [f"sciper_{s}" for s in scipers], "source": INFOSCIENCE})
    refused_links = list(refused_links)
    must_link = must_links(works, scipers, orcid_by_sciper, verified_links, confirmed_orcids_only, refused_links)
    cannot_link = cannot_links(works, scipers, refused_links)
    logger.info(
        "setmatch: %d publications, %d authorships, %d profiles, %d publication matches, "
        "%d distinct profiles (scipers), %d must-link pairs, %d cannot-link pairs",
        len(publications_frame), len(authorships_frame),
        len(authorships_frame.drop_duplicates(["profile_id", "source"])), len(matches_frame),
        len(distinct), len(must_link), len(cannot_link),
    )
    resolve_options.setdefault("large_publication_authors", config.LARGE_PUBLICATION_AUTHORS)
    return setmatch.resolve(
        publications_frame, authorships_frame,
        publication_matches=matches_frame, must_link=must_link, cannot_link=cannot_link, distinct=distinct,
        **resolve_options,
    )


def kept_clusters(
    partition: pd.DataFrame,
    pair_probabilities: pd.DataFrame,
    min_link: float = config.MIN_CLUSTER_LINK,
) -> list[dict[str, Any]]:
    """The clusters that hold a sciper, each with the profiles that are firmly in it.

    `partition` and `pair_probabilities` are the frames of that name of a
    `ResolveResult`: one row per profile with its `block_id`, and one row
    per pair of profiles that could be one person, with its probability.

    setmatch's partition is its single best grouping, and it can hold a
    profile that setmatch itself doubts: one whose every link to the rest
    has a low probability. Step 5 fetches all the works of every profile
    kept, so such a profile would bring a stranger's publications. A cluster
    therefore keeps the profiles joined to its sciper by a chain of links of
    at least `min_link`, inside the block; the others are listed apart.

    Each kept cluster is {"sciper", "infoscience", "openalex", "doubtful"}:
    its sciper (never two: `resolve_authors` passes the scipers as distinct
    people), its other Infoscience profile IDs, its OpenAlex profile IDs,
    and the profiles left out, as "<source>:<profile ID>". A block without
    a sciper is dropped.
    """
    block_of = dict(zip(zip(partition["source"], partition["profile_id"]), partition["block_id"]))
    strong: dict[tuple[str, str], list[tuple[str, str]]] = {}
    pairs = pair_probabilities
    firm = pairs[pairs["probability"].astype(float) >= min_link]
    for p, q in zip(
        zip(firm["source_1"], firm["profile_id_1"]), zip(firm["source_2"], firm["profile_id_2"])
    ):
        if block_of[p] == block_of[q]:
            strong.setdefault(p, []).append(q)
            strong.setdefault(q, []).append(p)

    clusters = []
    for _, block in partition.groupby("block_id", sort=True):
        members = sorted(zip(block["source"], block["profile_id"]))
        scipers = [m for m in members if m[0] == INFOSCIENCE and m[1].startswith("sciper_")]
        if not scipers:
            continue
        (anchor,) = scipers
        kept, waiting = {anchor}, [anchor]
        while waiting:
            for other in strong.get(waiting.pop(), ()):
                if other not in kept:
                    kept.add(other)
                    waiting.append(other)
        clusters.append({
            "sciper": anchor[1].removeprefix("sciper_"),
            "infoscience": [i for s, i in members if s == INFOSCIENCE and (s, i) in kept - {anchor}],
            "openalex": [i for s, i in members if s == OPENALEX and (s, i) in kept],
            "doubtful": [f"{s}:{i}" for s, i in members if (s, i) not in kept],
        })
    return clusters
