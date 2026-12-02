import logging
import re
import threading
import time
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

# Copying documents between indices: how often the count is read, and how long
# without progress before giving up.
COPY_POLL_SECONDS = 5
COPY_STALLED_SECONDS = 300


def index_config() -> dict:
    """Settings and mapping every index is created with (`index-config.json`)."""
    with open(INDEX_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


# How many dated indices are kept behind the index's name: the one in use and its predecessors.
KEPT_VERSIONS = 3


def versions(index_name: Optional[str] = None) -> list[str]:
    """The dated indices behind the index's name, oldest first: `<name>_<YYYYMMDD>_<HHMM>`."""
    index_name = index_name or CONFIG["OPENSEARCH_INDEX_NAME"]
    dated = re.compile(re.escape(index_name) + r"_\d{8}_\d{4}")
    return sorted(name for name in get_client().indices.get(index=f"{index_name}_*") if dated.fullmatch(name))


def new_version(index_name: Optional[str] = None) -> str:
    """Create an empty dated index, `<name>_<YYYYMMDD>_<HHMM>`, and return its name.

    The index's name is an alias of the dated index in use. A new version
    is filled on the side, then `publish_version` moves the alias to it:
    searches see the old documents until that moment, then the new ones.
    """
    index_name = index_name or CONFIG["OPENSEARCH_INDEX_NAME"]
    version = f"{index_name}_{datetime.now().strftime('%Y%m%d_%H%M')}"
    get_client().indices.create(index=version, body=index_config())
    logger.info(f"Created index {version}")
    return version


def copy_documents(source: str, version: str, except_types: list[str]) -> int:
    """Copy into `version` every document of `source` whose type is not in `except_types`; returns how many.

    Documents are copied with their embedding and without the ingest
    pipeline, so the embedding model is not called. For what the pipeline
    does not rebuild (grants, EU calls). The copy runs as a task on the
    cluster, which is watched through the document count: the gateway cuts
    a request after a minute, and this account may not read tasks.
    """
    client = get_client()
    query = {"bool": {"must_not": {"terms": {"type": except_types}}}}
    expected = client.count(index=source, body={"query": query})["count"]
    if not expected:
        return 0
    client.reindex(
        body={"source": {"index": source, "query": query, "size": 500}, "dest": {"index": version, "pipeline": "_none"}},
        wait_for_completion=False,
    )
    copied, last_progress = 0, time.time()
    while copied < expected:
        time.sleep(COPY_POLL_SECONDS)
        client.indices.refresh(index=version)
        count = client.count(index=version)["count"]
        if count > copied:
            copied, last_progress = count, time.time()
        elif time.time() - last_progress > COPY_STALLED_SECONDS:
            raise RuntimeError(f"Copy from {source} to {version} stopped at {copied} of {expected} documents")
    logger.info(f"Copied {copied} documents from {source} to {version}")
    return copied


def publish_version(version: str, index_name: Optional[str] = None, keep: int = KEPT_VERSIONS) -> list[str]:
    """Point the index's name at `version`, in one step, and delete the versions beyond the `keep` latest.

    Returns the names of the indices deleted. The first time, the name is
    still an index of its own: it is removed in the same step, so there is
    no moment without an index under that name.
    """
    index_name = index_name or CONFIG["OPENSEARCH_INDEX_NAME"]
    client = get_client()
    actions: list[dict] = []
    removed: list[str] = []
    if client.indices.exists_alias(name=index_name):
        actions += [{"remove": {"index": old, "alias": index_name}} for old in client.indices.get_alias(name=index_name)]
    elif client.indices.exists(index=index_name):
        actions.append({"remove_index": {"index": index_name}})
        removed.append(index_name)
    actions.append({"add": {"index": version, "alias": index_name}})
    client.indices.update_aliases(body={"actions": actions})
    logger.info(f"{index_name} now points at {version}")

    older = [name for name in versions(index_name) if name < version]
    for name in older[:max(0, len(older) - (keep - 1))]:
        client.indices.delete(index=name)
        removed.append(name)
    if removed:
        logger.info(f"Deleted {', '.join(removed)}")
    return removed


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
