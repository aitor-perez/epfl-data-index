"""Fetch every work of the kept researchers, and say who signed what.

    python scripts/fetch_researcher_works.py [--since 2016] [--data data] [--refresh]

Step 5 of the pipeline (AGENTS.md, *Planned pipeline*), after scripts/resolve_authors.py:

1. Read the kept clusters (<data>/authors/clusters.jsonl): for each researcher, a sciper,
   other Infoscience profiles and OpenAlex author IDs.
2. Download, through the cache, every OpenAlex work of those author IDs in the window,
   with or without an EPFL affiliation: a researcher's publications from before EPFL.
3. Match the Infoscience publications with all the OpenAlex works now known (those of
   steps 1 and 5), as scripts/reconcile_publications.py does.

4. Set aside the OpenAlex profiles that hold an implausible number of works with almost
   none tied to EPFL (several people in one OpenAlex profile): their works are not credited.

Output, in <data>/publications/:
- authorships.csv: sciper, source, record_id, profile_id: every Infoscience publication
  and OpenAlex work a kept profile of the researcher signed, and under which profile
- implausible_profiles.csv: sciper, profile_id, works, tied_to_epfl: the profiles set
  aside, to review
- matches.csv, duplicates.csv: which Infoscience record and OpenAlex work are one
  publication (same format as scripts/reconcile_publications.py)
"""
import argparse
import csv
import json
import logging
from collections import Counter
from datetime import date
from pathlib import Path

from edi_pipeline.env import load_env

load_env()  # before the rest of edi_pipeline: its config reads env vars at import time

from edi_pipeline.download import window_years
from edi_pipeline.merge.publications import write_results
from edi_pipeline.pipeline import (
    implausible_profiles,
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
    signed = {(source, record) for _, source, record, _ in authorships}
    matches, duplicates = match_publications(
        {uuid: p for uuid, p in publications.items() if ("infoscience", uuid) in signed},
        {work_id: w for work_id, w in works.items() if ("openalex", work_id) in signed},
    )
    write_results(out_dir, matches, duplicates)

    # OpenAlex starts one year before Infoscience (see load_sources).
    years = date.today().year - args.since + 2
    set_aside = implausible_profiles(authorships, works, (work["id"] for _, work, *_ in matches), years)
    with open(out_dir / "implausible_profiles.csv", "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["sciper", "profile_id", "works", "tied_to_epfl"])
        writer.writerows(
            (entry["sciper"], profile, entry["works"], entry["tied"])
            for profile, entry in sorted(set_aside.items(), key=lambda item: -item[1]["works"])
        )
    left_out = sum(entry["works"] for entry in set_aside.values())
    authorships = [row for row in authorships if row[3] not in set_aside]
    signed = {(source, record) for _, source, record, _ in authorships}
    with open(out_dir / "authorships.csv", "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["sciper", "source", "record_id", "profile_id"])
        writer.writerows(authorships)

    per_source = Counter(source for _, source, _, _ in authorships)
    records = Counter(source for source, _ in signed)
    researchers = {sciper for sciper, _, _, _ in authorships}
    print(f"{len(clusters)} researchers, {len(researchers)} with a record")
    print(f"OpenAlex works: {known_before} from steps 1, {len(works) - known_before} more from the kept profiles")
    print(f"authorships -> {out_dir / 'authorships.csv'}: {per_source['infoscience']} in Infoscience "
          f"({records['infoscience']} publications), {per_source['openalex']} in OpenAlex ({records['openalex']} works)")
    print(f"{len(matches)} pairs of records are one publication in both sources -> {out_dir / 'matches.csv'}")
    print(f"{len(set_aside)} OpenAlex profiles set aside as implausible, {left_out} works not credited "
          f"-> {out_dir / 'implausible_profiles.csv'}")


if __name__ == "__main__":
    main()
