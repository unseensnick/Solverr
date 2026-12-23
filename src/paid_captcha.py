"""The paid CAPTCHA service's client, with its calls going through the request's proxy.

Each call names the website, and twocaptcha's own client can only connect
directly. So the provider saw this server's address next to a site the caller
had asked to reach through a proxy.
"""
import asyncio
from typing import Optional
from urllib.parse import quote

import requests
from twocaptcha.async_api import ApiException, NetworkException
from twocaptcha.async_solver import AsyncTwoCaptcha

_TIMEOUT_SECONDS = 15
# The spelling that has the proxy look the provider's name up as well.
_SCHEMES = {"socks4": "socks4a", "socks5": "socks5h"}


def client(api_key: str, server: str, proxy_config: Optional[dict]) -> AsyncTwoCaptcha:
    solver = AsyncTwoCaptcha(apiKey=api_key, server=server)
    if proxy_config:
        solver.api_client = _ProxiedClient(server, _proxy_url(proxy_config))
    return solver


def _proxy_url(proxy_config: dict) -> str:
    scheme, _, address = proxy_config["server"].partition("://")
    login = ""
    if proxy_config.get("username") or proxy_config.get("password"):
        login = "%s:%s@" % (quote(proxy_config.get("username", ""), safe=""),
                            quote(proxy_config.get("password", ""), safe=""))
    return "%s://%s%s" % (_SCHEMES.get(scheme, scheme), login, address)


class _ProxiedClient:
    """The two calls AsyncTwoCaptcha makes, as its AsyncApiClient makes them."""

    def __init__(self, server: str, proxy: str):
        self._server = server
        self._proxies = {"http": proxy, "https": proxy}

    async def in_(self, files=None, **fields) -> str:
        return await self._call("post", "in.php", data=fields, files=files or None)

    async def res(self, **fields) -> str:
        return await self._call("get", "res.php", params=fields)

    async def _call(self, method: str, page: str, **content) -> str:
        try:
            answer = await asyncio.to_thread(self._send, method, page, content)
        except requests.RequestException as e:
            # Only the kind: its message quotes the URL, API key included.
            raise NetworkException(type(e).__name__) from None
        if answer.status_code != 200:
            raise NetworkException("bad response: %s" % answer.status_code)
        if "ERROR" in answer.text:
            raise ApiException(answer.text)
        return answer.text

    def _send(self, method: str, page: str, content: dict) -> requests.Response:
        with requests.Session() as session:
            # Or a NO_PROXY in the environment sends the call around the proxy.
            session.trust_env = False
            return session.request(method, "https://%s/%s" % (self._server, page),
                                   proxies=self._proxies, timeout=_TIMEOUT_SECONDS,
                                   allow_redirects=False, **content)
