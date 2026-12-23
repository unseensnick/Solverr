import json
import logging
import os
import sys

import certifi
from bottle import run, response, Bottle, request, ServerAdapter

from bottle_plugins.error_plugin import error_plugin
from bottle_plugins.logger_plugin import logger_plugin
from bottle_plugins import prometheus_plugin
import config
from dtos import V1RequestBase
import flaresolverr_service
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
    data = request.json or {}
    if not data.get('proxy'):
        # One reader for the proxy environment (config.env_proxy), shared with
        # the startup lookup and the passthrough. Upstream read PROXY_URL here
        # itself and only checked that it was set, so PROXY_URL= (empty, the
        # shape a compose file leaves behind) sent every request a proxy with no
        # server and failed all of them with an error the client never caused.
        env_proxy = config.env_proxy()
        if env_proxy is not None:
            logging.info('Using the proxy from the environment')
            data['proxy'] = env_proxy
    req = V1RequestBase(data)
    res = flaresolverr_service.controller_v1_endpoint(req)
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

    # validate configuration
    log_level = os.environ.get('LOG_LEVEL', 'info').upper()
    log_file = os.environ.get('LOG_FILE', None)
    log_html = utils.get_config_log_html()
    headless = utils.get_config_headless()
    server_host = os.environ.get('HOST', '0.0.0.0')
    server_port = int(os.environ.get('PORT', 8191))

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
    # Its debug lines quote every DevTools message, a POST's form included.
    logging.getLogger('websockets').setLevel(logging.WARNING)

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
