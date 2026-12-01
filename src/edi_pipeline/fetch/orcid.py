"""Sciper -> ORCID lookup from EPFL's ORCID integration service.

The service is sometimes down (maintenance pages, errors), and a run must not
differ because of that: the links it gives are hard constraints of the author
disambiguation. So the last export fetched is kept on disk
(`<cache_dir>/orcid/export.json`), and used when the service does not answer.
Each run asks the service first: the copy is a fallback, never a way to skip
the request.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

import requests

from edi_pipeline.config import CACHE_DIR, ORCID_INTEGRATION_URL, REQUEST_TIMEOUT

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


def fetch_orcid_map(cache_dir: str | os.PathLike[str] | None = None) -> dict[str, str]:
    """Return {sciper: orcid}: from the service, or from the copy of its last answer.

    Never raises. With neither the service nor a copy, the result is empty
    and a warning says so: the run then has no ORCID link.
    """
    copy = Path(cache_dir or CACHE_DIR) / "orcid" / "export.json"
    try:
        orcid_map = _from_service()
    except (requests.RequestException, ValueError, KeyError) as error:
        if not copy.exists():
            logger.warning("ORCID integration: no answer (%s) and no copy of an earlier one: no ORCID links", error)
            return {}
        orcid_map = json.loads(copy.read_text(encoding="utf-8"))
        age = (time.time() - copy.stat().st_mtime) / 86400
        logger.warning(
            "ORCID integration: no answer (%s); using the copy of %.0f days ago, %d scipers with ORCID",
            error, age, len(orcid_map),
        )
        return orcid_map

    copy.parent.mkdir(parents=True, exist_ok=True)
    partial = copy.with_name(copy.name + ".partial")
    partial.write_text(json.dumps(orcid_map, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(partial, copy)
    logger.info("ORCID integration: %d scipers with ORCID", len(orcid_map))
    return orcid_map
