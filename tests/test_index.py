from typing import Literal
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from epfl_data_index.index import index_documents
from epfl_data_index.models import Document


class SampleDocument(Document):
    type: Literal["sample"] = "sample"


def test_document_requires_name():
    with pytest.raises(ValidationError, match="name"):
        SampleDocument(id="sample:1", text="some text")


def test_document_requires_text():
    with pytest.raises(ValidationError, match="text"):
        SampleDocument(id="sample:1", name="Sample")


# --- how indexing handles failures (no cluster: the bulk helper is replaced) ---

from epfl_data_index import index
from epfl_data_index.models import Publication


def _docs(n):
    return [Publication(id=f"publication:{i}", name=f"P{i}", text=f"text {i}") for i in range(n)]


def _fake_bulk(fail, sent):
    """A stand-in for `helpers.parallel_bulk`: fails the IDs `fail(call number)` gives."""
    calls = []

    def parallel_bulk(client, actions, **options):
        calls.append(1)
        assert options["raise_on_error"] is False and options["raise_on_exception"] is False
        for action in actions:
            sent.append(action["_id"])
            failed = action["_id"] in fail(len(calls))
            yield (not failed, {"index": {"_id": action["_id"], "status": 429 if failed else 201}})

    return parallel_bulk


def test_a_few_failed_documents_are_sent_once_more(monkeypatch):
    sent = []
    monkeypatch.setattr(index, "get_client", lambda: None)
    monkeypatch.setattr(index.helpers, "parallel_bulk", _fake_bulk(
        lambda call: {"publication:3", "publication:7"} if call == 1 else set(), sent))
    index.index_documents(_docs(10), index_name="test")
    assert sent[:10] == [f"publication:{i}" for i in range(10)]
    assert sent[10:] == ["publication:3", "publication:7"]


def test_documents_failing_twice_raise(monkeypatch):
    monkeypatch.setattr(index, "get_client", lambda: None)
    monkeypatch.setattr(index.helpers, "parallel_bulk", _fake_bulk(lambda call: {"publication:3"}, []))
    with pytest.raises(RuntimeError, match="failed twice for 1 of 10"):
        index.index_documents(_docs(10), index_name="test")


def test_indexing_stops_early_when_failures_pile_up(monkeypatch):
    sent = []
    monkeypatch.setattr(index, "get_client", lambda: None)
    monkeypatch.setattr(index, "MAX_FAILURES", 5)
    monkeypatch.setattr(index.helpers, "parallel_bulk", _fake_bulk(
        lambda call: {f"publication:{i}" for i in range(1000)}, sent))
    with pytest.raises(RuntimeError, match="stopped after 5 failures"):
        index.index_documents(_docs(1000), index_name="test")
    assert len(sent) < 20  # the feed was cut: the other documents were never sent


# --- dated indices behind one name ---

class _Indices:
    """The cluster's indices and aliases, as far as publishing a version needs them."""

    def __init__(self, indices, aliases=None):
        self.indices, self.aliases, self.calls = set(indices), dict(aliases or {}), []

    def get(self, index):
        return {name: {} for name in self.indices if name.startswith(index.rstrip("*"))}

    def exists(self, index):
        return index in self.indices or index in self.aliases

    def exists_alias(self, name):
        return name in self.aliases

    def get_alias(self, name):
        return {self.aliases[name]: {}}

    def update_aliases(self, body):
        self.calls.append(body["actions"])
        for action in body["actions"]:
            (kind, args), = action.items()
            if kind == "remove_index":
                self.indices.discard(args["index"])
            elif kind == "remove":
                self.aliases.pop(args["alias"])
            else:
                self.aliases[args["alias"]] = args["index"]

    def delete(self, index):
        self.indices.discard(index)


def _publish(monkeypatch, indices, aliases=None, **options):
    cluster = _Indices(indices, aliases)
    client = type("Client", (), {"indices": cluster})()
    monkeypatch.setattr(index, "get_client", lambda: client)
    removed = index.publish_version("core_20261205_0900", "core", **options)
    return cluster, removed


def test_the_name_moves_to_the_new_version_in_one_step_and_three_versions_are_kept(monkeypatch):
    versions = ["core_20261201_0900", "core_20261202_0900", "core_20261203_0900", "core_20261204_0900", "core_20261205_0900"]
    cluster, removed = _publish(monkeypatch, versions + ["core-mine", "core_trial"], {"core": "core_20261204_0900"})

    assert cluster.calls == [[
        {"remove": {"index": "core_20261204_0900", "alias": "core"}}, {"add": {"index": "core_20261205_0900", "alias": "core"}}]]
    assert cluster.aliases == {"core": "core_20261205_0900"}
    assert removed == ["core_20261201_0900", "core_20261202_0900"]
    # a collection and an index that only resembles a version are not touched
    assert cluster.indices == {"core_20261203_0900", "core_20261204_0900", "core_20261205_0900", "core-mine", "core_trial"}


def test_the_first_time_the_name_is_an_index_and_is_replaced_in_the_same_step(monkeypatch):
    cluster, removed = _publish(monkeypatch, ["core", "core_20261205_0900"])

    assert cluster.calls == [[{"remove_index": {"index": "core"}}, {"add": {"index": "core_20261205_0900", "alias": "core"}}]]
    assert removed == ["core"] and cluster.indices == {"core_20261205_0900"} and cluster.aliases == {"core": "core_20261205_0900"}


# --- a new version reuses what did not change ---

def test_only_new_documents_and_new_texts_are_embedded(monkeypatch):
    def doc(i, text=None, name=None):
        return Document(id=f"publication:{i}", type="publication", name=name or f"P{i}", text=text or f"text {i}")

    before = [doc(1), doc(2), doc(3), doc(5)]
    docs = [doc(1), doc(2, name="Renamed"), doc(3, text="another text"), doc(4)]   # 5 is no longer built
    stored = {d.id: (index.content_hash(d), index.text_hash(d)) for d in before}
    held = {"n": 0}
    calls = {"delete": [], "update": [], "embedded": []}

    def copy(source, version, query):
        assert (source, version, query) == ("core", "core_v2", {"match_all": {}})
        held["n"] = len(before) + 2                        # the publications and two grants
        return held["n"]

    def bulk(client, actions, **options):
        for action in actions:
            calls[action["_op_type"]].append(action["_id"])
            held["n"] -= action["_op_type"] == "delete"
            if action["_op_type"] == "update":
                assert action["script"]["params"]["doc"]["name"] == "Renamed"   # every field replaced, embedding kept
            yield True, {}

    def index_documents(to_index, index_name):
        calls["embedded"] = [d.id for d in to_index]
        held["n"] += len(to_index)

    client = MagicMock()
    client.count.side_effect = lambda **kw: {"count": held["n"]}
    monkeypatch.setattr(index, "get_client", lambda: client)
    monkeypatch.setattr(index, "stored_hashes", lambda name, types: stored)
    monkeypatch.setattr(index, "copy_documents", copy)
    monkeypatch.setattr(index.helpers, "streaming_bulk", bulk)
    monkeypatch.setattr(index, "index_documents", index_documents)
    monkeypatch.setattr(index, "verify_version", lambda version, built: calls.setdefault("verified", len(built)))

    counts = index.fill_version("core_v2", docs, "core")

    assert counts == {"unchanged": 1, "updated": 1, "embedded": 2, "removed": 1, "others": 2}
    assert calls == {
        "delete": ["publication:3", "publication:5"],        # another text, and no longer built
        "update": ["publication:2"],                         # same text: keeps its embedding
        "embedded": ["publication:3", "publication:4"],
        "verified": 4,
    }


def test_fingerprints_of_a_document():
    doc = Document(id="publication:1", type="publication", name="P", text="text")
    same = Document(id="publication:1", type="publication", name="P", text="text", updated="2026-12-08")
    renamed = doc.model_copy(update={"name": "Q"})
    assert index.content_hash(doc) == index.content_hash(same)          # timestamps do not count
    assert index.content_hash(doc) != index.content_hash(renamed)
    assert index.text_hash(doc) == index.text_hash(renamed)             # the embedding depends on the text alone


def test_a_version_is_read_back_and_a_stale_field_is_caught(monkeypatch):
    docs = [Document(id=f"publication:{i}", type="publication", name=f"P{i}", text=f"text {i}") for i in (1, 2)]
    stored = {d.id: (index.content_hash(d), index.text_hash(d)) for d in docs}
    held = {d.id: index._source(d, "2026-12-08") | {"created": "2026-12-01"} for d in docs}
    client = MagicMock()
    client.mget.side_effect = lambda **kw: {"docs": [{"_id": i, "_source": held[i]} for i in kw["body"]["ids"]]}
    monkeypatch.setattr(index, "get_client", lambda: client)
    monkeypatch.setattr(index, "stored_hashes", lambda name, types: stored)

    index.verify_version("core_v2", docs)                                   # as built: fine

    held["publication:2"]["name"] = "a stale name"                           # copied from before, never corrected
    with pytest.raises(RuntimeError, match=r"publication:2 is not the document built; fields that differ: \['name'\]"):
        index.verify_version("core_v2", docs)
    held["publication:2"]["name"] = "P2"

    held["publication:2"]["leftover"] = "a field no longer built"
    with pytest.raises(RuntimeError, match="leftover"):
        index.verify_version("core_v2", docs)
    del held["publication:2"]["leftover"]

    monkeypatch.setattr(index, "stored_hashes", lambda name, types: stored | {"publication:9": ("x", "y")})
    with pytest.raises(RuntimeError, match="1 documents that are not built"):
        index.verify_version("core_v2", docs)
    monkeypatch.setattr(index, "stored_hashes", lambda name, types: stored | {"publication:1": ("older", "older")})
    with pytest.raises(RuntimeError, match="do not carry the fingerprint"):
        index.verify_version("core_v2", docs)
