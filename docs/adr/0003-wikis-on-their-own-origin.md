# 0003 · Wikis are built by the office and served on their own origin

Date: 2026-11-07 · Status: accepted

## Context

software-factory 0.8+ turns a repository's roadmap, specs, tickets, decisions and job records
into a vault of linked notes; the owner wants to open it from the repository's room in the
office. The first plan had a GitHub Action build the site with Quartz and upload it, but the
office runs on the owner's machine (127.0.0.1), out of reach of GitHub's runners. The office page
keeps the office token in `localStorage`, and Quartz pages need inline scripts and styles.

## Decision

- The factory sends the vault (markdown only, tar.gz) to `POST /wiki` with the office token,
  through the same link as events. The office builds the site with Quartz (pinned in its image)
  and keeps the last good build. One builder, one Quartz configuration, nothing to install per
  repository; a CI job can send the same upload once the office is on a public host.
- The sites are served by a second server on another port (`8766`), a different origin from the
  office page, under a CSP that allows inline scripts and styles and `'unsafe-eval'` (Quartz's
  graph view uses Pixi.js, which compiles shaders with `new Function`), with every source still
  limited to that origin. Their pages cannot read the office token even if a note smuggled markup
  past the factory's escaping.
- Signing in to the wiki origin is a ticket from the office (HMAC keyed by the office token, 60 s,
  bound to the page) traded for an HttpOnly session cookie (12 h). It works the same with two
  hostnames behind a TLS proxy. Rotating the token signs everyone out.

## Consequences

- Two ports to publish (and, on a server, two hostnames or paths behind the proxy).
- The office image carries Node and Quartz; an office without them still stores vaults and says
  so on the whiteboard.
- Anyone holding the office token can read every wiki, as with events (ADR 0002).
