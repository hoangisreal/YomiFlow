# ADR-0016: Send books to a reader over OPDS on the home network

**Status:** accepted (amended 2026-12-31)

## Context
KOReader, Moon+ Reader and FBReader can browse an OPDS catalog, which saves copying files by cable. The phone must
then reach the computer, while the API holds the user's keys and stays on loopback (ADR-0011). Opening anything to
the LAN is a security decision.

## Decision
- **A second, separate listener** (`web/opds.py`) with GET routes only: feeds, books, covers and a script-free browser list at `/books` using the same download links. It has no `/api/v1`,
  no token and no database, and cannot change anything.
- **Only `out/`.** Books are named by an opaque id from the feed and looked up in a listing, so no path from a client
  reaches the disk. Hidden files and symlinks that leave `out/` are skipped.
- **Basic auth on every route**: user `yomiflow` and a random PIN of 8 characters, new at each start. Five wrong tries
  in 5 minutes lock that address out for 5 minutes; forwarded-for headers are ignored.
- **Off by default and never remembered.** It is started by hand (Settings, `/api/v1/sharing/opds`, `yomiflow share`)
  and ends with its process, so a switch flipped at home does not leave the library open at a café.
- It binds `0.0.0.0` on `[run] opds_port` (8789). Binding one address would break when the laptop changes network.

## Threat model
- **Someone on the same Wi-Fi** meets a 401. 31^8 PINs at 5 tries per 5 minutes are out of reach. With the PIN they
  can download exported books and nothing else.
- **A computer with a public address** is reachable from the internet while sharing is on. The PIN and lockout still
  hold, and the card says to use it at home only.
- **Sniffing:** plain HTTP, so the PIN and books can be read on the network. Reader apps would refuse a self-signed
  certificate. Accepted; the app says so, and the PIN ends with the session.
- **DNS rebinding:** being on the network grants nothing here, there is no CORS and nothing to change, so a Host list
  would only break readers.

## Not adopted
A QR code and mDNS (new dependencies); IPv6, OPDS 2.0, search and page streaming (not needed to download a book).
