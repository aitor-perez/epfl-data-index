"""Collections: your own documents, added to the index.

The index is searched as one thing. Behind its name there are several
indices: the one the pipeline maintains (EPFL's publications, researchers
and units), which nobody else writes to, and one per collection. A
collection is a set of documents you add yourself (the publications of
another university, a list of calls, the documents of a project) and can
delete as a whole without touching the rest:

    create_collection("my_docs")
    add_documents("my_docs", [Document(id="thing:1", type="thing", name="...", text="...")])
    search("solar cells")                    # finds them with everything else
    search("solar cells", type="thing")      # or them only
    delete_collection("my_docs")

A document needs `id`, `type`, `name` and `text`; `text` is what is
embedded and searched. Any other field is kept as it is. IDs are shared by
the whole index: start them with a type of your own (`thing:1`), and adding
a document whose ID is already in the collection replaces it.
"""
from __future__ import annotations

import logging
import re

from epfl_data_index.client import get_client
from epfl_data_index.config import CONFIG
from epfl_data_index.index import index_config, index_documents
from epfl_data_index.models import Document

logger = logging.getLogger(__name__)


def _index_of(name: str) -> str:
    """The index behind a collection: `<index>-<name>`, which the searches' pattern `<index>-*` covers."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name or ""):
        raise ValueError(f"Collection name {name!r}: lowercase letters, digits, '_' and '-' only.")
    return f"{CONFIG['OPENSEARCH_INDEX_NAME']}-{name}"


def list_collections() -> list[str]:
    """Names of the collections there are."""
    prefix = f"{CONFIG['OPENSEARCH_INDEX_NAME']}-"
    return sorted(index[len(prefix):] for index in get_client().indices.get(index=f"{prefix}*"))


def create_collection(name: str) -> None:
    """Create an empty collection. Raises if it exists: nothing is ever overwritten."""
    index = _index_of(name)
    client = get_client()
    if client.indices.exists(index=index):
        raise ValueError(f"Collection {name!r} already exists.")
    client.indices.create(index=index, body=index_config())
    logger.info(f"Created collection {name} ({index})")


def add_documents(name: str, documents: list[Document]) -> None:
    """Add documents to a collection; a document whose ID is already in it is replaced.

    The documents can be searched as soon as this returns.
    """
    index = _index_of(name)
    index_documents(documents, index_name=index)
    get_client().indices.refresh(index=index)


def delete_collection(name: str) -> None:
    """Delete a collection and all its documents. This cannot be undone."""
    index = _index_of(name)
    get_client().indices.delete(index=index)
    logger.info(f"Deleted collection {name} ({index})")
