"""Step 6: the index documents, from the pipeline's results.

`publication_records` turns what steps 1 to 5 found into one list of
publications: an Infoscience record and the OpenAlex work matched to it are
one publication, only the indexed types are kept, and a preprint whose
published version is there too gives way to it. `build_documents` then makes
the Publication, Professor (every researcher, professor or not) and Unit
documents of `epfl_data_index.models`, ready for `index_documents`.
"""
from __future__ import annotations

import logging
from collections import Counter, defaultdict
from typing import Any, Iterable

from epfl_data_index.models import Professor, Publication, Unit
from epfl_data_index.models.professor import NestedProfessor
from epfl_data_index.models.publication import NestedPublication
from epfl_data_index.models.relations import ProfessorUnit, UnitProfessor
from epfl_data_index.models.unit import NestedUnit

from edi_pipeline.config import (
    DOCTORAL_SCHOOL_ACRONYM,
    INDEXED_INFOSCIENCE_ENTITY,
    INDEXED_OPENALEX_TYPES,
    TEACHING_UNIT_SUFFIX,
)
from edi_pipeline.merge import publications as matcher

logger = logging.getLogger(__name__)

INFOSCIENCE, OPENALEX = "infoscience", "openalex"


def publication_records(
    publications: dict[str, dict[str, Any]],
    works: dict[str, dict[str, Any]],
    authorships: Iterable[tuple[str, str, str, str]],
    matches: Iterable[tuple[str, str]],
) -> list[dict[str, Any]]:
    """One record per publication to index, with the researchers who signed it.

    `publications` are `fetch.infoscience.parse_publication` results by uuid,
    `works` are `fetch.openalex.parse_work` results by work ID (URL form),
    `authorships` the rows of `pipeline.researcher_authorships` once the
    implausible profiles are set aside, `matches` the (Infoscience uuid,
    OpenAlex work ID) pairs that are one publication.

    - An Infoscience record is kept when it is a publication (not a patent,
      not a product), an OpenAlex work when its type is one of
      `INDEXED_OPENALEX_TYPES`. A matched pair is one record, which the
      Infoscience side decides: its type, title, abstract and units; the
      OpenAlex side adds its link, and the DOI or abstract when missing.
    - A preprint and its published version (same title and authors, by the
      publication matcher) are one publication: the published one is kept,
      and takes the preprint's researchers. A preprint with no published
      version among the records is kept as it is.

    A record is {id, title, abstract, year, doi, type, is_preprint,
    infoscience_url, openalex_url, written_at, sponsorship, scipers,
    author_names}; `id` is the Infoscience uuid, or the OpenAlex work ID
    ("W...") for a work that is in OpenAlex only.
    """
    signed: dict[tuple[str, str], set[str]] = defaultdict(set)
    for sciper, source, record_id, _ in authorships:
        signed[(source, record_id)].add(sciper)
    work_of = {uuid: work_id for uuid, work_id in matches}

    records: list[dict[str, Any]] = []
    merged_works: set[str] = set()
    for uuid, publication in publications.items():
        work_id = work_of.get(uuid)
        work = works.get(work_id) if work_id else None
        scipers = signed.get((INFOSCIENCE, uuid), set()) | (signed.get((OPENALEX, work_id), set()) if work else set())
        if work:
            merged_works.add(work_id)
        if not scipers or publication.get("entity_type") != INDEXED_INFOSCIENCE_ENTITY:
            continue
        kind = publication.get("type") or ""
        records.append({
            "id": uuid,
            "title": publication.get("title") or (work or {}).get("title"),
            "abstract": publication.get("abstract") or (work or {}).get("abstract"),
            "year": publication.get("year") or (work or {}).get("year"),
            "doi": publication.get("doi") or (work or {}).get("doi"),
            "type": kind,
            "is_preprint": "preprint" in kind.lower(),
            "infoscience_url": publication.get("url"),
            "openalex_url": work_id if work else None,
            "written_at": publication.get("written_at"),
            "sponsorship": list(publication.get("sponsorship") or []),
            "scipers": scipers,
            "author_names": [author["name"] for author in publication.get("authors", []) if author.get("name")],
        })
    for work_id, work in works.items():
        scipers = signed.get((OPENALEX, work_id))
        if not scipers or work_id in merged_works or work.get("type") not in INDEXED_OPENALEX_TYPES:
            continue
        records.append({
            "id": work_id.rsplit("/", 1)[-1],
            "title": work.get("title"),
            "abstract": work.get("abstract"),
            "year": work.get("year"),
            "doi": work.get("doi"),
            "type": work["type"],
            "is_preprint": work["type"] == "preprint",
            "infoscience_url": None,
            "openalex_url": work_id,
            "written_at": None,
            "sponsorship": [],
            "scipers": set(scipers),
            "author_names": [author["name"] for author in work.get("authors", []) if author.get("name")],
        })
    return _without_published_preprints(records)


def _without_published_preprints(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop the preprints whose published version is among the records, giving it their researchers."""
    def as_matcher_records(selected: Iterable[dict[str, Any]]) -> dict[str, dict]:
        return matcher.by_id(
            matcher._record(r["id"], r["doi"], r["title"], r["year"], r["type"], r["author_names"]) for r in selected
        )

    by_id = {record["id"]: record for record in records}
    preprints = [record for record in records if record["is_preprint"]]
    published = [record for record in records if not record["is_preprint"]]
    pairs, _ = matcher.match(as_matcher_records(preprints), as_matcher_records(published))
    dropped = set()
    for preprint, version, *_ in pairs:
        by_id[version["id"]]["scipers"] |= by_id[preprint["id"]]["scipers"]
        dropped.add(preprint["id"])
    logger.info("publications: %d preprints, %d of them with their published version among the records", len(preprints), len(dropped))
    return [record for record in records if record["id"] not in dropped]


def researcher_names(publications: Iterable[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """{sciper: (firstname, lastname)}: each researcher's most frequent name in Infoscience.

    Infoscience writes "Lastname, Firstname"; a name without a comma is
    taken as a last name. The longest spelling wins a tie, so that
    "Bierlaire, Michel" is preferred to "Bierlaire, M.".
    """
    seen: dict[str, Counter[str]] = defaultdict(Counter)
    for publication in publications:
        for author in publication.get("authors", []):
            if author.get("sciper") and author.get("name"):
                seen[author["sciper"]][author["name"].strip()] += 1
    names = {}
    for sciper, counts in seen.items():
        name = max(counts, key=lambda spelling: (counts[spelling], len(spelling), spelling))
        last, _, first = name.partition(",")
        names[sciper] = (first.strip(), last.strip())
    return names


def build_documents(
    records: Iterable[dict[str, Any]],
    names: dict[str, tuple[str, str]],
    units: dict[str, dict[str, Any] | None],
    orcid_by_sciper: dict[str, str] | None = None,
) -> tuple[list[Publication], list[Professor], list[Unit]]:
    """The Publication, Professor and Unit documents of the index.

    `records` are `publication_records`, `names` are `researcher_names`,
    `units` the result of `fetch.units.fetch_units` for the sponsorship codes
    of the records (a code that is no current unit is None, or absent).

    Two unit relations, kept apart (see AGENTS.md): a publication's units
    are those Infoscience records on it (`sponsorship`), a researcher's units
    are those whose current member list holds them. A researcher in no
    current unit's list has `at_epfl=False`: they have left, or, for a few
    percent, sit in a unit that sponsors no publication.

    A teaching unit (`TEACHING_UNIT_SUFFIX`) lists everyone who teaches in a
    section, professors of other laboratories included, and a doctoral
    program (a unit under `DOCTORAL_SCHOOL_ACRONYM`) its students and their
    thesis directors: such a unit is a researcher's unit only if one of their
    publications names it. Being on its list still counts as being at EPFL.

    Every researcher with a kept publication gets a document of type
    "professor". `is_professor` is true for the head of one of the units:
    the units are those that sponsor publications, research units, whose
    heads are professors; a professor who heads no such unit is missed.
    """
    records = sorted(records, key=lambda r: (-(r["year"] or 0), r["id"]))
    orcid_by_sciper = orcid_by_sciper or {}
    current = {acronym: unit for acronym, unit in units.items() if unit and unit.get("cf")}

    def nested_unit(unit: dict[str, Any], cls=NestedUnit, **extra):
        return cls(id=f"unit:{unit['cf']}", name=unit["name"], cf=unit["cf"], unit_name=unit["name"], **extra)

    def person(sciper: str) -> tuple[str, str, str]:
        first, last = names.get(sciper, ("", f"sciper {sciper}"))
        return first, last, f"{first} {last}".strip()

    def nested_professor(sciper: str, cls=NestedProfessor, **extra):
        first, last, full = person(sciper)
        return cls(id=f"professor:{sciper}", name=full, sciper=sciper, firstname=first or None, lastname=last, **extra)

    def nested_publication(record: dict[str, Any]) -> NestedPublication:
        return NestedPublication(
            id=f"publication:{record['id']}", name=record["title"], publication_id=record["id"],
            title=record["title"], year=record["year"], doi=record["doi"],
        )

    heads = {unit["head"]["sciper"] for unit in current.values() if (unit.get("head") or {}).get("sciper")}
    membership: dict[str, list[tuple[dict[str, Any], str | None]]] = defaultdict(list)
    for unit in current.values():
        for member in unit.get("members") or []:
            membership[member["sciper"]].append((unit, member.get("position")))

    publications: list[Publication] = []
    by_researcher: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_unit: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        authors = [nested_professor(sciper) for sciper in sorted(record["scipers"])]
        record_units = [current[code] for code in dict.fromkeys(record["sponsorship"]) if code in current]
        parts = [part for part in (record["title"], (record["abstract"] or "").strip()) if part]
        if authors:
            parts.append("Authors: " + ", ".join(author.name for author in authors))
        publications.append(Publication(
            id=f"publication:{record['id']}",
            name=record["title"] or "",
            text=". ".join(parts),
            url=record["infoscience_url"] or record["openalex_url"],
            publication_id=record["id"],
            title=record["title"],
            year=record["year"],
            doi=record["doi"],
            infoscience_url=record["infoscience_url"],
            openalex_url=record["openalex_url"],
            abstract=record["abstract"],
            written_at=record["written_at"],
            publication_type=record["type"],
            authors=authors,
            units=[nested_unit(unit) for unit in record_units],
        ))
        for sciper in record["scipers"]:
            by_researcher[sciper].append(record)
        for unit in record_units:
            by_unit[unit["acronym"]].append(record)

    def is_their_unit(sciper: str, unit: dict[str, Any]) -> bool:
        teaching = (unit["acronym"] or "").upper().endswith(TEACHING_UNIT_SUFFIX)
        doctoral = DOCTORAL_SCHOOL_ACRONYM in (unit.get("unit_path") or [])[:-1]
        if not (teaching or doctoral):
            return True
        return any(unit["acronym"] in record["sponsorship"] for record in by_researcher.get(sciper, ()))

    professors: list[Professor] = []
    for sciper in sorted(by_researcher):
        first, last, full = person(sciper)
        own_units = [
            nested_unit(unit, ProfessorUnit, role=position)
            for unit, position in membership.get(sciper, []) if is_their_unit(sciper, unit)
        ]
        own_publications = [nested_publication(record) for record in by_researcher[sciper]]
        text = [f"Researcher {full}"]
        if own_units:
            text.append("Units: " + ", ".join(unit.name for unit in own_units if unit.name))
        titles = [publication.title for publication in own_publications if publication.title]
        if titles:
            text.append("Publications: " + " | ".join(titles))
        professors.append(Professor(
            id=f"professor:{sciper}", name=full, text="\n".join(text), sciper=sciper,
            firstname=first or None, lastname=last, orcid=orcid_by_sciper.get(sciper),
            is_professor=sciper in heads, at_epfl=sciper in membership,
            units=own_units, publications=own_publications,
        ))

    unit_documents: list[Unit] = []
    for acronym in sorted(current):
        unit = current[acronym]
        members = [
            nested_professor(member["sciper"], UnitProfessor, role=member.get("position"))
            for member in unit.get("members") or []
            if member["sciper"] in by_researcher and is_their_unit(member["sciper"], unit)
        ]
        unit_publications = [nested_publication(record) for record in by_unit.get(acronym, [])]
        if not members and not unit_publications:
            continue
        path = unit.get("unit_path") or []
        text = [unit["name"] or acronym]
        titles = [publication.title for publication in unit_publications if publication.title]
        if titles:
            text.append("Publications: " + " | ".join(titles))
        unit_documents.append(Unit(
            id=f"unit:{unit['cf']}", name=unit["name"] or acronym, text="\n".join(text), cf=unit["cf"],
            unit_name=unit["name"], acronym_level_2=path[1] if len(path) > 1 else None,
            acronym_level_3=path[2] if len(path) > 2 else None,
            professors=members, publications=unit_publications,
        ))
    return publications, professors, unit_documents
