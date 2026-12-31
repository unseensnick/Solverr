import glob
import json
import logging
import os
import platform
import re
import shutil
import sys
import tempfile
import time
import urllib.parse

from func_timeout import FunctionTimedOut, func_timeout
from selenium.common import UnexpectedAlertPresentException
from selenium.webdriver.chrome.webdriver import WebDriver
import undetected_chromedriver as uc

import config
import geo
from socks4 import Socks4Relay

FLARESOLVERR_VERSION = None
PLATFORM_VERSION = None
CHROME_EXE_PATH = None
CHROME_MAJOR_VERSION = None
USER_AGENT = None
XVFB_DISPLAY = None
PATCHED_DRIVER_PATH = None

# How long a session's browser gets to say it is still there. One that takes
# longer has a command stuck in its driver, so it could not be used either.
_ALIVE_SECONDS = 5

# Where the Vulkan loader looks for drivers. lvp is Mesa's software renderer.
_SOFTWARE_VULKAN_DRIVERS = ("/usr/share/vulkan/icd.d/lvp_icd*.json",
                            "/etc/vulkan/icd.d/lvp_icd*.json")

# Ten seconds for the proxy extension's service worker to start after launch.
_EXTENSION_POLL_SECONDS = 0.1
_EXTENSION_LOAD_POLLS = 100


def get_config_log_html() -> bool:
    return config.env_bool('LOG_HTML', False)


def get_config_headless() -> bool:
    return config.env_bool('HEADLESS', True)


def get_config_disable_media() -> bool:
    return config.env_bool('DISABLE_MEDIA', False)


def get_flaresolverr_version() -> str:
    global FLARESOLVERR_VERSION
    if FLARESOLVERR_VERSION is not None:
        return FLARESOLVERR_VERSION

    package_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, 'package.json')
    if not os.path.isfile(package_path):
        package_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'package.json')
    with open(package_path) as f:
        FLARESOLVERR_VERSION = json.loads(f.read())['version']
        return FLARESOLVERR_VERSION

def get_current_platform() -> str:
    global PLATFORM_VERSION
    if PLATFORM_VERSION is not None:
        return PLATFORM_VERSION
    PLATFORM_VERSION = os.name
    return PLATFORM_VERSION


def _proxy_switch(server: str) -> str:
    """The --proxy-server argument, in a form undetected_chromedriver leaves alone.

    It drops any argument containing "headless", which sent every request
    straight to the site, and reads a language or a profile path out of the
    other two. Chrome ignores the case of a host name.
    """
    return '--proxy-server=' + re.sub('headless|lang|user-data-dir',
                                      lambda word: word[0].upper(), server)


def create_proxy_extension(proxy: dict) -> str:
    parsed_url = urllib.parse.urlparse(proxy['url'])
    scheme = parsed_url.scheme
    host = parsed_url.hostname
    port = parsed_url.port
    username = proxy['username']
    password = proxy['password']
    manifest_json = """
    {
        "version": "1.0.0",
        "manifest_version": 3,
        "name": "Chrome Proxy",
        "permissions": [
            "proxy",
            "tabs",
            "storage",
            "webRequest",
            "webRequestAuthProvider"
        ],
        "host_permissions": [
          "<all_urls>"
        ],
        "background": {
          "service_worker": "background.js"
        },
        "minimum_chrome_version": "76.0.0"
    }
    """

    # Values below originate from the untrusted `proxy` object of the /v1 API
    # request. They must be encoded as JSON string/number literals, never
    # interpolated as raw text, so none of them can break out of their
    # intended position in the generated JavaScript.
    background_js = """
    var config = {
        mode: "fixed_servers",
        rules: {
            singleProxy: {
                scheme: %s,
                host: %s,
                port: %s
            },
            bypassList: ["localhost"]
        }
    };

    chrome.proxy.settings.set({value: config, scope: "regular"}, function() {});

    function callbackFn(details) {
        return {
            authCredentials: {
                username: %s,
                password: %s
            }
        };
    }

    chrome.webRequest.onAuthRequired.addListener(
        callbackFn,
        { urls: ["<all_urls>"] },
        ['blocking']
    );
    """ % (
        json.dumps(scheme),
        json.dumps(host),
        json.dumps(port),
        json.dumps(username),
        json.dumps(password)
    )

    proxy_extension_dir = tempfile.mkdtemp()

    # Cleans up after itself: background.js holds the proxy username and
    # password in plaintext, and a failure between mkdtemp and the caller taking
    # ownership left the directory (and on the second write, the credentials)
    # behind with nobody holding the path.
    try:
        with open(os.path.join(proxy_extension_dir, "manifest.json"), "w") as f:
            f.write(manifest_json)

        with open(os.path.join(proxy_extension_dir, "background.js"), "w") as f:
            f.write(background_js)
    except Exception:
        shutil.rmtree(proxy_extension_dir, ignore_errors=True)
        raise

    return proxy_extension_dir


def _has_software_vulkan() -> bool:
    return any(glob.glob(pattern) for pattern in _SOFTWARE_VULKAN_DRIVERS)


def get_webdriver(proxy: dict = None) -> WebDriver:
    global PATCHED_DRIVER_PATH, USER_AGENT
    logging.debug('Launching web browser...')
    proxy_config = geo.proxy_to_config(proxy)

    # undetected_chromedriver
    options = uc.ChromeOptions()
    # By default chromedriver holds back every command until each image has
    # loaded. Measured on a challenged site: its page was ready 0.3 s after the
    # challenge cleared, and one advert image held the driver for 2 to 10 s, now
    # and then past the request's whole share. The engine waits for the rest of
    # a page itself, for a limited time.
    options.page_load_strategy = 'eager'
    options.add_argument('--no-sandbox')
    options.add_argument('--window-size=1920,1080')
    options.add_argument('--disable-search-engine-choice-screen')
    # todo: this param shows a warning in chrome head-full
    options.add_argument('--disable-setuid-sandbox')
    options.add_argument('--disable-dev-shm-usage')
    # this option removes the zygote sandbox (it seems that the resolution is a bit faster)
    options.add_argument('--no-zygote')
    # attempt to fix Docker ARM32 build
    IS_ARMARCH = platform.machine().startswith(('arm', 'aarch'))
    if IS_ARMARCH:
        options.add_argument('--disable-gpu-sandbox')
    options.add_argument('--ignore-certificate-errors')
    options.add_argument('--ignore-ssl-errors')
    # Collected and passed once, at the end. Chrome keeps switches in a map, so a
    # second --disable-features replaces the first rather than adding to it, and
    # the popup fix below was being dropped whenever an authenticated proxy added
    # its own.
    disabled_features = [
        # disable breaking popup
        "LocalNetworkAccessChecks",
        # disable AI model download (FlareSolverr 4df093c). Three of these also
        # remove the Translator, LanguageDetector and LanguageModel globals a
        # stock Chrome exposes to pages; taken anyway, on the owner's ruling.
        "OptimizationGuideOnDeviceModel",
        "GlicActor", "GlicActorUi", "PromptAPIForGeminiNano", "PromptAPIX",
        "PromptAPINoTranslation", "SummarizationAPIForGeminiNano", "WriterAPIForGeminiNano",
        "TranslationAPI", "LanguageDetectionAPI", "AIPromptAPI", "AIRewriteAPI",
        "AIWritingAssistant", "AIGenerativeSuggestions", "AIGeneratedFlags",
        "AICompositionFeature", "HistoryAI", "TabOrganizer", "SmartSuggestion",
    ]
    # A browser that lives past its first minute downloads about 85 MB of
    # components (text to speech, suggestion models) into its profile in /tmp,
    # the disk writes FlareSolverr/FlareSolverr#1791 reported. A fresh profile
    # has none installed for that first minute, so a request solved inside it
    # already runs without them; this keeps a long-lived session the same.
    options.add_argument('--disable-component-update')
    # Cloudflare's interstitial scores the WebGL renderer, and a container has no
    # GPU: left to itself Chromium falls back to SwiftShader, which lost the
    # verdict on 2026-12-31 where Mesa's lavapipe cleared it. Only with the
    # driver installed, as the image has it: without one these switches leave the
    # page no WebGL at all, where Chromium's own choice still gives it some.
    if _has_software_vulkan():
        options.add_argument('--use-gl=angle')
        options.add_argument('--use-angle=vulkan')
        options.add_argument('--enable-features=Vulkan')
        options.add_argument('--ignore-gpu-blocklist')
        # WebGL alone needs the driver. Without this the CPU also draws every
        # page animation through it: 0.58 of a core for one spinner against 0.06,
        # for as long as a session keeps the page open.
        options.add_argument('--disable-gpu-compositing')

    # Always set, and shared with the stealth engine, so one request does not
    # change language depending on which engine answered it. Sent as the
    # "tag, base" pair a desktop browser sends, since --accept-lang is passed
    # through verbatim and a single-element navigator.languages stands out.
    language = geo.browser_language(proxy_config)
    options.add_argument('--accept-lang=%s' % geo.accept_language(language))
    # Added after the pair, and deliberately: undetected_chromedriver derives
    # Chrome's --lang from the last argument whose name contains "lang", and
    # would otherwise take the header pair, launching the browser with
    # --lang=de-DE, de. The UI language is one tag.
    options.add_argument('--lang=%s' % language)

    if config.response_headers():
        # The only way Selenium can see response headers: ask the browser to log
        # network events, then read them back per request. Deliberately not
        # undetected_chromedriver's enable_cdp_events, which also turns on browser
        # logging and starts a polling thread per driver for events nothing reads.
        options.set_capability("goog:loggingPrefs", {"performance": "ALL"})

    # Fix for Chrome 117 | https://github.com/FlareSolverr/FlareSolverr/issues/910
    if USER_AGENT is not None:
        options.add_argument('--user-agent=%s' % USER_AGENT)

    if proxy_config:
        # WebRTC otherwise sends UDP around the proxy, and hands the page itself
        # the real address. The older --force-webrtc-ip-handling-policy spelling
        # was measured to do nothing on Chromium 156.
        options.add_argument('--webrtc-ip-handling-policy=disable_non_proxied_udp')

    proxy_extension_dir = None
    relay = None
    if proxy_config:
        server = proxy_config["server"]
        logging.debug("Using webdriver proxy: %s", server)
        if server.startswith("socks4:"):
            relay = Socks4Relay(server, proxy_config.get("username"))
            server = relay.url
        # Without the switch a late or missing extension sent traffic direct and
        # reported success, where this way it meets the proxy's 407.
        options.add_argument(_proxy_switch(server))
        if relay is None and ("username" in proxy_config or "password" in proxy_config):
            # The switch cannot carry a login, so an extension supplies it.
            proxy_extension_dir = create_proxy_extension({
                "url": server, "username": proxy_config.get("username", ""),
                "password": proxy_config.get("password", "")})

    # Everything from here on is inside the try because the extension directory
    # holds the proxy username and password in plaintext, and every step below
    # can raise: finding Chrome, reading its version and starting the display
    # all failed with the credentials still on disk. The cleanup waits for the
    # extension's worker, not the constructor: Chromium 156 loads --load-extension
    # after startup returns, so a directory deleted then is never read.
    try:
        if proxy_extension_dir is not None:
            disabled_features.append("DisableLoadExtensionCommandLineSwitch")
            options.add_argument("--load-extension=%s" % os.path.abspath(proxy_extension_dir))

        options.add_argument('--disable-features=%s' % ','.join(disabled_features))

        # note: headless mode is detected (headless = True)
        # we launch the browser in head-full mode with the window hidden
        windows_headless = False
        if get_config_headless():
            if os.name == 'nt':
                windows_headless = True
            else:
                start_xvfb_display()
        # For normal headless mode:
        # options.add_argument('--headless')

        # if we are inside the Docker container, we avoid downloading the driver
        driver_exe_path = None
        version_main = None
        if os.path.exists("/app/chromedriver"):
            # running inside Docker
            driver_exe_path = "/app/chromedriver"
        else:
            version_main = get_chrome_major_version()
            if PATCHED_DRIVER_PATH is not None:
                driver_exe_path = PATCHED_DRIVER_PATH

        # detect chrome path
        browser_executable_path = get_chrome_exe_path()

        # downloads and patches the chromedriver
        # if we don't set driver_executable_path it downloads, patches, and deletes the driver each time
        try:
            driver = uc.Chrome(options=options, browser_executable_path=browser_executable_path,
                               driver_executable_path=driver_exe_path, version_main=version_main,
                               windows_headless=windows_headless, headless=get_config_headless())
        except Exception as e:
            logging.error("Error starting Chrome: %s" % e)
            # No point in continuing if we cannot retrieve the driver
            raise e

        if proxy_extension_dir is not None:
            _await_proxy_extension(driver)
    except BaseException:
        if relay is not None:
            relay.close()
        raise
    finally:
        if proxy_extension_dir is not None:
            try:
                shutil.rmtree(proxy_extension_dir)
            except Exception:
                logging.debug("proxy extension cleanup failed", exc_info=True)
    if relay is not None:
        _close_with(driver, relay)

    # save the patched driver to avoid re-downloads
    if driver_exe_path is None:
        saved_path = os.path.join(driver.patcher.data_path, driver.patcher.exe_name)
        try:
            if saved_path != driver.patcher.executable_path:
                shutil.copy(driver.patcher.executable_path, saved_path)
            PATCHED_DRIVER_PATH = saved_path
        except OSError:
            # The browser runs either way; the next launch downloads it again.
            logging.warning("Could not keep the patched chromedriver", exc_info=True)

    # selenium vanilla
    # options = webdriver.ChromeOptions()
    # options.add_argument('--no-sandbox')
    # options.add_argument('--window-size=1920,1080')
    # options.add_argument('--disable-setuid-sandbox')
    # options.add_argument('--disable-dev-shm-usage')
    # driver = webdriver.Chrome(options=options)

    return driver


def _close_with(driver: WebDriver, relay: Socks4Relay) -> None:
    quit_browser = driver.quit

    def quit_both():
        try:
            quit_browser()
        finally:
            relay.close()

    driver.quit = quit_both


def _await_proxy_extension(driver: WebDriver) -> None:
    """Return once the proxy extension's service worker runs, else close the browser and raise.

    Counted in polls so a patched sleep cannot turn the wait into a busy loop.
    """
    for _ in range(_EXTENSION_LOAD_POLLS):
        targets = driver.execute_cdp_cmd("Target.getTargets", {})["targetInfos"]
        if any(target["type"] == "service_worker" and target["url"].startswith("chrome-extension://")
               for target in targets):
            return
        time.sleep(_EXTENSION_POLL_SECONDS)
    driver.quit()
    raise Exception("Chrome did not load the proxy extension, so the proxy cannot authenticate")


def get_chrome_exe_path() -> str:
    global CHROME_EXE_PATH
    if CHROME_EXE_PATH is not None:
        return CHROME_EXE_PATH
    # linux pyinstaller bundle
    chrome_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'chrome', "chrome")
    if os.path.exists(chrome_path):
        if not os.access(chrome_path, os.X_OK):
            raise Exception(f'Chrome binary "{chrome_path}" is not executable. '
                            f'Please, extract the archive with "tar xzf <file.tar.gz>".')
        CHROME_EXE_PATH = chrome_path
        return CHROME_EXE_PATH
    # windows pyinstaller bundle
    chrome_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'chrome', "chrome.exe")
    if os.path.exists(chrome_path):
        CHROME_EXE_PATH = chrome_path
        return CHROME_EXE_PATH
    # system
    CHROME_EXE_PATH = uc.find_chrome_executable()
    return CHROME_EXE_PATH


def get_chrome_major_version() -> str:
    global CHROME_MAJOR_VERSION
    if CHROME_MAJOR_VERSION is not None:
        return CHROME_MAJOR_VERSION

    if os.name == 'nt':
        # Example: '104.0.5112.79'
        try:
            complete_version = extract_version_nt_executable(get_chrome_exe_path())
        except Exception:
            try:
                complete_version = extract_version_nt_registry()
            except Exception:
                # Example: '104.0.5112.79'
                complete_version = extract_version_nt_folder()
    else:
        chrome_path = get_chrome_exe_path()
        process = os.popen(f'"{chrome_path}" --version')
        # Example 1: 'Chromium 104.0.5112.79 Arch Linux\n'
        # Example 2: 'Google Chrome 104.0.5112.79 Arch Linux\n'
        complete_version = process.read()
        process.close()

    CHROME_MAJOR_VERSION = complete_version.split('.')[0].split(' ')[-1]
    return CHROME_MAJOR_VERSION


def extract_version_nt_executable(exe_path: str) -> str:
    import pefile
    pe = pefile.PE(exe_path, fast_load=True)
    pe.parse_data_directories(
        directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]]
    )
    return pe.FileInfo[0][0].StringTable[0].entries[b"FileVersion"].decode('utf-8')


def extract_version_nt_registry() -> str:
    stream = os.popen(
        'reg query "HKLM\\SOFTWARE\\Wow6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Google Chrome"')
    output = stream.read()
    google_version = ''
    for letter in output[output.rindex('DisplayVersion    REG_SZ') + 24:]:
        if letter != '\n':
            google_version += letter
        else:
            break
    return google_version.strip()


def extract_version_nt_folder() -> str:
    # Check if the Chrome folder exists in the x32 or x64 Program Files folders.
    for i in range(2):
        path = 'C:\\Program Files' + (' (x86)' if i else '') + '\\Google\\Chrome\\Application'
        if os.path.isdir(path):
            paths = [f.path for f in os.scandir(path) if f.is_dir()]
            for path in paths:
                filename = os.path.basename(path)
                pattern = r'\d+\.\d+\.\d+\.\d+'
                match = re.search(pattern, filename)
                if match and match.group():
                    # Found a Chrome version.
                    return match.group(0)
    return ''


def get_user_agent(driver=None) -> str:
    global USER_AGENT
    if USER_AGENT is not None:
        return USER_AGENT

    # Only a browser launched here is closed here. Quitting a caller's driver
    # would end the request that lent it, or the session it belongs to.
    own_driver = driver is None
    try:
        if own_driver:
            # On the configured proxy, because a browser sends requests of its own.
            # Without the login, which this needs no answer from the proxy for.
            proxy = geo.proxy_to_config(config.env_proxy())
            driver = get_webdriver(proxy and {"url": proxy["server"]})
        USER_AGENT = driver.execute_script("return navigator.userAgent")
        # Fix for Chrome 117 | https://github.com/FlareSolverr/FlareSolverr/issues/910
        USER_AGENT = re.sub('HEADLESS', '', USER_AGENT, flags=re.IGNORECASE)
        return USER_AGENT
    except Exception as e:
        raise Exception("Error getting browser User-Agent. " + str(e))
    finally:
        if own_driver and driver is not None:
            quit_driver(driver)


def quit_driver(driver: WebDriver) -> None:
    """Close a Selenium driver. The extra close() is a Windows-only quirk kept
    from upstream: quit() alone leaves the window behind there."""
    try:
        if PLATFORM_VERSION == "nt":
            driver.close()
    except Exception:
        logging.debug("could not close the browser window", exc_info=True)
    finally:
        driver.quit()


def is_driver_alive(driver: WebDriver) -> bool:
    """Whether the driver still has a browser and a page to load things in."""
    try:
        # Answered by the browser itself, so a page busy with its own scripts
        # does not hold it up, and it fails for a crashed page as well.
        func_timeout(_ALIVE_SECONDS, driver.execute_cdp_cmd, ("Browser.getVersion", {}))
        return True
    except UnexpectedAlertPresentException:
        return True  # a dialog the last page left open; the driver closed it
    except (Exception, FunctionTimedOut):
        return False


def start_xvfb_display():
    global XVFB_DISPLAY
    if XVFB_DISPLAY is None:
        from xvfbwrapper import Xvfb
        XVFB_DISPLAY = Xvfb()
        XVFB_DISPLAY.start()


def object_to_dict(_object):
    json_dict = json.loads(json.dumps(_object, default=lambda o: o.__dict__))
    # remove hidden fields
    return {k: v for k, v in json_dict.items() if not k.startswith('__')}
