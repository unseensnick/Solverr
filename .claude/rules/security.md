---
paths:
  - "src/**"
---

# Security

- Solverr has no auth: exposing it publicly makes it an open proxy. That's the deployer's job (reverse proxy + auth); `docs/installation.md` ("Keep it private") covers it. Don't add an auth layer unasked.
- Never log secrets: `PROXY_PASSWORD`, `CAPTCHA_API_KEY`, and returned cookies (`cf_clearance`, `__ddg2_`). `LOG_HTML=true` is debug-only and dumps page HTML; keep it off by default.
- User-controlled values that reach a browser (POST body, cookies, URL) must stay escaped. The POST form builder (`postform.build_post_html`) HTML-escapes the action, the field names and the field values; the form is on the target's origin, so markup let through would run there.
- Never concatenate request input into a shell command. Browser navigation uses the driver/page API, not the shell.
- Treat the `/v1` request as an untrusted boundary: keep the existing validations in the controller before handing a URL to an engine.
- **Only `http(s)` URLs may reach a browser** (`_validate_url` in `flaresolverr_service.py`, called by both request commands). Do not loosen it: before v1.2.1 a `file://` URL was fetched and its contents returned in `solution.response`, which made any reachable port a local-file reader.
