from typing import Literal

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
