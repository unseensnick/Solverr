import atexit
import json
import logging
import os
import shutil
import signal
import sys
import tempfile
import time


def _remove_run_folder(folder: str) -> None:
    """Delete this run's temporary files, while its browsers are still closing."""
    gone = 0
    for _ in range(40):
        gone = 0 if os.path.exists(folder) else gone + 1
        if gone == 8:
            return
        shutil.rmtree(folder, ignore_errors=True)
        # Firefox makes its profile again to save its last settings, just
        # after it was told to close. Kept short: Docker can kill us within 3s.
        time.sleep(0.1)


if __name__ == "__main__":
    # Every browser profile goes in a folder of this run's own. A stopped
    # container never closed its browsers, so their profiles stayed in /tmp and
    # piled up with each restart. Before the other imports, because Python runs
    # exit handlers last to first and multiprocessing has files in there too.
    tempfile.tempdir = os.environ["TMPDIR"] = tempfile.mkdtemp(prefix="solverr-")
    atexit.register(_remove_run_folder, tempfile.tempdir)

import certifi
from bottle import run, response, Bottle, HTTPError, request, ServerAdapter

from bottle_plugins.error_plugin import error_plugin
from bottle_plugins.logger_plugin import logger_plugin
from bottle_plugins import prometheus_plugin
import config
from dtos import V1RequestBase
import flaresolverr_service
import redact
import utils


# The background reaper, once the server has started it. Kept so its stop() can
# be reached.
SESSION_REAPER = None


class JSONErrorBottle(Bottle):
    """
    Handle 404 errors
    """
    def default_error_handler(self, res):
        response.content_type = 'application/json'
        return json.dumps(dict(error=res.body, status_code=res.status_code))


app = JSONErrorBottle()


@app.route('/')
def index():
    """
    Show welcome message
    """
    res = flaresolverr_service.index_endpoint()
    return utils.object_to_dict(res)


@app.route('/health')
def health():
    """
    Healthcheck endpoint.
    This endpoint is special because it doesn't print traces
    """
    res = flaresolverr_service.health_endpoint()
    return utils.object_to_dict(res)


@app.post('/v1')
def controller_v1():
    """
    Controller v1
    """
    unreadable = "The request body must be a JSON object."
    try:
        data = request.json
    except (HTTPError, RecursionError) as e:
        data = ""
        if getattr(e, "status_code", None) == 413:
            # bottle's own limit, which FlareSolverr has as well.
            unreadable = f"The request body is larger than {request.MEMFILE_MAX // 1024} KB."
    if data is None:
        data = {}
    is_object = isinstance(data, dict)
    if is_object and not data.get('proxy'):
        # One reader for the proxy environment (config.env_proxy), shared with
        # the startup lookup and the passthrough. Upstream read PROXY_URL here
        # itself and only checked that it was set, so PROXY_URL= (empty, the
        # shape a compose file leaves behind) sent every request a proxy with no
        # server and failed all of them with an error the client never caused.
        env_proxy = config.env_proxy()
        if env_proxy is not None:
            logging.info('Using the proxy from the environment')
            data['proxy'] = env_proxy
    req = V1RequestBase(data) if is_object else None
    res = flaresolverr_service.controller_v1_endpoint(req, unreadable)
    if res.__error_500__:
        response.status = 500
    return utils.object_to_dict(res)


if __name__ == "__main__":
    # check python version
    if sys.version_info < (3, 9):
        raise Exception("The Python version is less than 3.9, a version equal to or higher is required.")

    # fix for HEADLESS=false in Windows binary
    # https://stackoverflow.com/a/27694505
    if os.name == 'nt':
        import multiprocessing
        multiprocessing.freeze_support()

    # fix ssl certificates for compiled binaries
    # https://github.com/pyinstaller/pyinstaller/issues/7229
    # https://stackoverflow.com/q/55736855
    os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()
    os.environ["SSL_CERT_FILE"] = certifi.where()

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    # validate configuration
    log_level = (os.environ.get('LOG_LEVEL', '').strip() or 'info').upper()
    log_file = os.environ.get('LOG_FILE', '').strip() or None
    log_html = utils.get_config_log_html()
    headless = utils.get_config_headless()
    server_host = config.listen_host()
    server_port = config.env_int('PORT', 8191)

    # configure logger
    logger_format = '%(asctime)s %(levelname)-8s %(message)s'
    if log_level == 'DEBUG':
        logger_format = '%(asctime)s %(levelname)-8s ReqId %(thread)s %(message)s'
    if log_file:
        log_file = os.path.realpath(log_file)
        log_path = os.path.dirname(log_file)
        os.makedirs(log_path, exist_ok=True)
        logging.basicConfig(
            format=logger_format,
            level=log_level,
            datefmt='%Y-%m-%d %H:%M:%S',
            handlers=[
                logging.StreamHandler(sys.stdout),
                logging.FileHandler(log_file)
            ],
            # The stealth engine's imports (camoufox/playwright) add a root logging
            # handler, which would make this basicConfig a no-op. force=True removes it
            # so our stdout/INFO config wins and logs reach `docker logs`.
            force=True
        )
    else:
        logging.basicConfig(
            format=logger_format,
            level=log_level,
            datefmt='%Y-%m-%d %H:%M:%S',
            handlers=[
                logging.StreamHandler(sys.stdout)
            ],
            # See note above: force our config over any handler an import installed.
            force=True
        )

    # disable warning traces from urllib3
    logging.getLogger('urllib3').setLevel(logging.ERROR)
    logging.getLogger('selenium.webdriver.remote.remote_connection').setLevel(logging.WARNING)
    logging.getLogger('undetected_chromedriver').setLevel(logging.WARNING)
    redact.silence_libraries()

    logging.info(f'Solverr {utils.get_flaresolverr_version()}')
    logging.debug('Debug log enabled')

    # Get current OS for global variable
    utils.get_current_platform()

    # test browser installation
    flaresolverr_service.test_browser_installation()

    # start the idle-session reaper for every active engine
    import config
    from datetime import timedelta
    from session_reaper import SessionReaper
    reaper_managers = [flaresolverr_service.SESSIONS_STORAGE]
    if flaresolverr_service.STEALTH_ENGINE is not None:
        reaper_managers.append(flaresolverr_service.STEALTH_ENGINE)
    # Kept, rather than started and forgotten: its stop() is the only way to
    # bring the thread down, and nothing could reach it.
    SESSION_REAPER = SessionReaper(
        reaper_managers,
        timedelta(minutes=config.session_ttl_minutes()),
        config.session_max(),
        config.reaper_interval_seconds(),
    )
    SESSION_REAPER.start()

    # start the optional passthrough proxy (dormant unless PASSTHROUGH_ENABLED)
    import passthrough
    passthrough.start()

    # start bootle plugins
    # plugin order is important
    app.install(logger_plugin)
    app.install(error_plugin)
    prometheus_plugin.setup()
    app.install(prometheus_plugin.prometheus_plugin)

    # start webserver
    # default server 'wsgiref' does not support concurrent requests
    # https://github.com/FlareSolverr/FlareSolverr/issues/680
    # https://github.com/Pylons/waitress/issues/31
    class WaitressServerPoll(ServerAdapter):
        def run(self, handler):
            from waitress import serve
            serve(handler, host=self.host, port=self.port, asyncore_use_poll=True)
    run(app, host=server_host, port=server_port, quiet=True, server=WaitressServerPoll)
