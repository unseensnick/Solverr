# Changelog

Solverr follows its own [Semantic Versioning](https://semver.org/), starting at 1.0.0. It began as a fork of [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) 3.5.0; for history before this fork, see the upstream releases.

## [Unreleased]

## [1.11.0]

### Additions

- **The stealth engine now returns files such as `.zip` and `.gz` instead of failing with `Download is starting`, Base64-encoded in `solution.response` with their type in `solution.contentType`, up to 32 MiB.**

### Changes

- **RSS and Atom feeds and other XML documents now come back as their own XML text on both engines, instead of an HTML page with the XML inside it; a client that unwrapped that page should read `solution.response` directly.**
- **Chrome screenshots now show Chinese, Japanese, Korean, Thai, Hindi and most emoji as empty boxes, because the image no longer includes those fonts; use `engine: "stealth"` for screenshots of such pages.**
- **Chrome uses more CPU on animated pages than before, about five times as much in one test.**

### Fixes

- **RSS feeds and other XML documents no longer fail with HTTP 500 and `Download is starting` on the stealth engine, with or without a Cloudflare challenge in front of them.**
- **Chrome can again clear Cloudflare challenges it had recently started to fail; the Docker image has all it needs, and an install from source on a machine without a GPU needs the `mesa-vulkan-drivers` package.**
- **Ordinary pages that load a Cloudflare script are no longer mistaken for a challenge, which made both engines time out on them.**
- **The passthrough now serves feeds as XML and other files under their own type.**

### Other

- The image is about 195 MB larger on disk, because it now includes a software graphics driver for Chrome.

## [1.10.0]

### Additions

- **A cookie's expiry can now be sent as `expires` or `expiry` on both engines.**
- **Proxy addresses can now be `socks5h://` or `socks4a://`, and on Chrome they can contain the login or leave out `http://`.**

### Changes

- **`PROXY_URL` and `proxy` must now be one address like `http://host:port`; Solverr does not start with a `PROXY_URL` that is a list, `direct://` or `host:port:user:password`.**
- **A `+` in `postData` now means a space, as in any submitted form; write a real plus sign as `%2B`.**
- **The stealth engine now needs a proxy that accepts connections to an IP address; with one that does not, set `BROWSER_GEO` and use Chrome.**
- **With a `socks4://` proxy, Chrome now has the proxy look website names up instead of doing it from the server's own address, so the proxy has to support SOCKS4a.**
- **Calls to a paid CAPTCHA service now go through the request's proxy, so that proxy has to be able to reach `CAPTCHA_API_URL`.**
- **After Solverr restarts, a request on a session that had its own proxy now fails instead of going out from the server's own address; call `sessions.create` with the proxy again, or send the proxy with the request.**
- **A session with its own `proxy` is no longer started when Solverr cannot write to `/config`, because after a restart it would go out from the server's own address; add a volume for `/config` to your compose file to keep it.**
- **`sessions.create` with a `proxy` now fails when the session is already open with another proxy or with none, instead of answering that all is well; call `sessions.destroy` first.** Without a `proxy` it keeps the session's own.
- **`GEO_IP_LOOKUP_URLS` now applies only without a proxy; through a proxy, Solverr looks up the IP address at Cloudflare's `1.1.1.1`.**
- **Updating Solverr no longer downloads the stealth browser again when it has not changed, which saves about 300 MB per update.** The first update to this version still downloads everything.

### Fixes

- **A `request.post` the site may already have received is no longer sent again by the other engine; the request fails and says so.** When the browser could not connect at all, the other engine is usually still tried.
- **A `request.post` with `cookies` is sent once, with those cookies, instead of twice.**
- **A `request.post` now carries the session's login cookies and the site's own `Origin`, so forms that need you logged in work.**
- **Destroying a session while a request is using it now lets that request finish, instead of failing it or sending it out from the server's own address.**
- **At startup Chrome now uses `PROXY_URL` too, instead of connecting from the server's own address.**
- **The CAPTCHA API key, proxy passwords, API key headers, Turnstile tokens, JSON `postData` and unusually written cookies no longer reach the log; check older logs before you share them.**
- **A `debug` log no longer contains screenshots, nor whole pages unless `LOG_HTML` is `true`.**
- **Chrome no longer returns the previous page, or its own start page, as a success when a website answers with a download or with nothing.**
- **The URL, headers, HTML and cookies in an answer now always describe the same page, also when the website redirects late.**
- **With `waitInSeconds`, a page that turns into a block or error page during the wait is now reported as a failure.**
- **With `waitInSeconds`, the stealth engine no longer returns half a page when the website moves on during the wait and the next page is slow to arrive.**
- **Chrome no longer waits for every image on a page, so one slow advert cannot use up `maxTimeout`; for a screenshot of a page with slow images, set `waitInSeconds`.**
- **A session whose browser crashed gets a new one on its next request, instead of failing every request until it is destroyed.** The cookies of the crashed browser are lost.
- **A page with a common loading spinner, or a title that only starts like a challenge or "Access denied", is no longer mistaken for a challenge or an IP ban.**
- **A `waitInSeconds` longer than half of `maxTimeout` no longer makes every request fail.**
- **The stealth engine no longer holds an answer back for up to 30 seconds when its browser is slow to close.**
- **With `returnOnlyCookies`, Solverr now tries the other engine when the first one is still on a challenge page.**
- **A page with a Turnstile widget that stays unsolved is now returned, instead of failing the request when `maxTimeout` runs out.**
- **A PDF the site sends in answer to a `request.post` is never replaced by whatever a second request to that address returns.**
- **On the stealth engine, a page that starts a download by itself is returned as that page, not as the downloaded PDF or with the download's headers.**
- **A form field named `submit` is now sent.**
- **In a session, a URL with a `#` is loaded again instead of returning the page an earlier request left there, and `cookies` sent with it are used.**
- **The stealth engine now sends a cookie that expires more than 400 days ahead, instead of leaving it out without saying so.**
- **A request waiting for a busy session no longer fails when the request before it times out.**
- **A request on a session that is destroyed and created again with another proxy now fails, instead of finishing through the new proxy.**
- **`sessions.destroy` now also closes a session that is still starting, instead of answering that it does not exist.**
- **Two `sessions.create` calls for the same id at the same moment, one per engine, no longer open two browsers.**
- **Stopping the container no longer leaves browser profiles behind in `/tmp`, where they piled up with each restart.**
- **The container no longer reports itself unhealthy when `HOST` is set to a single address.**
- **Passthrough requests waiting for the same page no longer wait for the slowest client to receive it.**
- **The passthrough no longer refuses an address with a slash in its query and no path, such as `/example-site.tld?next=/page`.**
- **`PASSTHROUGH_PORT` in the compose file now publishes the port the passthrough listens on.**
- **Chrome no longer reports an embedded frame's headers as the page's own when `RESPONSE_HEADERS` is on.**
- **A `/v1` body that is not a JSON object, or is larger than 100 KB, now gets the usual error answer with `status` and a `message` that says so.**
- **`userAgent`, `returnRawHtml` and `download`, which FlareSolverr removed, no longer fail a request whatever value they hold.**
- **An empty `PROMETHEUS_PORT`, `PORT`, `HOST` or `LOG_LEVEL` now means the default instead of stopping Solverr from starting, and an empty `HEADLESS`, `STEALTH_ENGINE`, `STEALTH_HEADLESS` or `ENGINE_FALLBACK` means `true` instead of `false`.**
- **`LOG_HTML`, `HEADLESS`, `DISABLE_MEDIA` and `PROMETHEUS_ENABLED` now accept `true` with spaces around it, and spaces around `HOST`, `PROXY_URL` and `LOG_FILE` are ignored.**
- **Prometheus metrics no longer count session commands as website requests, and a taken `PROMETHEUS_PORT` is logged as an error.**

### Other

- The stealth engine's browser is updated from invisible-playwright 0.7.2 to 0.64.1.
- On arm64 the stealth engine runs the Firefox build that Byparr publishes, because the library no longer has one.
- The image no longer includes `vim`, and unused video decoding libraries are left out.

## [1.9.4]

### Fixes

- **A website can no longer use WebRTC to find your real IP address when either engine is behind a proxy.**
- **Chrome now uses a proxy whose address contains the word `headless`, instead of ignoring it and connecting directly.**
- **The stealth engine no longer submits a form twice when the site accepts it and the next page gets stuck on a challenge.**
- **A failed POST through the stealth engine no longer writes the form's values, passwords included, to the log.**
- **The stealth engine now fails when a site's response is corrupted, instead of returning the browser's error page as a success.**
- **A POST that a site answers without a page now fails on both engines, instead of returning the submitted form as a success.**
- **The stealth engine now waits for a slow answer to a POST to arrive in full, instead of returning part of the page.**
- **Repeated POSTs in a stealth session to a hostname that does not exist now fail within about 10 seconds instead of using up `maxTimeout`.**

## [1.9.3]

### Fixes

- **The stealth engine now reloads a Cloudflare challenge that has not cleared after 12 seconds, instead of waiting out the whole `maxTimeout`.** It needs at least 8 seconds left to do so.
- **A POST through the stealth engine now waits for a slow site instead of returning a blank form as a success.**
- **A POST through the stealth engine now fails when the site cannot be reached, instead of returning the browser's error page as a success.**
- **An image you build yourself starts again with Debian's current Chromium.**

### Other

- The image runs Python 3.15.
- Selenium, bottle, certifi, packaging, prometheus-client, websockets and xvfbwrapper are updated.

## [1.9.2]

### Fixes

- **The Chrome engine no longer goes around a proxy that has a username and password, which on the 1.9.1 image could expose your real IP address while the request reported success.** Requests could also hang well past `maxTimeout`. If the proxy cannot be set up, the launch now fails instead.

### Other

- Selenium, certifi, websockets and xvfbwrapper updated to the versions FlareSolverr uses.

## [1.9.1]

### Fixes

- **A proxy username or password containing a quote now works with the Chrome engine; it used to make Chrome skip the proxy without saying so, and could run script inside the browser.**
- **A Chrome session no longer writes about 85 MB of browser downloads to disk, and the compose file now shows an optional tmpfs that keeps every browser profile in memory.** Sizing is in the troubleshooting guide.

### Other

- Chrome now starts with its built-in AI features switched off, as FlareSolverr does.
- Chrome's checkbox key presses now vary their timing slightly, as FlareSolverr's do.

## [1.9.0]

### Changes

- **The Chrome engine now waits for a page to finish loading and redirecting before reading it, like the Camoufox engine, so pages without a challenge take about half a second longer on Chrome.** A site whose own script checks the browser and then redirects used to come back as the check page from Chrome and as the real page from Camoufox.

### Fixes

- **An address the Chrome engine cannot reach now fails the request instead of sometimes answering "ok" with Chrome's own error page as the response.**
- **The Camoufox engine now loads `http://` addresses behind a Cloudflare challenge instead of failing every time.** Plain `http://` pages without a challenge also load about three seconds faster on it.
- **The Chrome engine now returns the Turnstile token of a widget that solves itself, as the Camoufox engine already did, so a widget that needs pressing costs Chrome up to 5 seconds when no `tabs_till_verify` is sent.**
- **`BROWSER_TIMEZONE` now accepts every timezone name the system knows, including `Europe/Oslo` and `UTC`, which it used to ignore with a warning.**
- **A `TZ` the browsers cannot use, such as `UTC0`, now gives them `UTC` with a warning instead of being passed to them unchanged.**

## [1.8.0]

### Additions

- **Choose which services look up the exit IP for the browser timezone and language with `GEO_IP_LOOKUP_URLS`.** They are tried before the built-in ones, which stay as the fallback.

## [1.7.0]

### Additions

- **`PASSTHROUGH_CACHE_REQUIRES` stops the passthrough serving a site's own error page for the whole cache window.** Name something every real page carries (the link prefix your result rows use, say) and a body without it is kept for a minute rather than an hour, so an indexer stops looking broken for an hour after one bad moment upstream. Unset, nothing changes.
- **The passthrough now keeps one warm browser session per site instead of launching a browser for every request.** It was documented as reusing sessions and never named one, so each request paid a full browser launch and met the challenge again from cold.

### Changes

- **The passthrough port now honours `HOST` like the API port does, instead of accepting connections on every interface.** Setting `HOST` to restrict which interface Solverr answers on covered port 8191 only; the passthrough bound every interface regardless, so it stayed reachable from anywhere the container was.
- **An empty `PROXY_URL` now means no proxy, and says so once in the log, instead of failing every request with "Request parameter 'proxy' must have a 'url' field naming the proxy server."** Leaving the variable set but blank, which is what a compose file or an `.env` does, sent every request a proxy with no server in it. Traffic now leaves directly, which a deployer who meant to proxy everything would otherwise never find out.
- **Lowering `MAX_TIMEOUT_MS` below 60000 now bounds requests that ask for no `maxTimeout` too.** The default budget ignored the ceiling, so those requests kept a browser for a minute whatever the limit said.
- **`disableMedia` blocks the same things on both engines now: images, CSS and fonts, as the README says.** The Camoufox engine blocked video and audio but not CSS, so one option meant two different things depending on which engine answered. A Chrome session also kept blocking for every later request on it, including requests that asked for media.

### Fixes

- **The log no longer records proxy passwords, cookie values or form field values, in any shape they arrive in; logs written by earlier versions may hold your `PROXY_PASSWORD`, so clear them or change it.** Every request was logged at the default level with the proxy password filled in from `PROXY_PASSWORD`, and debug logging added the solved cookies and the Turnstile token. A failed timezone lookup wrote the proxy URL, credentials included, at the default level, and in the percent-encoded form the library quotes back. A password carrying a `/`, `?` or `#`, a proxy URL with no scheme, and a proxy sent inside a list or a nested object each defeated the parser the redaction relied on, so anything credential-shaped it cannot read is now replaced whole. The lines still show the command, the URL and every name, with the values replaced by `<redacted>`.
- **A browser launch that fails before the browser starts, or while writing the proxy extension, no longer leaves the proxy username and password in a temp directory.** The cleanup only covered the launch itself, so a host with no Chrome installed, no display or no matching driver failed earlier than that, and a failed write inside the extension directory left the credentials there with nobody holding the path.
- **Configuring a paid CAPTCHA solver no longer turns a hard challenge into a timeout, or eats the free attempt on an ordinary budget.** The escalation started only once the solve deadline had passed, with a couple of seconds left before the request had to answer, so it never finished. It has its own room inside the budget now, taken only when what is left can fit both, so a request too small for a paid call keeps its free one.
- **A session's browser is no longer closed moments after a long request finishes.** Idle time was counted from the start of the last request on the session, so a solve that ran longer than `SESSION_TTL_MINUTES` left the session looking that idle the instant it returned, and the next cleanup pass closed a browser a request had just finished with. It is counted from the end of the request now.
- **A `BROWSER_TIMEZONE` the container's timezone data does not list, such as a misspelled `Europe/Stockholmm`, is now ignored with a warning naming it, instead of being handed to both browsers unchecked.** Chrome refused the bad zone and quietly kept the container's own, while the other engine was still given the value, so the timezone a site saw depended on which engine answered. The timezone falls back to following the exit IP.
- **The startup log now says when `SESSION_TTL_MINUTES` or `SESSION_MAX` is set to `0` or less, which switches off idle session cleanup and the per-engine session cap respectively.** Both were printed as `0`, which reads as the most aggressive setting rather than as off.
- **One slow passthrough client no longer holds up every other passthrough request.** A body served from the cache was written to the client while the shared cache lock was held, so every request arriving meanwhile waited for that client to finish reading.
- **A passthrough path like `/download.php?id=1`, and a page whose query string ends in `.js` or `.css`, are now fetched instead of refused.** The first was answered `403` because its first path segment contained a dot; the second `404` because the static-asset check looked at the query as well as the path. Any first path segment that is not an allow-listed host now routes to the default mirror, which is where the site's own links were always meant to go.
- **`PASSTHROUGH_TIMEOUT_MS` set to `0` or less now falls back to 60000ms instead of failing passthrough requests that arrive while another is being solved.** The solver already substituted its own default for such a value, so the request waiting behind it gave up before the solve it was waiting on could answer.
- **A session keeps solving through the proxy it was created with, instead of silently falling back to the server's own address after it is rebuilt.** A session's browser is rebuilt whenever its lifetime runs out, the idle cleanup closes it, the session cap evicts it, or the other engine takes the request over. Each rebuild used whatever proxy the current request carried, and the API ignores that field once a session is named, so the proxy was usually nothing at all. The Chrome engine also reports the timezone of the session's own proxy now, rather than the one on the request.
- **A solve on the Camoufox engine returns only the requested site's cookies, instead of every site the session has visited.** A session keeps one browser context alive, and the cookie jar was read whole, so a response could carry another site's clearance and login cookies. Clients add returned cookies by name without checking where they came from, so those then went out to the wrong site. The Chrome engine always returned the page's own.
- **A request now finishes inside its `maxTimeout` even when a browser has to be started for it, instead of overrunning by the launch time.** Starting Chrome or Camoufox takes seconds, and those seconds used to sit outside the budget: an engine got its full share to solve in on top of them, a Camoufox session launch was bounded only by `STEALTH_START_TIMEOUT` (120 seconds by default), and with both engines in play a request could take close to twice what was asked. The post-solve settle wait on the Camoufox engine is bounded by the same budget now, so a page that clears late comes back as a page rather than a timeout.
- **A Camoufox session whose browser fails to start now reports "Error solving the challenge." with the reason, instead of an empty message.** The failure happened before the engine's error handling began, so a launch timeout in particular came back as `Error: ` and nothing else. The Chrome engine always reported it properly.
- **Two requests naming one session no longer share its browser at the same time, which could answer one of them with the other's page.** They take the browser in turn now, on both engines, and a request that waits longer than its own `maxTimeout` for its turn is told so. The Camoufox engine already worked this way.
- **A host that only one engine can clear is no longer sent back to the engine that failed once a session exists on both.** After a fallback the same session id is live in both pools, and the request went to whichever pool was listed first rather than to the engine that actually cleared that host. A page that still looks challenged also stops being recorded as a clearance.
- **`sessions.create` for an id that already exists on the other engine reports it instead of opening a second browser for the same id.** `"engine": "auto"` also honours `DEFAULT_ENGINE` now, rather than always creating a Chrome session.
- **Pinning `BROWSER_TIMEZONE` no longer leaves the language half calling out to the exit IP; pin `LANG` too, or set `BROWSER_GEO`, for a deployment with no outbound access.** Those lookups sit inside the request's own `maxTimeout` and spend up to a minute failing on a host that cannot reach them, which is a minute the solve does not get.
- **A failed exit-IP lookup is retried a minute later instead of pinning the fallback timezone and language for the whole `SESSION_TTL_MINUTES` window.** A failure also no longer replaces an answer another request resolved while it was out, so one unreachable moment costs a minute rather than the rest of the window.
- **Two proxy accounts on one endpoint now resolve their own timezone and language, instead of sharing whichever was looked up first.** Residential providers select the exit country through the username, and the lookup was cached by proxy server alone, so switching account left the browser claiming the previous country until the cache expired.
- **With `RESPONSE_HEADERS=true`, `solution.headers` describes the page you asked for rather than an iframe on it.** A cleared Cloudflare page leaves its challenge iframe's response behind, and whichever document response came last was reported. The browser's network log is also emptied on every request now, so a long-lived session stops accumulating it when the headers are not reported (`returnOnlyCookies`, or a solve that failed).
- **A cookie sent with a `path` but no domain no longer fails the whole request on the Camoufox engine.** Cookies that do not say where they belong now take the requested site's host and apply to all of it, which is what the Chrome engine does with them; they were scoped to the requested URL's directory before, so a cookie sent for `/a/b` was not sent back for `/c`.
- **A `request.post` to a URL containing a `%` or a `#` now posts to that URL, instead of a mangled or truncated one.** The form's target was escaped for the markup but not for the decode the browser does first. A field name carrying a quote can no longer break out of the form either.
- **A Turnstile checkbox that Cloudflare adds after the page first renders is now clicked on the Camoufox engine, instead of being waited out.** Whether there was a checkbox to press was decided once, before the wait began, so a challenge that started as a plain interstitial and then grew one ran to its deadline untouched. The read that follows a filled token also survives the navigation it triggers, rather than failing the request.
- **A page carrying a site's own Turnstile widget, such as a login form, is no longer treated as an unsolved challenge.** It was sent to the other engine to be solved again and the passthrough refused to cache it, though the page was exactly what was asked for.
- **A cookie sent as text instead of an object is refused by name, instead of failing the request after the page had already been fetched.** The list was checked, its items were not, so the error arrived late, named a Python type, and cost an attempt on the other engine first.
- **The Chrome browser's interface language is set from one tag again.** It was taking the `Accept-Language` header's `"de-DE, de"` pair as its `--lang` value, which no ordinary browser sends.
- **Per-host engine memory is now capped at 500 hosts, so a deployment that reaches many different sites cannot grow it for the life of the process.** Past the cap the host asked for longest ago is forgotten, which costs it one routing decision.
- **A `tabs_till_verify` count sent to the Camoufox engine is now reported in the log as not needed, instead of being dropped without a word.** That engine reaches the checkbox by coordinate, so the count has nothing to do; each engine now declares whether it needs one.
- **`solution.turnstile_token` now means the same thing on both engines: the token the page's widget carries.** The Chrome engine reported one only when the request also asked it to press the checkbox with `tabs_till_verify`, so the same page answered by the two engines disagreed about whether there was a token at all.
- **A solve that runs out of time no longer leaves its browser for the next request on that session.** The worker is stopped while its browser command may still be running, so the session's browser is closed and the next request builds a fresh one, on the same proxy. Without that, two requests could drive one browser and one could answer with the other's page.
- **A second engine that fails to start no longer throws away the page the first one returned.** Adding a fallback engine could make the answer worse than having none: the challenge page came back as an error instead.
- **The browser timezone is skipped when a slow lookup would leave the solve no time at all.** Resolving it for a proxy nobody has used yet can take tens of seconds, which used to come out of the same budget as the solve.
- **Form POST requests from Prowlarr work again, instead of failing with "Request parameter 'headers' must be a list".** 1.6.0 started checking the type of the deprecated `headers` field, which Solverr has never read and which clients send as an object; it is accepted in any shape again and still ignored.


## [1.6.0]

### Additions

- **`RESPONSE_HEADERS=true` returns the page's real response headers in `solution.headers` instead of an empty map.** Both engines or neither, so the answer never depends on which one solved the request. Off by default, because the field has been empty since the fork and turning it on changes what the Chrome engine's browser does on every request.
- **Slow sites can be given more patience per attempt with `BROWSER_WAIT_TIMEOUT` (default 1 second).** Applies to the Chrome engine, which waits a fixed moment for the challenge to clear before retrying; the stealth engine already polls until the request's own deadline. Raising it never extends `maxTimeout`.

### Fixes

- **Cookies a page sets from its own JavaScript during `waitInSeconds` are now returned instead of missed.** Both engines read the cookie jar before that wait, so a request could get back the page that set a cookie together with a cookie list that did not have it.
- **A `tabs_till_verify` request no longer loses the Turnstile checkbox after its first failed attempt.** Each retry added another focusable element to the page, which moved the checkbox further along the tab order every time, so only the first attempt could reach it.
- **A `tabs_till_verify` request now finds a Turnstile widget that appears after the page has loaded, instead of answering "Challenge not detected!" with no token.** The widget was looked for once, the instant navigation finished, which is before the site has injected it; it now gets up to 5 seconds to show up. A read that races the page re-rendering no longer fails the whole request either.
- **A Turnstile checkbox that never yields a token no longer holds the request for its entire `maxTimeout`.** Pressing now stops in time to return the page and let the other engine try, rather than retrying until the budget runs out.
- **A request that sends both `cookies` and `tabs_till_verify` now returns a token for the page it actually hands back.** The token was read before the cookie reload, so it described a document that had already been replaced.
- **A malformed `proxy` is now refused instead of quietly sending the request unproxied from the server's own address.** A proxy given as a plain string, or as an object with no `url`, used to read as "no proxy" and the solve went ahead and reported success, so nothing revealed that the traffic never went through it.
- **Proxy credentials are no longer left behind on disk when a browser fails to start.** The temporary extension carrying the proxy username and password was only cleaned up after a successful launch.
- **A browser behind an authenticated proxy now reports the timezone and language of the country it actually exits from.** The startup lookup that resolves them left the proxy credentials out, so with `PROXY_USERNAME` set it was refused and the fallback was cached for every request after it, leaving the browser claiming a country its address did not match.
- **Cookies sent as `{"name": ..., "value": ...}` now work on the Camoufox engine instead of failing the request.** That is the shape this README documents and the one FlareSolverr clients send, and it worked on the Chrome engine, so a request carrying one either wasted an engine attempt before falling back or failed outright when the Camoufox engine was pinned. Cookies without a domain now apply to the page being requested, which is what the Chrome engine already did.
- **A session is no longer closed out from under a request that just picked it up.** Two separate moments allowed it: replacing a session that had outlived its lifetime, where the check for whether anything was using it and the replacement were separate steps, and simply being handed a session, which stayed idle for an instant after being found and so could be closed by the idle cleanup before the request could claim it. Either one failed a solve with an error the caller could do nothing about. Both engines were affected, and the stealth engine did not lock the first check at all.
- **A request parameter of the wrong type is now refused by name instead of misbehaving or failing obscurely.** `"returnOnlyCookies": "false"` was truthy and dropped the response body, a numeric `url` reported a Python type rather than the parameter, and a bad `waitInSeconds` failed only after the challenge had already been solved. A misspelled parameter is now logged as ignored rather than passing silently.

### Other

- Bumped Selenium, requests, certifi, websockets, packaging, prometheus-client, and xvfbwrapper to the versions upstream FlareSolverr now pins.
- The two engines now share the rules they used to implement separately: how a response is assembled, what counts as a challenge, when the page is reloaded, and how much of the budget is kept back to answer with. No change to what a request returns; a change to one engine can no longer miss the other.

## [1.5.0]

### Changes

- **A request's `maxTimeout` is now capped at 180000 ms, raised with `MAX_TIMEOUT_MS`.** Nothing bounded it above, so a single request could hold a browser for as long as the caller asked, and because the session it was using counted as busy the whole time, the reaper could not reclaim that browser either. A larger value is clamped with a warning rather than refused, so callers already asking for more keep working.
- **The passthrough cache now holds at most 256 MB, set with `PASSTHROUGH_CACHE_MAX_BYTES`, and never caches a body larger than a quarter of that.** It expired bodies on age but never limited how many it held at once, so a client working through many pages inside one cache window could pin all of them in memory, and large non-HTML documents counted for far more than pages do. Entries closest to expiry are evicted first. Lower the ceiling far enough and ordinary pages stop being cached at all, which is the quarter rule doing its job rather than caching being broken.
- **Prometheus metrics, when enabled, now report at most 100 distinct domains, and every host past that as `other`.** Prometheus keeps one time series per label value for as long as the process runs and nothing evicted them, so pointing Solverr at many hosts grew the registry and the exported payload without limit. The exporter is off unless `PROMETHEUS_ENABLED=true`.

## [1.4.0]

### Fixes

- **A solved page is no longer handed back while the challenge is still running.** Cloudflare briefly removes the challenge from the page between rounds, and that gap could be mistaken for the challenge being over, which returned the waiting page instead of the site. A solve now confirms the challenge is really gone, and waits for the page it was hiding to load. Solving takes about a second longer as a result.

- **A `request.post` to a URL containing a double quote now reaches that URL.** The quote ended the form's target early, so the request went to a truncated address and was sent as a GET instead of a POST, losing both the rest of the URL and the method.

- **The passthrough now answers before an indexer app gives up on it.** `PASSTHROUGH_TIMEOUT_MS` drops from 120000 to 90000, under the roughly 100 seconds those apps wait. A solve that outlived that was recorded as an indexer failure and put the indexer into backoff, so one slow page disabled it for everything until the backoff cleared. Set the variable if you want the old value.

- **`maxTimeout` now covers the whole request, not each engine in turn.** When a request fell back to the other engine, that engine started a fresh full timeout, so a 60 second request could take 120. Measured against an unreachable host: 44.4 seconds for a 20 second request before, 21.6 after. Clients that set their own timeout, like the *arr apps, were hitting it while Solverr still thought it was inside the budget. With fallback on, each engine gets an even share of what is left, so raise `maxTimeout` if a site needs a long solve on a single engine.

- **A misspelled `engine` is refused instead of being answered by the default engine.** `engine: "stelth"` used to fall through and solve on whichever engine was primary, so a client that meant to pin one never found out it hadn't. The accepted values are `chrome`, `stealth`, and `auto`.

- **`session_ttl_minutes` has to be a positive number of minutes.** A negative value made every session compare as already expired, so the browser was rebuilt on every request and sessions quietly stopped being sessions.

- **A `url` has to start with `http://` or `https://` exactly.** `" https://example-site.tld"` and `"https:/example-site.tld"` were accepted and left to the browser to sort out; both are now refused at the door, like every other scheme.

- **Chrome keeps its popup fix when a proxy with a username and password is set.** The two browser flags involved were passed separately and the second replaced the first, so configuring an authenticated proxy silently switched the other one off.

- **A busy session is no longer closed out from under the request using it.** The cleanup that closes idle browsers, and the one that enforces the session cap, both judged a session only by when it was last handed out. Under load, or with a short `SESSION_TTL_MINUTES`, either could close the browser mid-request and fail it with an error the caller could do nothing about.

- **A session now browses through the proxy the request asked for.** A session named by a request before it existed, or rebuilt after its lifetime ran out, was created without one. Requests kept succeeding, so there was nothing to notice: they simply went out from the server's own address instead of through the proxy.

### Changes

- **Sites that show a checkbox to click are more likely to clear on the Camoufox engine.** The checkbox could only be found when the site embedded the widget itself; on Cloudflare's own full-page challenge it was invisible to the solver, so those requests fell through to the other engine or ran out of time. It is now located a second way that works on both.

### Other

- Updated the stealth browser to invisible-playwright 0.7.2. Measured against the previous version over 18 challenge solves: same success rate, same timings.

## [1.3.0]

### Additions

- **`LANG` now sets the browser language on both engines.** Only Chrome read it before. The value is normalized to a language tag first, so `en_US.UTF-8` reaches the browser as `en-US` instead of verbatim, and a value that isn't a language is ignored with a warning rather than passed through.

- **`BROWSER_TIMEZONE` pins the browser to a timezone.** Set it to an IANA zone like `Europe/Berlin` and both engines use it with no lookup, which is also how an offline deployment avoids the egress check. Left unset, the zone is derived from the exit IP as before.

- **`BROWSER_GEO` sets the browser's language and timezone together.** One tag like `de-DE` puts both engines in German and in `Europe/Berlin`, with no lookup at all, which is the shortest way to match a proxy that always exits the same country. The chosen timezone is written to the log, and `LANG` and `BROWSER_TIMEZONE` each still win for their own half.

### Fixes

- **A solve no longer fails because the browser's timezone could not be worked out.** Behind a proxy, an unreachable address-lookup service used to abort the whole request; it now falls back to the container's `TZ` with a warning in the log.
- **Both engines report the same timezone and the same language.** Camoufox followed the exit IP while Chrome reported the container's timezone and its own build's language, so the same request could place the browser in two different countries depending on which engine answered it, and a fallback could change it mid-session. Both now come from one lookup. Chrome also reports the two-entry `navigator.languages` a desktop browser sends, instead of a single entry.
- **A URL that returns JSON now comes back as JSON, whichever engine solved it.** The stealth engine used to return the browser's built-in JSON viewer page instead of the payload, so the same request gave usable JSON through Chrome and markup through Camoufox.
- **A solved response always reports the User-Agent that fetched it.** When the browser's user agent could not be read at startup, every response from that browser came back with an empty `userAgent`, which breaks reusing its cookies.

### Other

- The image ships the geolocation database used to work out the browser's timezone, instead of downloading it on the first solve. That adds about 120 MB to the image and removes a download from a fresh container's first request. The copy refreshes with each release.

## [1.2.2]

### Fixes

- **Interactive Turnstile checkboxes are clicked again on the stealth engine, and one that stays unsolved is no longer reported as solved.** The click had stopped working, and the engine answered "Challenge solved!" with an empty `turnstile_token` instead of failing, so a request never fell back to the other engine. A page gated by a widget now either comes back with its token or fails over to Chrome.

### Other

- The stealth browser now installs from a published release on PyPI (`invisible-playwright` 0.6.1) instead of a git checkout, so a rebuild resolves to a fixed version. The image no longer ships `git`.

## [1.2.1]

### Fixes

- **Solverr no longer opens `file://` or `data:` URLs, which could be used to read files from inside the container.** Anything able to reach the API could ask the browser for a local file and get the contents back in `solution.response`. Only `http://` and `https://` are accepted now.

### Other

- The image reports container health, so a wedged instance shows as unhealthy instead of up. The check only proves the API is answering, not that solving works.

## [1.2.0]

### Additions

- **A URL that serves a PDF now comes back as the actual file.** The stealth engine returns the PDF Base64-encoded with `solution.contentType: application/pdf` instead of the browser viewer's HTML, and the passthrough serves it under its real content type.

### Fixes

- **Cookies look the same whichever engine solved the request.** The stealth engine used to report an expiry the Chrome engine never did, so a client that stored them saw two different shapes for the same site. If you persist cookies, read `expiry` (absent for session cookies), the field FlareSolverr has always returned.
- **Interactive Turnstile checkboxes are now clicked reliably on the stealth engine.** Non-interactive interstitials already solved; this is the click-to-verify kind, which previously ran out the clock.
- **Destroying a session now closes every browser it opened**, instead of leaving one running until the idle reaper caught it.
- **A request that names a session stays on that session's browser.** It used to open a second one whenever another engine had last cleared that host, so the warmed-up cookies went unused.
- **A busy browser is no longer closed out from under an in-flight request** when the idle reaper or the session cap kicks in.
- **A challenge that resists solving now hands over to the other engine** rather than failing the whole request with a timeout.
- **A browser that fails to launch no longer leaks**, and the request explains what happened instead of returning an empty error.
- **A challenge that clears at just the wrong moment no longer fails the request.** Checking the page while it was navigating to the real content errored out, right at the point the solve had actually worked.

### Other

- The stealth engine's browser build is pinned to an exact commit, so rebuilding an image can't silently pick up a broken one.

## [1.1.1]

### Fixes

- **Following a site's own links through the passthrough now works.** A root-relative link (a details page, the next page) is routed to the default mirror instead of being refused, so downloads and pagination succeed.

### Other

- Passthrough no longer logs a traceback when a client disconnects mid-response.

## [1.1.0]

### Additions

- **A built-in passthrough proxy lets clients that would re-fetch the URL use the solved page directly.** Enable `PASSTHROUGH_ENABLED` with a host allow-list and point the client at the passthrough port; off by default.

### Fixes

- **Solved pages no longer trigger a redundant second solve.** Cloudflare's post-clearance beacon was mistaken for an unsolved challenge, so many requests fell back to the other engine and solved twice; sites that carry the beacon now solve about twice as fast.

## [1.0.0]

### Additions

- **A second solving engine clears the newer Cloudflare challenges Chrome can't.** Camoufox (an anti-detect Firefox) plus playwright-captcha handles Turnstile and Managed Challenges that headless Chromium gives up on.
- **Requests fall back to the other engine automatically when one is blocked or returns an unsolved page.** Solverr also remembers which engine cleared each host and tries it first next time.
- **Pick the engine per request with a new `engine` field** (`chrome`, `stealth`, or `auto`).
- **Optional paid CAPTCHA fallback for hard challenges.** Set `CAPTCHA_SOLVER` + `CAPTCHA_API_KEY` (2captcha/CapSolver) and Solverr escalates to it only when free solving fails; dormant otherwise.

### Changes

- **Idle browser sessions are now cleaned up on their own.** A background reaper closes sessions left idle past a timeout and caps how many run at once, so abandoned browsers no longer pile up.

### Other

- Dual-browser Docker image (Chromium + Camoufox) with a ghcr publishing workflow for amd64/arm64.
- Rewrote the README and repo workflows/issue templates for the fork; switched to Solverr's own SemVer.
- Fixed logging being suppressed after the stealth libraries loaded (no output reached `docker logs`).
- Relicensed under GPL-3.0 (Byparr's copyleft license, the stricter of the two upstreams); FlareSolverr's MIT notice preserved in `NOTICE`.
- Base image updated to Python 3.14.
