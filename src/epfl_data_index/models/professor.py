from __future__ import annotations

from typing import Literal, Optional

from epfl_data_index.models.document import Document, NestedDocument


class Professor(Document):
    type: Literal["professor"] = "professor"
    sciper: str
    email: Optional[str] = None
    lastname: Optional[str] = None
    firstname: Optional[str] = None
    creation_date: Optional[str] = None
    class_acc: Optional[str] = None
    orcid: Optional[str] = None
    is_professor: bool = False
    # Whether the person is in EPFL's directory today; None when not known.
    at_epfl: Optional[bool] = None

    publications: list["NestedPublication"] = []
    # The unit of the person's main accreditation, then (secondary_units)
    # those of their other accreditations: sections where they teach,
    # doctoral programs, centres.
    units: list["ProfessorUnit"] = []
    secondary_units: list["ProfessorUnit"] = []


class NestedProfessor(NestedDocument):
    type: Literal["professor"] = "professor"
    sciper: str
    lastname: Optional[str] = None
    firstname: Optional[str] = None
