"""The pipeline's steps as the `edi-pipeline` command runs them (edi_pipeline.cli).

Each step reads what the earlier ones left in the data folder, writes its own results
there and prints a short summary. The downloads go through the yearly cache
(edi_pipeline.download), so a step run again downloads nothing that is still fresh.

    download   both sources into the cache                       (step 1)
    match      Infoscience <-> OpenAlex  -> matches.csv           (steps 1-2)
    resolve    who is who                -> authors/              (steps 1-4)
    works      the kept researchers' works -> publications/       (step 5)
    documents  the index documents       -> documents/            (step 6)
    index      the documents into OpenSearch

`since` is the first Infoscience year (OpenAlex starts one year earlier); None is the
pipeline's window. The steps of one run must be given the same `since`.
"""
from __future__ import annotations

import csv
import json
import time
from collections import Counter
from datetime import date
from pathlib import Path

from edi_pipeline import config
from edi_pipeline.documents import build_documents, publication_records, researcher_names
from edi_pipeline.download import download_openalex_by_authors, window_years
from edi_pipeline.fetch.directory import fetch_directory
from edi_pipeline.fetch.openalex import parse_work
from edi_pipeline.fetch.orcid import fetch_orcid_map
from edi_pipeline.merge.publications import write_results
from edi_pipeline.pipeline import (
    implausible_profiles,
    namesake_profiles,
    load_researcher_works,
    load_sources,
    match_publications,
    researcher_authorships,
)

DOCUMENT_FILES = ("publications", "professors", "units")
INDEXED_TYPES = ("publication", "professor", "unit")


def _since(since: int | None) -> int:
    return window_years()[0] if since is None else since


def _read_clusters(data: Path) -> list[dict]:
    with open(data / "authors" / "clusters.jsonl", encoding="utf-8") as lines:
        return [json.loads(line) for line in lines]


def download(since: int | None = None, refresh: bool = False) -> None:
    """Step 1: both sources into the yearly cache."""
    publications, works = load_sources(_since(since), refresh)
    print(f"{len(publications)} Infoscience publications, {len(works)} OpenAlex works")


def match(since: int | None = None, data: Path = Path("data"), refresh: bool = False) -> None:
    """Steps 1-2: match the publications of the two sources -> <data>/matches.csv, duplicates.csv.

    Method and results: src/edi_pipeline/docs/publication-reconciliation.md
    """
    data.mkdir(parents=True, exist_ok=True)
    publications, works = load_sources(_since(since), refresh)
    matches, duplicates = match_publications(publications, works)
    write_results(data, matches, duplicates)

    methods = Counter(method for _, _, method, _ in matches)
    print(f"{len(matches)} pairs -> {data / 'matches.csv'}  "
          f"({methods['doi']} by DOI, {methods['title+authors']} by title and authors)")
    print(f"{len(duplicates)} same-DOI pairs left out -> {data / 'duplicates.csv'}")
    for name, records, side in (("Infoscience", publications, 0), ("OpenAlex", works, 1)):
        found = len({pair[side]["id"] for pair in matches})
        print(f"{name}: {found} of {len(records)} records matched ({found / len(records):.1%})")


def resolve(
    since: int | None = None,
    data: Path = Path("data"),
    refresh: bool = False,
    judge: bool = True,
    batches: int | None = None,
    batch_size: int | None = None,
    workers: int = 8,
) -> None:
    """Steps 1-4: find which author profiles are one person, keep the clusters with a sciper.

    The authors are disambiguated with setmatch, on the Infoscience publications and the
    OpenAlex works matched to them (edi_pipeline.merge.authors). The LLM judge is asked
    when RCP is configured, unless `judge` is false: the sampling stops `batches` times to
    ask it `batch_size` questions (defaults: `config.JUDGE_BATCHES` and `JUDGE_BATCH_SIZE`), then runs until it
    settles. Its answers are kept in <data>/verdicts.jsonl, one line per question, which
    can be corrected by hand.

    Output, in <data>/authors/:
    - clusters.jsonl: one kept cluster per line, {"sciper", "infoscience", "openalex",
      "doubtful"}: its sciper, its other Infoscience profile IDs, its OpenAlex author IDs,
      and the profiles grouped with them on links given less than an even chance, which
      are left out.
    - setmatch's own frames as CSV, among them review_distinct: the pairs of scipers the
      data would have linked, which may be one person entered twice in Infoscience.
    """
    from edi_pipeline.merge import authors  # needs setmatch, which the other steps do not
    from edi_pipeline.merge import links

    out_dir = data / "authors"
    out_dir.mkdir(parents=True, exist_ok=True)

    publications, works = load_sources(_since(since), refresh)
    matches, _ = match_publications(publications, works)
    pairs = [(publication["id"], work["id"]) for publication, work, *_ in matches]
    matched_works = [works[work_id] for _, work_id in pairs]
    print(f"{len(publications)} Infoscience publications, {len(matched_works)} matched OpenAlex works")

    verdicts = data / "verdicts.jsonl"
    llm = authors.rcp_judge(str(verdicts)) if judge else None
    print("judge:", f"{llm.model}, answers in {verdicts}" if llm else "none (plain run)")

    options = {}
    if llm:
        options["max_rounds"] = (batches or config.JUDGE_BATCHES) + 1  # setmatch counts the last stretch too
        options["judge_batch_size"] = batch_size or config.JUDGE_BATCH_SIZE
    started = time.time()
    result = authors.resolve_authors(
        list(publications.values()), matched_works, pairs,
        orcid_by_sciper=fetch_orcid_map(), listeprof_links=links.read_listeprof(),
        known_pairs=links.read_known_pairs(),
        judge=llm, workers=workers, seed=42, **options,
    )
    clusters = authors.kept_clusters(result.partition, result.pair_probabilities)

    result.to_csv(out_dir)
    with open(out_dir / "clusters.jsonl", "w", encoding="utf-8") as out:
        for cluster in clusters:
            out.write(json.dumps(cluster, ensure_ascii=False) + "\n")

    profiles_per_cluster = Counter(min(len(cluster["openalex"]), 3) for cluster in clusters)
    print(f"setmatch: {time.time() - started:.0f} s, {len(result.partition)} profiles, "
          f"{len(result.verdicts)} verdicts")
    print(f"  authors of large publications seen nowhere else, left out: {result.stats.left_out_profiles}")
    print(f"{len(clusters)} kept clusters -> {out_dir / 'clusters.jsonl'}")
    print(f"  OpenAlex profiles per cluster: none {profiles_per_cluster[0]}, one {profiles_per_cluster[1]}, "
          f"two {profiles_per_cluster[2]}, three or more {profiles_per_cluster[3]}")
    print(f"  doubtful profiles left out of their cluster: {sum(len(c['doubtful']) for c in clusters)}")
    print(f"  pairs of scipers that resemble each other: {len(result.review_distinct)} "
          f"-> {out_dir / 'review_distinct.csv'}")
    print(f"  pairs to review: {len(result.review_pairs)} -> {out_dir / 'review_pairs.csv'}")


def works(since: int | None = None, data: Path = Path("data"), refresh: bool = False) -> None:
    """Step 5: every work of the kept researchers, and who signed what.

    Reads <data>/authors/clusters.jsonl, fetches from OpenAlex every work of the kept
    profiles (with or without an EPFL affiliation), matches the researchers' Infoscience
    publications with all the OpenAlex works now known, and sets aside the OpenAlex
    profiles whose works are not credited (pipeline.implausible_profiles, namesake_profiles).

    Output, in <data>/publications/: authorships.csv (sciper, source, record_id,
    profile_id), matches.csv, duplicates.csv, implausible_profiles.csv, namesake_profiles.csv.
    """
    since = _since(since)
    out_dir = data / "publications"
    out_dir.mkdir(parents=True, exist_ok=True)
    clusters = _read_clusters(data)

    publications, known_works = load_sources(since, refresh)
    known_before = len(known_works)
    for work_id, work in load_researcher_works(clusters, since, refresh).items():
        known_works.setdefault(work_id, work)

    authorships = researcher_authorships(clusters, publications, known_works)
    signed = {(source, record) for _, source, record, _ in authorships}
    matches, duplicates = match_publications(
        {uuid: p for uuid, p in publications.items() if ("infoscience", uuid) in signed},
        {work_id: w for work_id, w in known_works.items() if ("openalex", work_id) in signed},
    )
    write_results(out_dir, matches, duplicates)

    # OpenAlex starts one year before Infoscience (see load_sources).
    years = date.today().year - since + 2
    set_aside = implausible_profiles(authorships, known_works, (work["id"] for _, work, *_ in matches), years)
    with open(out_dir / "implausible_profiles.csv", "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["sciper", "profile_id", "works", "tied_to_epfl"])
        writer.writerows(
            (entry["sciper"], profile, entry["works"], entry["tied"])
            for profile, entry in sorted(set_aside.items(), key=lambda item: -item[1]["works"])
        )
    left_out = sum(entry["works"] for entry in set_aside.values())
    authorships = [row for row in authorships if row[3] not in set_aside]
    namesakes = namesake_profiles(authorships, known_works, (work["id"] for _, work, *_ in matches), fetch_orcid_map())
    with open(out_dir / "namesake_profiles.csv", "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["sciper", "profile_id", "works", "matched_to_infoscience", "orcid", "researcher_orcid"])
        writer.writerows(
            (entry["sciper"], profile, entry["works"], entry["matched"], entry["orcid"], entry["researcher_orcid"])
            for profile, entry in sorted(namesakes.items(), key=lambda item: -item[1]["works"])
        )
    authorships = [row for row in authorships if row[3] not in namesakes]
    signed = {(source, record) for _, source, record, _ in authorships}
    with open(out_dir / "authorships.csv", "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["sciper", "source", "record_id", "profile_id"])
        writer.writerows(authorships)

    per_source = Counter(source for _, source, _, _ in authorships)
    records = Counter(source for source, _ in signed)
    researchers = {sciper for sciper, _, _, _ in authorships}
    print(f"{len(clusters)} researchers, {len(researchers)} with a record")
    print(f"OpenAlex works: {known_before} from step 1, {len(known_works) - known_before} more from the kept profiles")
    print(f"authorships -> {out_dir / 'authorships.csv'}: {per_source['infoscience']} in Infoscience "
          f"({records['infoscience']} publications), {per_source['openalex']} in OpenAlex ({records['openalex']} works)")
    print(f"{len(matches)} pairs of records are one publication in both sources -> {out_dir / 'matches.csv'}")
    print(f"{len(set_aside)} OpenAlex profiles set aside as implausible, {left_out} works not credited "
          f"-> {out_dir / 'implausible_profiles.csv'}")
    print(f"{len(namesakes)} OpenAlex profiles set aside as a namesake's, "
          f"{sum(entry['works'] for entry in namesakes.values())} works not credited -> {out_dir / 'namesake_profiles.csv'}")


def documents(since: int | None = None, data: Path = Path("data")) -> None:
    """Step 6: build the Publication, Professor and Unit documents -> <data>/documents/*.jsonl.

    One record per publication, the indexed types only (edi_pipeline.config), a preprint
    giving way to its published version. Researchers' names are those Infoscience gives
    them; their unit, function and rank come from EPFL's directory, and a researcher who
    is not in it is marked as not at EPFL.
    """
    since = _since(since)
    out_dir = data / "documents"
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(data / "publications" / "authorships.csv", encoding="utf-8") as lines:
        authorships = [(r["sciper"], r["source"], r["record_id"], r["profile_id"]) for r in csv.DictReader(lines)]
    with open(data / "publications" / "matches.csv", encoding="utf-8") as lines:
        matches = [(r["infoscience_uuid"], r["openalex_id"]) for r in csv.DictReader(lines)]
    clusters = _read_clusters(data)

    publications, _ = load_sources(since)
    # Every credited OpenAlex work is a work of a kept author: all are in step 5's download.
    credited = {record for _, source, record, _ in authorships if source == "openalex"}
    authors = [profile for cluster in clusters for profile in cluster["openalex"] if profile[1:].isdigit()]
    credited_works = {}
    for work in download_openalex_by_authors(authors, years=range(since - 1, window_years()[-1] + 1)):
        if work["id"] in credited and work["id"] not in credited_works:
            credited_works[work["id"]] = parse_work(work)

    records = publication_records(publications, credited_works, authorships, matches)
    directory = fetch_directory()
    built = build_documents(records, researcher_names(publications.values()), directory, fetch_orcid_map())
    for name, docs in zip(DOCUMENT_FILES, built):
        with open(out_dir / f"{name}.jsonl", "w", encoding="utf-8") as out:
            for doc in docs:
                out.write(doc.model_dump_json() + "\n")

    publication_docs, professors, unit_docs = built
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


def index(data: Path = Path("data"), index_name: str | None = None) -> None:
    """Publish <data>/documents/*.jsonl as the index's publications, professors and units.

    The documents go into a new dated index, with a copy of what the pipeline does not
    build (grants, EU calls). The previous index is the cache of embeddings: a document
    whose text did not change keeps the embedding it had, and only the new documents and
    those with another text are embedded. Only when the new index is complete does the index's name
    (`index_name`; None is OPENSEARCH_INDEX_NAME) move to it, in one step: searches see the
    old documents until then, and a run that fails leaves the index as it was. The three
    latest dated indices are kept.
    """
    from epfl_data_index import index as store
    from epfl_data_index.client import get_client
    from epfl_data_index.config import CONFIG
    from epfl_data_index.models import Professor, Publication, Unit
    from epfl_data_index.search import embed

    # Indexing embeds every document with a model the cluster shares with other users.
    # When that model is saturated the requests time out: do not start then.
    started = time.time()
    try:
        embed(["Is the embedding model answering?"])
    except Exception as error:
        raise RuntimeError(f"The embedding model does not answer ({error}): nothing was indexed. "
                           "Run `edi-pipeline index` again later; the documents are on disk.") from error
    print(f"embedding model: answers in {time.time() - started:.1f} s")

    docs = []
    for name, model in zip(DOCUMENT_FILES, (Publication, Professor, Unit)):
        with open(data / "documents" / f"{name}.jsonl", encoding="utf-8") as lines:
            docs.extend(model.model_validate_json(line) for line in lines)

    index_name = index_name or CONFIG["OPENSEARCH_INDEX_NAME"]
    client = get_client()
    previous = index_name if client.indices.exists(index=index_name) else None
    version = store.new_version(index_name)
    try:
        counts = store.fill_version(version, docs, previous)
    except BaseException:
        client.indices.delete(index=version)  # the index's name still points at the previous documents
        raise
    removed = store.publish_version(version, index_name)
    print(f"index {index_name} -> {version}: {len(docs)} documents built: {counts['embedded']} embedded (new, or with "
          f"another text), {counts['updated']} updated with the embedding they had, {counts['unchanged']} unchanged; "
          f"{counts['removed']} no longer built; {counts['others']} of other types copied"
          + (f"; deleted {', '.join(removed)}" if removed else ""))


def run(
    since: int | None = None,
    data: Path = Path("data"),
    refresh: bool = False,
    to_index: bool = False,
    index_name: str | None = None,
    **resolve_options,
) -> None:
    """The whole pipeline: resolve, works, documents, and index when asked."""
    resolve(since, data, refresh, **resolve_options)
    works(since, data)
    documents(since, data)
    if to_index:
        index(data, index_name)
