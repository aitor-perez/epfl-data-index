# EPFL Data Index

A shared, searchable index of EPFL research: publications, researchers, units, and whatever documents you add to it. This Python library searches it by meaning.

```python
import epfl_data_index as edi

edi.search("perovskite solar cells", type="professor", size=3)
# [{'id': 'professor:...', 'name': 'Mohammad Khaja Nazeeruddin', '_score': 0.68, ...}, ...]
```

Every document has a `text`, from which an embedding is computed when it is indexed (by a model hosted at [RCP](https://www.epfl.ch/research/facilities/rcp/)). A search embeds your query the same way and returns the closest documents, so it finds documents on the topic even when they share no word with the query.

## Install

Python ≥ 3.11, from EPFL's GitLab:

```bash
pip install git+ssh://git@gitlab-ssh.epfl.ch/p-data/epfl-data-index.git
```

Then tell it where the index is, in a `.env` file or in your shell (ask P-DATA for the values):

```env
OPENSEARCH_HOST=...
OPENSEARCH_PORT=9200
OPENSEARCH_USER=...
OPENSEARCH_PASSWORD=...
```

The library reads the environment; it does not load `.env` itself. In a script or notebook:

```python
from dotenv import load_dotenv; load_dotenv()
```

Two optional variables: `OPENSEARCH_INDEX_NAME` (the index, default `shared_test`) and `OPENSEARCH_EMBEDDING_MODEL_ID`.

## What is in the index

| `type` | What | ID | How many (Dec. 2026) |
|---|---|---|---|
| `publication` | Publications of EPFL researchers, 2021–2026, from Infoscience and OpenAlex | `publication:<Infoscience UUID or OpenAlex ID>` | 138,887 |
| `professor` | Researchers: everyone with a sciper who signed a publication in Infoscience, professors or not | `professor:<sciper>` | 11,508 |
| `unit` | EPFL units (labs, institutes, sections, centres...) | `unit:<cf>`, or `unit:code-<code>` | 860 |
| `grant` | Grants (placeholder data) | `grant:<id>` | 13,215 |
| `eu_call` | EU calls (placeholder data) | `eu_call:<id>` | 434 |

Every document has `id`, `type`, `name`, `url`, `created`, `updated`, plus `text` and `embedding`, which are heavy and left out of results unless you ask (`include_text=True`, `include_embeddings=True`).

### publication

| Field | |
|---|---|
| `title`, `abstract`, `year`, `doi` | |
| `publication_type` | Infoscience's type when the record is in Infoscience (`text::journal::journal article::research article`, `text::thesis::doctoral thesis`...), OpenAlex's otherwise (`article`, `conference-paper`, `preprint`...) |
| `openalex_type` | OpenAlex's type (`article`, `review`, `preprint`...) whenever the publication is in OpenAlex, also when it is in Infoscience too |
| `infoscience_url`, `openalex_url` | Which sources hold it: both, or one. To keep what Infoscience holds, filter on a non-empty `infoscience_url` |
| `written_at` | `"EPFL"` when Infoscience says it was written at EPFL; empty for works deposited afterwards and for OpenAlex-only works |
| `authors` | The authors **who are researchers in the index**, not all authors: `id`, `sciper`, `name`, `firstname`, `lastname` |
| `units` | The units the publication is attributed to in Infoscience; empty for OpenAlex-only works |

About three quarters of the publications are in OpenAlex only: mostly what researchers published before joining or after leaving EPFL. Keep `written_at == "EPFL"` or a non-empty `infoscience_url` to stay with EPFL's own output.

### professor (researchers)

| Field | |
|---|---|
| `sciper`, `firstname`, `lastname`, `email`, `orcid` | |
| `is_professor` | True for the professorial ranks; the type is `professor` for everyone |
| `at_epfl` | True if the person is in EPFL's directory today. False: they have left |
| `class_acc` | Rank class in the directory (`Corps professoral`, `Personnel scientifique`, `Assistant-e`...) |
| `units` | Their main unit today, with their function as `role` |
| `secondary_units` | Their other units: sections where they teach, doctoral programs, centres |
| `publications` | Their publications in the index: `id`, `title`, `year`, `doi` |

### unit

| Field | |
|---|---|
| `acronym`, `unit_name`, `unit_type` | `unit_type` is the directory's category: `Laboratoire`, `Institut`, `Section`, `Centre`... |
| `cf`, `unit_code` | Centre financier (some units have none) and unit code |
| `acronym_level_2`, `acronym_level_3`, `cf_level_2`, `cf_level_3` | Its school (`SB`) and institute (`ISIC`) |
| `professors` | The researchers whose main unit it is, with their `role` |
| `publications` | The publications attributed to it in Infoscience |

A publication's units and its authors' units are two different things: where the work was attributed, and where each person is today. They often differ.

## Search

`search`, `knn` and `fetch_all` take `type` (one type or a list) and return a list of dicts, or a pandas DataFrame with `as_dataframe=True`. [`examples/usage.py`](examples/usage.py) runs the typical uses end to end: experts on a topic, what is close to a lab or an EU call, EPFL's output on a topic, your own documents.

**By topic.** The closest documents, best first, each with a `_score`:

```python
edi.search("machine learning for protein design", type="unit", size=5)
edi.search(["battery recycling", "lithium recovery"], type="publication", size=20)
```

**By similarity to a document.** The nearest neighbours of a document you know:

```python
# Who works on what this EU call asks for?
edi.knn("eu_call:HORIZON-CID-2026-01-01", type="professor", size=20)
# Publications close to a lab's work
edi.knn("unit:634", type="publication", size=10)
```

**One document by its ID:**

```python
edi.get("professor:105292")   # None when there is no such document
```

**Everything of a type**, to filter and count yourself:

```python
researchers = edi.fetch_all("professor", as_dataframe=True)
current_professors = researchers[researchers.is_professor & (researchers.at_epfl == True)]
```

`fetch_all("publication")` returns the whole 139,000: allow a few minutes.

Searches rank by meaning only. To restrict on a field (year, unit, professors only), ask for more results than you need and filter them:

```python
people = edi.search("quantum sensing", type="professor", size=100, as_dataframe=True)
people[people.is_professor & (people.at_epfl == True)].head(10)
```

## Add your own documents

Documents you add go in a *collection*: a set you create, fill and can delete as a whole. Once added they are part of the index, found by the same searches as everything else.

```python
from epfl_data_index import Document

edi.create_collection("startups")
edi.add_documents("startups", [
    Document(
        id="startup:CHE-123.456.789",       # unique in the whole index: start it with your own type
        type="startup",
        name="ABC SA",
        text="ABC SA develops perovskite modules for building facades...",   # what is searched
    ),
])

edi.search("solar facades")                        # finds it among everything else
edi.search("solar facades", type="startup")        # or among startups only
edi.knn("startup:CHE-123.456.789", type="professor")   # researchers close to it

edi.list_collections()            # ['startups']
edi.delete_collection("startups") # removes the collection and its documents; cannot be undone
```

For fields of your own, subclass `Document`:

```python
from typing import Literal, Optional

class Startup(Document):
    type: Literal["startup"] = "startup"
    zip: Optional[str] = None
```

Adding a document whose `id` is already in the collection replaces it. Write a good `text`: it is all the search sees. Put in it what the document is about, in full sentences (title, description, keywords), not codes or numbers. Embedding takes time: count roughly a minute per 2,000 documents.

The publications, researchers and units are maintained by the pipeline below and cannot be changed from here.

## For maintainers

The publications, researchers and units are rebuilt from Infoscience, OpenAlex and EPFL's directory by the `edi_pipeline` package of this repository:

```bash
git clone git@gitlab-ssh.epfl.ch:p-data/epfl-data-index.git && cd epfl-data-index
pip install -e ".[pipeline,test]" -e ../setmatch
edi-pipeline run --index      # disambiguate the authors, fetch their works, build the documents, publish a new version of the index
edi-pipeline --help           # the steps one by one
python -m pytest tests/
```

How it works, what it assumes and what is still open: [`src/edi_pipeline/AGENTS.md`](src/edi_pipeline/AGENTS.md). For the client and the index: [`AGENTS.md`](AGENTS.md).
