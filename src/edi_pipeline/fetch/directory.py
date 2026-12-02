"""EPFL's directory (LDAP): the units and the people who are at EPFL now.

The directory is the official source for who is where: `ldap.epfl.ch`,
public, read without credentials. It gives, for a unit, its type, its centre
financier and its head; for a person, one entry per accreditation, each with
the unit, the function, the rank class and the order of the accreditation
(1 is the person's main unit: a professor is accredited in their laboratory
first, and in the sections where they teach after).

It holds the present only: somebody who has left EPFL has no entry.

`fetch_directory` asks the directory at every run and keeps a copy of its
answer (`<cache_dir>/directory/directory.json`), used when it does not answer.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from edi_pipeline.config import CACHE_DIR, LDAP_BASE, LDAP_HOST

logger = logging.getLogger(__name__)

UNIT_ATTRIBUTES = ["ou", "cn", "description", "businessCategory", "accountingNumber", "uniqueIdentifier", "unitManager"]
PERSON_ATTRIBUTES = ["uniqueIdentifier", "EPFLAccredOrder", "title", "userClass", "mail", "givenName", "sn"]


def _first(attributes: dict[str, Any], name: str) -> str | None:
    value = attributes.get(name)
    if isinstance(value, list):
        value = value[0] if value else None
    return str(value) if value not in (None, "") else None


def _path(dn: str) -> list[str]:
    """Acronyms from the top of the organisation down: "ou=transp-or,ou=iic,ou=enac,o=epfl,c=ch" -> EPFL, ENAC, IIC, TRANSP-OR."""
    units = [part[3:].upper() for part in dn.split(",") if part.lower().startswith("ou=")]
    return ["EPFL", *reversed(units)]


def parse_unit(dn: str, attributes: dict[str, Any]) -> dict[str, Any]:
    """One unit: {acronym, name, type, cf, code, head, path}.

    `type` is the directory's category ("Laboratoire", "Section", "Centre",
    "Institut", ...), `cf` the centre financier without leading zeros (some
    units have none), `code` the unit's number in the directory, `head` the
    sciper of its manager, `path` the acronyms from EPFL down to the unit.
    """
    path = _path(dn)
    cf = _first(attributes, "accountingNumber")
    return {
        "acronym": path[-1],
        "name": _first(attributes, "description"),
        "type": _first(attributes, "businessCategory"),
        "cf": cf.lstrip("0") or "0" if cf else None,
        "code": _first(attributes, "uniqueIdentifier"),
        "head": _first(attributes, "unitManager"),
        "path": path,
    }


def parse_accreditation(dn: str, attributes: dict[str, Any]) -> dict[str, Any] | None:
    """One accreditation of a person: {sciper, unit, order, title, user_class, email, firstname, lastname}.

    `unit` is the acronym of the unit the entry sits in, `order` the rank of
    the accreditation among the person's (1: the main one), `title` the
    function ("Professeur ordinaire") and `user_class` the rank class
    ("Corps professoral"). None for an entry without a sciper.
    """
    sciper = _first(attributes, "uniqueIdentifier")
    if not sciper:
        return None
    order = _first(attributes, "EPFLAccredOrder")
    return {
        "sciper": sciper,
        "unit": _path(dn.split(",", 1)[1])[-1],
        "order": int(order) if order and order.isdigit() else 99,
        "title": _first(attributes, "title"),
        "user_class": _first(attributes, "userClass"),
        "email": _first(attributes, "mail"),
        "firstname": _first(attributes, "givenName"),
        "lastname": _first(attributes, "sn"),
    }


def _from_directory() -> dict[str, Any]:
    """The directory as it is now; raises when it cannot be read."""
    from ldap3 import SUBTREE, Connection, Server  # imported here: only this step needs it

    connection = Connection(Server(LDAP_HOST, connect_timeout=30), auto_bind=True, receive_timeout=300)

    def entries(query: str, attributes: list[str]):
        return connection.extend.standard.paged_search(
            LDAP_BASE, query, SUBTREE, attributes=attributes, paged_size=1000, generator=True)

    units = {}
    for entry in entries("(objectClass=organizationalUnit)", UNIT_ATTRIBUTES):
        unit = parse_unit(entry["dn"], entry["attributes"])
        units[unit["acronym"]] = unit
    people: dict[str, list[dict[str, Any]]] = {}
    for entry in entries("(objectClass=person)", PERSON_ATTRIBUTES):
        accreditation = parse_accreditation(entry["dn"], entry["attributes"])
        if accreditation:
            people.setdefault(accreditation["sciper"], []).append(accreditation)
    for accreditations in people.values():
        accreditations.sort(key=lambda a: (a["order"], a["unit"]))
    if not units or not people:
        raise ValueError("the directory answered with no unit or no person")
    return {"units": units, "people": people}


def fetch_directory(cache_dir: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """{"units": {acronym: unit}, "people": {sciper: [accreditations, main one first]}}.

    From the directory, or from the copy of its last answer when it does not
    answer. With neither, raises: without the directory nobody is at EPFL and
    no publication has a unit, which is not a result to index.
    """
    copy = Path(cache_dir or CACHE_DIR) / "directory" / "directory.json"
    try:
        directory = _from_directory()
    except Exception as error:  # the LDAP library has its own family of errors
        if not copy.exists():
            raise RuntimeError(f"EPFL directory: no answer ({error}) and no copy of an earlier one") from error
        age = (time.time() - copy.stat().st_mtime) / 86400
        logger.warning("EPFL directory: no answer (%s); using the copy of %.0f days ago", error, age)
        return json.loads(copy.read_text(encoding="utf-8"))
    copy.parent.mkdir(parents=True, exist_ok=True)
    partial = copy.with_name(copy.name + ".partial")
    partial.write_text(json.dumps(directory, ensure_ascii=False), encoding="utf-8")
    os.replace(partial, copy)
    logger.info("EPFL directory: %d units, %d people", len(directory["units"]), len(directory["people"]))
    return directory
