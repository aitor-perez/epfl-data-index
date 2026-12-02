"""Build the index documents from the pipeline's results, and index them when asked.

    python scripts/build_documents.py [--since 2016] [--data data] [--index [NAME]]

Step 6 of the pipeline (AGENTS.md, *Planned pipeline*), after
scripts/fetch_researcher_works.py:

1. Read who signed what (<data>/publications/authorships.csv) and which Infoscience
   record and OpenAlex work are one publication (matches.csv).
2. Make the list of publications: one record per publication, the indexed types only
   (edi_pipeline.config), a preprint giving way to its published version.
3. Read EPFL's directory (LDAP): the units, and the people who are at EPFL now.
4. Build the Publication, Professor and Unit documents; researchers' names are those
   Infoscience gives them; their unit, function and rank come from the directory, and
   a researcher who is not in it is marked as not at EPFL.

Output, in <data>/documents/: publications.jsonl, professors.jsonl, units.jsonl, one
document per line. With --index, the publications, professors and units of the index
(NAME, or the default one, OPENSEARCH_INDEX_NAME) are replaced by these documents;
its other documents (grants, EU calls) stay. The index must exist.
"""
import argparse
import csv
import json
import logging
from collections import Counter
from pathlib import Path

from edi_pipeline.env import load_env

load_env()  # before the rest of edi_pipeline: its config reads env vars at import time

from edi_pipeline.documents import build_documents, publication_records, researcher_names
from edi_pipeline.download import download_openalex_by_authors, window_years
from edi_pipeline.fetch.openalex import parse_work
from edi_pipeline.fetch.orcid import fetch_orcid_map
from edi_pipeline.fetch.directory import fetch_directory
from edi_pipeline.pipeline import load_sources


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", type=int, default=window_years()[0],
                        help="first Infoscience year, as given to the earlier steps; default: the pipeline's window")
    parser.add_argument("--data", type=Path, default=Path("data"), help="folder of the earlier steps' results")
    parser.add_argument("--index", metavar="NAME", nargs="?", const="",
                        help="replace the index's publications, professors and units by these documents "
                             "(default index when no name is given)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    out_dir = args.data / "documents"
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(args.data / "publications" / "authorships.csv", encoding="utf-8") as lines:
        authorships = [(r["sciper"], r["source"], r["record_id"], r["profile_id"]) for r in csv.DictReader(lines)]
    with open(args.data / "publications" / "matches.csv", encoding="utf-8") as lines:
        matches = [(r["infoscience_uuid"], r["openalex_id"]) for r in csv.DictReader(lines)]
    with open(args.data / "authors" / "clusters.jsonl", encoding="utf-8") as lines:
        clusters = [json.loads(line) for line in lines]

    publications, _ = load_sources(args.since)
    # Every credited OpenAlex work is a work of a kept author: all are in step 5's download.
    credited = {record for _, source, record, _ in authorships if source == "openalex"}
    authors = [profile for cluster in clusters for profile in cluster["openalex"] if profile[1:].isdigit()]
    works = {}
    for work in download_openalex_by_authors(authors, years=range(args.since - 1, window_years()[-1] + 1)):
        if work["id"] in credited and work["id"] not in works:
            works[work["id"]] = parse_work(work)

    records = publication_records(publications, works, authorships, matches)
    directory = fetch_directory()
    documents = build_documents(records, researcher_names(publications.values()), directory, fetch_orcid_map())
    for name, docs in zip(("publications", "professors", "units"), documents):
        with open(out_dir / f"{name}.jsonl", "w", encoding="utf-8") as out:
            for doc in docs:
                out.write(doc.model_dump_json() + "\n")

    publication_docs, professors, unit_docs = documents
    sources = Counter(
        "both" if d.infoscience_url and d.openalex_url else "Infoscience only" if d.infoscience_url else "OpenAlex only"
        for d in publication_docs)
    print(f"{len(publication_docs)} publications -> {out_dir / 'publications.jsonl'}: {dict(sources)}")
    print(f"{len(professors)} researchers -> {out_dir / 'professors.jsonl'}: "
          f"{sum(bool(p.at_epfl) for p in professors)} at EPFL, {sum(not p.at_epfl for p in professors)} not, "
          f"{sum(p.is_professor for p in professors)} professors")
    codes = {code.upper() for record in records for code in record["sponsorship"]}
    print(f"{len(unit_docs)} units -> {out_dir / 'units.jsonl'} "
          f"({len(codes - set(directory['units']))} of {len(codes)} unit codes on publications are no current unit)")

    if args.index is not None:
        from epfl_data_index.index import delete_documents, index_documents

        name = args.index or None  # None: the default index
        deleted = delete_documents(["publication", "professor", "unit"], index_name=name)
        index_documents([*publication_docs, *professors, *unit_docs], index_name=name)
        print(f"index {name or 'default'}: {deleted} documents replaced by "
              f"{len(publication_docs) + len(professors) + len(unit_docs)}")


if __name__ == "__main__":
    main()
