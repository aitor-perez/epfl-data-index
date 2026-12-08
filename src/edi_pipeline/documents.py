"""Step 6: the index documents, from the pipeline's results.

`publication_records` turns what steps 1 to 5 found into one list of
publications: an Infoscience record and the OpenAlex work matched to it are
one publication, only the indexed types are kept, and a preprint whose
published version is there too gives way to it. `build_documents` then makes
the Publication, Professor (every researcher, professor or not) and Unit
documents of `epfl_data_index.models`, ready for `index_documents`.
"""
from __future__ import annotations

import html
import logging
import re
from collections import Counter, defaultdict
from typing import Any, Iterable

from epfl_data_index.models import Professor, Publication, Unit
from epfl_data_index.models.professor import NestedProfessor
from epfl_data_index.models.publication import NestedPublication
from epfl_data_index.models.relations import ProfessorUnit, UnitProfessor
from epfl_data_index.models.unit import NestedUnit

from edi_pipeline.config import INDEXED_INFOSCIENCE_ENTITY, INDEXED_OPENALEX_TYPES, PROFESSOR_CLASSES
from edi_pipeline.merge import publications as matcher

logger = logging.getLogger(__name__)

INFOSCIENCE, OPENALEX = "infoscience", "openalex"

# An HTML or MathML tag: "<i>", "</sub>", "<mml:mi mathvariant=...>". Not a bare "<" ("z < 6").
_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9:_-]*(?:\s[^<>]*)?/?>")


def clean_text(raw: str | None) -> str | None:
    """A title or abstract as plain text: no tags, no HTML entities, single spaces.

    'α‐FAPbI\n   <sub>3</sub>\n   Microcrystals &amp; more' -> 'α‐FAPbI 3 Microcrystals & more'
    A tag stuck to its neighbours leaves no space: 'Er<sup>3+</sup>' -> 'Er3+'.
    """
    if not raw:
        return raw
    return " ".join(html.unescape(_TAG.sub("", raw)).split())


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

    Titles and abstracts are given as plain text (`clean_text`).

    A record is {id, title, abstract, year, doi, type, openalex_type, is_preprint,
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
            "title": clean_text(publication.get("title") or (work or {}).get("title")),
            "abstract": clean_text(publication.get("abstract") or (work or {}).get("abstract")),
            "year": publication.get("year") or (work or {}).get("year"),
            "doi": publication.get("doi") or (work or {}).get("doi"),
            "type": kind,
            "openalex_type": (work or {}).get("type"),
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
            "title": clean_text(work.get("title")),
            "abstract": clean_text(work.get("abstract")),
            "year": work.get("year"),
            "doi": work.get("doi"),
            "type": work["type"],
            "openalex_type": work["type"],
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
    directory: dict[str, Any],
    orcid_by_sciper: dict[str, str] | None = None,
) -> tuple[list[Publication], list[Professor], list[Unit]]:
    """The Publication, Professor and Unit documents of the index.

    `records` are `publication_records`, `names` are `researcher_names`,
    `directory` is `fetch.directory.fetch_directory`: EPFL's units, and the
    accreditations of the people who are at EPFL now.

    Two unit relations, kept apart (see edi_pipeline/AGENTS.md): a publication's units
    are those Infoscience records on it (`sponsorship`, acronyms that are
    looked up in the directory; one that is no current unit is left out), a
    researcher's units are those of their accreditations. The first
    accreditation is their unit (`units`); the others (`secondary_units`) are
    where they also teach or sit, which is not where they do their research.

    Every researcher with a kept publication gets a document of type
    "professor". From the directory: `at_epfl` (they have an entry),
    `is_professor` (their rank class is one of `PROFESSOR_CLASSES`), their
    function in each unit, their rank class (`class_acc`) and their email.
    Their name is the one Infoscience gives them, also for those who left.

    A unit gets a document when a kept publication names it or a kept
    researcher has it as their unit. Its ID is `unit:<cf>`, or
    `unit:code-<code>` for a unit with no centre financier.
    """
    records = sorted(records, key=lambda r: (-(r["year"] or 0), r["id"]))
    orcid_by_sciper = orcid_by_sciper or {}
    all_units: dict[str, dict[str, Any]] = directory["units"]
    people: dict[str, list[dict[str, Any]]] = directory["people"]

    def unit_id(unit: dict[str, Any]) -> str:
        return f"unit:{unit['cf']}" if unit["cf"] else f"unit:code-{unit['code']}"

    def nested_unit(unit: dict[str, Any], cls=NestedUnit, **extra):
        ancestors = [all_units.get(acronym) for acronym in unit["path"][1:3]]
        level_2, level_3 = (ancestors + [None, None])[:2]
        return cls(
            id=unit_id(unit), name=unit["name"], cf=unit["cf"], unit_code=unit["code"], acronym=unit["acronym"],
            unit_name=unit["name"], unit_type=unit["type"],
            cf_level_2=(level_2 or {}).get("cf"), cf_level_3=(level_3 or {}).get("cf"),
            acronym_level_2=(level_2 or {}).get("acronym"), acronym_level_3=(level_3 or {}).get("acronym"),
            **extra,
        )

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

    publications: list[Publication] = []
    by_researcher: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_unit: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        authors = [nested_professor(sciper) for sciper in sorted(record["scipers"])]
        codes = dict.fromkeys(code.upper() for code in record["sponsorship"])
        record_units = [all_units[code] for code in codes if code in all_units]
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
            openalex_type=record["openalex_type"],
            authors=authors,
            units=[nested_unit(unit) for unit in record_units],
        ))
        for sciper in record["scipers"]:
            by_researcher[sciper].append(record)
        for unit in record_units:
            by_unit[unit["acronym"]].append(record)

    professors: list[Professor] = []
    members: dict[str, list[tuple[str, str | None]]] = defaultdict(list)
    for sciper in sorted(by_researcher):
        first, last, full = person(sciper)
        accreditations = [a for a in people.get(sciper, []) if a["unit"] in all_units]
        linked = [nested_unit(all_units[a["unit"]], ProfessorUnit, role=a["title"]) for a in accreditations]
        main = accreditations[0] if accreditations else None
        if main:
            members[main["unit"]].append((sciper, main["title"]))
        own_publications = [nested_publication(record) for record in by_researcher[sciper]]
        text = [f"Researcher {full}"]
        if linked:
            text.append("Unit: " + (linked[0].name or linked[0].acronym or ""))
        titles = [publication.title for publication in own_publications if publication.title]
        if titles:
            text.append("Publications: " + " | ".join(titles))
        professors.append(Professor(
            id=f"professor:{sciper}", name=full, text="\n".join(text), sciper=sciper,
            firstname=first or None, lastname=last, orcid=orcid_by_sciper.get(sciper),
            email=main["email"] if main else None, url=f"mailto:{main['email']}" if main and main["email"] else None,
            class_acc=main["user_class"] if main else None,
            is_professor=any(a["user_class"] in PROFESSOR_CLASSES for a in people.get(sciper, [])),
            at_epfl=sciper in people,
            units=linked[:1], secondary_units=linked[1:], publications=own_publications,
        ))

    unit_documents: list[Unit] = []
    for acronym in sorted(set(by_unit) | set(members)):
        unit = all_units[acronym]
        nested = nested_unit(unit)
        unit_publications = [nested_publication(record) for record in by_unit.get(acronym, [])]
        text = [unit["name"] or acronym]
        titles = [publication.title for publication in unit_publications if publication.title]
        if titles:
            text.append("Publications: " + " | ".join(titles))
        unit_documents.append(Unit(
            **nested.model_dump(exclude={"type", "name"}), name=unit["name"] or acronym, text="\n".join(text),
            professors=[nested_professor(sciper, UnitProfessor, role=role) for sciper, role in members.get(acronym, [])],
            publications=unit_publications,
        ))
    return publications, professors, unit_documents
