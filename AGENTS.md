# AGENTS.md — EPFL Data Index

## Quick Reference

| Item | Value |
|------|-------|
| Language | Python 3.11+ |
| Build tool | Hatchling (`pip install -e .`) |
| Packages | `src/epfl_data_index` (OpenSearch index) · `src/edi_pipeline` (live data retrieval) |
| Author | Aitor Pérez <aitor.perez@epfl.ch> |

## Build & Run

### Users (install from GitLab)

The repository is open within EPFL's GitLab. Install the package directly from the Git URL:

```bash
pip install git+ssh://git@gitlab-ssh.epfl.ch/p-data/epfl-data-index.git
```

Pin to a tag or branch for reproducibility:

```bash
pip install git+ssh://git@gitlab-ssh.epfl.ch/p-data/epfl-data-index.git@v0.1.0
```

### Developers (editable install)

Clone the repository and install in editable mode:

```bash
git clone git@gitlab-ssh.epfl.ch:p-data/epfl-data-index.git
cd epfl-data-index
pip install -e .
```

### Required environment variables

Set these in a `.env` file or in your shell:

```env
OPENSEARCH_HOST=your_host
OPENSEARCH_PORT=9200
OPENSEARCH_USER=your_user
OPENSEARCH_PASSWORD=your_password
```

### Optional environment variables

The `edi-pipeline` command calls `edi_pipeline.env.load_env()`, which reads the project's `.env` and then `~/.config/p-data/credentials.env`, a personal file outside any repository for the credentials several P-Data projects share (OpenAlex key, Infoscience token, RCP endpoint). A variable already set is never overridden, so the shell wins over `.env`, and `.env` over the shared file. Libraries only read the environment. The judge's model, reasoning effort and number of parallel requests are not environment settings: they are defined in `edi_pipeline/config.py`.

| Variable | Default | Description |
|----------|---------|-------------|
| `OPENSEARCH_EMBEDDING_MODEL_ID` | `77D-56ABnEX0QP_uqWw7` | OpenSearch text-embedding model ID. |
| `OPENSEARCH_INDEX_NAME` | `shared_test_260928` | Default index name used when `index_name` is not passed explicitly. |
| `OPENALEX_API_KEY` | — | OpenAlex API key used by `edi_pipeline`. Needed to page past the first results. |
| `RCP_BASE_URL`, `RCP_API_KEY` | — | Endpoint and key of EPFL's RCP inference service, for the LLM judge of author disambiguation. Without the URL, runs have no judge. |
| `EDI_PIPELINE_CACHE_DIR` | `data/cache` | Folder of the yearly download cache (`edi_pipeline/download.py`). |
| `INFOSCIENCE_TOKEN` | — | Optional Infoscience bearer token; anonymous access already covers public metadata. |

## Architecture

- **client.py** — `get_client()` returns a configured `opensearchpy.OpenSearch` instance (SSL, no cert verify).
- **config.py** — A thin `_Config` class that reads required settings from environment variables. Optional variables are listed in `OPTIONAL_ENV_DEFAULTS` and fall back to their default values when not set.
- **models/** — Pydantic models: `Document` base class, `Publication`, `Professor`, `Unit`, `Grant`, `EUCall`, plus nested variants for many-to-many relations. `Document` requires `id`, `type`, `name` and `text`. Recent additions: `Professor.orcid` and `Professor.is_professor` (non-professor researchers are also indexed, under type `professor`), and `Publication.written_at` (Infoscience `epfl.writtenAt`: `"EPFL"` or `None` for retrospective deposits).
- **search.py** — Public API surface (`search`, `fetch_all`, `knn`, `embed`). `search` performs neural (embedding) search over the `text` field and returns a list of source dicts (including `_score`). `fetch_all` uses point-in-time (PIT) pagination and returns a list of source dicts. `knn` finds nearest neighbors by document ID and returns a list of source dicts (including `_score`). `search`, `fetch_all` and `knn` accept `include_text` and `include_embeddings` flags (both default to `False`) to avoid returning heavy fields, and `as_dataframe` for a pandas DataFrame instead of a list of dicts. All three search the index *and its collections*, with the pattern `<index>,<index>-*`: the user names one index and does not know how it is stored. `knn` therefore looks its reference document up with an `ids` search, not `client.get`, which reads one index.
- **collections.py** — A collection is a set of documents a colleague adds to the index: physically an index of its own, `<index>-<name>`, created with the core index's configuration. `create_collection(name)` (never over an existing one), `add_documents(name, docs)`, `delete_collection(name)`, `list_collections()`. The user gives the short name only, so these functions cannot reach the core index. Document IDs are shared by the whole index, so a collection's IDs start with a type of its own. Tried on the cluster on 2 December 2026: this account may create and delete indices, and search by pattern.
- **index.py** — Index management (`create_index`, `index_documents`, and `delete_documents` to remove every document of given types). Documents are indexed once with the `text` field defined by the loader scripts; the cluster's default ingest pipeline computes the embedding from that text.
- **scripts/load_grants.py** and **scripts/load_eu_calls.py** — Placeholder data, kept for now; nothing runs them since `scripts/reindex.py` and the listeprof loader `load_prof_api.py` were removed (the pipeline replaced them).
- **scripts/load_grants.py** — Loads grants from the Tableau API (requires the external `tableau_api` repo).
- **scripts/load_eu_calls.py** — Loads EU calls from a local CSV (`data/eu_calls.csv`).

### edi_pipeline — live data retrieval (`src/edi_pipeline/`)

Pipeline for publications and researchers from live sources (no source CSVs). The six steps of the plan below are implemented: downloading both sources, matching their publications, disambiguating the authors with the external `setmatch` package, keeping the clusters that hold a sciper, fetching the kept researchers' other works, and building the index documents. So far everything has run on 2024–2026 only, and the documents have not been indexed. See *Planned pipeline*.

- **http_client.py** — `get_json`, with retries on 403/429 and a polite delay between requests. A refusal's `Retry-After` header is obeyed; otherwise the waits grow up to 300 s. Infoscience answers 429 with `Retry-After: 900` (15 minutes), with or without a personal token, and it documents no limit: avoid bursts of quick requests, and run bulk downloads off-peak as its API page asks. It never caches; caching is done per year by `download.py`.
- **fetch/\_\_init\_\_.py** — Shared helpers: `normalize_doi` (bare, lowercase; applied to both sources) and `window_start(n)`, the lower date bound of the pipeline's window: 1 January, n calendar years before the current year (10 by default).
- **cli.py** — The `edi-pipeline` command (installed by `pip install -e .`; also `python -m edi_pipeline.cli`): one subcommand per step, `download`, `match`, `resolve`, `works`, `documents`, `index`, and `run` for resolve, works and documents in a row (`--index [NAME]` to index at the end). It only parses arguments, loads the environment and calls `steps.py`.
- **steps.py** — One function per subcommand: each reads what the earlier steps left in the data folder (`--data`, default `data`), writes its results there and prints a summary. The steps of one run must be given the same `--since`.
- **env.py** — `load_env()`, for the command: project `.env`, then the shared credentials file.
- **config.py** — API endpoints, page sizes and HTTP behaviour; optional credentials from env; the judge's model and reasoning effort; yearly cache location (`EDI_PIPELINE_CACHE_DIR`, default `data/cache`) and maximum age (30 days, for every year).
- **download.py** — Downloads the window year by year (`download_infoscience`, `download_openalex_epfl` and `download_openalex_by_doi`, all yielding raw records). Each year is kept as `<cache_dir>/<source>/<year>.jsonl.gz` and read from there. A year's file is reused for 30 days, then that year is downloaded again; `refresh=True` downloads every year again. The current year is treated like the others: it is downloaded up to the day of the run, so until its next download it misses the records that appeared since (up to 30 days). Past years are not frozen at the source (retrospective deposits, authors linked to a profile later, OpenAlex reprocessing), which is why the cache expires. A year's file appears only once that year is completely downloaded, so an interrupted run resumes from the years already done. `download_openalex_by_authors` (step 5) is cached in parts, `openalex_by_authors/<part>/`, each with the author IDs it was downloaded for (`authors.json`) and one file per year: for each year a run reads the parts that have a fresh file for it and downloads only the authors none of them covers, so a disambiguation run that changes 1% of the kept profiles fetches 1% of the authors, and a wider window fetches the added years only (the full download is about an hour for 2023–2026). In that download, works of `LARGE_PUBLICATION_AUTHORS` (300) authors or more, the limit the author disambiguation uses, keep the first 100 authors OpenAlex lists and are marked `is_authors_truncated` (OpenAlex's `authors_count` filter tells them apart): completing their lists took one request per work for about 17,000 collaboration papers. Such a work is credited to a researcher only if they are among those 100, or through its Infoscience record. Incremental harvesting through Infoscience's `lastModified` was considered and set aside: it cannot see deleted records, so full runs would still be needed.
- **fetch/infoscience.py** — EPFL publications since a date: `configuration=RELATION.OrgUnit.publications` scoped to the EPFL root OrgUnit, `dc.date.issued` range capped at today (forthcoming deposits with future dates are left out; OpenAlex is capped the same way), 100/page. Deliberately *not* filtered on `epfl.writtenAt` (retrospective deposits are kept; the value is captured as `written_at`) and *not* using `projection=preventMetadataSecurity` (it strips the `cris.virtual.*` fields). The download is slow, roughly 4 s per page (about 64,000 records for 10 years). `publications_of` keeps the records of given profiles locally, by authority UUID or sciper. `parse_publication` returns each author as `{name, sciper, authority}`. `authority` is the Infoscience person UUID, kept even when there is no sciper. The sciper is resolved by aligning that UUID with `cris.virtualsource.sciperId`/`cris.virtual.sciperId` (never by position in the author list, which gives wrong scipers: see the module docstring), or read from a pending link `will be referenced::SCIPER-ID::<sciper>`, which has no UUID. `parse_publication` also keeps `dc.description.sponsorship` for lab attribution (never `cris.virtual.department` — that reflects the author's *current* affiliation).
- **fetch/openalex.py** — Works with an EPFL-affiliated authorship since a date (`fetch_epfl_works`: `authorships.institutions.lineage:I5124864`, so EPFL's child institutions are included, all types by default, cursor paging at 200/page, yields lazily). Also works by DOI (OR-filter chunks of ≤100; the field name is written once, `doi:a|b`), works since a date by batches of ≤100 author IDs, with no EPFL affiliation required (`fetch_works_by_authors`, each work yielded once), author details, and `parse_work` (normalized DOI, rebuilt abstract, authors with `raw_author_name`, ORCID and an `is_epfl` flag that follows the same lineage rule). List endpoints truncate `authorships` at 100, so any work returned with 100 is re-fetched on its own to get the full author list (`complete_authorships`).
- **fetch/directory.py** — EPFL's directory, `ldap.epfl.ch` (public, read without credentials, with `ldap3`): the official source for who is where. `fetch_directory` returns the units by acronym (`type`: the directory's category, "Laboratoire", "Section", "Centre", "Institut"…; `cf`: the centre financier, which 293 of 1,513 units do not have; `code`; `head`; `path`) and the accreditations of every person by sciper, the main one first (`unit`, `order`, `title`: the function, `user_class`: the rank class, email). One query for the units and one for the 50,000 accreditations, about 15 seconds; the answer is kept as `<cache_dir>/directory/directory.json` and used when the directory does not answer. It holds the present only: somebody who has left has no entry. It replaced the unit search API (`search-api.epfl.ch`), which gave neither a unit's type nor its CF, and listeprof's hand-made export of the official list of professors.
- **fetch/orcid.py** — sciper → ORCID map from EPFL's ORCID integration service, used for the `must_link` pairs of the author disambiguation. The service is asked at every run; its last answer is kept as `<cache_dir>/orcid/export.json` and used when it does not answer (maintenance page, error), so that a run does not silently lose its ORCID links (it did on 30 November and 1 December 2026). With neither, the run has none and a warning says so.
- **pipeline.py** — What the steps are made of: `load_sources` (both sources through the yearly cache, with the DOI lookup; OpenAlex works are reduced by `slim_work`, since the whole window is held in memory), `match_publications`, and for step 5 `load_researcher_works` (every work of the kept clusters' OpenAlex author IDs, with or without an EPFL affiliation; profiles that are only a name, `ext_...`, have no works to fetch) `researcher_authorships` (sciper, source, record ID, profile ID for every record a kept profile signed; doubtful profiles bring nothing) and `implausible_profiles` (the OpenAlex profiles whose works are not credited: `IMPLAUSIBLE_WORKS_PER_YEAR`, 25, works a year or more with under `IMPLAUSIBLE_MAX_EPFL_SHARE`, 10%, tied to EPFL, that is matched to an Infoscience record or signed with an EPFL affiliation). Run by `edi-pipeline works` (`--since YEAR`, `--refresh`), which reads `data/authors/clusters.jsonl`, matches the researchers' Infoscience publications with all the OpenAlex works now known, and writes `data/publications/authorships.csv`, `matches.csv`, `duplicates.csv` and `implausible_profiles.csv`.
- **merge/authors.py** — Author disambiguation with the external `setmatch` package (installed from a local checkout with `pip install -e`). Builds its inputs from the pipeline's records and the publication matches, turns into hard `must_link` pairs the ORCIDs shared by a sciper (EPFL's ORCID integration) and an OpenAlex author (only publisher-supplied OpenAlex ORCIDs by default) and the links of a table verified by hand (`VERIFIED_LINKS_FILE`, `data/sciper_openalex.csv`: `sciper`, `openalex_id`; 435 links for 406 scipers, not exhaustive, so it does not say who is a professor; an OpenAlex author the two sources give to two scipers is left out with a warning), passes the profiles with a sciper as `distinct` (one sciper is one person: no two are ever grouped, and setmatch's `review_distinct` frame lists the pairs of scipers that look like one person entered twice, to report to Infoscience), runs `setmatch.resolve` (`rcp_judge()` gives the LLM judge when RCP is configured; `LARGE_PUBLICATION_AUTHORS`, 300, is passed as setmatch's `large_publication_authors`: a publication with that many authors or more counts only for its authors who also appear in a smaller one and for the scipers, since the collaboration papers otherwise tie 50,000 profiles into one component that takes hours — at 300, 94 more researchers of 8,355 are left without a possible OpenAlex profile) and keeps the clusters that hold a sciper (`kept_clusters`, one sciper each). A cluster keeps the profiles joined to its sciper by a chain of links of at least `MIN_CLUSTER_LINK` (0.5): setmatch's partition is its single best grouping and can hold a profile on links it gives less than an even chance (about 80 to 90 profiles on 2024–2026), which step 5 would turn into a stranger's publications; those are listed under `doubtful` in each cluster. Run by `edi-pipeline resolve` (`--since YEAR`, `--no-judge`, `--batches N`, `--batch-size N`, `--workers N`; the judge is asked `JUDGE_PARALLEL_REQUESTS` questions at a time), which writes the kept clusters to `data/authors/clusters.jsonl` next to setmatch's own frames. The judge's answers are kept in `data/verdicts.jsonl`, one line per question (two lists of names, the answer, who gave it); the file can be corrected by hand, and `data/` is not versioned.
- **documents.py** — Step 6. `publication_records`: one record per publication to index, from who signed what (step 5) and the Infoscience ↔ OpenAlex matches. An Infoscience record is kept when its entity type is `INDEXED_INFOSCIENCE_ENTITY` ("Publication": not patents, not products), an OpenAlex work with no Infoscience record when its type is in `INDEXED_OPENALEX_TYPES` (article, review, conference-paper, book, book-chapter, preprint: what listeprof indexed, in OpenAlex's current type names). A matched pair is one record, decided by the Infoscience side. A preprint and its published version (same title and authors, by the publication matcher) are one publication: the published one is kept; a preprint with no published version among the records stays (489 of 7,380 preprints had one on 2024–2026). `researcher_names`: each researcher's most frequent name in Infoscience, for everyone. `build_documents`: the `Publication`, `Professor` and `Unit` models of `epfl_data_index`; every researcher is a document of type `professor`. From the directory: `at_epfl` (the person has an entry), `is_professor` (their rank class is one of `PROFESSOR_CLASSES`: 489 people in the directory, 446 of the 451 of listeprof's official list), their unit (`units`: the unit of their first accreditation, with their function as `role`), the units of their other accreditations (`secondary_units`: sections where they teach, doctoral programs, centres), `class_acc` and email. A publication's units are the sponsorship acronyms found in the directory. A unit document carries its type, CF and the acronyms and CFs of its faculty and institute; its ID is `unit:<cf>`, or `unit:code-<code>` when it has no CF. Units get a document when a kept publication names them or a kept researcher has them as their unit. Run by `edi-pipeline documents` (`--since YEAR`), which writes `data/documents/{publications,professors,units}.jsonl`. `edi-pipeline index` (`--name INDEX`) then reads those files and replaces the index's publications, professors and units by them, with `index.delete_documents` then `index_documents`, leaving its grants and EU calls.
- **merge/publications.py** — One-to-one matching of Infoscience records and OpenAlex works: same DOI first, then same normalized title with agreeing authors (surname trigram overlap). Same-DOI pairs left out are reported as duplicates. It takes the pipeline's records directly (`infoscience_record`, `openalex_record`, `by_id`), with no intermediate file. Run by `edi-pipeline match`, which downloads both sources side by side through the yearly cache (`--since YEAR`, `--refresh`), adds the OpenAlex works found by DOI, and writes `data/matches.csv` and `data/duplicates.csv`. Method and results: `src/edi_pipeline/docs/publication-reconciliation.md`.

Researchers are *not* fetched as profiles: they are derived from publication authors downstream, so a researcher appears only if they authored a publication since the cutoff date.

#### Planned pipeline (all steps implemented; run on 2024–2026 only)

The goal is to use OpenAlex to recover researchers' history before they joined EPFL, which Infoscience barely covers for recent hires. Everything is limited to a window of whole calendar years, in every step and both sources: from 1 January ten years before the current year up to today (2016–2026 during 2026). The window only moves on 1 January, and every year but the current one is closed, which is what lets `download.py` cache past years. This replaces the approach `listeprof` used: there, OpenAlex author IDs were inferred from Infoscience DOIs and works were fetched over a fixed year window.

1. **Fetch** the window (2016–2026 during 2026) of Infoscience publications and of OpenAlex works affiliated with EPFL. Then look up in OpenAlex, by DOI, the Infoscience records that the EPFL-affiliated download does not contain (see *What the two sources cover*).
2. **Match publications** Infoscience ↔ OpenAlex with a fuzzy matcher that does not rely on DOI alone. Gaël owns it; the first version is `merge/publications.py`.
3. **Disambiguate authors** with `setmatch`, which groups author profiles from both sources into clusters.
4. **Keep sciper-anchored clusters**: a cluster is kept if it contains at least one Infoscience profile with a sciper, and then *all* its profiles are kept. For example, two Infoscience profiles (one with a sciper, one without) plus three OpenAlex profiles → all five are kept.
5. **Fetch every publication involving a kept profile**, still within the same window: from OpenAlex by batches of author IDs, which adds the works without an EPFL affiliation. Infoscience needs no second download: step 1 already holds all its records for the window, and `publications_of` selects those of the kept profiles. Then optionally re-run the fuzzy publication matcher to merge duplicates.
6. **Transform and index** Publication, Professor and Unit documents. Each publication carries `written_at` (Infoscience `epfl.writtenAt`: `"EPFL"`, or empty for retrospective deposits and OpenAlex-only works), so the index can be filtered on it. Records are downloaded whatever its value.

Implications for the current code:

- The fetch side is complete: `fetch_publications_since`, `fetch_epfl_works`, `fetch_works_by_dois`, `fetch_works_by_authors`, `publications_of`, and `fetch_directory`.
- `fetch_works_by_dois` is used for the second OpenAlex pass, on the Infoscience DOIs missing from the EPFL-affiliated download (`download_openalex_by_doi`, cached per Infoscience year).

Two separate unit relations, recorded independently:

- **Publication → unit:** exactly as Infoscience records it (`dc.description.sponsorship`), when the publication is in Infoscience. Publications that exist only in OpenAlex, with no Infoscience match, have no units, and units are never inferred from authors. A publication's units can differ from all of its authors' units.
- **Researcher → unit:** the accreditations of the person in EPFL's directory: the first is their unit, the others are secondary.

Scope assumptions: researchers are people with publications in Infoscience. Nobody is looked up to decide who is a researcher (every EPFL employee has a sciper); the directory only says where a kept researcher is now.

In practice (2024–2026): 4,381 of 8,306 researchers are in the directory; the others have left. 813 units get a document, and 763 of the 766 unit codes on publications are current units.

The two relations mean different things: where the work was attributed versus where the person is now. They are not expected to agree and must not be reconciled with each other.

#### What the two sources cover

With the first version of the matcher, on 2024–2026, about 82% of the Infoscience records find their OpenAlex work, almost all of them by DOI.

- **It depends on the work type.** Research and review articles match at 97–99%, conference papers at 88%, preprints and book chapters around 73%, datasets, doctoral theses and conference presentations below 40%, master theses and patents not at all.
- **Unmatched Infoscience records are a difference of coverage.** About 60% of them have no DOI (student work, presentations, patents), and the rest have a DOI that OpenAlex does not know (mostly doctoral theses, preprints, datasets).
- **OpenAlex's EPFL affiliation is incomplete.** About 9% of the Infoscience records are in OpenAlex under the same DOI without being tagged EPFL: half have no affiliation at all, half have affiliations of which none is EPFL. The second OpenAlex pass, by DOI, recovers them; without it the match rate is about 73%.
- **About 70–77% of the OpenAlex works affiliated with EPFL have an Infoscience record**, for the years Infoscience has had time to fill. The others are mostly preprints, datasets, peer reviews and software, which Infoscience rarely holds, plus a number of articles and conference papers that are not in Infoscience, often with a single author tagged EPFL.
- **The matcher misses little**: a few dozen plausible pairs for some 10,000 matched. Typical misses are a preprint and its published article under different DOIs, and author names written in a different order or script.
- **A download can lose a few records.** Infoscience is paged by page number over a live index: if the index changes during a download, a few records come twice and as many are skipped. The record count still equals the announced total.

Open questions:

- **Which work types to index.** Decided on 1 December 2026, as listeprof did: every Infoscience publication (theses, presentations and posters included; patents and products excluded), and from OpenAlex articles, reviews, conference papers, books and book chapters, plus a preprint when its published version is not there (`config.INDEXED_*`, `documents.py`). Both sources are still downloaded with all types.
- **OpenAlex works with one EPFL-tagged author and no Infoscience record.** Publications missing from Infoscience, or wrong affiliations in OpenAlex? They enter the pipeline through the EPFL-affiliated download either way.

- **What a researcher's record should hold.** Step 5 takes an OpenAlex profile as one person and credits everything in it. On 2023–2026 that is 122,024 authorships for 7,406 researchers: 33% also in Infoscience, 17% signed with an EPFL affiliation, 35% signed under another institution, 14% with no affiliation. The last two are what the step is for (a researcher's works before EPFL), and also where OpenAlex's own errors land: profiles that hold several people with a common name (one researcher got 1,233 works in four years). `implausible_profiles` only sets aside the extreme cases (53 profiles, 9% of the authorships). A finer test, by co-authors shared with the works tied to EPFL, was considered and not adopted: a recent arrival whose earlier works share no co-author with their EPFL ones is exactly who the step is for.
- **Chained matches.** If clusters are joined through links, one wrong link can pull a namesake into a sciper's cluster, and step 5 then fetches all that person's works in the window. Two scipers can no longer end in one cluster (they are passed to setmatch as distinct people), but a namesake without a sciper still can.
- **Output format of the fuzzy matcher.** For example, (Infoscience UUID, OpenAlex work ID, score) pairs.
- **After step 5.** Does `setmatch` need to run again? Co-authors who appear only in the new works are not kept.
- **Researchers who left EPFL.** Decided: they are indexed, with `at_epfl` false so that they can be filtered out (4,493 of 8,305 researchers on 2024–2026).
- **Coverage.** Researchers with no EPFL-affiliated work in the window are not covered, and no publication from before the window is indexed.
- **Infoscience scope.** Step 1 searches under the EPFL root OrgUnit (63,823 records from 2016-11-19 to 2026-11-19, counted before the window moved to whole years). The unscoped search listeprof uses returns 66,041 for the same window. What the 2,218 extra records are has not been checked.

## To discuss

### With Gaël

- **Thesis directors.** listeprof credits a professor with every Infoscience record that carries their sciper, whatever their role: on 2024–2026, 1,832 records where the professor is the advisor (`dc.contributor.advisor`: 1,179 doctoral theses, about 420 master theses and student projects) and 31 where they are a scientific editor. The pipeline credits authors only, which is the main difference between the two for the 451 professors (86% of listeprof's 15,790 publications are in the index; most of the rest are these). Options: keep authors only, credit advisors as listeprof does, or credit them with a role on the publication so that a search can include or leave them out. Not changed for now.
- **How the index is updated.** Today the pipeline replaces the publications, researchers and units and leaves the other documents (`edi-pipeline index`). Deleting and recreating the index is the other safe option. Anything finer (updating only what changed) is undecided.
- **What a researcher's record should hold**, **which duplicates the publication matcher should merge** (a preprint and its article under different titles are not paired), and the other points under *Open questions* above.
- **Being in the directory is not being employed.** `at_epfl` is true for anyone with an entry, which includes guests, students and people listed as "Etudiant exmatriculé". Whether some classes should count as having left is open.

### With BI (the cluster's administrators)

- **Index templates.** One index per pipeline (below) means every such index needs the same mapping and embedding step. Today each is created from `index-config.json`. An index template would give them to any new index automatically; creating one probably needs rights this account does not have.
- **Scrolling.** This account may not scroll through an index (`indices:data/read/scroll/clear` is refused), so documents are looked up by ID or paged with a point in time.

### Indices

To its users the index is one thing with one name (`OPENSEARCH_INDEX_NAME`); they filter on `type` and never need to know what is stored where. Behind the name there is one index per pipeline, not per document type, because the documents of a pipeline refer to each other (a publication to its authors, an author to their units): the core index `<name>` holds the publications, researchers and units of this pipeline and is written by it alone; a collection (a colleague's own documents, and later the grants or the EU calls if they get their own pipeline) is an index `<name>-<collection>`. Searches run over `<name>,<name>-*`. A collection is deleted or rebuilt by dropping its index, with no risk to the others. Implemented in the client (`collections.py`, `search.py`); the grants and EU calls are still in the core index.

## OpenSearch Details

- **Index config**: `src/epfl_data_index/index-config.json`, inside the package so that it is installed with it.
- **Pipeline**: `nlp-ingest-pipeline` must exist on the cluster (declared as `default_pipeline`).
- **Vector field**: `embedding` is `knn_vector`, 4096 dims, `l2` space.
- **Dynamic mapping**: Strings map to `text` with a `keyword` subfield (`ignore_above: 256`).

## Conventions

- Env var keys are **uppercase** and named after the service they configure (`OPENSEARCH_HOST`, `OPENALEX_API_KEY`, `RCP_BASE_URL`), with no project prefix, so that the shared credentials file serves several projects. Only the pipeline's own settings keep one (`EDI_PIPELINE_CACHE_DIR`, `EDI_VERIFIED_LINKS_FILE`).
- Document IDs are namespaced: `publication:<id>`, `professor:<sciper>`, `unit:<cf>` (`unit:code-<code>` for a unit with no centre financier).
- `text` field is the canonical field for embedding and full-text search; it is assembled manually in each loader script (`build_text` helpers).
- The package `__init__.py` exports what colleagues use: `search`, `fetch_all`, `knn`, `embed`, `Document`, and the collection functions `create_collection`, `add_documents`, `delete_collection`, `list_collections`. `index_documents`, `delete_documents` and `create_index` are the pipeline's, imported from `epfl_data_index.index`.

## Common Tasks

- **Add a new doc type**: Add a Pydantic model in `models/` inheriting from `Document`, then build its instances (as `edi_pipeline/documents.py` does for the pipeline's types), and index them with `index_documents`.
- **Change embedding behavior**: Edit `index-config.json` (dimension, space_type) and the `embed()` call in `search.py`.
- **Add search variants**: Put new query DSL builders in `search.py` and expose in `__init__.py` if public.

## Notes

- All search and index functions accept an optional `index_name` parameter; they default to the value of `OPENSEARCH_INDEX_NAME` (or `shared_test_260928` if it is not set).
- Run tests with `python -m pytest tests/`.
- Rebuild and reindex the publications, researchers and units with `edi-pipeline run --index` (about 2.5 h for 2021–2026 from a partly cold cache).
- Both packages are in the wheel. The client's dependencies are the default ones; the pipeline's are the `pipeline` extra (`pip install -e ".[pipeline]"`: `ldap3`, `openai`, `requests`), plus `setmatch` from its own checkout for `edi-pipeline resolve`. `tests/test_edi_pipeline.py` is offline, with HTTP monkeypatched.
