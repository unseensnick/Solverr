import logging

from prometheus_client import Counter, Histogram, start_http_server

REQUEST_COUNTER = Counter(
    name='flaresolverr_request',
    documentation='Total requests with result',
    labelnames=['domain', 'result']
)
REQUEST_DURATION = Histogram(
    name='flaresolverr_request_duration',
    documentation='Request duration in seconds',
    labelnames=['domain'],
    buckets=[0, 10, 25, 50]
)


def start_metrics_http_server(prometheus_port: int):
    try:
        start_http_server(port=prometheus_port)
    except (OSError, OverflowError) as e:
        logging.error("Could not serve the Prometheus exporter on port %s: %s", prometheus_port, e)
        return
    logging.info(f"Serving Prometheus exporter on http://0.0.0.0:{prometheus_port}/metrics")
