# Architecture

```text
src/factory_office/
  store.py    SQLite: schema, validation of schema-1 events, idempotent ingest, projection, tokens
  wiki.py     wikis on disk: safe unpacking of vaults, the build worker (Quartz), wiki sign-in
  server.py   ThreadingHTTPServer: /health, /events, /state, /stream, /wiki (office origin) and
              WikiServer for the built sites (wiki origin)
  cli.py      serve (both servers), token, state, tail
  web/
    index.html  the page shell (no inline script or style: CSP 'self')
    model.js    pure functions over /state and /stream data: zones, who is working, counts, SSE parsing
    client.js   HTTP only: token, GET /state, the /stream loop with reconnects, GET /events
    office.js   Canvas renderer and panels; reads the office only through model.js
```

Allowed imports: `cli → server → store, wiki`, `cli → store, wiki`. `store` and `wiki` import only
the standard library (and never each other).
In the browser: `office.js → client.js, model.js`; `model.js` imports nothing. Replacing the
Canvas renderer (Phaser + Tiled) means replacing `office.js` only.

## Deployment

`Dockerfile` + `compose.yaml`: Python slim image, non-root user, read-only root filesystem, no
capabilities, the database in the `office-data` volume, port published on 127.0.0.1 only and a
healthcheck on `/health`.

## Where a job sits

`model.placeFor(job)` maps the stage, and the claim from its latest `job.json`, to a zone and to
"someone is working". Tickets: intake → reception, needs-info → waiting, build → workshop,
gate → QA, review → review, merging → elevator, ready → outbox, needs-human → human, done →
archive, rejected → bin. Specs: building → listed in the room header, final-review → review (or
QA while its final gate runs), final-build → workshop.

## Wikis

`<wiki dir>/<owner>/<name>/` holds `content/` (the last vault received), `site/` (the last good
build) and `status.json`. An upload is unpacked into `content.new/` (regular `.md` files only,
no `..`, absolute paths or links, 64 MiB and 5000 files at most) and swapped in; a worker thread
builds one repository at a time from a copy of `content/` and swaps `site/` in whole, so a failed
build leaves the previous site online. Like the database, it is a projection: the factory sends
the whole vault again on its next transition (or `factory-job office wiki`).

The sites are served by a second server on another port: another origin, so their inline scripts
(Quartz) run under a looser CSP without reaching the office page's storage. Sign-in is stateless,
HMAC-SHA256 keyed by the office token: a ticket (60 s, bound to the page) from `POST /wiki/ticket`
becomes an HttpOnly `SameSite=Lax` session cookie (12 h) on the wiki origin. Rotating the token
signs everyone out. See ADR 0003.

`quartz/` holds what the image adds to a pinned Quartz checkout: `quartz.config.ts` (title and
base URL from `QUARTZ_TITLE` and `QUARTZ_BASE_URL`, set per build by `wiki.quartz_builder`),
`quartz.layout.ts` and `patch.sh` (mermaid from `/_assets/mermaid/`, no cdnjs preconnect).

## Data

| Table | Holds | Written by |
| --- | --- | --- |
| `events` | every event once (`id` unique), with `seq` in arrival order and the raw JSON | ingest |
| `jobs` | per `repo` + `job_id`: latest stage, `ts`, machine and last known `job.json` | ingest (projection) |
| `repos` | per `repo` + `machine`: last time seen | ingest (projection) |
| `office` | the office token (one row, key `token`) | first start, `token --rotate` |

Projection rule: an event updates its job only if its `ts` is not older than the stored one
(ties go to the last received). An event without a snapshot moves the stage and keeps the
previous snapshot. One invalid event rejects the whole batch, so a 2xx means everything is stored.

## Live updates

`GET /stream` polls the `events` table once a second per open page and sends each new event
together with its job's projected state, so the page never re-reads `/state` except to recover
from a disconnect (it resumes from the last `seq` it saw).

## Next

- Phaser + Tiled renderer with the user's own tilesets, replacing `office.js`.
