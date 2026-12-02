# The hot cache on gpubox

Optional. The example host is gpubox with two archive disks, `~/bigpool` and
`~/archivedisk`; substitute your own machine and paths (they are set at the top of `sync.py`).

What Mowca reads every day, copied to the NVMe so that everyday use does not spin up the
archive disks. Bigpool and archivedisk stay the authority: the cache is copied one way,
nothing else writes to it, and it can be deleted at any time.

| Source (authority) | Cache | Read by |
|---|---|---|
| `~/bigpool/music` (MP3s only) | `/var/cache/mowca/music` | `[music] hot_folder` in `config.toml` |
| `~/archivedisk/wikipedia` (newest whole `_maxi` ZIM per language) | `/var/cache/mowca/wikipedia` | the `kiwix` container (`deploy/kiwix/run.sh`) |

About 416 GB in all. Backups need not cover `/var/cache`.

## When it runs

Nightly at 05:45, ten minutes after `mowca-index` (05:35) has woken both disks, so a run
costs no spin-up of its own. A cron line on gpubox (the repo at `~/mowca` there):

```cron
45 5 * * * /usr/bin/python3 $HOME/mowca/deploy/hotcache/sync.py >> $HOME/.local/state/mowca-hotcache.log 2>&1
```

Run it under a job wrapper that publishes retained JSON status to
`home/jobs/<source>/<job>/status` on the MQTT broker (format in `src/mowca/lan_jobs.py`),
and "did the jobs work?" covers it and a failed or overdue run is announced like any
other job's.

## What it refuses to do

- **Empty the cache because a disk is missing:** the source's mount is checked first, and
  one run deletes at most 500 tracks.
- **Copy half a download:** a download job that writes with `wget -c` straight to the
  final name leaves a partial file under the real name. A ZIM's header says where its checksum is, the file's last 16 bytes, so a
  whole file's size is known exactly. While the download job runs, ZIMs wait for another
  night.
- **Remove the month Kiwix serves:** the old month goes only after Kiwix has restarted on
  the new one.

## By hand

```sh
deploy/hotcache/sync.py --dry-run             # what would change
deploy/hotcache/sync.py --only music          # one half
rm -rf /var/cache/mowca/music                 # safe: music plays from bigpool until the next run
```

With the cache gone, music falls back to `folder` by itself (slower to start). If the
Wikipedia copy is deleted, run `deploy/kiwix/run.sh` to go back to archivedisk; until
then, or until the next sync, lookups go to Wikipedia online.
