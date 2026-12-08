"""Offline tests for edi_pipeline fetchers (HTTP is monkeypatched)."""
from datetime import date

import pytest
from urllib.parse import parse_qs, urlparse

from edi_pipeline.fetch import normalize_doi, window_start
from edi_pipeline import download
from edi_pipeline.fetch import infoscience, openalex
from edi_pipeline.fetch.infoscience import parse_publication

UUID_A = "0a1b2c3d-1111-2222-3333-444455556666"
UUID_B = "9f8e7d6c-1111-2222-3333-444455556666"


# --- shared helpers ----------------------------------------------------------

def test_normalize_doi():
    assert normalize_doi(" https://doi.org/10.1000/ABC ") == "10.1000/abc"
    assert normalize_doi("doi:10.1/X") == "10.1/x"
    assert normalize_doi("") is None
    assert normalize_doi(None) is None


def test_window_start():
    assert window_start(today=date(2026, 11, 19)) == "2016-01-01"
    assert window_start(today=date(2027, 1, 1)) == "2017-01-01"
    assert window_start(3, today=date(2028, 2, 29)) == "2025-01-01"


# --- Infoscience -------------------------------------------------------------

def _item(authors):
    return {
        "uuid": "pub-1",
        "metadata": {
            "dc.title": [{"value": "T"}],
            "dc.identifier.doi": [{"value": "https://doi.org/10.1/ABC"}],
            "dc.date.issued": [{"value": "2021-03"}],
            "dc.contributor.author": authors,
            "cris.virtualsource.sciperId": [{"value": UUID_A}, {"value": UUID_B}],
            "cris.virtual.sciperId": [
                {"value": "123456"},
                {"value": "#PLACEHOLDER_PARENT_METADATA_VALUE#"},
            ],
        },
    }


def test_parse_publication_authority_forms():
    pub = parse_publication(_item([
        {"value": "Linked, With Sciper", "authority": UUID_A},
        {"value": "Linked, No Sciper", "authority": UUID_B},
        {"value": "Pending, Link", "authority": "will be referenced::SCIPER-ID::365358"},
        {"value": "External, Author"},
    ]))
    assert pub["doi"] == "10.1/abc"
    assert pub["year"] == 2021
    assert pub["authors"] == [
        {"name": "Linked, With Sciper", "sciper": "123456", "authority": UUID_A},
        {"name": "Linked, No Sciper", "sciper": None, "authority": UUID_B},
        {"name": "Pending, Link", "sciper": "365358", "authority": None},
        {"name": "External, Author", "sciper": None, "authority": None},
    ]


# --- OpenAlex ----------------------------------------------------------------

def _authorship(i, epfl=False):
    return {
        "author": {"id": f"https://openalex.org/A{i}", "display_name": f"Author {i}",
                   "orcid": "https://orcid.org/0000-0000-0000-0001" if i == 0 else None},
        "raw_author_name": f"A. {i}",
        "institutions": [{"id": f"https://openalex.org/{openalex.EPFL_OPENALEX_ID}"}] if epfl else [],
    }


def _work(wid, n_authors, doi=None):
    return {"id": f"https://openalex.org/{wid}", "doi": doi,
            "authorships": [_authorship(i) for i in range(n_authors)]}


def test_truncated_author_list_is_completed(monkeypatch):
    calls = []

    def fake_get_json(url, headers=None):
        calls.append(url)
        path = urlparse(url).path
        if path.endswith("/works/W2"):
            return _work("W2", 250)
        return {"results": [_work("W1", 3), _work("W2", 100)], "meta": {"next_cursor": None}}

    monkeypatch.setattr(openalex, "get_json", fake_get_json)
    works = list(openalex.fetch_epfl_works(since="2016-11-17"))
    assert [len(w["authorships"]) for w in works] == [3, 250]
    # one list page + one single-work request for the truncated work only
    assert len(calls) == 2


def test_fetch_epfl_works_filter(monkeypatch):
    seen = {}

    def fake_get_json(url, headers=None):
        seen.update(parse_qs(urlparse(url).query))
        return {"results": [], "meta": {"next_cursor": None}}

    monkeypatch.setattr(openalex, "get_json", fake_get_json)
    list(openalex.fetch_epfl_works(since="2016-11-17"))
    assert seen["filter"] == [
        f"authorships.institutions.lineage:{openalex.EPFL_OPENALEX_ID},"
        f"from_publication_date:2016-11-17,to_publication_date:{date.today().isoformat()}"
    ]
    assert seen["cursor"] == ["*"]


def test_infoscience_date_range_capped_at_today(monkeypatch):
    seen = {}

    def fake_get_json(url, headers=None):
        seen.update(parse_qs(urlparse(url).query))
        return {"_embedded": {"searchResult": {"page": {"totalPages": 1}}}}

    monkeypatch.setattr(infoscience, "get_json", fake_get_json)
    list(infoscience.fetch_publications_since("2016-11-17"))
    assert seen["query"] == [f"dc.date.issued:[2016-11-17 TO {date.today().isoformat()}]"]


def test_doi_filter_names_the_field_once(monkeypatch):
    seen = {}

    def fake_get_json(url, headers=None):
        seen.update(parse_qs(urlparse(url).query))
        return {"results": [_work("W1", 1, doi="https://doi.org/10.1/a")]}

    monkeypatch.setattr(openalex, "get_json", fake_get_json)
    works = openalex.fetch_works_by_dois(["10.1/A", "https://doi.org/10.1/b"])
    assert seen["filter"] == ["doi:10.1/a|10.1/b"]
    assert works["10.1/a"]["id"] == "https://openalex.org/W1"
    assert works["10.1/b"] is None


def test_parse_work():
    work = _work("W9", 2, doi="https://doi.org/10.1/X")
    work["authorships"][1] = _authorship(1, epfl=True)
    work["authorships"].append({"author": {}, "raw_author_name": None, "institutions": []})
    work["abstract_inverted_index"] = {"world": [1], "hello": [0]}
    parsed = openalex.parse_work(work)
    assert parsed["openalex_id"] == "W9"
    assert parsed["doi"] == "10.1/x"
    assert parsed["abstract"] == "hello world"
    assert [a["openalex_id"] for a in parsed["authors"]] == ["A0", "A1"]  # empty authorship dropped
    assert parsed["authors"][0]["name"] == "A. 0"
    assert parsed["authors"][0]["orcid"] == "0000-0000-0000-0001"
    assert [a["is_epfl"] for a in parsed["authors"]] == [False, True]


# --- step 5: works by kept authors ----------------------------------------------------

def test_works_by_authors_batches_and_dedups(monkeypatch):
    filters = []

    def fake_get_json(url, headers=None):
        filters.append(parse_qs(urlparse(url).query)["filter"][0])
        # W1 is shared by an author of each batch
        results = [_work("W1", 1), _work(f"W{len(filters) + 1}", 1)]
        return {"results": results, "meta": {"next_cursor": None}}

    monkeypatch.setattr(openalex, "get_json", fake_get_json)
    ids = [f"https://openalex.org/A{i:03d}" for i in range(150)]
    works = list(openalex.fetch_works_by_authors(ids, since="2016-11-19"))
    assert len(filters) == 2  # 150 authors -> 2 queries, not 150
    assert filters[0].count("|") == 99 and filters[0].startswith("author.id:A000|A001")
    assert filters[0].endswith(f",from_publication_date:2016-11-19,to_publication_date:{date.today().isoformat()}")
    assert sorted(_w["id"].rsplit("/", 1)[-1] for _w in works) == ["W1", "W2", "W3"]


def test_works_by_authors_keeps_large_works_with_their_first_authors(monkeypatch):
    """With `large_from`, a work of that many authors or more is not fetched
    again for its full author list; smaller ones still are."""
    filters, completed = [], []

    def fake_get_json(url, headers=None):
        query = parse_qs(urlparse(url).query)["filter"][0]
        filters.append(query)
        name = "W-large" if "authors_count:>299" in query else "W-medium"
        return {"results": [_work(name, 100)], "meta": {"next_cursor": None}}

    def fake_fetch_work(work_id):
        completed.append(work_id.rsplit("/", 1)[-1])
        return _work("W-medium", 150)

    monkeypatch.setattr(openalex, "get_json", fake_get_json)
    monkeypatch.setattr(openalex, "fetch_work", fake_fetch_work)
    works = {w["id"].rsplit("/", 1)[-1]: w for w in openalex.fetch_works_by_authors(
        ["A1"], since="2024-01-01", large_from=300)}
    assert [f.rsplit(",", 1)[-1] for f in filters] == ["authors_count:<300", "authors_count:>299"]
    assert completed == ["W-medium"]
    assert len(works["W-medium"]["authorships"]) == 150 and "is_authors_truncated" not in works["W-medium"]
    assert len(works["W-large"]["authorships"]) == 100 and works["W-large"]["is_authors_truncated"]


def test_publications_of():
    def pub(uuid, *authors):
        return {"uuid": uuid, "authors": [{"name": "n", "sciper": s, "authority": a} for s, a in authors]}

    pubs = [
        pub("by-uuid", (None, UUID_B)),
        pub("by-pending-sciper", ("365358", None)),
        pub("other", ("999999", UUID_A), (None, None)),
    ]
    kept = infoscience.publications_of(pubs, authorities=[UUID_B], scipers=[365358])
    assert [p["uuid"] for p in kept] == ["by-uuid", "by-pending-sciper"]


# --- yearly download cache ---------------------------------------------------

def _fake_source(calls):
    def fetch_range(since, until):
        calls.append((since, until))
        return [{"id": f"{since[:4]}-{i}"} for i in range(2)]
    return fetch_range


def test_download_years_caches_closed_years_only(tmp_path):
    today = date(2026, 11, 19)
    calls = []
    run = lambda **kw: list(download.download_years(
        "src", _fake_source(calls), years=[2024, 2025, 2026, 2027], cache_dir=tmp_path, today=today, **kw))

    first = run()
    assert calls == [("2024-01-01", "2024-12-31"), ("2025-01-01", "2025-12-31"), ("2026-01-01", "2026-11-19")]
    assert sorted(p.name for p in (tmp_path / "src").iterdir()) == ["2024.jsonl.gz", "2025.jsonl.gz", "2026.jsonl.gz"]

    calls.clear()
    assert run() == first  # same records, every year now read from disk
    assert calls == []

    assert run(max_age_days=0) == first
    assert len(calls) == 3  # nothing is young enough: all three years fetched again

    calls.clear()
    run(refresh=True)
    assert len(calls) == 3


def test_download_years_refetches_stale_cache(tmp_path):
    import os, time
    calls = []
    run = lambda: list(download.download_years(
        "src", _fake_source(calls), years=[2025], cache_dir=tmp_path, max_age_days=30, today=date(2026, 11, 19)))
    run()
    old = time.time() - 31 * 86400
    os.utime(tmp_path / "src" / "2025.jsonl.gz", (old, old))
    run()
    assert len(calls) == 2  # 31 days old -> downloaded again


def test_interrupted_download_leaves_no_cache_file(tmp_path):
    def failing(since, until):
        yield {"id": 1}
        raise RuntimeError("network down")

    try:
        list(download.download_years("src", failing, years=[2025], cache_dir=tmp_path, today=date(2026, 11, 19)))
    except RuntimeError:
        pass
    assert list((tmp_path / "src").iterdir()) == []


def test_window_years():
    assert download.window_years(today=date(2026, 11, 19)) == list(range(2016, 2027))


# --- HTTP retries ------------------------------------------------------------

def test_retry_after_header_is_obeyed(monkeypatch):
    from edi_pipeline import http_client

    class Response:
        def __init__(self, status, headers=None):
            self.status_code, self.headers = status, headers or {}
        def raise_for_status(self): pass
        def json(self): return {"ok": True}

    responses = [Response(429, {"Retry-After": "900"}), Response(429), Response(200)]
    waits = []
    monkeypatch.setattr(http_client.requests, "get", lambda *a, **k: responses.pop(0))
    monkeypatch.setattr(http_client.time, "sleep", waits.append)
    assert http_client.get_json("https://example.org") == {"ok": True}
    # header obeyed (+ margin), then the configured delay for a refusal without header, then the polite pause
    assert waits == [905, http_client.WAIT_ON_RETRY[1], http_client.POLITE_DELAY_SECONDS]


# --- publication matcher inputs ----------------------------------------------

def test_matcher_takes_pipeline_records_directly():
    from edi_pipeline.merge import publications as merge

    pub = parse_publication(_item([{"value": "Li, Wei", "authority": UUID_A}]))
    pub["doi"] = "10.1234/abc"  # the matcher only accepts realistic DOIs (10.<4+ digits>/...)
    same_doi = _work("W1", 1, doi="https://doi.org/10.1234/ABC")
    other = _work("W2", 1, doi="https://doi.org/10.5678/zzz")
    infoscience_records = merge.by_id([merge.infoscience_record(pub)])
    openalex_records = merge.by_id(merge.openalex_record(w) for w in (same_doi, other, same_doi))
    assert list(openalex_records) == ["https://openalex.org/W1", "https://openalex.org/W2"]
    matches, duplicates = merge.match(infoscience_records, openalex_records)
    assert [(p["id"], w["id"], method) for p, w, method, _ in matches] == [("pub-1", "https://openalex.org/W1", "doi")]
    assert duplicates == []


def test_download_openalex_by_doi_caches_per_year(tmp_path, monkeypatch):
    asked = []

    def fake_by_dois(dois):
        asked.append(list(dois))
        return {doi: ({"id": f"W-{doi}"} if "found" in doi else None) for doi in dois}

    monkeypatch.setattr(download.openalex, "fetch_works_by_dois", fake_by_dois)
    missing = {2025: {"10.1234/found-a", "10.1234/unknown"}, 2026: {"10.1234/found-b"}}
    run = lambda: list(download.download_openalex_by_doi(missing, cache_dir=tmp_path, today=date(2026, 11, 19)))
    assert sorted(w["id"] for w in run()) == ["W-10.1234/found-a", "W-10.1234/found-b"]
    assert asked == [["10.1234/found-a", "10.1234/unknown"], ["10.1234/found-b"]]
    asked.clear()
    assert len(run()) == 2
    assert asked == []  # both years from cache


def test_client_errors_are_not_retried(monkeypatch):
    from edi_pipeline import http_client

    class Response:
        status_code, headers, text = 400, {}, "bad filter"

    calls, waits = [], []
    monkeypatch.setattr(http_client.requests, "get", lambda *a, **k: calls.append(1) or Response())
    monkeypatch.setattr(http_client.time, "sleep", waits.append)
    try:
        http_client.get_json("https://example.org")
        assert False, "should have raised"
    except RuntimeError as error:
        assert "HTTP 400" in str(error)
    assert len(calls) == 1 and waits == []


# --- units -------------------------------------------------------------------

def test_directory_units_and_accreditations():
    from edi_pipeline.fetch import directory

    unit = directory.parse_unit("ou=transp-or,ou=iic,ou=enac,o=epfl,c=ch", {
        "ou": ["TRANSP-OR", "Laboratoire transport et mobilité"], "cn": ["transp-or"],
        "description": ["Laboratoire transport et mobilité"], "businessCategory": ["Laboratoire"],
        "accountingNumber": ["0948"], "uniqueIdentifier": ["11418"], "unitManager": ["118332"],
    })
    assert unit == {"acronym": "TRANSP-OR", "name": "Laboratoire transport et mobilité", "type": "Laboratoire",
                    "cf": "948", "code": "11418", "head": "118332", "path": ["EPFL", "ENAC", "IIC", "TRANSP-OR"]}
    # A doctoral program has no centre financier.
    assert directory.parse_unit("ou=edic,ou=edoc,ou=etu,o=epfl,c=ch", {"uniqueIdentifier": ["50238"]})["cf"] is None

    entry = directory.parse_accreditation("cn=Michel Bierlaire,ou=edma-ens,ou=avp-dle-edoc,ou=vpe-avp-dle,o=epfl,c=ch", {
        "uniqueIdentifier": ["118332"], "EPFLAccredOrder": 2, "title": ["Professeur ordinaire"],
        "userClass": ["Corps professoral"], "mail": ["x@epfl.ch"], "givenName": ["Michel"], "sn": ["Bierlaire"],
    })
    assert (entry["sciper"], entry["unit"], entry["order"], entry["user_class"]) == ("118332", "EDMA-ENS", 2, "Corps professoral")
    assert directory.parse_accreditation("cn=x,ou=y,o=epfl,c=ch", {}) is None


def test_directory_falls_back_on_its_copy(tmp_path, monkeypatch):
    from edi_pipeline.fetch import directory

    answers = iter([RuntimeError("down"), {"units": {"A": {}}, "people": {"1": []}}, RuntimeError("down")])

    def from_directory():
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(directory, "_from_directory", from_directory)
    with pytest.raises(RuntimeError, match="no copy"):
        directory.fetch_directory(tmp_path)
    assert directory.fetch_directory(tmp_path)["units"] == {"A": {}}
    assert directory.fetch_directory(tmp_path)["people"] == {"1": []}  # the copy



# --- author disambiguation (setmatch) ----------------------------------------

def _oa_work(wid, authors):
    """authors: (author id or None, printed name, author orcid, raw_orcid)"""
    return {"id": f"https://openalex.org/{wid}", "doi": None, "authorships": [
        {"author": {"id": f"https://openalex.org/{aid}" if aid else None, "display_name": name, "orcid": orcid},
         "raw_author_name": name, "raw_orcid": raw}
        for aid, name, orcid, raw in authors]}


def test_setmatch_frames_and_must_links():
    from edi_pipeline.merge import authors

    pub = parse_publication(_item([
        {"value": "Bierlaire, Michel", "authority": UUID_A},   # sciper 123456
        {"value": "Linked, No Sciper", "authority": UUID_B},
        {"value": "External, Author"},
    ]))
    orcid = "0000-0001-2345-6789"
    work = _oa_work("W1", [
        ("A1", "Michel Bierlaire", f"https://orcid.org/{orcid}", orcid),           # publisher-confirmed
        ("A2", "M. Bierlaire", f"https://orcid.org/{orcid}", None),                # assigned by OpenAlex only
        (None, "External Author", None, None),
    ])
    pubs, auths, matches = authors.setmatch_frames([pub], [work], [("pub-1", work["id"]), ("pub-1", "unknown-work")])
    assert sorted(auths.loc[auths["source"] == "infoscience", "profile_id"]) == [
        "ext_External_Author", "sciper_123456", f"uuid_{UUID_B}"]
    assert sorted(auths.loc[auths["source"] == "openalex", "profile_id"]) == ["A1", "A2", "ext_External_Author"]
    assert len(pubs) == 2 and len(matches) == 1  # the match to an unknown work is left out

    links = authors.orcid_must_links([work], {"123456": f"https://orcid.org/{orcid}"}, scipers=["123456"])
    assert links.values.tolist() == [["sciper_123456", "infoscience", "A1", "openalex"]]
    every = authors.orcid_must_links([work], {"123456": orcid}, scipers=["123456"], confirmed_only=False)
    assert sorted(every["profile_id_2"]) == ["A1", "A2"]
    assert authors.orcid_must_links([work], {"123456": orcid}, scipers=[]).empty  # researcher not in the data


def _links_folder(tmp_path, **files):
    for name, text in files.items():
        (tmp_path / f"{name}.csv").write_text(text, encoding="utf-8")
    return tmp_path


def test_link_evidence_is_read_from_one_file_per_source(tmp_path):
    from edi_pipeline.merge import links

    folder = _links_folder(
        tmp_path,
        listeprof="sciper,openalex_id,display_name\n123456,https://openalex.org/A1,Michel Bierlaire\n654321,A4,Other\n",
        infoscience="profile_id_1,profile_id_2,same_person,reason\n123456,ext_Bierlaire_M,yes,same lab\n",
        openalex="profile_id_1,profile_id_2,same_person,reason\nA1,https://openalex.org/A7,no,namesake\n",
        infoscience_openalex="infoscience_id,openalex_id,same_person,reason\nsciper_123456,A9,no,physicist\n",
        infoscience_authors=(
            "handle,author,sciper,right_sciper,reason\n"
            "https://infoscience.epfl.ch/handle/20.500.14299/777,\"Li, Hua\",123456,,other person\n"
            "777,\"Tang, Li\",,123456,the sciper was on a neighbour\n"),
    )
    assert links.read_listeprof(folder) == [("123456", "A1"), ("654321", "A4")]
    assert links.read_known_pairs(folder) == [
        (("sciper_123456", "infoscience"), ("ext_Bierlaire_M", "infoscience"), True),
        (("A1", "openalex"), ("A7", "openalex"), False),
        (("sciper_123456", "infoscience"), ("A9", "openalex"), False),
    ]
    assert links.read_author_corrections(folder) == {("777", "Li, Hua"): ("123456", None), ("777", "Tang, Li"): (None, "123456")}
    empty = tmp_path / "nothing"
    assert links.read_listeprof(empty) == [] and links.read_known_pairs(empty) == [] and not links.read_author_corrections(empty)

    (tmp_path / "openalex.csv").write_text("profile_id_1,profile_id_2,same_person\nA1,A7,maybe\n", encoding="utf-8")
    with pytest.raises(ValueError, match="yes or no"):
        links.read_known_pairs(folder)


def test_authors_attached_to_the_wrong_person_are_read_as_who_they_are():
    from edi_pipeline.merge import links

    publication = {"url": "https://infoscience.epfl.ch/handle/20.500.14299/777", "authors": [
        {"name": "Li, Hua", "sciper": "123456", "authority": UUID_A},       # a stranger with Tang's sciper
        {"name": "Tang, Li", "sciper": None, "authority": None},           # Tang, without it
        {"name": "Frossard, P.", "sciper": "123456", "authority": UUID_A}, # a colleague with Tang's sciper
        {"name": "Fixed, Since", "sciper": "111111", "authority": UUID_B}, # Infoscience corrected it meanwhile
    ]}
    links.correct_authors(publication, {
        ("777", "Li, Hua"): ("123456", None), ("777", "Tang, Li"): (None, "123456"),
        ("777", "Frossard, P."): ("123456", "101475"), ("777", "Fixed, Since"): ("123456", None),
        ("888", "Tang, Li"): ("123456", None),                               # another record
    })
    assert [(a["name"], a["sciper"], a["authority"]) for a in publication["authors"]] == [
        ("Li, Hua", None, None), ("Tang, Li", "123456", None), ("Frossard, P.", "101475", None),
        ("Fixed, Since", "111111", UUID_B),
    ]


def test_link_constraints_from_every_source_of_evidence():
    from edi_pipeline.merge import authors

    orcid = "0000-0001-2345-6789"
    work = _oa_work("W1", [
        ("A1", "Michel Bierlaire", None, None), ("A2", "Somebody", None, None),
        ("A4", "Other One", f"https://orcid.org/{orcid}", orcid), ("A5", "M Bierlaire", None, None),
    ])
    I, O = "infoscience", "openalex"
    profiles = {("sciper_123456", I), ("sciper_654321", I), ("ext_Bierlaire_M", I),
                ("A1", O), ("A2", O), ("A4", O), ("A5", O)}
    listeprof = [("123456", "A1"), ("123456", "A3"), ("999999", "A2"), ("654321", "A4")]  # A3, 999999: not in the run

    must, cannot = authors.link_constraints(profiles, [work], listeprof_links=listeprof)
    assert must.values.tolist() == [["sciper_123456", I, "A1", O], ["sciper_654321", I, "A4", O]]
    assert cannot.empty

    # ORCID gives A4 to the other sciper: two scipers for one author, so A4 is linked to nobody.
    must, _ = authors.link_constraints(profiles, [work], {"123456": orcid}, listeprof)
    assert must.values.tolist() == [["sciper_123456", I, "A1", O]]

    known = [
        (("sciper_123456", I), ("A1", O), False),                 # against listeprof: our finding wins
        (("sciper_123456", I), ("ext_Bierlaire_M", I), True),
        (("A5", O), ("ext_Bierlaire_M", I), True),                # given in any order
        (("sciper_123456", I), ("sciper_654321", I), True),       # two scipers: reported, not linked
        (("sciper_123456", I), ("A99", O), False),                # not in the run
    ]
    must, cannot = authors.link_constraints(profiles, [work], listeprof_links=listeprof, known_pairs=known)
    assert must.values.tolist() == [
        ["ext_Bierlaire_M", I, "A5", O], ["ext_Bierlaire_M", I, "sciper_123456", I], ["sciper_654321", I, "A4", O]]
    assert cannot.values.tolist() == [["sciper_123456", I, "A1", O]]


def test_a_pair_known_not_to_be_one_person_stays_out_of_the_cluster():
    from edi_pipeline.merge import authors

    pub = parse_publication(_item([{"value": "Bierlaire, Michel", "authority": UUID_A}]))
    work = _oa_work("W1", [("A1", "Michel Bierlaire", None, None)])

    def clusters(**options):
        out = authors.resolve_authors([pub], [work], [("pub-1", work["id"])], seed=1, **options)
        return authors.kept_clusters(out.partition, out.pair_probabilities)

    assert clusters()[0]["openalex"] == ["A1"]
    refused = [(("sciper_123456", "infoscience"), ("A1", "openalex"), False)]
    assert clusters(listeprof_links=[("123456", "A1")], known_pairs=refused)[0]["openalex"] == []


def test_resolve_authors_keeps_sciper_anchored_clusters():
    from edi_pipeline.merge import authors

    pub = parse_publication(_item([{"value": "Bierlaire, Michel", "authority": UUID_A}, {"value": "Smith, Jane"}]))
    work = _oa_work("W1", [("A1", "Michel Bierlaire", None, None), ("A2", "Jane Smith", None, None)])
    out = authors.resolve_authors([pub], [work], [("pub-1", work["id"])], seed=1)
    clusters = authors.kept_clusters(out.partition, out.pair_probabilities)
    # Jane Smith's cluster is dropped
    assert clusters == [{"sciper": "123456", "infoscience": [], "openalex": ["A1"], "doubtful": []}]


def test_resolve_authors_never_groups_two_scipers():
    from edi_pipeline.merge import authors

    # Two EPFL people with one name, each on a paper of their own; OpenAlex has them as one author.
    pubs = [
        parse_publication({**_item([{"value": "Rubin, Thomas", "authority": UUID_A}]), "uuid": "pub-1"}),
        parse_publication({
            **_item([{"value": "Rubin, Thomas", "authority": "will be referenced::SCIPER-ID::654321"}]),
            "uuid": "pub-2",
        }),
    ]
    works = [_oa_work("W1", [("A1", "Thomas Rubin", None, None)]), _oa_work("W2", [("A1", "Thomas Rubin", None, None)])]
    out = authors.resolve_authors(pubs, works, [("pub-1", works[0]["id"]), ("pub-2", works[1]["id"])], seed=1)
    clusters = authors.kept_clusters(out.partition, out.pair_probabilities)
    assert sorted(cluster["sciper"] for cluster in clusters) == ["123456", "654321"]
    # A1 is grouped with one of them, on a toss-up: it is kept by neither, and listed as doubtful.
    assert [cluster["openalex"] for cluster in clusters] == [[], []]
    assert sorted(d for cluster in clusters for d in cluster["doubtful"]) == ["openalex:A1"]
    assert len(out.review_distinct) == 1  # and the pair is listed, for Infoscience to look at


def test_kept_clusters_leave_out_the_profiles_setmatch_doubts():
    import pandas as pd
    from edi_pipeline.merge import authors

    # One block: the sciper, firmly linked to A1, which is firmly linked to A2 (a chain);
    # A3 hangs on a link at 0.17 only, and x has no link at all.
    partition = pd.DataFrame({
        "block_id": ["0"] * 5 + ["1"],
        "source": ["infoscience", "openalex", "openalex", "openalex", "infoscience", "openalex"],
        "profile_id": ["sciper_1", "A1", "A2", "A3", "x", "A9"],
    })
    pairs = pd.DataFrame(
        [("sciper_1", "infoscience", "A1", "openalex", 0.99), ("A1", "openalex", "A2", "openalex", 0.8),
         ("A3", "openalex", "A1", "openalex", 0.17), ("A9", "openalex", "A1", "openalex", 0.9)],
        columns=["profile_id_1", "source_1", "profile_id_2", "source_2", "probability"],
    )
    assert authors.kept_clusters(partition, pairs) == [{
        "sciper": "1", "infoscience": [], "openalex": ["A1", "A2"],
        "doubtful": ["infoscience:x", "openalex:A3"],  # A9 is in another block: its link does not count
    }]
    assert authors.kept_clusters(partition, pairs, min_link=0.1)[0]["openalex"] == ["A1", "A2", "A3"]


def test_orcid_map_falls_back_on_the_copy_of_the_last_answer(tmp_path, monkeypatch):
    from edi_pipeline.fetch import orcid

    class _Response:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            if self.payload is None:
                raise ValueError("not JSON")  # what a maintenance page gives
            return self.payload

    answers = iter([
        None,                                                              # down, and no copy yet
        {"123456": {"orcid": "0000-0001"}, "x": {"orcid": "no"}, "654321": {}},  # up
        None,                                                              # down again
    ])
    monkeypatch.setattr(orcid.requests, "get", lambda *a, **k: _Response(next(answers)))
    assert orcid.fetch_orcid_map(tmp_path) == {}
    assert orcid.fetch_orcid_map(tmp_path) == {"123456": "0000-0001"}
    assert (tmp_path / "orcid.csv").read_text().splitlines() == ["sciper,orcid", "123456,0000-0001"]
    assert orcid.fetch_orcid_map(tmp_path) == {"123456": "0000-0001"}  # the copy


def test_works_by_authors_cache_only_downloads_the_new_authors(tmp_path, monkeypatch):
    asked = []

    def by_authors(ids, since, until=None, types=None, large_from=None):
        asked.append(tuple(ids))
        for author in ids:
            yield _oa_work(f"W-{author}-{since[:4]}", [(author, "N", None, None)])

    monkeypatch.setattr(download.openalex, "fetch_works_by_authors", by_authors)
    year = date.today().year
    get = lambda ids, **o: sorted({w["id"].rsplit("/", 1)[-1] for w in download.download_openalex_by_authors(
        ids, years=[year], cache_dir=tmp_path, **o)})

    assert get(["A1", "A2"]) == [f"W-A1-{year}", f"W-A2-{year}"]
    assert asked == [("A1", "A2")]
    # One profile dropped, one new: only the new one is downloaded; A2's works are still
    # in the part read, for the caller to ignore.
    assert get(["A1", "A3"]) == [f"W-A1-{year}", f"W-A2-{year}", f"W-A3-{year}"]
    assert asked == [("A1", "A2"), ("A3",)]
    # The same authors again: nothing is asked.
    get(["A1", "A3"])
    assert len(asked) == 2
    # refresh downloads them all again.
    get(["A1", "A3"], refresh=True)
    assert asked[-1] == ("A1", "A3")
    # A wider window: the year before is downloaded for everybody, the year already there for nobody.
    before = len(asked)
    sorted(w["id"] for w in download.download_openalex_by_authors(["A1", "A3"], years=[year - 1, year], cache_dir=tmp_path))
    assert asked[before:] == [("A1", "A3")]


def test_step_5_works_of_the_kept_profiles_and_who_signed_what(tmp_path, monkeypatch):
    from edi_pipeline import download, pipeline

    asked = []
    this_year = date.today().year

    def by_authors(ids, since, until=None, types=None, large_from=None):
        assert large_from == 300
        assert types == "article|book|book-chapter|conference-paper|preprint|review"   # the indexed types only
        asked.append((tuple(ids), since))
        if since.startswith(str(this_year)):
            yield {**_oa_work("W9", [("A1", "Michel Bierlaire", None, None), ("A7", "Someone Else", None, None)]), "type": "article"}
            # a part of the cache downloaded before the restriction can still hold other types
            yield {**_oa_work("W8", [("A1", "Michel Bierlaire", None, None)]), "type": "dataset"}

    monkeypatch.setattr(download.openalex, "fetch_works_by_authors", by_authors)
    monkeypatch.setattr(download, "CACHE_DIR", str(tmp_path))
    clusters = [
        {"sciper": "123456", "infoscience": ["ext_Bierlaire_M"], "openalex": ["A1", "ext_M_Bierlaire"], "doubtful": []},
        {"sciper": "654321", "infoscience": [], "openalex": [], "doubtful": ["openalex:A7"]},
    ]
    works = pipeline.load_researcher_works(clusters, since=this_year)
    assert list(works) == ["https://openalex.org/W9"]
    # Only real author IDs are asked about, one year earlier than `since` onwards, and the answer is cached.
    assert {ids for ids, _ in asked} == {("A1",)}
    assert [since for _, since in asked] == [f"{this_year - 1}-01-01", f"{this_year}-01-01"]
    pipeline.load_researcher_works(clusters, since=this_year)
    assert len(asked) == 2

    publication = parse_publication(_item([{"value": "Bierlaire, M"}, {"value": "Other, A"}]))
    work = pipeline.slim_work(_oa_work("W9", [("A1", "Michel Bierlaire", None, None), ("A7", "Someone Else", None, None)]))
    rows = pipeline.researcher_authorships(clusters, {publication["uuid"]: publication}, {work["id"]: work})
    # The doubtful profile A7 brings nothing to the second researcher.
    assert rows == [
        ("123456", "infoscience", "pub-1", "ext_Bierlaire_M"), ("123456", "openalex", work["id"], "A1"),
    ]


def test_step_5_sets_aside_openalex_profiles_holding_several_people():
    from edi_pipeline import pipeline

    def work(wid, author, epfl):
        raw = _oa_work(wid, [(author, "N", None, None)])
        raw["authorships"][0]["institutions"] = [{"id": "https://openalex.org/I5124864" if epfl else "https://openalex.org/I1"}]
        return pipeline.slim_work(raw)

    works, rows = {}, []
    for author, sciper, n, at_epfl in (("A1", "1", 60, 0), ("A2", "2", 60, 30), ("A3", "3", 10, 0), ("A4", "4", 60, 3)):
        for i in range(n):
            w = work(f"W{author}{i}", author, epfl=i < at_epfl)
            works[w["id"]] = w
            rows.append((sciper, "openalex", w["id"], author))
    matched = [w for w in works if "WA4" in w][10:16]  # six other works of A4 are also in Infoscience
    out = pipeline.implausible_profiles(rows, works, matched, years=2)
    # A1: 30 works a year, none tied to EPFL. A2 has the tie, A3 not the volume, and A4 is
    # tied by 3 EPFL affiliations and 6 Infoscience records: 9 of 60, above a tenth.
    assert out == {"A1": {"sciper": "1", "works": 60, "tied": 0}}
    assert set(pipeline.implausible_profiles(rows, works, matched, years=2, max_epfl_share=0.2)) == {"A1", "A4"}


def test_step_6_publication_records_and_documents():
    from edi_pipeline import documents

    def pub(uuid, title, kind="text::journal::journal article", entity="Publication", sponsorship=()):
        return {"uuid": uuid, "title": title, "abstract": None, "doi": None, "year": 2025, "url": f"https://infoscience/{uuid}",
                "written_at": "EPFL", "entity_type": entity, "type": kind, "sponsorship": list(sponsorship),
                "authors": [{"name": "Bierlaire, Michel", "sciper": "1", "authority": None},
                            {"name": "Smith, Jane", "sciper": None, "authority": None}]}

    def work(wid, title, kind="article", abstract=None):
        return {"openalex_id": wid, "title": title, "abstract": abstract, "doi": f"10.1/{wid.lower()}", "year": 2025,
                "type": kind, "authors": [{"name": "Michel Bierlaire"}, {"name": "Jane Smith"}]}

    publications = {p["uuid"]: p for p in (
        pub("u1", "A study of choice models", sponsorship=["TRANSP-OR", "GONE"]),
        pub("u2", "A patent", entity="Patent"),
        pub("u3", "Early results on demand", kind="text::preprint"),
    )}
    url = "https://openalex.org/"
    works = {url + w["openalex_id"]: w for w in (
        work("W1", "A study of choice models", abstract="We study."),   # the same publication as u1
        work("W2", "Early results on demand"),                          # the article of preprint u3
        work("W3", "A dataset", kind="dataset"),
        work("W4", "Something not yet published", kind="preprint"),
    )}
    rows = [("1", "infoscience", u, "sciper_1") for u in publications] + [("2", "openalex", w, "A9") for w in works]
    records = documents.publication_records(publications, works, rows, [("u1", url + "W1")])
    by_id = {r["id"]: r for r in records}
    # The patent and the dataset are not indexed; the preprint u3 gives way to its article W2.
    assert sorted(by_id) == ["W2", "W4", "u1"]
    assert by_id["u1"]["openalex_url"] == url + "W1" and by_id["u1"]["abstract"] == "We study."
    assert by_id["u1"]["scipers"] == {"1", "2"} and by_id["W2"]["scipers"] == {"1", "2"}
    assert by_id["W4"]["is_preprint"]

    names = documents.researcher_names(publications.values())
    assert names == {"1": ("Michel", "Bierlaire")}
    def unit(acronym, cf, name, kind, path):
        return {"acronym": acronym, "name": name, "type": kind, "cf": cf, "code": "9" + (cf or "0"), "head": None, "path": path}

    def accreditation(sciper, acronym, order, title, user_class):
        return {"sciper": sciper, "unit": acronym, "order": order, "title": title, "user_class": user_class,
                "email": f"{sciper}@epfl.ch", "firstname": None, "lastname": None}

    directory = {
        "units": {
            "ENAC": unit("ENAC", "12000", "Faculté ENAC", "Faculté", ["EPFL", "ENAC"]),
            "IIC": unit("IIC", "12301", "Institut d'ingénierie civile", "Institut", ["EPFL", "ENAC", "IIC"]),
            "TRANSP-OR": unit("TRANSP-OR", "948", "Transport and Mobility Laboratory", "Laboratoire", ["EPFL", "ENAC", "IIC", "TRANSP-OR"]),
            "SAR-ENS": unit("SAR-ENS", "4809", "SAR - Enseignement", "Section", ["EPFL", "ENAC", "ENAC-SAR", "SAR-ENS"]),
            "EDIC": unit("EDIC", None, "Doctoral program", None, ["EPFL", "ETU", "EDOC", "EDIC"]),
        },
        # Researcher 1 is a professor: the laboratory first, then a section where they teach. Researcher 2 has left.
        "people": {"1": [accreditation("1", "TRANSP-OR", 1, "Professeur ordinaire", "Corps professoral"),
                         accreditation("1", "SAR-ENS", 2, "Professeur ordinaire", "Corps professoral")],
                   "7": [accreditation("7", "EDIC", 1, "Doctorant", "Etudiant")]},
    }
    by_id["W4"]["sponsorship"] = ["edic", "GONE"]   # a doctoral program, and a code that is no current unit
    pubs, professors, units = documents.build_documents(records, names, directory, {"1": "0000-0001"})
    assert [p.id for p in pubs] == ["publication:W2", "publication:W4", "publication:u1"]
    first = next(p for p in pubs if p.id == "publication:u1")
    assert [(u.id, u.cf, u.unit_type, u.acronym_level_2, u.acronym_level_3, u.cf_level_2) for u in first.units] == [
        ("unit:948", "948", "Laboratoire", "ENAC", "IIC", "12000")]
    assert [a.sciper for a in first.authors] == ["1", "2"]
    assert first.text == "A study of choice models. We study.. Authors: Michel Bierlaire, sciper 2"
    assert [u.id for u in next(p for p in pubs if p.id == "publication:W4").units] == ["unit:code-90"]

    michel, other = professors
    assert (michel.name, michel.at_epfl, michel.is_professor, michel.class_acc, michel.orcid, michel.email) == (
        "Michel Bierlaire", True, True, "Corps professoral", "0000-0001", "1@epfl.ch")
    # The unit is the first accreditation; the section where they teach is secondary.
    assert [(u.acronym, u.role) for u in michel.units] == [("TRANSP-OR", "Professeur ordinaire")]
    assert [u.acronym for u in michel.secondary_units] == ["SAR-ENS"]
    assert (other.sciper, other.at_epfl, other.is_professor, other.units, len(other.publications)) == ("2", False, False, [], 3)
    # Units with a publication or a researcher of their own: the section has neither.
    assert [(u.id, u.acronym, [m.sciper for m in u.professors], len(u.publications)) for u in units] == [
        ("unit:code-90", "EDIC", [], 1), ("unit:948", "TRANSP-OR", ["1"], 1)]


# --- environment and judge ---------------------------------------------------

def test_load_env_project_file_wins_over_shared_credentials(tmp_path, monkeypatch):
    import os
    from edi_pipeline import env

    (tmp_path / ".env").write_text("EDI_TEST_BOTH=project\nEDI_TEST_PROJECT=p\n")
    shared = tmp_path / "credentials.env"
    shared.write_text("EDI_TEST_BOTH=shared\nEDI_TEST_SHARED=s\nEDI_TEST_SHELL=shared\n")
    for name in ("EDI_TEST_BOTH", "EDI_TEST_PROJECT", "EDI_TEST_SHARED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EDI_TEST_SHELL", "shell")
    monkeypatch.setenv("P_DATA_CREDENTIALS_FILE", str(shared))
    env.load_env(tmp_path / ".env")
    assert (os.environ["EDI_TEST_BOTH"], os.environ["EDI_TEST_PROJECT"]) == ("project", "p")
    assert (os.environ["EDI_TEST_SHARED"], os.environ["EDI_TEST_SHELL"]) == ("s", "shell")
    for name in ("EDI_TEST_BOTH", "EDI_TEST_PROJECT", "EDI_TEST_SHARED"):
        monkeypatch.delenv(name, raising=False)
    env.load_env(tmp_path / "missing.env")  # a missing project file is skipped


def test_rcp_judge_only_when_configured(monkeypatch):
    from edi_pipeline import config
    from edi_pipeline.merge import authors

    monkeypatch.setattr(config, "RCP_BASE_URL", None)
    assert authors.rcp_judge() is None
    monkeypatch.setattr(config, "RCP_BASE_URL", "http://localhost:9/v1")
    judge = authors.rcp_judge()
    assert isinstance(judge, authors.setmatch.OpenAICompatibleJudge)
    assert judge.request_options == {"reasoning_effort": config.JUDGE_REASONING_EFFORT}
    assert judge.parallel == config.JUDGE_PARALLEL_REQUESTS


# --- pipeline steps ----------------------------------------------------------

def test_load_sources_and_match(monkeypatch):
    from edi_pipeline import pipeline

    def raw_item(uuid, doi, title):
        item = _item([{"value": "Bierlaire, Michel", "authority": UUID_A}])
        item["uuid"] = uuid
        item["metadata"]["dc.identifier.doi"] = [{"value": doi}]
        item["metadata"]["dc.title"] = [{"value": title}]
        item["metadata"]["dc.date.issued"] = [{"value": "2025-03"}]
        return item

    def work(wid, doi, title):
        w = _oa_work(wid, [("A1", "Michel Bierlaire", None, None)])
        w.update(doi=doi, title=title, publication_year=2025, abstract_inverted_index={"big": [0]})
        w["authorships"][0]["institutions"] = [{"id": "I1", "lineage": ["I1"]}]
        return w

    asked = {}
    monkeypatch.setattr(pipeline, "download_infoscience", lambda **kw: iter([
        raw_item("p1", "10.1234/tagged", "Tagged paper"), raw_item("p2", "10.1234/untagged", "Untagged paper"),
        raw_item("p1", "10.1234/tagged", "Tagged paper"),  # the same record twice
    ]))
    monkeypatch.setattr(pipeline, "download_openalex_epfl", lambda **kw: iter([work("W1", "https://doi.org/10.1234/TAGGED", "Tagged paper")]))

    def by_doi(missing, **kw):
        asked.update(missing)
        return iter([work("W2", "https://doi.org/10.1234/untagged", "Untagged paper")])

    monkeypatch.setattr(pipeline, "download_openalex_by_doi", by_doi)
    publications, works = pipeline.load_sources(since=2025)
    assert list(publications) == ["p1", "p2"]
    assert asked == {2025: {"10.1234/untagged"}}  # only the DOI the EPFL download lacks
    assert sorted(works) == ["https://openalex.org/W1", "https://openalex.org/W2"]
    slim = works["https://openalex.org/W1"]
    assert "abstract_inverted_index" not in slim and "institutions" not in slim["authorships"][0]

    matches, duplicates = pipeline.match_publications(publications, works)
    assert sorted((p["id"], w["id"]) for p, w, *_ in matches) == [
        ("p1", "https://openalex.org/W1"), ("p2", "https://openalex.org/W2")]
    assert duplicates == []


# --- the edi-pipeline command ---

def test_cli_passes_its_arguments_to_the_steps(monkeypatch):
    from pathlib import Path

    from edi_pipeline import cli, steps

    calls = []
    monkeypatch.setattr(cli, "load_env", lambda: None)
    for name in ("resolve", "index", "run"):
        monkeypatch.setattr(steps, name, lambda *args, _name=name, **options: calls.append((_name, args, options)))

    cli.main(["resolve", "--since", "2024", "--no-judge", "--batches", "3"])
    cli.main(["index", "--name", "trial"])
    cli.main(["run", "--index"])

    judge = {"batches": None, "batch_size": None, "workers": 8}
    assert calls == [
        ("resolve", (2024, Path("data"), False), {**judge, "judge": False, "batches": 3}),
        ("index", (Path("data"), "trial"), {}),
        ("run", (None, Path("data"), False), {**judge, "judge": True, "to_index": True, "index_name": None}),
    ]


def test_titles_and_abstracts_become_plain_text():
    from edi_pipeline.documents import clean_text

    assert clean_text("α‐FAPbI\n      <sub>3</sub>\n      Microcrystals") == "α‐FAPbI 3 Microcrystals"
    assert clean_text("Emission of Er<sup>3+</sup> &amp; <i>Euclid</i>") == "Emission of Er3+ & Euclid"
    assert clean_text('<mml:math display="inline"><mml:mi>x</mml:mi></mml:math> at 6.6 &lt; z &lt; 7') == "x at 6.6 < z < 7"
    assert clean_text("p < 0.05 and a <b") == "p < 0.05 and a <b"   # a bare "<" is no tag
    assert clean_text(None) is None and clean_text("") == ""


def test_no_index_is_created_when_the_embedding_model_does_not_answer(tmp_path, monkeypatch):
    import importlib

    from edi_pipeline import steps
    from epfl_data_index import index
    search = importlib.import_module("epfl_data_index.search")  # the package also exports a function of that name

    def no_answer(texts):
        raise TimeoutError("read timed out")

    created = []
    monkeypatch.setattr(search, "embed", no_answer)
    monkeypatch.setattr(index, "new_version", lambda *a, **k: created.append(a))
    with pytest.raises(RuntimeError, match="nothing was indexed"):
        steps.index(tmp_path)
    assert not created


def test_a_thesis_counts_among_its_advisors_publications():
    from edi_pipeline import pipeline

    item = _item([{"value": "Student, Sam"}])
    item["metadata"]["dc.contributor.advisor"] = [
        {"value": "Bierlaire, Michel", "authority": UUID_A},      # sciper 123456
        {"value": "External, Advisor"},
    ]
    thesis = parse_publication(item)
    assert thesis["advisors"] == [
        {"name": "Bierlaire, Michel", "sciper": "123456", "authority": UUID_A},
        {"name": "External, Advisor", "sciper": None, "authority": None},
    ]
    assert [a["name"] for a in thesis["authors"]] == ["Student, Sam"]   # advisors are not authors

    clusters = [{"sciper": "123456", "infoscience": [], "openalex": [], "doubtful": []}]
    rows = pipeline.researcher_authorships(clusters, {thesis["uuid"]: thesis}, {})
    assert rows == [("123456", "infoscience", "pub-1", "sciper_123456")]


def test_a_namesakes_profile_is_set_aside_on_two_signs():
    from edi_pipeline import pipeline

    def work(wid, author, orcid):
        return {"id": wid, "authorships": [{"author": {"id": f"https://openalex.org/{author}", "orcid": orcid}}]}

    mine, other = "https://orcid.org/0000-0001-0000-0001", "https://orcid.org/0000-0002-0000-0002"
    works, rows = {}, []
    def credit(sciper, profile, orcid, n):
        for i in range(n):
            wid = f"{profile}-{i}"
            works[wid] = work(wid, profile, orcid)
            rows.append((sciper, "openalex", wid, profile))
    credit("1", "A-main", mine, 20)        # the researcher's own profile: 15 works matched
    credit("1", "A-namesake", other, 40)   # another ORCID, 2 works matched of 40
    credit("1", "A-small", other, 10)      # another ORCID, but few works
    credit("1", "A-no-orcid", None, 40)    # no ORCID: no first sign
    credit("1", "A-tied", other, 40)       # another ORCID, but 10 works matched
    credit("2", "B-only", other, 40)       # a researcher with no known ORCID and no matched profile
    matched = [f"A-main-{i}" for i in range(15)] + ["A-namesake-0", "A-namesake-1"] + [f"A-tied-{i}" for i in range(10)]

    found = pipeline.namesake_profiles(rows, works, matched)
    assert set(found) == {"A-namesake"}
    assert found["A-namesake"] == {
        "sciper": "1", "works": 40, "matched": 2, "orcid": "0000-0002-0000-0002", "researcher_orcid": "0000-0001-0000-0001"}

    # EPFL's ORCID service says who the researcher is: it wins over the main profile.
    found = pipeline.namesake_profiles(rows, works, matched, {"1": other, "2": mine})
    assert set(found) == {"B-only"}


def test_a_firewall_challenge_stops_the_download_at_once(monkeypatch):
    from edi_pipeline import http_client

    class _Challenge:
        status_code = 405
        headers = {"x-amzn-waf-action": "captcha"}
        text = "<!DOCTYPE html><title>Human Verification</title>"

    calls = []
    monkeypatch.setattr(http_client.requests, "get", lambda *a, **k: calls.append(a) or _Challenge())
    monkeypatch.setattr(http_client.time, "sleep", lambda seconds: None)
    with pytest.raises(RuntimeError, match="human verification"):
        http_client.get_json("https://infoscience.epfl.ch/server/api/x")
    assert len(calls) == 1   # not retried
