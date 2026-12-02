from opensearchpy import OpenSearch

from epfl_data_index.config import CONFIG


def get_client():
    return OpenSearch(
        hosts=[{"host": CONFIG["OPENSEARCH_HOST"], "port": CONFIG["OPENSEARCH_PORT"]}],
        http_auth=(CONFIG["OPENSEARCH_USER"], CONFIG["OPENSEARCH_PASSWORD"]),
        use_ssl=True,
        verify_certs=False,
        ssl_show_warn=False,
        # A search embeds its query with a model the cluster calls, which can take a while when it is busy.
        timeout=60,
    )
