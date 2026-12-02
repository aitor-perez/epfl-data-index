from unittest.mock import MagicMock, patch

import pytest

from epfl_data_index import Document, add_documents, create_collection, delete_collection, list_collections
from epfl_data_index.config import CONFIG

CORE = CONFIG["OPENSEARCH_INDEX_NAME"]


def test_a_collection_is_an_index_of_its_own_with_the_index_configuration():
    client = MagicMock()
    client.indices.exists.return_value = False
    with patch("epfl_data_index.collections.get_client", return_value=client):
        create_collection("mine")
        created = client.indices.create.call_args.kwargs
        assert created["index"] == f"{CORE}-mine"
        assert created["body"]["mappings"]["properties"]["embedding"]["type"] == "knn_vector"

        client.indices.exists.return_value = True
        with pytest.raises(ValueError, match="already exists"):
            create_collection("mine")
    assert client.indices.create.call_count == 1 and not client.indices.delete.called


@pytest.mark.parametrize("name", ["", "*", "a,b", "Mine", "-x", "a*"])
def test_a_name_that_could_reach_another_index_is_refused(name):
    client = MagicMock()
    with patch("epfl_data_index.collections.get_client", return_value=client), \
            patch("epfl_data_index.collections.index_documents") as index_documents:
        for write in (create_collection, delete_collection, lambda n: add_documents(n, [])):
            with pytest.raises(ValueError, match="Collection name"):
                write(name)
    assert not client.mock_calls and not index_documents.called


def test_documents_are_added_to_the_collection_and_collections_are_listed():
    docs = [Document(id="thing:1", type="thing", name="A thing", text="A thing, described.")]
    client = MagicMock()
    with patch("epfl_data_index.collections.index_documents") as index_documents, \
            patch("epfl_data_index.collections.get_client", return_value=client):
        add_documents("mine", docs)
    index_documents.assert_called_once_with(docs, index_name=f"{CORE}-mine")
    client.indices.refresh.assert_called_once_with(index=f"{CORE}-mine")   # searchable on return

    client = MagicMock()
    client.indices.get.return_value = {f"{CORE}-mine": {}, f"{CORE}-calls": {}}
    with patch("epfl_data_index.collections.get_client", return_value=client):
        assert list_collections() == ["calls", "mine"]
