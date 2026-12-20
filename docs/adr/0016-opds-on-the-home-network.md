# ADR-0016: Send books to a reader over OPDS on the home network

**Status:** proposed (2026-12-18)

## Context
Readers use KOReader, Moon+ Reader or FBReader on a phone or e-reader. After an export they copied the EPUB by
cable or through a cloud drive. All three apps can browse an OPDS catalog: the user adds one address and downloads
books from inside the app. That needs something on the computer that the phone can reach, while ADR-0011 keeps
the API on loopback with a bearer token on purpose: the API spends the user's keys, reads the secret store and
writes the library. Opening anything to the LAN is therefore a security decision, not a convenience flag.

## Decision
- **A second, separate listener** (`web/opds.py`), never the API widened. It is a tiny Starlette app with six GET
  routes: `/` (redirect), `/opds` (navigation feed: "all books" plus one entry per series), `/opds/all` and
  `/opds/series/{id}` (acquisition feeds), `/opds/book/{id}.epub` and `/opds/cover/{id}`. `/api/v1` is never
  mounted on it, the API token means nothing there, it has no OpenAPI/docs routes, and it accepts no method but
  GET/HEAD: it cannot change anything.
- **Only `out/`.** The catalog lists the `.epub` files under the library's export folder, the same folder
  `/api/v1` already serves downloads from. Hidden files (the exporter's temp files) and anything whose real path
  leaves `out/` (symlinks) are skipped. A client names a book only by an opaque id the feed handed out
  (16 hex digits of a hash of its relative path), looked up in the latest listing (reused only while that file
  is still a regular file at the same real path with the same size and mtime, rescanned otherwise): no
  client-supplied path ever reaches the file system, so there is nothing to traverse. Series and volume come from
  the export file name (`<series> - T02 (vi).epub`); title, author and cover from the EPUB itself, read with the
  bounded zip reads of `epub/`, once per file version (a memo pruned to the files present, so a large library
  stays fast). Feeds list `out/` again on every request. No database access.
- **Feeds:** OPDS 1.2 Atom built with lxml (`application/atom+xml;profile=opds-catalog;kind=navigation|acquisition`),
  links as absolute paths so they work whatever host name the reader used; files as `application/epub+zip` with
  `Content-Disposition` carrying an ASCII fallback and the UTF-8 name (RFC 5987/6266).
- **Basic auth on every route**, user `yomiflow`, PIN of 8 characters from `secrets` over a 31-symbol alphabet
  without look-alikes (lower case, no `0 o 1 l i`), minted on every start; compared in constant time (case
  ignored, for on-screen keyboards). A request without credentials gets the 401 challenge and does not count;
  5 wrong attempts from one address within 5 minutes lock that address out for 5 minutes (429 + `Retry-After`).
  Uvicorn runs with `proxy_headers=False` so a forwarded-for header cannot move the lockout to another address.
  Every answer carries `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, a `default-src 'none';
  sandbox` CSP and no CORS headers.
- **Lifecycle:** off by default. The desktop Settings card ("Gửi sách sang máy đọc (OPDS)") and
  `GET/POST/DELETE /api/v1/sharing/opds` (loopback + token, like every other route) start and stop it in a
  background thread of the sidecar or `serve` process; `POST` on a running share returns it unchanged (same PIN).
  It binds `0.0.0.0` (IPv4) on `[run] opds_port` (default 8789; a taken port is the coded 409 `opds_port_busy`).
  The response lists `http://<LAN IPv4>:<port>/opds` for every non-loopback, non-link-local address found with
  the stdlib (a UDP `connect` towards TEST-NET-1, which sends no packet, plus a hostname lookup).
  `yomiflow share [--port N]` does the same in the foreground until Ctrl+C.
- **Not remembered.** Sharing ends when the app (or `serve`, or `share`) exits and is never started on the next
  launch: a switch flipped once at home must not leave the library open at the next café; a new PIN each time
  also means a PIN seen once does not keep working.

## Threat model
- **Someone else on the same Wi-Fi** (flatmate, guest, a compromised smart device) can reach the port. Without the
  PIN they get 401s; guessing 31^8 ≈ 8.5·10^11 PINs at 5 tries per 5 minutes per address is out of reach even
  from a whole /24. With the PIN they can download the exported books and nothing else: no API, no writes, no
  source books, database, logs or secrets, which live outside `out/`.
- **Every interface, not only the Wi-Fi:** the listener binds `0.0.0.0`, so a computer with a public IPv4 address
  and no router or firewall in front (some campus and hotel networks) is reachable from the internet while sharing
  is on. The PIN and the per-address lockout still hold, and sharing is off unless turned on by hand; the card
  says not to turn it on outside the home. Binding only the routed address was not adopted: it changes when the
  laptop moves between networks while sharing is on.
- **Sniffing:** plain HTTP, so Basic credentials and books cross the Wi-Fi unencrypted; someone who can read the
  traffic (open Wi-Fi, a shared WPA2 password and a captured handshake) can read the PIN. TLS would need a
  certificate the reader apps would refuse anyway (self-signed). Accepted for a home network; the card and CLI say
  the connection is not encrypted and is for the home network only, and the PIN dies with the session.
- **DNS rebinding / malicious web pages:** the danger ADR-0011 guards against is a page in the user's own browser
  driving an API that trusts the network position. Here the network position grants nothing: the browser has no
  Basic credentials for this realm (the user types the PIN into the reader app, never into a browser), so a
  rebound page meets the same 401 as any LAN host and the same per-address lockout; it cannot use the API token
  either, because the API is not on this port. A cross-origin read is impossible anyway (no CORS) and nothing
  here changes state, so there is no CSRF to guard. A Host allow-list would add nothing and would break readers
  that use a different name for the computer.
- **Path traversal:** ids are looked up, never resolved; symlinks out of `out/` are skipped; tests try `..`,
  encoded slashes and well-formed unknown ids.
- **Firewall prompts:** Windows asks whether to let the app listen on the network the first time; the card says
  to allow private networks only.

## Not adopted
- A QR code of the address: it needs a new dependency (no QR encoder in the stdlib or current deps).
- mDNS/Bonjour discovery: also a dependency, and readers still need the address typed once.
- IPv6 listening, OPDS 2.0 (JSON), OpenSearch and page streaming (OPDS-PSE): not needed by the three target
  readers for downloading EPUBs.
- Remembering the switch across launches (see Lifecycle).

## Consequences
ADR-0011 is unchanged: the API stays loopback-only and token-guarded; the new listener is a separate socket with a
separate, read-only app. `opds_port` is a new `[run]` key.
