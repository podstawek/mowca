# kiwix-serve on gpubox — the house's own copy of Wikipedia

Optional: without it, Mowca reads Wikipedia online. The example host is gpubox
(192.168.1.10); substitute your own host, address and folder.

A nightly download job (in the example, reported over MQTT as the `wikipedia` job)
keeps Kiwix ZIM files of English and Polish Wikipedia in `~/archivedisk/wikipedia`
(get them from download.kiwix.org): `wikipedia_en_all_maxi_YYYY-MM.zim` (~127 GB) and `wikipedia_pl_all_maxi_YYYY-MM.zim`
(~23 GB). A "maxi" ZIM holds every article as HTML with its pictures, a title index and a
Xapian full-text index — nothing to build. kiwix-serve serves them over HTTP; Mowca reads
them through `[sources.kiwix]` in `external.toml` (mowca/encyclopedia.py): the catalogue
(which books, which month), title suggestions, the full-text search, an article's page.

## Run it (once, as your user on gpubox)

```sh
~/mowca/deploy/kiwix/run.sh
```

It starts (or replaces) a container named `kiwix` from `ghcr.io/kiwix/kiwix-tools`, with
the hot cache `/var/cache/mowca/wikipedia` mounted read-only (or `~/archivedisk/wikipedia`
while the cache has no ZIMs; see `deploy/hotcache/`), serving the newest English and Polish
`_maxi` ZIM on port 8181, restarting with the machine. Check it:

```sh
curl -s 'http://192.168.1.10:8181/catalog/v2/entries' | grep -o 'href="/content/[^"]*"'
curl -s 'http://192.168.1.10:8181/suggest?content=wikipedia_en_all_maxi_2026-08&term=synesth'
```

## When a new month's ZIM arrives

kiwix-serve is given file names at start, so a new month needs a restart. The nightly
hot cache job does that by itself (`deploy/hotcache/`): it copies a new month's ZIM once
the download is whole, runs `run.sh`, then removes the old month from the cache.
Mowca re-reads the catalogue every hour and follows the new book's name by itself.

## What Mowca asks of it

- `GET /catalog/v2/entries?count=50` — OPDS: `<entry>…<language>eng</language>…<link
  type="text/html" href="/content/wikipedia_en_all_maxi_2026-08"/>` — that href is the
  book's name for the URLs below (`<name>` is the ZIM's metadata name, `wikipedia_en_all`,
  which the URLs do not take)
- `GET /suggest?content=<book>&term=<topic>&count=6` — JSON `[{"value", "label", "kind", "path"}]`
- `GET /search?content=<book>&pattern=<topic>&pageLength=5&format=xml` — RSS items with
  `<title>` and `<link>/content/<book>/Title</link>` (~0.6–0.9 s on the 127 GB file)
- `GET /content/<book>/Title` — the article's HTML, Parsoid's: `<section data-mw-section-id>`
  with `<h2>` headings (`/A/Title`, the old namespace form, is redirected)

Only gpubox's LAN address is in `hosts`; nothing about this leaves the house, and the
strip's red outside-LAN bar stays dark for it (`lan = true`).
