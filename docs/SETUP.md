# Setup

Everything needed to run and maintain BoardGame Broke. Real values never go in
this file or anywhere else in the repository, only the placeholders shown here.

## 1. Firecrawl key

The Firecrawl API key is **required** — the app will not start without it. It is
never stored in the repository; `config.py` resolves it at runtime from Streamlit
secrets first, then from an environment variable of the same name.

**Streamlit Cloud:** add it under *App settings → Secrets*:

```toml
FIRECRAWL_API_KEY = "<your-firecrawl-key>"
```

**Local development:** put the same line in `.streamlit/secrets.toml` (git-ignored),
or export it in your shell for running the scraper outside Streamlit:

```bash
export FIRECRAWL_API_KEY="<your-firecrawl-key>"
```

The optional `PUBLIC_FINDBAR_BEARER_TOKEN` and `PUBLIC_FINDBAR_SESSION_ID`
overrides are resolved the same way, and fall back to built-in defaults.

### Stores that refuse direct requests

Most stores are searched over plain HTTP, which uses no Firecrawl credits. A store
can refuse those requests from Streamlit's servers while still working from a home
connection. It then shows as ❌ in *Store Coverage Details*, with the reason.

To send such a store through Firecrawl, name it in the Streamlit secrets. This
needs no redeploy, and each named store uses one more credit per search:

```toml
BGB_FORCE_FIRECRAWL = "Store One,Store Two"
```

Meeple Planet already goes through Firecrawl for this reason. GenX refuses
Firecrawl too and Hobby Planet's site cannot be reached from either, so both are read
from their Skroutz shops. Ozon.gr's search needs a key
that lasts a day. The app reads it from Ozon's site, through Firecrawl if Ozon
refuses the request, which then costs one credit a day.

VP shop is paused in `PAUSED_STORES` in `app.py`: on 4 December 2026 its whole site
answered HTTP 503 to everyone, and it was still off on 28 December. Take a store out of
that set to bring it back.

Results from stores searched through Firecrawl are kept for 3 hours
(`SEARCH_RESULT_TTL`) and shared by all visitors, so repeating a search in that time
costs nothing. Capitals and extra spaces don't count as a different search. Failed
searches are not kept, and a restart clears them.

Skroutz refuses the app, so its shops always go through Firecrawl. Each one is searched
a page at a time (one credit per search) until it has been searched, in the last 24
hours, as many times as its whole board-game list has pages. Its list then loads in the
background, and later searches use it for a day at no cost. When it expires, the shop
goes back to searching page by page until it is busy enough again, so it uses whichever
costs less as traffic changes. A restart clears the count. On 3 December 2026 the lists
had these pages: Lex Hobby Store 18, Hobby Planet 8, GenX 4, SoHotTCG 3, Tech City 3,
Game Theory 2, The Bunker 1. Dragons Eye Store had 5 on 28 December 2026
(`_SKROUTZ_LIST_PAGES`; each load updates the number).
Lex Hobby Store's list takes about two minutes to load. No Label X had 67 pages on
28 December 2026, more than the 25 the app reads (`_CATALOG_MAX_PAGES`), so it is always
searched page by page.

Some stores are not searched. The app reads their game categories, keeps them for a day,
and searches those lists, so their prices and stock can be a day old. If a store refuses
the request, its list comes through Firecrawl, once a day and again after a restart:

| Store | What is read | Credits per load through Firecrawl |
|---|---|---|
| Cosmic Realms | Board games and role-playing games | About 2 |
| Roll 'n' Trade | Board games and role-playing games | 1 per 100 products |
| Perfect Toys | Five board game categories | 5 |
| My Friends Games | Everything except rentals and accessories | 1 per 100 products (3 on 1 December 2026) |
| One More Game | Board games and role-playing games | 1 per 12 products (9 on 1 December 2026) |
| Miniature Games | Board games and role-playing games | 2, and 1 per game found, as its lists don't show stock |
| Playhouse | Board games, and role-playing adventures, rulebooks and starter sets | 1 per 100 products (7 on 1 December 2026) |
| Nerdom | Board games | 1 per 52 products (14 on 1 December 2026), and it has always needed Firecrawl so far |

If that fails too, the app waits 30 minutes before trying again. Roll 'n' Trade's
categories are listed by number in `_ROLLNTRADE_CATEGORY_IDS`, so a new role-playing
category has to be added there. Perfect Toys' are in `_PERFECTTOYS_CATEGORIES`, and toys
left out of its list in `_PERFECTTOYS_NOT_GAMES`. Playhouse's are in
`_PLAYHOUSE_CATEGORY_IDS`, with the toys and accessories left out below it.

My Friends Games and Playhouse also take orders for games they don't have. Those are
labelled `[Backorder]` and shown as out of stock.

SD Boardgames limits repeated requests hard, so each search is one request to its quick
search, which returns at most 10 products. If the store refuses, the app leaves it alone
for 30 minutes (`_SDB_REFUSAL_PAUSE`) and searches it through Firecrawl, one credit per
search. Its results are kept like those of the Firecrawl stores. It labels its products:

| Label | How it is recognised | Shown as |
|---|---|---|
| `[Pre-order]` | The `Pre-Orders` tag, or the Coming Soon section | Out of stock |
| `[Used]` | The Secondhand section, or "(SH)" in the title | Never an exact match |
| `[Damaged]` | "(Damaged)" in the title | Never an exact match |

Most second-hand copies have nothing in their title that says so, so the Secondhand and
Coming Soon sections are read once a day through Firecrawl, one credit each. Its health
check searches for wargames (`STORE_CHECK_QUERIES_BY_STORE`), as it sells none of the
games the other stores are checked with.

### What the ❌ messages mean

| Message | Meaning |
|---|---|
| `refused by the store (HTTP ...)` | The store turned the request away. |
| `no response from the store (...)` | The request timed out or could not connect. |
| `results could not be read ...` | The search worked, but popular games find nothing either, so the store has probably changed its pages and its parser needs fixing. |

A store with ✅ and 0 items was checked and simply doesn't list that game. The
check runs when a store finds nothing and has returned no products in the last
three days, so it can take up to three days to catch a change. It uses at most a
few credits per Firecrawl store each time, usually one.

## 2. Usage analytics (Supabase)

The app can log anonymous usage events to Supabase for permanent analytics storage.

Open **SQL Editor** in Supabase and run the SQL from `supabase_usage_events.sql`.

Then add these to the Streamlit secrets:

```toml
SUPABASE_URL = "https://<your-project-ref>.supabase.co"
SUPABASE_SERVICE_ROLE_KEY = "<your-service-role-key>"
SUPABASE_EVENTS_TABLE = "usage_events"
```

Optional runtime flags:

```toml
BGB_USAGE_LOGGING = "1"
BGB_USAGE_LOCAL_FALLBACK = "1"
```

- `BGB_USAGE_LOGGING=0` disables analytics.
- `BGB_USAGE_LOCAL_FALLBACK=1` writes local JSONL when Supabase is unavailable.

### What gets logged

- One event per search action: `search`
- `status` is `completed` or `failed`
- Includes timestamp, anonymous session ID, query, and summary fields
  (duration, results, error count, selected store count), plus which stores
  returned results, had the game in stock, and were cheapest.
- One event per click on a store link: `click` (once click tracking is set up)

## 3. Click tracking

Store links can go through the `go` Edge Function, which logs the click and
forwards the visitor to the store. Clicks use the existing `usage_events` table,
so no database change is needed. No IP address or browser details are stored.

Until `CLICK_REDIRECT_URL` and `CLICK_SIGNING_SECRET` are both set, links go
straight to the store with UTM tags and clicks are not counted.

To set it up, generate a secret, then run the rest from the project folder.
`<your-project-ref>` is the first part of your `SUPABASE_URL`.

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
npx supabase login
npx supabase secrets set CLICK_SIGNING_SECRET=<generated-value> --project-ref <your-project-ref>
npx supabase functions deploy go --no-verify-jwt --use-api --project-ref <your-project-ref>
```

Then add the same secret to the Streamlit secrets:

```toml
CLICK_REDIRECT_URL = "https://<your-project-ref>.supabase.co/functions/v1/go"
CLICK_SIGNING_SECRET = "<generated-value>"
```

Open the app with `?internal=1` to keep your own testing out of the numbers.

### Troubleshooting

| What you see after clicking View | Cause |
|---|---|
| `Invalid link` | The secret in Streamlit and Supabase is not the same. |
| `Not configured` | `CLICK_SIGNING_SECRET` is missing from the Supabase secrets. |
| An error about a missing authorization header | The function was deployed without `--no-verify-jwt`. |
| The store opens but no click is saved | Check the `go` function logs in Supabase. |

## 4. Store reports

`supabase_store_report.sql` holds the per-store, missing-games and weekly reports.
Run each block on its own in the Supabase SQL Editor, after setting its dates.
