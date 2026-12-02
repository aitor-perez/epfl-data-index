"""Client of the EPFL Data Index: search it, and add collections of your own to it."""
from epfl_data_index.collections import add_documents, create_collection, delete_collection, list_collections
from epfl_data_index.models import Document
from epfl_data_index.search import embed, fetch_all, get, knn, search

__all__ = [
    "search", "knn", "get", "fetch_all", "embed",
    "Document", "create_collection", "add_documents", "delete_collection", "list_collections",
]
