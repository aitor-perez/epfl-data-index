"""Fetch every work of the kept researchers, and say who signed what.

    python scripts/fetch_researcher_works.py [--since 2016] [--data data] [--refresh]

Step 5 of the pipeline (AGENTS.md, *Planned pipeline*), after scripts/resolve_authors.py:

1. Read the kept clusters (<data>/authors/clusters.jsonl): for each researcher, a sciper,
   other Infoscience profiles and OpenAlex author IDs.
2. Download, through the cache, every OpenAlex work of those author IDs in the window,
   with or without an EPFL affiliation: a researcher's publications from before EPFL.
3. Match the Infoscience publications with all the OpenAlex works now known (those of
   steps 1 and 5), as scripts/reconcile_publications.py does.

Output, in <data>/publications/:
- authorships.csv: sciper, source, record_id: every Infoscience publication and OpenAlex
  work a kept profile of the researcher signed
- matches.csv, duplicates.csv: which Infoscience record and OpenAlex work are one
  publication (same format as scripts/reconcile_publications.py)
"""
import argparse
import csv
import json
import logging
from collections import Counter
from pathlib import Path

from edi_pipeline.env import load_env

load_env()  # before the rest of edi_pipeline: its config reads env vars at import time

from edi_pipeline.download import window_years
from edi_pipeline.merge.publications import write_results
from edi_pipeline.pipeline import (
    load_researcher_works,
    load_sources,
    match_publications,
    researcher_authorships,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", type=int, default=window_years()[0],
                        help="first Infoscience year (OpenAlex starts one year earlier); default: the pipeline's window")
    parser.add_argument("--data", type=Path, default=Path("data"), help="folder of the clusters and of the results")
    parser.add_argument("--refresh", action="store_true", help="download every year again, ignoring the yearly cache")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    out_dir = args.data / "publications"
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(args.data / "authors" / "clusters.jsonl", encoding="utf-8") as lines:
        clusters = [json.loads(line) for line in lines]

    publications, works = load_sources(args.since, args.refresh)
    known_before = len(works)
    for work_id, work in load_researcher_works(clusters, args.since, args.refresh).items():
        works.setdefault(work_id, work)

    authorships = researcher_authorships(clusters, publications, works)
    with open(out_dir / "authorships.csv", "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["sciper", "source", "record_id"])
        writer.writerows(authorships)

    signed = {(source, record) for _, source, record in authorships}
    matches, duplicates = match_publications(
        {uuid: p for uuid, p in publications.items() if ("infoscience", uuid) in signed},
        {work_id: w for work_id, w in works.items() if ("openalex", work_id) in signed},
    )
    write_results(out_dir, matches, duplicates)

    per_source = Counter(source for _, source, _ in authorships)
    records = Counter(source for source, _ in signed)
    researchers = {sciper for sciper, _, _ in authorships}
    print(f"{len(clusters)} researchers, {len(researchers)} with a record")
    print(f"OpenAlex works: {known_before} from steps 1, {len(works) - known_before} more from the kept profiles")
    print(f"authorships -> {out_dir / 'authorships.csv'}: {per_source['infoscience']} in Infoscience "
          f"({records['infoscience']} publications), {per_source['openalex']} in OpenAlex ({records['openalex']} works)")
    print(f"{len(matches)} of those records are one publication in both sources -> {out_dir / 'matches.csv'}")


if __name__ == "__main__":
    main()
