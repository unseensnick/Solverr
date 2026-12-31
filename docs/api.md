# API

_Doc map: [README.md](README.md)._

Solverr answers the FlareSolverr `/v1` API. If your app already supports FlareSolverr, you only need to give it Solverr's address and can skip this page. It is for people writing their own client, or checking what a request can ask for.

Every command is a `POST` to `http://localhost:8191/v1` with a JSON body and the header `Content-Type: application/json`. The `cmd` field says which command it is. The body can be at most 100 KB.

## A first request

```bash
curl -sX POST 'http://localhost:8191/v1' \
  -H 'Content-Type: application/json' \
  --data '{ "cmd": "request.get", "url": "https://www.google.com/", "maxTimeout": 60000 }'
```

The same request from Python:

```python
import requests
r = requests.post("http://localhost:8191/v1", json={
    "cmd": "request.get", "url": "https://www.google.com/", "maxTimeout": 60000,
})
print(r.text)
```

And from PowerShell:

```powershell
$body = @{ cmd = "request.get"; url = "https://www.google.com/"; maxTimeout = 60000 } | ConvertTo-Json
irm -UseBasicParsing 'http://localhost:8191/v1' -Headers @{"Content-Type"="application/json"} -Method Post -Body $body
```

## `request.get`

Opens a URL, clears any challenge, and returns the page.

| Parameter | Notes |
| --------- | ----- |
| `url` | Required. Only `http://` and `https://` URLs are accepted. |
| `engine` | Optional. `chrome`, `stealth`, or `auto` (the default). See [Fallback](how-it-works.md#fallback-trying-the-other-engine). |
| `session` | Optional. Reuse a session's browser. Without it, Solverr starts a browser for this request and closes it afterwards. |
| `session_ttl_minutes` | Optional. Rebuild the session's browser if it is older than this many minutes and no other request is using it. `0` means no limit. |
| `maxTimeout` | Optional, default 60000. The most time the whole request may take, in milliseconds, starting a browser included. Closing the browser afterwards can add a few seconds. A fallback to the other engine shares it instead of getting a fresh one. Capped at `MAX_TIMEOUT_MS` (180000 by default), and so is the default when this field is not sent. |
| `cookies` | Optional. Cookies to set before the page loads, for example `"cookies": [{"name": "a", "value": "1"}]`. Both must be strings, an optional `sameSite` is `Strict`, `Lax` or `None`, and an optional `expiry` (or `expires`) is a time in seconds since 1970. |
| `returnOnlyCookies` | Optional, default false. Return only the cookies, without the page body or headers. |
| `returnScreenshot` | Optional, default false. Return a Base64 PNG of the final page in the `screenshot` field. Chrome does not wait for every image, so set `waitInSeconds` when the page's images are slow. In the Docker image, Chrome has no fonts for Chinese, Japanese, Korean, Thai, Hindi and most emoji and draws empty boxes, so use `stealth` for those pages. |
| `proxy` | Optional. A proxy for this request, for example `"proxy": {"url": "http://127.0.0.1:8888"}`. The URL is a scheme (`http://`, `https://`, `socks4://` or `socks5://`; `socks4a://` and `socks5h://` mean the same as the last two), a host and a port. On Chrome a `socks4://` proxy has to support SOCKS4a. With a password: `{"url": "...", "username": "user", "password": "pass"}`. Chrome cannot log in to a SOCKS5 proxy, so send `"engine": "stealth"` for one that needs a password. Ignored when `session` names a session that already exists, because a session keeps the proxy it was created with; `sessions.create` with another proxy for an open session fails. A request that creates the session gives it this proxy. |
| `waitInSeconds` | Optional. Extra seconds to wait after the challenge clears, before returning, so content that loads late has time to appear. The response describes the page as it is after the wait. The wait counts against `maxTimeout`, so leave room for the solve. Not used with `returnOnlyCookies`. |
| `disableMedia` | Optional, defaults to the `DISABLE_MEDIA` setting (false unless you set it). Block images, CSS and fonts, which makes loading faster. Both engines block the same three, and only for this request. Chrome goes by the file extension in the address, so it still loads an image or font whose address has none. A session does not keep blocking them afterwards. |
| `tabs_till_verify` | Optional, Chrome engine and `request.get` only. How many `Tab` presses reach a Turnstile checkbox on the page. See [Turnstile checkboxes](#turnstile-checkboxes). |

### What comes back

An example response, shortened:

```json
{
  "status": "ok",
  "message": "Challenge solved!",
  "solution": {
    "url": "https://www.google.com/",
    "status": 200,
    "headers": {},
    "response": "<!DOCTYPE html>...",
    "cookies": [ { "name": "cf_clearance", "value": "...", "domain": ".google.com", "path": "/" } ],
    "userAgent": "Mozilla/5.0 ...",
    "turnstile_token": null
  },
  "startTimestamp": 1594872947467,
  "endTimestamp": 1594872949617,
  "version": "1.11.0"
}
```

- **`solution.response`** is the page's HTML, or a [feed or file](#feeds-and-files) when that is what the site answered with.
- **`solution.cookies`** are the browser's cookies for the page.
- **`solution.userAgent`** is the browser's user agent. If you reuse the cookies in your own requests, send this user agent with them. Cloudflare challenges again when the user agent and `cf_clearance` do not match.
- **`solution.headers`** is empty unless `RESPONSE_HEADERS=true`, which fills it on both engines or neither. Empty is what FlareSolverr returns, so it is the default.
- **`solution.turnstile_token`** is the token the page's own Turnstile widget holds when the page is read. Both engines wait up to a few seconds for a widget that fills its token by itself. A widget that needs its checkbox pressed is pressed by the Camoufox engine on its own, and by the Chrome engine only when the request sends `tabs_till_verify`. Without it, such a widget costs Chrome up to 5 seconds of waiting before the page comes back without a token. The Camoufox engine keeps trying until its share of `maxTimeout` is nearly used up, and then returns the page without one.
- **`solution.contentType`** appears only when `solution.response` is a file in Base64. See [Feeds and files](#feeds-and-files).

### Turnstile checkboxes

`tabs_till_verify` is the number of `Tab` presses from the top of the page to the checkbox. It depends on how many things on the page can take keyboard focus before the widget: a widget with nothing focusable ahead of it is `1`. The token the press produces comes back in `solution.turnstile_token`.

To find the right number, send the same request with `1`, then `2`, `3` and so on. The value that comes back with a filled `solution.turnstile_token` is the one. Use a small `maxTimeout` while you search, because a wrong count spends the whole time limit pressing before it gives up.

Solverr waits up to 5 seconds for a widget that appears after the page loads, so a page with no widget at all costs that long before the request carries on without a token. It stops pressing in time to still return the page if the checkbox never gives a token.

The stealth engine finds Turnstile checkboxes by itself and does not need this. It says so in the log when a request sends a count it will not use.

### Feeds and files

- **An RSS or Atom feed, or any other XML document,** comes back as its own text in `solution.response`, on both engines and without a `contentType`.
- **A file the browser downloads instead of showing,** such as a `.zip` or a `.gz`, comes back Base64-encoded, with its type in `solution.contentType`. Only the stealth engine can do this. A request that names no engine moves on to it by itself, and `"engine": "stealth"` saves the Chrome attempt. A file sent as `text/html`, or without a type, is reported as `application/octet-stream`.
- A file over 32 MiB, or one that breaks off partway, fails the request.
- JSON and plain text come back inside the small HTML page the browser shows them in, as FlareSolverr returns them. So does an image.

### PDFs

When a URL serves a PDF, the stealth engine returns the file itself, Base64-encoded in `solution.response`, with `solution.contentType` set to `application/pdf`. The Chrome engine returns the browser's PDF viewer page instead, so send `"engine": "stealth"` when you expect a PDF.

Check `contentType` before treating the response as a file. It is missing for ordinary HTML, and also when Solverr could not get the file's bytes, or the file is over 32 MiB, and returned the viewer page. When the file answered a `request.post` and its bytes are gone, the request fails, because asking for it again would be a different request.

## `request.post`

Like `request.get`, and it also sends a form.

| Parameter | Notes |
| --------- | ----- |
| `postData` | Required. The form as an `application/x-www-form-urlencoded` string, for example `a=b&c=d`. A `+` means a space, so write a real plus sign as `%2B`. |

The form is submitted from a page on the site's own origin, so the site sees its own `Origin` and gets the cookies your session holds for it. `cookies` are set before the form is sent.

The form is sent to the site once. If something goes wrong after the site may have received it, Solverr returns an error saying so and does not try the other engine, because that could place an order twice. Check with the site before you send the request again.

## `sessions.create`

Starts a browser that keeps its cookies until you remove it with `sessions.destroy`, or until the [automatic cleanup](how-it-works.md#automatic-cleanup) closes it. Reusing it avoids solving the same challenge again and starting a new browser.

| Parameter | Notes |
| --------- | ----- |
| `session` | Optional. The id to give the session. A random UUID is used if you leave it out. |
| `engine` | Optional. `chrome` or `stealth` ties the session to that engine. Left out, or `auto`, it uses `DEFAULT_ENGINE`, which means Chrome unless you changed it. An id that is already open on either engine is reported back instead of being opened twice. |
| `proxy` | Optional. Same shape as in `request.get`. Every request on this session goes out through it. If the session is already open with another proxy, or with none, the command fails: call `sessions.destroy` first. Without a `proxy`, an open session keeps its own. |

## `sessions.list`

Returns the ids of all open sessions on both engines.

```json
{ "status": "ok", "sessions": ["session_id_1", "session_id_2"] }
```

## `sessions.destroy`

Closes a session's browser and frees its memory. A request still using the session finishes first, and the browser closes after it.

| Parameter | Notes |
| --------- | ----- |
| `session` | The id of the session to close. |

## Fields FlareSolverr removed

`headers`, `userAgent`, `returnRawHtml` and `download` were removed from the API in FlareSolverr v2. Solverr accepts a request that still sends them, ignores them, and logs a warning.
