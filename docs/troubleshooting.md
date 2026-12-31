# Troubleshooting

_Doc map: [README.md](README.md)._

Start with the log: `docker logs solverr`. For more detail, set `LOG_LEVEL=debug` and try again. Attach a `debug` log if you report a bug.

## A site fails on both engines

The site is most likely refusing your IP address, not Solverr. An address from a data centre or a VPS fails far more challenges than one from a home connection, and no solver fixes that.

Open the site in a normal browser from the same network to confirm. The fix is a residential proxy: set `PROXY_URL` (and its username and password), or send a `proxy` with the request. See [Why your IP address matters most](how-it-works.md#why-your-ip-address-matters-most).

The same applies to "Cloudflare has blocked this request" or "IP banned" messages.

## Chrome alone times out on gated sites while stealth clears them

The log repeats `Try to find the Cloudflare verify checkbox...` until the request times out, and the same request works with `engine: "stealth"`.

Cloudflare appears to judge the browser's graphics and fonts, and a container has no GPU. The Docker image therefore includes Mesa's software graphics driver and only a small set of fonts. If you run from source, install the driver too (`mesa-vulkan-drivers` on Debian); Solverr uses it when it is there, and Chrome picks its own renderer when it is not. Extra fonts, such as Liberation, may also make Chrome fail.

If Chrome still times out, set `DEFAULT_ENGINE=stealth` so requests start with the engine that works.

## Chrome screenshots show empty boxes instead of text

The Docker image has no fonts for Chinese, Japanese, Korean, Thai, Hindi or most emoji on the Chrome engine. Only the picture is affected: `solution.response` still holds the text. Send `engine: "stealth"` for that request, because that browser brings its own fonts.

## A protected site returns no results, and the log says `Challenge not detected!`

`Challenge not detected!` on its own is normal: it means the page had no challenge on it, which is what an unprotected site returns. It points to a problem only when the site is one you know is behind Cloudflare and your app gets no results. Then an engine loaded the page but did not recognise a newer managed or Turnstile challenge on it, and returned it as if there were none. Fallback exists to catch this and try the other engine, so check that `ENGINE_FALLBACK` is on (it is by default) and that the stealth engine is loaded (`STEALTH_ENGINE`, also on by default). If it still fails, the site is probably refusing your IP address: see [A site fails on both engines](#a-site-fails-on-both-engines).

## An indexer app still fails even though Solverr solved the page

Many apps fetch the page again themselves with the cookie Solverr gave them, and Cloudflare challenges that second fetch. Use the [passthrough proxy](passthrough.md), which hands the app the solved page so it never fetches again.

## Prowlarr marks the indexer as failing after a slow search

Prowlarr waits roughly 100 seconds for an indexer. A search slower than that is recorded as a failure, and Prowlarr then stops using the indexer for a while: searches return HTTP 400 with "All indexers are unavailable due to failures" until that wears off.

Through the passthrough, each request gets `PASSTHROUGH_TIMEOUT_MS` (90 seconds by default), which stays under Prowlarr's limit. Do not raise it above about 100000. If searches are regularly that slow, check the log for which engine solved them and how long each took: a site that challenges hard from your IP address is one cause.

## An indexer fails with "No title provided" on every result

The indexer's definition file lost characters it needs. A few definitions contain invisible characters, and copying and pasting the file's text (through a chat or some editors) strips them. Download the raw definition file again instead. See [Add an indexer to Prowlarr or Jackett](passthrough.md#add-an-indexer-to-prowlarr-or-jackett).

## The log says every IP lookup service failed

The warning starts like this: `could not resolve a timezone for the direct connection (could not discover the egress IP directly (no proxy set): ...`, followed by one line for each service it tried and why that one failed.

When every line says `dns_failure` after almost no time, the container cannot resolve any hostname at that moment. Changing lookup services will not help; check the container's DNS, for example when its network runs through a VPN container.

Solverr carries on with the container's `TZ` and `en-US` in the meantime, so solving still works. See [When the lookup fails](language-and-timezone.md#when-the-lookup-fails).

## Out-of-memory errors, or the browser fails to start

Common on low-memory machines and in Proxmox LXC containers.

- Give the container more shared memory: `shm_size: 512mb` in `docker-compose.yml`, or `--shm-size=512m` with `docker run`.
- Lower `SESSION_MAX`, and keep `SESSION_TTL_MINUTES` modest, so idle browsers close sooner.
- Avoid sending many requests at once.

On a Debian host, also check `libseccomp2`: see [Debian hosts](installation.md#debian-hosts).

## The container writes a lot to disk

Every browser gets a fresh profile in `/tmp`, which is on the disk. Measured per browser: a Chrome session holds about 10 MB, a Camoufox session about 130 MB, and each request solved without a session writes up to about 60 MB that is deleted when it finishes.

To keep all of it in memory instead, put `/tmp` on a tmpfs in `docker-compose.yml`:

```yaml
    tmpfs:
      - /tmp:size=1g,mode=1777
```

Size it for the sessions you keep open, since a full `/tmp` makes browsers fail to start: about 130 MB for each Camoufox session and 10 MB for each Chrome session, plus 60 MB for each request solved at the same moment. `1g` fits about six Camoufox sessions. With `SESSION_MAX` at its default of 20, allow about 3 GB, or lower `SESSION_MAX`. The tmpfs uses the machine's memory only as it fills.

## Camoufox or Firefox errors on ARM or a NAS

Support for the stealth engine on ARM and NAS devices is best-effort. If it will not start, set `STEALTH_ENGINE=false` to run with Chrome only.

## The container says `healthy` but requests fail

The health check only proves the API answers; it does not try a solve. Docker also does not restart a container that is stuck but still running. Check the log, and restart the container by hand if needed. See [Is it healthy?](installation.md#is-it-healthy).
