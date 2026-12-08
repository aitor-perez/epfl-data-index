import hashlib
import logging
import random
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
# Documents read at a time when listing what an index holds.
HASH_PAGE_SIZE = 5000
# Documents of a new version read back and compared field by field with the ones built.
VERIFIED_SAMPLE = 2000
# What a stored document holds beside the built fields.
STORED_ONLY = ("embedding", "created", "updated")
# Replaces every field of a stored document by the built ones, keeping its embedding and
# creation date. Not a partial update: that would leave behind a field no longer built.
REPLACE_FIELDS = (
    "def kept = ['embedding': ctx._source.embedding, 'created': ctx._source.created]; "
    "ctx._source.clear(); ctx._source.putAll(params.doc); ctx._source.putAll(kept);"
)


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


def copy_documents(source: str, version: str, query: dict) -> int:
    """Copy into the empty index `version` the documents of `source` that match `query`; returns how many.

    Documents are copied with their embedding and without the ingest
    pipeline, so the embedding model is not called. The copy runs as a task
    on the cluster, which is watched through the document count: the
    gateway cuts a request after a minute, and this account may not read
    tasks.
    """
    client = get_client()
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


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def content_hash(doc: Document) -> str:
    """Fingerprint of a document's content: all its fields but the timestamps."""
    return _hash(json.dumps(doc.model_dump(exclude={"created", "updated"}), sort_keys=True, ensure_ascii=False))


def text_hash(doc: Document) -> str:
    """Fingerprint of a document's `text`, which is all its embedding depends on."""
    return _hash(doc.text)


def _source(doc: Document, now: str) -> dict:
    """What is stored for a document: its fields, `updated`, and the two fingerprints."""
    return doc.model_dump(exclude={"created", "updated"}) | {
        "updated": now, "content_hash": content_hash(doc), "text_hash": text_hash(doc)}


def stored_hashes(index_name: str, types: list[str]) -> dict[str, tuple[Optional[str], Optional[str]]]:
    """{document ID: (content_hash, text_hash)} for the documents of these types; None for a missing one."""
    client = get_client()
    pit = client.create_pit(index=index_name, keep_alive="5m")["pit_id"]
    body = {
        "size": HASH_PAGE_SIZE, "_source": ["content_hash", "text_hash"], "query": {"terms": {"type": types}},
        "sort": [{"_id": "asc"}], "pit": {"id": pit, "keep_alive": "5m"},
    }
    hashes: dict[str, tuple[Optional[str], Optional[str]]] = {}
    try:
        while True:
            response = client.search(body=body)
            hits = response["hits"]["hits"]
            hashes.update(
                (hit["_id"], (hit["_source"].get("content_hash"), hit["_source"].get("text_hash"))) for hit in hits)
            if len(hits) < HASH_PAGE_SIZE:
                return hashes
            body["pit"]["id"] = pit = response.get("pit_id", pit)
            body["search_after"] = hits[-1]["sort"]
    finally:
        client.delete_pit(body={"pit_id": pit})


def _bulk(client, actions, what: str) -> None:
    """Send delete or update actions; they do not go through the ingest pipeline. Raises on the first failure."""
    for ok, info in helpers.streaming_bulk(client, actions, chunk_size=500, request_timeout=300, raise_on_error=False):
        if not ok:
            raise RuntimeError(f"Could not {what}: {str(info)[:500]}")


def fill_version(version: str, docs: list[Document], previous: Optional[str] = None) -> dict[str, int]:
    """Fill the empty index `version` with `docs` and with everything else `previous` holds.

    `docs` are all the documents of their types; `previous` is the index in
    use, if there is one, and serves as the cache of embeddings: an
    embedding depends on the document's `text` alone. Compared with what
    `previous` holds (by `content_hash` and `text_hash`), a document is

    - unchanged: copied from `previous` as it is, inside the cluster;
    - changed, with the same text (a publication whose units changed):
      copied too, then every one of its fields is replaced by the built
      ones, and its embedding stays;
    - new, or with another text: indexed, which is what calls the
      embedding model;
    - no longer built: left out of `version`.

    "Unchanged" is decided on the fingerprint of the whole document, every
    field and every nested list, so nothing stale is carried over; and
    `verify_version` then reads the result back. The documents of other
    types (grants, EU calls) are copied as they are. Returns how many documents were {"unchanged", "updated", "embedded",
    "removed", "others"}; raises when `version` does not hold exactly them.
    """
    client = get_client()
    now = datetime.now(timezone.utc).isoformat()
    types = sorted({doc.type for doc in docs})
    stored = stored_hashes(previous, types) if previous else {}
    unchanged, updated, embedded = [], [], []
    for doc in docs:
        content, text = stored.get(doc.id, (None, None))
        (unchanged if content == content_hash(doc) else updated if text == text_hash(doc) else embedded).append(doc)
    if unchanged or updated:
        # Everything is copied in one task, then what is outdated is taken out or corrected:
        # a query naming 150,000 documents to copy would be too large.
        copied = copy_documents(previous, version, {"match_all": {}})
        kept = {doc.id for doc in unchanged} | {doc.id for doc in updated}
        _bulk(client, ({"_op_type": "delete", "_index": version, "_id": doc_id} for doc_id in stored if doc_id not in kept),
              f"take an outdated document out of {version}")
        _bulk(client, ({"_op_type": "update", "_index": version, "_id": doc.id,
                        "script": {"source": REPLACE_FIELDS, "lang": "painless", "params": {"doc": _source(doc, now)}}}
                       for doc in updated), f"update a document of {version}")
        others = copied - len(stored)
    else:
        embedded = list(docs)
        others = copy_documents(previous, version, {"bool": {"must_not": {"terms": {"type": types}}}}) if previous else 0
    index_documents(embedded, index_name=version)

    client.indices.refresh(index=version, request_timeout=600)
    held = client.count(index=version, request_timeout=600)["count"]
    if held != others + len(docs):
        raise RuntimeError(f"{version} holds {held} documents, not the {len(docs)} built and {others} of other types")
    verify_version(version, docs)
    counts = {"unchanged": len(unchanged), "updated": len(updated), "embedded": len(embedded),
              "removed": len(set(stored) - {doc.id for doc in docs}), "others": others}
    logger.info(f"{version}: {counts}")
    return counts


def verify_version(version: str, docs: list[Document], sample: int = VERIFIED_SAMPLE) -> None:
    """Check that `version` holds the documents as built; raises on the first difference.

    Two checks, since most documents were copied from the previous version
    and not sent: every document carries the fingerprint of the one built
    and no other document of these types is there; and `sample` documents,
    drawn at random, are read back and compared field by field.
    """
    client = get_client()
    built = {doc.id: doc for doc in docs}
    stored = stored_hashes(version, sorted({doc.type for doc in docs}))
    if stored.keys() != built.keys():
        extra, missing = sorted(stored.keys() - built.keys()), sorted(built.keys() - stored.keys())
        raise RuntimeError(f"{version}: {len(extra)} documents that are not built (first: {extra[:3]}), "
                           f"{len(missing)} built ones missing (first: {missing[:3]})")
    wrong = [doc_id for doc_id, doc in built.items() if stored[doc_id] != (content_hash(doc), text_hash(doc))]
    if wrong:
        raise RuntimeError(f"{version}: {len(wrong)} documents do not carry the fingerprint of the one built (first: {wrong[:3]})")

    drawn = random.sample(sorted(built), min(sample, len(built)))
    for start in range(0, len(drawn), 200):
        found = client.mget(index=version, body={"ids": drawn[start:start + 200]}, _source_excludes=["embedding"])["docs"]
        for hit in found:
            held = {key: value for key, value in hit["_source"].items() if key not in STORED_ONLY}
            expected = {key: value for key, value in _source(built[hit["_id"]], "").items() if key not in STORED_ONLY}
            if held != json.loads(json.dumps(expected)):
                differing = sorted(key for key in held.keys() | expected.keys() if held.get(key) != expected.get(key))
                raise RuntimeError(f"{version}: {hit['_id']} is not the document built; fields that differ: {differing}")
    logger.info(f"{version}: fingerprints of {len(built)} documents checked, {len(drawn)} read back field by field")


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
    `updated` timestamps are always set by this function, and so are the
    fingerprints `content_hash` and `text_hash`.
    """
    index_name = index_name or CONFIG["OPENSEARCH_INDEX_NAME"]

    now = datetime.now(timezone.utc).isoformat()

    actions = [
        {
            "_index": index_name,
            "_id": doc.id,
            "_source": _source(doc, now) | {"created": now},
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
