from __future__ import annotations

from typing import Literal, Optional

from epfl_data_index.models.document import Document, NestedDocument


class Publication(Document):
    type: Literal["publication"] = "publication"
    publication_id: Optional[str] = None
    title: Optional[str] = None
    year: Optional[int] = None
    doi: Optional[str] = None
    infoscience_url: Optional[str] = None
    openalex_url: Optional[str] = None
    abstract: Optional[str] = None
    # Infoscience epfl.writtenAt: "EPFL" when written at EPFL, None for
    # retrospective deposits (kept, not filtered, at fetch time).
    written_at: Optional[str] = None
    # Kind of publication: Infoscience's dc.type when the record is in
    # Infoscience, OpenAlex's work type otherwise.
    publication_type: Optional[str] = None
    # OpenAlex's work type ("article", "preprint"...), whenever the
    # publication is in OpenAlex, also when Infoscience decides publication_type.
    openalex_type: Optional[str] = None

    authors: list["NestedProfessor"] = []
    units: list["NestedUnit"] = []


class NestedPublication(NestedDocument):
    type: Literal["publication"] = "publication"
    publication_id: Optional[str] = None
    title: Optional[str] = None
    year: Optional[int] = None
    doi: Optional[str] = None
