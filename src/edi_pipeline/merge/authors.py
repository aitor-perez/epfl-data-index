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

import logging
import re
from collections import Counter
from typing import Any, Iterable

import pandas as pd
import setmatch

from edi_pipeline import config
from edi_pipeline.merge import links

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


def link_constraints(
    profiles: set[tuple[str, str]],
    works: Iterable[dict[str, Any]],
    orcid_by_sciper: dict[str, str] | None = None,
    listeprof_links: Iterable[tuple[str, str]] = (),
    known_pairs: Iterable[links.KnownPair] = (),
    confirmed_orcids_only: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The `must_link` and `cannot_link` pairs of a run, from every source of evidence.

    `profiles` are the (profile ID, source) of the run; a pair is used when
    both its ends are among them. The evidence (`merge/links.py`):

    - a shared ORCID between a sciper and an OpenAlex author
      (`orcid_must_links`) and listeprof's table: one person;
    - our own findings, `known_pairs`: one person, or not.

    When they disagree our own findings win, with a warning: they are the
    most recent look at the pair. Two scipers are never one person for the
    run (they are `distinct`), so a finding that says they are is only
    reported: it is for Infoscience to merge them. And an OpenAlex author
    that the evidence gives to two scipers is linked to neither, with a
    warning: one of the links is wrong, and setmatch would refuse the
    contradiction.
    """
    def is_sciper(ref: tuple[str, str]) -> bool:
        return ref[1] == INFOSCIENCE and ref[0].startswith("sciper_")

    def ordered(first: tuple[str, str], second: tuple[str, str]) -> tuple[tuple[str, str], tuple[str, str]]:
        # Infoscience first, then by ID: one spelling per pair.
        return tuple(sorted((first, second), key=lambda ref: (ref[1] != INFOSCIENCE, ref[0])))

    works = list(works)
    scipers = {ref[0].removeprefix("sciper_") for ref in profiles if is_sciper(ref)}
    must: dict[tuple, str] = {}
    for sciper, author in listeprof_links:
        must[ordered((f"sciper_{sciper}", INFOSCIENCE), (author, OPENALEX))] = "listeprof"
    if orcid_by_sciper:
        by_orcid = orcid_must_links(works, orcid_by_sciper, scipers, confirmed_orcids_only)
        for sciper, author in zip(by_orcid["profile_id_1"], by_orcid["profile_id_2"]):
            must.setdefault(ordered((sciper, INFOSCIENCE), (author, OPENALEX)), "orcid")
    cannot: set[tuple] = set()
    for first, second, same in known_pairs:
        pair = ordered(first, second)
        if not same:
            cannot.add(pair)
            if pair in must:
                logger.warning("%s and %s: one person by %s, not one by our findings: not linked",
                               pair[0][0], pair[1][0], must.pop(pair))
        elif is_sciper(first) and is_sciper(second):
            logger.warning("%s and %s are one person by our findings: two scipers are kept apart, "
                           "this is for Infoscience to correct", first[0], second[0])
        else:
            must[pair] = "our findings"
    must = {pair: source for pair, source in must.items() if pair[0] in profiles and pair[1] in profiles}
    cannot = {pair for pair in cannot if pair[0] in profiles and pair[1] in profiles
              and not (is_sciper(pair[0]) and is_sciper(pair[1]))}

    owners: dict[tuple[str, str], set[str]] = {}
    for first, second in must:
        if is_sciper(first) and second[1] == OPENALEX:
            owners.setdefault(second, set()).add(first[0])
    contested = {author: sorted(found) for author, found in owners.items() if len(found) > 1}
    for author, found in sorted(contested.items()):
        logger.warning("OpenAlex author %s is linked to %s: none of these links is used", author[0], ", ".join(found))
    must = {pair: source for pair, source in must.items() if pair[1] not in contested}

    by_source = Counter(must.values())
    logger.info(
        "must-link pairs: %d (%s), %d OpenAlex authors left out as contested; cannot-link pairs: %d",
        len(must), ", ".join(f"{count} from {source}" for source, count in sorted(by_source.items())) or "none",
        len(contested), len(cannot),
    )

    def frame(pairs: Iterable[tuple]) -> pd.DataFrame:
        return pd.DataFrame([(a[0], a[1], b[0], b[1]) for a, b in sorted(pairs)], columns=PAIR_COLUMNS)

    return frame(must), frame(cannot)


def resolve_authors(
    publications: list[dict[str, Any]],
    works: list[dict[str, Any]],
    matches: Iterable[tuple[str, str]],
    orcid_by_sciper: dict[str, str] | None = None,
    confirmed_orcids_only: bool = True,
    listeprof_links: Iterable[tuple[str, str]] = (),
    known_pairs: Iterable[links.KnownPair] = (),
    **resolve_options: Any,
) -> setmatch.ResolveResult:
    """Run setmatch on the given records; `resolve_options` go to `setmatch.resolve` as they are.

    The profiles with a sciper are passed as `distinct`: one sciper is one
    person, so no two of them are ever grouped. Where Infoscience looks wrong
    (one person under two scipers), setmatch does not merge them: it lists the
    pair in its `review_distinct` frame. Shared ORCIDs (`orcid_by_sciper`),
    listeprof's table (`listeprof_links`) and our own findings
    (`known_pairs`) become `must_link` and `cannot_link` pairs (see
    `link_constraints`; the last two are read by `merge/links.py`). Publications of
    `config.LARGE_PUBLICATION_AUTHORS` authors or more count only for their
    authors who also appear in a smaller publication, and for the scipers
    (setmatch's `large_publication_authors`). Without a `judge` option it is
    a plain run, with no LLM step.
    """
    publications_frame, authorships_frame, matches_frame = setmatch_frames(publications, works, matches)
    scipers = sorted({a["sciper"] for p in publications for a in p["authors"] if a.get("sciper")})
    distinct = pd.DataFrame({"profile_id": [f"sciper_{s}" for s in scipers], "source": INFOSCIENCE})
    profiles = set(zip(authorships_frame["profile_id"], authorships_frame["source"]))
    must_link, cannot_link = link_constraints(
        profiles, works, orcid_by_sciper, listeprof_links, known_pairs, confirmed_orcids_only)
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
