"""What the pipeline's steps are made of; `steps.py` chains them (plan: AGENTS.md next to this file).

1. `load_sources`: Infoscience publications and OpenAlex works of the window.
2. `match_publications`: which records of the two sources are the same work.
3. and 4. are `merge.authors` (`resolve_authors`, `kept_clusters`): which
   author profiles are the same person, and the clusters kept because they
   hold a sciper.
5. `load_researcher_works` and `researcher_authorships`: every work of the
   kept profiles, and which researcher signed which record.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any, Iterable

from edi_pipeline.config import (
    EPFL_OPENALEX_ID,
    IMPLAUSIBLE_MAX_EPFL_SHARE,
    IMPLAUSIBLE_WORKS_PER_YEAR,
    INDEXED_OPENALEX_TYPES,
    NAMESAKE_MAX_MATCHED,
    NAMESAKE_MAX_MATCHED_SHARE,
    NAMESAKE_MIN_WORKS,
)
from edi_pipeline.download import (
    download_infoscience,
    download_openalex_by_authors,
    download_openalex_by_doi,
    download_openalex_epfl,
    window_years,
)
from edi_pipeline.fetch.infoscience import parse_publication
from edi_pipeline.merge import links
from edi_pipeline.merge import publications as publication_matcher

logger = logging.getLogger(__name__)


def slim_work(work: dict[str, Any]) -> dict[str, Any]:
    """A raw OpenAlex work reduced to what matching and author disambiguation read.

    Ten years of works are held in memory at once: the abstract and the
    institutions of every authorship are left in the cache files. Of the
    institutions only `is_epfl` is kept: whether the author signed with an
    EPFL affiliation (same rule as `fetch.openalex.parse_work`).
    """
    return {
        "id": work["id"],
        "doi": work.get("doi"),
        "title": work.get("title"),
        "publication_year": work.get("publication_year"),
        "publication_date": work.get("publication_date"),
        "type": work.get("type"),
        "authorships": [
            {
                "author": {
                    "id": (authorship.get("author") or {}).get("id"),
                    "display_name": (authorship.get("author") or {}).get("display_name"),
                    "orcid": (authorship.get("author") or {}).get("orcid"),
                },
                "raw_author_name": authorship.get("raw_author_name"),
                "raw_orcid": authorship.get("raw_orcid"),
                "is_epfl": any(
                    ancestor and ancestor.rsplit("/", 1)[-1] == EPFL_OPENALEX_ID
                    for institution in authorship.get("institutions") or []
                    for ancestor in (institution.get("lineage") or [institution.get("id")])
                ),
            }
            for authorship in work.get("authorships") or []
        ],
    }


def load_sources(
    since: int | None = None, refresh: bool = False
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Step 1: (Infoscience publications by uuid, OpenAlex works by ID), through the yearly cache.

    - Infoscience: every EPFL publication dated `since` or later (default:
      the window's first year), parsed by `parse_publication`. The authors
      known to be attached to the wrong person (`merge/links.py`,
      `infoscience_authors.csv`) are read as who they are.
    - OpenAlex: every EPFL-affiliated work from one year earlier, because a
      work Infoscience dates 2016 often has an OpenAlex date in 2015
      (online-first, preprint); then the works OpenAlex holds for the
      Infoscience DOIs that this download does not contain. All as
      `slim_work`.

    The first two downloads run side by side.
    """
    this_year = date.today().year
    since = window_years()[0] if since is None else since

    def infoscience() -> dict[str, dict[str, Any]]:
        publications: dict[str, dict[str, Any]] = {}
        corrections = links.read_author_corrections()
        for item in download_infoscience(years=range(since, this_year + 1), refresh=refresh):
            if item["uuid"] not in publications:
                publications[item["uuid"]] = links.correct_authors(parse_publication(item), corrections)
        return publications

    def openalex() -> dict[str, dict[str, Any]]:
        works: dict[str, dict[str, Any]] = {}
        for work in download_openalex_epfl(years=range(since - 1, this_year + 1), refresh=refresh):
            works.setdefault(work["id"], slim_work(work))
        return works

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = pool.submit(infoscience), pool.submit(openalex)
        publications, works = futures[0].result(), futures[1].result()

    norm_doi = publication_matcher.norm_doi
    known = {norm_doi(work["doi"]) for work in works.values()} - {None}
    missing: dict[int, set[str]] = defaultdict(set)
    for publication in publications.values():
        doi = norm_doi(publication["doi"])
        if doi and doi not in known and publication["year"]:
            missing[publication["year"]].add(doi)
    added = 0
    for work in download_openalex_by_doi(missing, refresh=refresh):
        if work["id"] not in works:
            works[work["id"]] = slim_work(work)
            added += 1
    logger.info(
        "sources: %d Infoscience publications, %d OpenAlex works (%d found by DOI among %d "
        "Infoscience DOIs not in the EPFL download)",
        len(publications), len(works), added, sum(map(len, missing.values())),
    )
    return publications, works


def match_publications(
    publications: dict[str, dict[str, Any]], works: dict[str, dict[str, Any]]
) -> tuple[list[publication_matcher.Pair], list[publication_matcher.Pair]]:
    """Step 2: (matches, same-DOI pairs left out), from `merge.publications.match`."""
    return publication_matcher.match(
        publication_matcher.by_id(map(publication_matcher.infoscience_record, publications.values())),
        publication_matcher.by_id(map(publication_matcher.openalex_record, works.values())),
    )


def _openalex_author_ids(clusters: Iterable[dict[str, Any]]) -> dict[str, str]:
    """{OpenAlex author ID: sciper} over the kept clusters.

    A cluster's OpenAlex profiles are author IDs ("A5012345678"), or names
    for the authorships OpenAlex gave no author to ("ext_..."): those have no
    works to fetch and are left out.
    """
    return {
        profile: cluster["sciper"]
        for cluster in clusters
        for profile in cluster["openalex"]
        if profile.startswith("A") and profile[1:].isdigit()
    }


def load_researcher_works(
    clusters: Iterable[dict[str, Any]], since: int | None = None, refresh: bool = False
) -> dict[str, dict[str, Any]]:
    """Step 5: every OpenAlex work of the kept profiles, by work ID, as `slim_work`.

    `clusters` are `merge.authors.kept_clusters`. Unlike step 1, the works
    need no EPFL affiliation and no Infoscience record: this is what brings
    in a researcher's publications from before they joined EPFL. Same years
    as the OpenAlex side of `load_sources` (from one year before `since`),
    through the per-year cache of `download_openalex_by_authors`.

    Only the types that are indexed (`config.INDEXED_OPENALEX_TYPES`) are
    fetched and kept: the others (datasets, peer reviews, software...) would
    never be shown and inflate what a profile seems to hold; one researcher
    had 875 monthly dataset entries of a facility. Steps 1 to 4 keep every type.

    Works of `config.LARGE_PUBLICATION_AUTHORS` authors or more come with
    their first 100 authors: `researcher_authorships` credits such a work to
    a researcher only if they are among those.
    """
    since = window_years()[0] if since is None else since
    years = range(since - 1, date.today().year + 1)
    works: dict[str, dict[str, Any]] = {}
    for work in download_openalex_by_authors(_openalex_author_ids(clusters), years=years, refresh=refresh):
        # Parts of the cache downloaded before 8 December 2026 hold every type.
        if work.get("type") in INDEXED_OPENALEX_TYPES:
            works.setdefault(work["id"], slim_work(work))
    return works


def researcher_authorships(
    clusters: Iterable[dict[str, Any]],
    publications: dict[str, dict[str, Any]],
    works: dict[str, dict[str, Any]],
) -> list[tuple[str, str, str, str]]:
    """Step 5: (sciper, source, record ID, profile ID) for every record a kept profile signed.

    An Infoscience publication counts for a researcher when one of its
    authors is the sciper or one of the cluster's other Infoscience
    profiles, or when the sciper is one of its advisors: a supervised thesis
    counts among its director's publications, as listeprof had it (decided
    on 8 December 2026; neither source lists an advisor as an author, and
    advisors take no part in the author disambiguation). An OpenAlex work when one of its authors is one of the
    cluster's OpenAlex author IDs (of the first 100, for a work fetched in
    step 5 with 300 authors or more: a collaboration paper is then credited
    through its Infoscience record, when there is one). The profile is the
    one the record was signed under. Doubtful profiles are not in the
    clusters' lists, so they bring nothing.
    """
    from edi_pipeline.merge import authors  # setmatch is only needed by the author steps

    clusters = list(clusters)
    infoscience_owner = {f"sciper_{c['sciper']}": c["sciper"] for c in clusters}
    infoscience_owner.update({profile: c["sciper"] for c in clusters for profile in c["infoscience"]})
    openalex_owner = _openalex_author_ids(clusters)
    rows: set[tuple[str, str, str, str]] = set()
    for publication in publications.values():
        for author in publication["authors"]:
            profile = authors.infoscience_profile_id(author)
            if profile in infoscience_owner:
                rows.add((infoscience_owner[profile], authors.INFOSCIENCE, publication["uuid"], profile))
        for advisor in publication.get("advisors", ()):
            profile = f"sciper_{advisor['sciper']}"
            if advisor["sciper"] and profile in infoscience_owner:
                rows.add((infoscience_owner[profile], authors.INFOSCIENCE, publication["uuid"], profile))
    for work in works.values():
        for authorship in work["authorships"]:
            profile = (authorship["author"]["id"] or "").rsplit("/", 1)[-1]
            if profile in openalex_owner:
                rows.add((openalex_owner[profile], authors.OPENALEX, work["id"], profile))
    return sorted(rows)


def implausible_profiles(
    authorships: Iterable[tuple[str, str, str, str]],
    works: dict[str, dict[str, Any]],
    matched_works: Iterable[str],
    years: int,
    works_per_year: float = IMPLAUSIBLE_WORKS_PER_YEAR,
    max_epfl_share: float = IMPLAUSIBLE_MAX_EPFL_SHARE,
) -> dict[str, dict[str, Any]]:
    """Step 5: the kept OpenAlex profiles whose works are not to be credited.

    OpenAlex sometimes puts several people with a common name into one
    author profile. A researcher rightly linked to such a profile, through
    a publication they did sign, would get everybody's papers: a thousand in
    four years. A profile is set aside when it holds `works_per_year` works
    a year or more, over the `years` fetched, and fewer than `max_epfl_share`
    of them are tied to EPFL: matched to an Infoscience record
    (`matched_works`, OpenAlex work IDs), or signed by that author with an
    EPFL affiliation.

    The volume alone is not the test, nor the missing tie alone: a prolific
    EPFL author has the tie, and a researcher who just arrived has few works
    tied to EPFL but not that many works. A prolific author of another
    institution who signed a few EPFL papers is set aside too: the list is
    for review, not a verdict.

    Returns {profile: {"sciper", "works", "tied"}}.
    """
    matched = set(matched_works)
    counts: dict[str, dict[str, Any]] = {}
    for sciper, source, record, profile in authorships:
        if source != "openalex":
            continue
        entry = counts.setdefault(profile, {"sciper": sciper, "works": 0, "tied": 0})
        entry["works"] += 1
        signed_at_epfl = any(
            authorship["is_epfl"] and (authorship["author"]["id"] or "").rsplit("/", 1)[-1] == profile
            for authorship in works[record]["authorships"]
        )
        entry["tied"] += record in matched or signed_at_epfl
    return {
        profile: entry for profile, entry in counts.items()
        if entry["works"] >= works_per_year * years and entry["tied"] < max_epfl_share * entry["works"]
    }


_ORCID = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]")


def _bare_orcid(value: Any) -> str | None:
    found = _ORCID.search(value) if isinstance(value, str) else None
    return found.group(0) if found else None


def namesake_profiles(
    authorships: Iterable[tuple[str, str, str, str]],
    works: dict[str, dict[str, Any]],
    matched_works: Iterable[str],
    orcid_by_sciper: dict[str, str] | None = None,
    min_works: int = NAMESAKE_MIN_WORKS,
    max_matched: int = NAMESAKE_MAX_MATCHED,
    max_matched_share: float = NAMESAKE_MAX_MATCHED_SHARE,
) -> dict[str, dict[str, Any]]:
    """Step 5: the kept OpenAlex profiles that belong to somebody with the researcher's name.

    For common names OpenAlex files a paper or two of an EPFL researcher in
    the profile of a namesake. The disambiguation then rightly links that
    profile (the researcher did sign those papers), and all its works would
    be credited: one researcher had nine profiles, eight of them other people's.

    A profile is set aside when two independent signs agree:

    - its ORCID in OpenAlex is not the researcher's. The researcher's ORCID
      is the one EPFL's ORCID service gives (`orcid_by_sciper`), or else that
      of their main profile, the one with the most works matched to an
      Infoscience record; a profile without ORCID is never set aside, nor
      any profile of a researcher for whom neither is known;
    - it holds `min_works` works or more, of which at most `max_matched`,
      and under `max_matched_share`, are matched to an Infoscience record
      (`matched_works`, OpenAlex work IDs).

    The few papers of the researcher that such a profile holds are in
    Infoscience, so they stay credited through that side. Checked on the
    index of 2 December 2026: 139 of the 142 profiles with the second sign
    also had the first, and the public ORCID records of a sample of them
    were other people's (`edi_pipeline/AGENTS.md`).

    Returns {profile: {"sciper", "works", "matched", "orcid", "researcher_orcid"}}.
    """
    matched = set(matched_works)
    known = {str(sciper): _bare_orcid(orcid) for sciper, orcid in (orcid_by_sciper or {}).items()}
    profiles: dict[str, dict[str, Any]] = {}
    for sciper, source, record, profile in authorships:
        if source != "openalex":
            continue
        entry = profiles.setdefault(profile, {"sciper": sciper, "works": 0, "matched": 0, "orcid": None})
        entry["works"] += 1
        entry["matched"] += record in matched
        if entry["orcid"] is None:
            entry["orcid"] = next(
                (_bare_orcid(authorship["author"].get("orcid")) for authorship in works[record]["authorships"]
                 if (authorship["author"]["id"] or "").rsplit("/", 1)[-1] == profile), None)
    main: dict[str, dict[str, Any]] = {}
    for entry in profiles.values():
        if entry["matched"] > main.get(entry["sciper"], {"matched": 0})["matched"]:
            main[entry["sciper"]] = entry
    set_aside = {}
    for profile, entry in profiles.items():
        researcher = known.get(entry["sciper"]) or main.get(entry["sciper"], {}).get("orcid")
        if (
            entry["orcid"] and researcher and entry["orcid"] != researcher
            and entry["works"] >= min_works
            and entry["matched"] <= max_matched and entry["matched"] < max_matched_share * entry["works"]
        ):
            set_aside[profile] = {**entry, "researcher_orcid": researcher}
    return set_aside
