"""Search functions of the client: `search`, `knn`, `get`, `fetch_all`, `embed`.

Common options of the first three:

- `type`: one document type or several ("publication", "professor", "unit"...).
- `index_name`: the index, `OPENSEARCH_INDEX_NAME` by default. It is searched
  as a whole: what the pipeline maintains and every collection added to it
  (`collections.py`), which are separate indices behind the same name.
- `include_text`, `include_embeddings`: the heavy fields, left out by default.
- `as_dataframe`: a pandas DataFrame, one row per document, instead of a list
  of dicts.
"""
from typing import Optional, Union

import pandas as pd

from epfl_data_index.client import get_client
from epfl_data_index.config import CONFIG


def _normalize_doc_type(doc_type: Optional[Union[str, list[str]]]) -> list[str]:
    if not doc_type:
        return []
    if isinstance(doc_type, str):
        return [doc_type]
    return doc_type


def _source_filter(include_text: bool, include_embeddings: bool) -> dict:
    excludes = []
    if not include_text:
        excludes.append("text")
    if not include_embeddings:
        excludes.append("embedding")
    return {"excludes": excludes}


def _everything(index_name: Optional[str]) -> str:
    """The index and its collections, as the pattern OpenSearch searches: `name,name-*`."""
    index_name = index_name or CONFIG["OPENSEARCH_INDEX_NAME"]
    return f"{index_name},{index_name}-*"


def _results(hits: list[dict], scored: bool, as_dataframe: bool):
    """Documents of the hits, with their score when there is one."""
    documents = [{**hit["_source"], **({"_score": hit["_score"]} if scored else {})} for hit in hits]
    return pd.DataFrame(documents) if as_dataframe else documents


def embed(texts: list[str]) -> list[list[float]]:
    """Compute embedding vectors for a list of texts using the configured model."""
    client = get_client()
    response = client.plugins.ml.predict(
        algorithm_name="text_embedding",
        model_id=CONFIG["OPENSEARCH_EMBEDDING_MODEL_ID"],
        body={
            "text_docs": texts,
            "target_response": ["sentence_embedding"]
        }
    )

    results = []
    for i, r in enumerate(response.get("inference_results", [])):
        if r.get("status_code") != 200 or "output" not in r or not r["output"]:
            raise RuntimeError(f"Embedding inference failed for text at index {i}: {r}")
        results.append(r["output"][0]["data"])

    return results


def get(
    id: str,
    include_text: bool = False,
    include_embeddings: bool = False,
    index_name: Optional[str] = None,
) -> Optional[dict]:
    """The document of this ID ("professor:105292", "unit:634"), or None when there is none."""
    hits = get_client().search(index=_everything(index_name), body={
        "_source": _source_filter(include_text, include_embeddings),
        "query": {"ids": {"values": [id]}},
        "size": 1,
    })["hits"]["hits"]
    return hits[0]["_source"] if hits else None


def fetch_all(
    type: Optional[Union[str, list[str]]] = None,
    page_size: int = 500,
    include_text: bool = False,
    include_embeddings: bool = False,
    index_name: Optional[str] = None,
    as_dataframe: bool = False,
) -> Union[list[dict], pd.DataFrame]:
    """Every document, or every document of the given types (options: module docstring)."""
    client = get_client()
    type = _normalize_doc_type(type)
    index_name = _everything(index_name)

    if type:
        query = {"terms": {"type": type}}
    else:
        query = {"match_all": {}}

    total = client.count(index=index_name, body={"query": query})["count"]

    body = {
        "_source": _source_filter(include_text, include_embeddings),
        "query": query,
        "sort": [{"_id": "asc"}, {"_index": "asc"}],
    }

    # Small result set: single regular search, no PIT needed
    if total <= page_size:
        body["size"] = total
        response = client.search(index=index_name, body=body)
        return _results(response["hits"]["hits"], False, as_dataframe)

    # Large result set: point-in-time pagination
    body["size"] = page_size
    pit_id = client.create_pit(index=index_name, keep_alive="5m")["pit_id"]
    body["pit"] = {"id": pit_id, "keep_alive": "5m"}
    all_hits = []

    try:
        remaining = total
        while True:
            # Fetch next batch
            body["size"] = min(page_size, remaining)
            response = client.search(body=body)  # no index= when using PIT

            # Break if no hits
            hits = response["hits"]["hits"]
            if not hits:
                break

            # Store new hits
            all_hits.extend(hits)

            # Refresh pit_id
            pit_id = response.get("pit_id", pit_id)
            body["pit"]["id"] = pit_id
            body["search_after"] = hits[-1]["sort"]

            # Update remaining documents
            remaining -= len(hits)

            # Break if no more documents
            if remaining <= 0 or len(hits) < body["size"]:
                break
    finally:
        # Clear pit
        client.delete_pit(body={"pit_id": pit_id})

    return _results(all_hits, False, as_dataframe)


def search(
    query: Union[str, list[str]],
    type: Optional[Union[str, list[str]]] = None,
    size: int = 10,
    include_text: bool = False,
    include_embeddings: bool = False,
    index_name: Optional[str] = None,
    as_dataframe: bool = False,
) -> Union[list[dict], pd.DataFrame]:
    """The `size` documents closest in meaning to the query, best first, each with its `_score`.

    `query` is a text or several; with several, a document's score adds up
    over the texts. Options: module docstring.
    """
    client = get_client()
    if isinstance(query, str):
        query = [query]

    type = _normalize_doc_type(type)
    index_name = _everything(index_name)

    # The type is filtered inside the vector search: the `size` closest documents *of that
    # type*. Filtered afterwards, the closest documents of any type are picked first, and a
    # type that is not among them comes back with unrelated documents.
    type_filter = {"filter": {"terms": {"type": type}}} if type else {}
    body = {
        "_source": _source_filter(include_text, include_embeddings),
        "size": size,
        "query": {
            "bool": {
                "should": [
                    {
                        "neural": {
                            "embedding": {
                                "query_text": q,
                                "model_id": CONFIG["OPENSEARCH_EMBEDDING_MODEL_ID"],
                                "k": size,
                                **type_filter,
                            }
                        }
                    }
                    for q in query
                ]
            }
        },
    }

    response = client.search(index=index_name, body=body)
    return _results(response["hits"]["hits"], True, as_dataframe)


def knn(
    id: str,
    type: Optional[Union[str, list[str]]] = None,
    size: int = 10,
    include_text: bool = False,
    include_embeddings: bool = False,
    index_name: Optional[str] = None,
    as_dataframe: bool = False,
) -> Union[list[dict], pd.DataFrame]:
    """The `size` documents closest to the document of this ID, best first, each with its `_score`.

    For example the publications closest to a professor, or the units closest
    to an EU call. Options: module docstring.
    """
    client = get_client()
    type = _normalize_doc_type(type)
    index_name = _everything(index_name)

    # Not `client.get`: it reads one index, and the document may be in a collection.
    found = client.search(index=index_name, body={
        "query": {"ids": {"values": [id]}}, "_source": ["embedding"], "size": 1,
    })["hits"]["hits"]
    embedding = found[0]["_source"].get("embedding") if found else None
    if not embedding:
        raise ValueError(f"Document {id} has no embedding")

    # The reference document is left out, and the type restricted, inside the vector search:
    # the `size` closest among the documents that qualify (see `search`).
    among = {"must_not": [{"ids": {"values": [id]}}]}
    if type:
        among["filter"] = [{"terms": {"type": type}}]
    body = {
        "_source": _source_filter(include_text, include_embeddings),
        "size": size,
        "query": {"knn": {"embedding": {"vector": embedding, "k": size, "filter": {"bool": among}}}},
    }

    response = client.search(index=index_name, body=body)
    return _results(response["hits"]["hits"], True, as_dataframe)

