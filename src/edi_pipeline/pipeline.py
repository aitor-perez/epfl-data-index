"""The pipeline's steps, as the scripts chain them (see AGENTS.md, *Planned pipeline*).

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
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any, Iterable

from edi_pipeline.download import (
    download_infoscience,
    download_openalex_by_authors,
    download_openalex_by_doi,
    download_openalex_epfl,
    window_years,
)
from edi_pipeline.fetch.infoscience import parse_publication
from edi_pipeline.merge import publications as publication_matcher

logger = logging.getLogger(__name__)


def slim_work(work: dict[str, Any]) -> dict[str, Any]:
    """A raw OpenAlex work reduced to what matching and author disambiguation read.

    Ten years of works are held in memory at once: the abstract and the
    institutions of every authorship are left in the cache files.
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
            }
            for authorship in work.get("authorships") or []
        ],
    }


def load_sources(
    since: int | None = None, refresh: bool = False
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Step 1: (Infoscience publications by uuid, OpenAlex works by ID), through the yearly cache.

    - Infoscience: every EPFL publication dated `since` or later (default:
      the window's first year), parsed by `parse_publication`.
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
        for item in download_infoscience(years=range(since, this_year + 1), refresh=refresh):
            publications.setdefault(item["uuid"], parse_publication(item))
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

    Works of `config.LARGE_PUBLICATION_AUTHORS` authors or more come with
    their first 100 authors: `researcher_authorships` credits such a work to
    a researcher only if they are among those.
    """
    since = window_years()[0] if since is None else since
    years = range(since - 1, date.today().year + 1)
    works: dict[str, dict[str, Any]] = {}
    for work in download_openalex_by_authors(_openalex_author_ids(clusters), years=years, refresh=refresh):
        works.setdefault(work["id"], slim_work(work))
    return works


def researcher_authorships(
    clusters: Iterable[dict[str, Any]],
    publications: dict[str, dict[str, Any]],
    works: dict[str, dict[str, Any]],
) -> list[tuple[str, str, str]]:
    """Step 5: (sciper, source, record ID) for every record a kept profile signed.

    An Infoscience publication counts for a researcher when one of its
    authors is the sciper or one of the cluster's other Infoscience
    profiles; an OpenAlex work when one of its authors is one of the
    cluster's OpenAlex author IDs (of the first 100, for a work fetched in
    step 5 with 300 authors or more: a collaboration paper is then credited
    through its Infoscience record, when there is one). Doubtful profiles
    are not in the clusters' lists, so they bring nothing.
    """
    from edi_pipeline.merge import authors  # setmatch is only needed by the author steps

    clusters = list(clusters)
    infoscience_owner = {f"sciper_{c['sciper']}": c["sciper"] for c in clusters}
    infoscience_owner.update({profile: c["sciper"] for c in clusters for profile in c["infoscience"]})
    openalex_owner = _openalex_author_ids(clusters)
    rows: set[tuple[str, str, str]] = set()
    for publication in publications.values():
        for author in publication["authors"]:
            sciper = infoscience_owner.get(authors.infoscience_profile_id(author))
            if sciper:
                rows.add((sciper, authors.INFOSCIENCE, publication["uuid"]))
    for work in works.values():
        for authorship in work["authorships"]:
            author_id = (authorship["author"]["id"] or "").rsplit("/", 1)[-1]
            sciper = openalex_owner.get(author_id)
            if sciper:
                rows.add((sciper, authors.OPENALEX, work["id"]))
    return sorted(rows)
