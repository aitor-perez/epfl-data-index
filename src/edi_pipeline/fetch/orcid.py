"""Sciper -> ORCID lookup from EPFL's ORCID integration service.

The service is sometimes down (maintenance pages, errors), and a run must not
differ because of that: the links it gives are hard constraints of the author
disambiguation. So its last answer is kept on disk, as `orcid.csv` (sciper,
orcid) in the folder of link evidence (`config.LINKS_DIR`, see
`merge/links.py`), and used when the service does not answer. Each run asks
the service first: the file is a fallback, never a way to skip the request.
"""
from __future__ import annotations

import csv
import logging
import os
import time
from pathlib import Path

import requests

from edi_pipeline.config import LINKS_DIR, ORCID_INTEGRATION_URL, REQUEST_TIMEOUT

logger = logging.getLogger(__name__)


def _from_service() -> dict[str, str]:
    """{sciper: orcid} as the service gives it now; raises when it does not."""
    response = requests.get(ORCID_INTEGRATION_URL, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    data = response.json()  # a maintenance page is HTML: ValueError
    if not isinstance(data, dict):
        raise ValueError("the export is not a mapping of scipers")
    return {
        sciper: entry["orcid"]
        for sciper, entry in data.items()
        if sciper.isdigit() and isinstance(entry, dict) and entry.get("orcid")
    }


def fetch_orcid_map(links_dir: str | os.PathLike[str] | None = None) -> dict[str, str]:
    """Return {sciper: orcid}: from the service, or from the copy of its last answer (`orcid.csv`).

    Never raises. With neither the service nor a copy, the result is empty
    and a warning says so: the run then has no ORCID link.
    """
    copy = Path(links_dir or LINKS_DIR) / "orcid.csv"
    try:
        orcid_map = _from_service()
    except (requests.RequestException, ValueError, KeyError) as error:
        if not copy.exists():
            logger.warning("ORCID integration: no answer (%s) and no copy of an earlier one: no ORCID links", error)
            return {}
        with open(copy, encoding="utf-8", newline="") as lines:
            orcid_map = {row["sciper"]: row["orcid"] for row in csv.DictReader(lines)}
        age = (time.time() - copy.stat().st_mtime) / 86400
        logger.warning(
            "ORCID integration: no answer (%s); using the copy of %.0f days ago, %d scipers with ORCID",
            error, age, len(orcid_map),
        )
        return orcid_map

    copy.parent.mkdir(parents=True, exist_ok=True)
    partial = copy.with_name(copy.name + ".partial")
    with open(partial, "w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["sciper", "orcid"])
        writer.writerows(sorted(orcid_map.items()))
    os.replace(partial, copy)
    logger.info("ORCID integration: %d scipers with ORCID", len(orcid_map))
    return orcid_map
