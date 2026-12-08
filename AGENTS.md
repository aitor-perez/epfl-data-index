# AGENTS.md — EPFL Data Index

This file covers the repository and the client package, `epfl_data_index`: what colleagues install to search the index and add their own documents (their guide is `README.md`). The pipeline that builds the publications, researchers and units, `edi_pipeline`, has its own notes, with its plan, assumptions and open questions: `src/edi_pipeline/AGENTS.md`. Read it before working on the pipeline.

## Quick Reference

| Item | Value |
|------|-------|
| Language | Python 3.11+ |
| Build tool | Hatchling (`pip install -e .`) |
| Packages | `src/epfl_data_index` (the client: search, collections, document models) · `src/edi_pipeline` (the pipeline; `edi-pipeline` command) |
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

The client reads the environment and loads no file; a program that uses it calls `load_dotenv()` itself. The pipeline's own variables and its credentials file: `src/edi_pipeline/AGENTS.md`.

| Variable | Default | Description |
|----------|---------|-------------|
| `OPENSEARCH_EMBEDDING_MODEL_ID` | `77D-56ABnEX0QP_uqWw7` | OpenSearch text-embedding model ID. |
| `OPENSEARCH_INDEX_NAME` | `shared_test` | The index's name, used when `index_name` is not passed explicitly: an alias of the dated index in use (`shared_test_<YYYYMMDD>_<HHMM>`). Until 2 December 2026 the index was the plain index `shared_test_260928`. |

## Architecture (`src/epfl_data_index/`)

- **client.py** — `get_client()` returns a configured `opensearchpy.OpenSearch` instance (SSL, no cert verify, 60 s timeout: the embedding model a search calls is at times slow or unavailable for a few minutes, as on 2 December 2026).
- **config.py** — A thin `_Config` class that reads required settings from environment variables. Optional variables are listed in `OPTIONAL_ENV_DEFAULTS` and fall back to their default values when not set.
- **models/** — Pydantic models: `Document` base class, `Publication`, `Professor`, `Unit`, `Grant`, `EUCall`, plus nested variants for many-to-many relations. `Document` requires `id`, `type`, `name` and `text`. Recent additions: `Professor.orcid` and `Professor.is_professor` (non-professor researchers are also indexed, under type `professor`), and `Publication.written_at` (Infoscience `epfl.writtenAt`: `"EPFL"` or `None` for retrospective deposits), and `Publication.openalex_type` (OpenAlex's work type whenever the publication is in OpenAlex; `publication_type` is Infoscience's type when the record is in Infoscience).
- **search.py** — Public API surface (`search`, `fetch_all`, `knn`, `get`, `embed`). `get` returns one document by ID. In `search` and `knn` the `type` filter (and, for `knn`, leaving out the reference document) is inside the vector search clause (`neural`/`knn` `filter`), so the results are the closest documents *of that type*; until 2 December 2026 it was a `bool` filter beside an optional `should`, which returned unrelated documents with score 0 whenever no document of that type was among the closest overall. Example uses: `examples/usage.py`, run against the live index. `search` performs neural (embedding) search over the `text` field and returns a list of source dicts (including `_score`). `fetch_all` uses point-in-time (PIT) pagination and returns a list of source dicts. `knn` finds nearest neighbors by document ID and returns a list of source dicts (including `_score`). `search`, `fetch_all` and `knn` accept `include_text` and `include_embeddings` flags (both default to `False`) to avoid returning heavy fields, and `as_dataframe` for a pandas DataFrame instead of a list of dicts. All three search the index *and its collections*, with the pattern `<index>,<index>-*`: the user names one index and does not know how it is stored. `knn` therefore looks its reference document up with an `ids` search, not `client.get`, which reads one index.
- **collections.py** — A collection is a set of documents a colleague adds to the index: physically an index of its own, `<index>-<name>`, created with the core index's configuration. `create_collection(name)` (never over an existing one), `add_documents(name, docs)` (refreshes the collection, so the documents can be searched at once), `delete_collection(name)`, `list_collections()`. The user gives the short name only, so these functions cannot reach the core index. Document IDs are shared by the whole index, so a collection's IDs start with a type of its own. Tried on the cluster on 2 December 2026: this account may create and delete indices, and search by pattern.
- **index.py** — Index management, the pipeline's side. `index_documents` sends documents in bulk; they are indexed with the `text` field defined by whoever built them, and the cluster's default ingest pipeline computes the embedding from that text (failures are logged at once, 100 of them stop the run, a few are sent once more). The index's name is an alias of a dated index: `new_version` creates `<name>_<YYYYMMDD>_<HHMM>`, `fill_version` fills it, `publish_version` moves the name to it in one request and deletes the versions beyond the three latest (`KEPT_VERSIONS`); `versions` lists them. Filling embeds only what is new: every document is stored with two fingerprints, `content_hash` (all its fields but the timestamps) and `text_hash` (its `text`, which is all the embedding depends on), and the previous version serves as the cache of embeddings. A document the previous version holds unchanged is copied from it inside the cluster, without the ingest pipeline (`copy_documents`), as are the documents of other types (grants, EU calls); one with the same text and other fields changed is copied too, then every one of its fields is replaced by the built ones (a script that clears the document and keeps only its embedding and creation date: a partial update would leave a field that is no longer built), so it keeps its embedding; only new documents and new texts are indexed normally, which calls the model; the ones no longer built are left out; and the count is checked. Since most documents are copied and not sent, the result is then read back (`verify_version`): every document must carry the fingerprint of the one just built, with no other document of these types, and 2,000 documents drawn at random are compared field by field; any difference stops the run before the name moves. "Unchanged" is decided on the fingerprint of the whole document, every field and nested list (a researcher's publications, a unit's members), so a corrected field or a new accreditation makes the document changed. `updated` is therefore the date a document's content last changed. The first time, the name is still a plain index: it is replaced by the alias in that same request.
- **scripts/load_grants.py** and **scripts/load_eu_calls.py** — Placeholder data, from the Tableau API (needs the external `tableau_api` repo) and from a local CSV (`data/eu_calls.csv`), kept for now; nothing runs them since `scripts/reindex.py` and the listeprof loader `load_prof_api.py` were removed (the pipeline replaced them).

## To discuss

Points for Gaël, about the pipeline: `src/edi_pipeline/AGENTS.md`.

### With BI (the cluster's administrators)

- **Index templates.** One index per pipeline (below) means every such index needs the same mapping and embedding step. Today each is created from `index-config.json`. An index template would give them to any new index automatically; creating one probably needs rights this account does not have.
- **The embedding model is shared.** The ingest pipeline `text-to-embedding` calls Qwen3-Embedding-8B on RCP for every document, 32 per request. On 2 December 2026 around 16:00 another user's bulk job put 7,780 requests in its queue and searches waited up to 16 minutes (they need the model for their query). Our own indexing is such a job for the others: 151,000 documents, 35 minutes. Worth asking BI whether bulk indexing can get a queue of its own or a lower priority than searches.
- **Scrolling.** This account may not scroll through an index (`indices:data/read/scroll/clear` is refused), so documents are looked up by ID or paged with a point in time.

### Indices

To its users the index is one thing with one name (`OPENSEARCH_INDEX_NAME`); they filter on `type` and never need to know what is stored where. Behind the name there are dated versions of the core index, `<name>_<YYYYMMDD>_<HHMM>`, the name being an alias of the latest: the pipeline fills a new version on the side and moves the alias when it is complete, so searches never see a half-filled index and a failed run changes nothing (the three latest versions are kept, to go back by moving the alias by hand). Collections are `<name>-<collection>`: the underscore and the hyphen keep the two apart. There is one index per pipeline, not per document type, because the documents of a pipeline refer to each other (a publication to its authors, an author to their units): the core index `<name>` holds the publications, researchers and units of this pipeline and is written by it alone; a collection (a colleague's own documents, and later the grants or the EU calls if they get their own pipeline) is an index `<name>-<collection>`. Searches run over `<name>,<name>-*`. A collection is deleted or rebuilt by dropping its index, with no risk to the others. Implemented in the client (`collections.py`, `search.py`); the grants and EU calls are still in the core index.

## OpenSearch Details

- **Index config**: `src/epfl_data_index/index-config.json`, inside the package so that it is installed with it.
- **Pipeline**: `nlp-ingest-pipeline` must exist on the cluster (declared as `default_pipeline`).
- **Vector field**: `embedding` is `knn_vector`, 4096 dims, `l2` space.
- **Dynamic mapping**: Strings map to `text` with a `keyword` subfield (`ignore_above: 256`).

## Conventions

- Env var keys are **uppercase** and named after the service they configure (`OPENSEARCH_HOST`, `OPENALEX_API_KEY`, `RCP_BASE_URL`), with no project prefix, so that the shared credentials file serves several projects. Only the pipeline's own settings keep one (`EDI_PIPELINE_CACHE_DIR`, `EDI_LINKS_DIR`).
- Document IDs are namespaced: `publication:<id>`, `professor:<sciper>`, `unit:<cf>` (`unit:code-<code>` for a unit with no centre financier).
- `text` field is the canonical field for embedding and full-text search; it is assembled manually in each loader script (`build_text` helpers).
- The package `__init__.py` exports what colleagues use: `search`, `fetch_all`, `knn`, `get`, `embed`, `Document`, and the collection functions `create_collection`, `add_documents`, `delete_collection`, `list_collections`. `index_documents` and the functions that publish a version of the index are the pipeline's, imported from `epfl_data_index.index`.

## Common Tasks

- **Add a new doc type**: Add a Pydantic model in `models/` inheriting from `Document`, then build its instances (as `edi_pipeline/documents.py` does for the pipeline's types), and index them with `index_documents`.
- **Change embedding behavior**: Edit `index-config.json` (dimension, space_type) and the `embed()` call in `search.py`.
- **Add search variants**: Put new query DSL builders in `search.py` and expose in `__init__.py` if public.

## Notes

- All search and index functions accept an optional `index_name` parameter; they default to the value of `OPENSEARCH_INDEX_NAME` (or `shared_test` if it is not set).
- Run tests with `python -m pytest tests/`.
- Rebuild and reindex the publications, researchers and units with `edi-pipeline run --index` (about 2.5 h for 2021–2026 from a partly cold cache).
- Both packages are in the wheel. The client's dependencies are the default ones; the pipeline's are the `pipeline` extra (`pip install -e ".[pipeline]"`: `ldap3`, `openai`, `requests`), plus `setmatch` from its own checkout for `edi-pipeline resolve`. `tests/test_edi_pipeline.py` is offline, with HTTP monkeypatched.
