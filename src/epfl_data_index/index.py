import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import json

from opensearchpy import helpers

from epfl_data_index.client import get_client
from epfl_data_index.config import CONFIG
from epfl_data_index.models import Document

logger = logging.getLogger(__name__)

# In the package, so that it is installed with it.
INDEX_CONFIG_PATH = Path(__file__).with_name("index-config.json")

# Failed documents after which an indexing run is stopped: more than a busy
# cluster explains, so something is wrong with the documents or the cluster.
MAX_FAILURES = 100


def index_config() -> dict:
    """Settings and mapping every index is created with (`index-config.json`)."""
    with open(INDEX_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def create_index(index_name: Optional[str] = None):
    """Create (or recreate) the index using `index-config.json`.

    WARNING: This deletes the index if it already exists.
    """
    index_name = index_name or CONFIG["OPENSEARCH_INDEX_NAME"]
    client = get_client()
    if client.indices.exists(index=index_name):
        client.indices.delete(index=index_name)

    client.indices.create(index=index_name, body=index_config())
    logger.info(f"Created index: {index_name}")


def delete_documents(types: list[str], index_name: Optional[str] = None) -> int:
    """Delete every document of the given types from the index; returns how many.

    For replacing one kind of content (the publications, professors and
    units of a pipeline run) while the others (grants, EU calls) stay.

    The number is counted in the index before and after, not read from the
    answer: the cluster's gateway can answer 502 to a deletion that goes
    through, and the client's second try then finds nothing left and says 0.
    Raises if documents of these types are still there.
    """
    index_name = index_name or CONFIG["OPENSEARCH_INDEX_NAME"]
    client = get_client()
    query = {"query": {"terms": {"type": types}}}

    def count() -> int:
        client.indices.refresh(index=index_name, request_timeout=600)
        return client.count(index=index_name, body=query, request_timeout=600)["count"]

    before = count()
    client.delete_by_query(index=index_name, body=query, refresh=True, request_timeout=600)
    left = count()
    if left:
        raise RuntimeError(f"{left} of {before} documents of types {types} are still in {index_name}")
    logger.info(f"Deleted {before} documents of types {types} from {index_name}.")
    return before


def index_documents(docs: list[Document], index_name: Optional[str] = None) -> None:
    """Index a list of Pydantic Document models in bulk.

    Documents must have `id`, `type`, `name` and `text` set. `created` and
    `updated` timestamps are always set by this function.
    """
    index_name = index_name or CONFIG["OPENSEARCH_INDEX_NAME"]

    now = datetime.now(timezone.utc).isoformat()

    actions = [
        {
            "_index": index_name,
            "_id": doc.id,
            "_source": doc.model_dump(exclude={"created", "updated"}) | {"created": now, "updated": now},
        }
        for doc in docs
    ]

    # The ingest pipeline batches `batch_size`=32 documents into a single
    # prediction request, and the remote gateway counts requests (not texts)
    # against max_parallel_requests. Keep chunk_size aligned with the
    # pipeline's batch_size so each chunk maps to exactly one inference call.
    # A failure must not be raised from inside the loop: `parallel_bulk` then
    # waits forever for its thread pool, and the error is never shown. So a
    # failed document is logged when it fails, and the run goes on; once
    # there are MAX_FAILURES of them the feed of documents is cut, which
    # ends the loop within the chunks already sent. A few failures are
    # usually a busy cluster: those documents are sent once more at the end.
    stop = threading.Event()

    def feed():
        for action in actions:
            if stop.is_set():
                return
            yield action

    def send(batch):
        return helpers.parallel_bulk(
            get_client(), batch, thread_count=5, chunk_size=32, request_timeout=300,
            raise_on_error=False, raise_on_exception=False,
        )

    failures = []
    for ok, info in send(feed()):
        if not ok:
            failures.append(info)
            logger.warning(f"Indexing failed for a document ({len(failures)} so far): {str(info)[:500]}")
            if len(failures) >= MAX_FAILURES:
                stop.set()
    if stop.is_set():
        raise RuntimeError(
            f"Indexing stopped after {len(failures)} failures; the first: {str(failures[0])[:1000]}"
        )
    if failures:
        failed = {next(iter(info.values())).get("_id") for info in failures}
        logger.warning(f"Sending {len(failed)} failed documents once more.")
        again = [info for ok, info in send(a for a in actions if a["_id"] in failed) if not ok]
        if again:
            raise RuntimeError(
                f"Indexing failed twice for {len(again)} of {len(docs)} documents; the first: {str(again[0])[:1000]}"
            )

    logger.info(f"Indexed {len(docs)} documents.")
