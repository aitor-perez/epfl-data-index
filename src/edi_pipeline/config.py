"""Pipeline settings: API endpoints, page sizes, and HTTP behaviour.

Run parameters (alias name, date ranges, ...) come from environment
variables / CLI flags, not from this module.
"""
import os

INFOSCIENCE_BASE_URL = "https://infoscience.epfl.ch/server/api"
# Optional bearer token; anonymous access covers public metadata already.
INFOSCIENCE_TOKEN = os.getenv("INFOSCIENCE_TOKEN")
OPENALEX_BASE_URL = "https://api.openalex.org"
ORCID_INTEGRATION_URL = "https://orcid-integration.epfl.ch/export/"

# Infoscience search returns at most 100 results per page.
INFOSCIENCE_PAGE_SIZE = 100
# OpenAlex OR-filters accept at most 100 values per request.
OPENALEX_CHUNK_SIZE = 100
# OpenAlex list endpoints allow up to 200 results per page.
OPENALEX_PER_PAGE = 200
# EPFL in OpenAlex, resolved from its ROR (https://ror.org/02s376052).
EPFL_OPENALEX_ID = "I5124864"

REQUEST_TIMEOUT = 60
POLITE_DELAY_SECONDS = 0.15
# Seconds between retries. Long tail on purpose: nothing is cached, so a bulk
# download that gives up on a rate limit loses everything fetched so far.
WAIT_ON_RETRY = (2, 10, 30, 60, 120, 300)
# A refusal's own `Retry-After` wins over WAIT_ON_RETRY: capped, plus a margin.
MAX_RETRY_AFTER_SECONDS = 3600
RETRY_AFTER_MARGIN_SECONDS = 5

# Free API key from https://openalex.org/settings/api. Without it, OpenAlex
# refuses to page past the first results. OPENALEX_API_KEY is the name to
# use; the other two are older names, still read.
OPENALEX_API_KEY = (
    os.getenv("OPENALEX_API_KEY")
    or os.getenv("EDI_PIPELINE_OPENALEX_API_KEY")
    or os.getenv("API_KEY_OPENALEX")
)

# LLM judge of the author disambiguation: EPFL's RCP inference service, an
# OpenAI-compatible endpoint. Only the endpoint and its key are environment
# settings, named after the service. No base URL means no judge.
RCP_BASE_URL = os.getenv("RCP_BASE_URL")
RCP_API_KEY = os.getenv("RCP_API_KEY")
# The judge's model and how much it reasons before answering are defined here
# and not in the environment.
JUDGE_MODEL = "epfl-aiaas/small"
JUDGE_REASONING_EFFORT = "none"
JUDGE_PARALLEL_REQUESTS = 5  # what RCP allows one key at a time
# How the judge is asked: the sampling stops JUDGE_BATCHES times to ask JUDGE_BATCH_SIZE
# questions. 5,000 questions in all: with setmatch's own defaults (5 batches of 200) more
# namesake profiles stay in the clusters (87 clusters differed on 2 December 2026).
JUDGE_BATCHES = 40
JUDGE_BATCH_SIZE = 125
# What is indexed (step 6). Infoscience: the records of this entity type, so
# not patents nor products. OpenAlex: these work types, for a work that has no
# Infoscience record; a preprint is dropped when its published version is there.
# listeprof indexed article, book and book-chapter when OpenAlex still called
# reviews and conference papers "article".
INDEXED_INFOSCIENCE_ENTITY = "Publication"
INDEXED_OPENALEX_TYPES = frozenset({"article", "review", "conference-paper", "book", "book-chapter", "preprint"})
# EPFL's directory (fetch/directory.py): public, read without credentials.
LDAP_HOST = "ldap.epfl.ch"
LDAP_BASE = "o=epfl,c=ch"
# The rank classes of the directory that make somebody a professor in the index
# (`is_professor`): the classes of EPFL's official list of professors.
PROFESSOR_CLASSES = frozenset({"Corps professoral", "Professeurs titulaires, boursiers, M.E.R"})
# What is known about who is who before the author disambiguation runs, one CSV file
# per source of evidence (merge/links.py), in two folders. LINKS_DIR: what comes from
# elsewhere (the ORCID service, listeprof). FINDINGS_DIR: our own findings, made by
# hand. They name people, so neither is in this repository: the findings are kept in a
# private repository of their own, checked out at that place.
LINKS_DIR = os.getenv("EDI_LINKS_DIR", "data/links")
FINDINGS_DIR = os.getenv("EDI_FINDINGS_DIR", "data/findings")
# From this many authors on, setmatch keeps of a publication only the authors who also
# appear in a smaller one, and the researchers with a sciper (its
# large_publication_authors): the collaboration papers otherwise take hours.
LARGE_PUBLICATION_AUTHORS = 300
# Step 5 does not credit the works of a kept OpenAlex profile that holds this many
# works a year or more, on average over the years fetched, when fewer than this
# share of them are tied to EPFL (also in Infoscience, or signed with an EPFL
# affiliation): OpenAlex puts several people with a common name into one profile.
IMPLAUSIBLE_WORKS_PER_YEAR = 25
IMPLAUSIBLE_MAX_EPFL_SHARE = 0.10
# Nor those of a namesake's profile: one whose ORCID is not the researcher's, and that
# holds this many works or more with at most this many, and under this share, matched
# to an Infoscience record. OpenAlex files a paper or two of the researcher in the
# profile of somebody with the same name (see pipeline.namesake_profiles).
NAMESAKE_MIN_WORKS = 30
NAMESAKE_MAX_MATCHED = 3
NAMESAKE_MAX_MATCHED_SHARE = 0.06
# A profile stays in a researcher's cluster if a chain of links of at least this
# probability joins it to the sciper (merge/authors.py, kept_clusters).
MIN_CLUSTER_LINK = 0.5

# Publication types fetched from OpenAlex (profdb parity).
OPENALEX_TYPES = "article|book|book-chapter"

# Yearly download cache (edi_pipeline/download.py). Every year, the current
# one included, is kept on disk and downloaded again once older than
# CACHE_MAX_AGE_DAYS. `data/` is git-ignored.
CACHE_DIR = os.getenv("EDI_PIPELINE_CACHE_DIR", "data/cache")
CACHE_MAX_AGE_DAYS = 30
