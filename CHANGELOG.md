# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `fitness_log_food`, `fitness_log_custom`, `fitness_quick_add` and
  `fitness_modify_food` take an optional `time` (24-hour `HH:MM`), saved as the
  time the food was eaten. An invalid time is an error and nothing is logged or
  removed. MyFitnessPal doesn't save a time for saved meals, so
  `fitness_log_custom` refuses one. Omitting `time` changes nothing.

## [0.7.0] - 2026-12-24

### Added

- `fitness_log_food` and `fitness_modify_food` take an optional `amount`
  such as `"150 g"`, converted to servings using the chosen serving, so 150 g
  of a "100 g" serving logs quantity 1.5 instead of 150. It works with
  servings measured in g, kg, oz, lb, ml, l, cup, tbsp, tsp or fl oz,
  replaces `quantity` (passing both is an error), and fails before anything
  is logged or removed when the serving cannot be converted. With
  `draft_id` and `option` but no `serving`, the first serving in the same
  kind of unit is chosen; the error lists the servings when none matches. A
  bare number such as `150` is rejected with a message asking for a unit,
  and so is an `amount` passed with `quantity`, both before any search or
  draft. When logging by name and the remembered or matching food's serving
  can't be converted, nothing is logged and a draft comes back to choose from.
  Omitting `amount` changes nothing.
- Food log results include `total`, the quantity times the serving (for
  example `"150 g"` or `"150 × 1 slice"`), and drafts show it on every
  serving when the quantity is not 1, so a model can see what is about to be
  logged. A draft that needs a choice includes a `next_step` hint.
- `fitness_log_weight` takes an optional `unit` (g, kg, oz or lb).
- `fitness_quick_add` Quick Adds calories, with optional carbohydrates, fat
  and protein in grams, to a meal and date without choosing a food. It sends
  the same request as the diary's "Quick add calories" dialog and reads the
  diary back to report the added entry. Each call adds an entry.
  `fitness_delete_food` and `fitness_modify_food` can find Quick Add entries,
  whose names include their calories so two in the same meal can be told
  apart.
- `fitness_list_custom` lists your custom foods, saved meals and recipes
  with their ids, servings and nutrition, and `fitness_log_custom` logs one
  by name (a saved meal logs as its ingredients). None of these show up in
  food search. `fitness_log_custom` takes `amount` and checks `quantity` the
  same way as `fitness_log_food`.
- `fitness_create_custom_food` creates a private custom food. It can take
  `serving_amount` (such as `"40 g"`), saved as a second serving size so the
  food can also be logged by weight or volume.
- `fitness_create_saved_meal` saves what is logged in one meal of a day, like
  the website's "Remember Meal".
- `fitness_create_recipe` creates a recipe from search results. Like the other
  two, it refuses a name already used by an item of the same kind.
- `fitness_search_food` candidates include `external_id`, which
  `fitness_create_recipe` takes for each ingredient.
- `fitness_delete_custom` deletes a custom food, saved meal or recipe by
  exact name. It deletes nothing when it can't tell which item a name means.

### Changed

- `fitness_log_food` and `fitness_modify_food` now refuse a `quantity` that
  makes one entry more than 2.5 kg or 2.5 L of a serving measured in g, kg,
  oz, lb, ml, l, cup, tbsp, tsp or fl oz, such as 150 of a "100 g" serving or
  150 of a "1 cup" serving. Nothing is logged or removed, and the error
  suggests `amount="150 g"`. Before, MyFitnessPal accepted it, so a model that
  read "150 grams" as `quantity=150` logged 15 kg. To log that much on
  purpose, pass it as `amount` (e.g. `"6 kg"`), which is not limited. Logging
  with `food_id` + `weight_id` is not checked, because the serving is not
  known there.
- The `fitness_search_food` description no longer offers its `food_id` +
  `weight_id` for logging any amount: it says they are the first serving's,
  and that a weight or volume such as `"150 g"` should be logged through
  `fitness_draft_food` with `amount`. Models may now draft instead of logging
  search results directly.
- `fitness_log_food`, `fitness_modify_food` and `fitness_draft_food` refuse a
  `quantity` that is zero or negative. Before, it was sent to MyFitnessPal, and
  `fitness_modify_food` had already removed the old entry by then.
- The read-only tools now declare `destructiveHint: false`, because Gemini
  listed them under "Write / delete" without it. In clients that group tools
  by annotations, they may move groups after upgrading, and some per-tool
  permissions may reset and need setting back to Allow.
- `fitness_log_weight` without `unit` reads the unit from your account. If it
  can't, it logs nothing and asks for `unit`.
- Days cached by an earlier release are read from MyFitnessPal again, because
  some hold unfinished totals (see Fixed). The first sync after upgrading
  refetches the last `MFP_SYNC_DAYS` days (30 by default), so it takes as long
  as on a new install, and `fitness_bulk_export` with `sync_first` refetches
  its range once. Cached data stays readable until then.

### Fixed

- `fitness_get_trends` and `fitness_bulk_export` kept a day's unfinished totals
  when the day was read before everything was logged, for example in the
  morning. Today and yesterday are now read again on each daily sync, and a
  day counts as cached from then on. Trends still sync only the last
  `MFP_SYNC_DAYS` days; to correct older days, run `fitness_bulk_export` once
  with `sync_first` over their dates.
- After an automatic session refresh, an unrelated error from the retried call,
  such as no matching diary entry, was reported as an expired session. It is
  now reported as itself.
- `fitness_log_weight` saved kilograms as pounds, so 80 kg became 36.3 kg.
  Weights already logged on a kilogram account stay wrong and need to be
  logged again.
- When the saved login had partly expired, so that the diary still opened but
  Quick Add, custom foods, saved meals and weight logging did not, the tools
  reported a bare "HTTP 400" or suggested Quick Add macros need Premium. They
  now refresh the session and retry, or say to sign in again.

## [0.6.0] - 2026-12-04

### Added

- `fitness_complete_day` reports whether a diary day is marked complete, or
  marks it complete or reopens it, as the website's "Complete This Entry"
  button does. A bare call only reports.
- Day records (`fitness_get_day`, the `day` in write results, and
  `fitness_bulk_export`) include `goals` (calories, protein, carbs, fat) and
  `remaining` (goal minus logged; negative means over the goal).

### Changed

- The cache database gains three `day_nutrition` columns (`goal_protein`,
  `goal_carbs`, `goal_fat`), added in place on first start. No refetch
  happens on upgrade, so days cached by an earlier release show null
  protein, carbs and fat goals in `fitness_bulk_export` until
  `fitness_get_day` or a write refetches them.
- Food log results include `added_entries`: the diary entries MyFitnessPal
  actually added, read back from the diary.
- A food log that adds nothing to the diary now fails with an error instead
  of reporting success. MyFitnessPal answers `/food/add` with 200 for any
  `food_id`/`weight_id`, so a stale or invented id used to look logged.
  Each log reads the day's diary once more to check. When
  `fitness_modify_food`'s replacement adds nothing, the error says the
  original entry was already removed. When the read-back itself fails, the
  log fails with an error that says the food may already be in the diary,
  and the session refresh does not re-send the add. In `fitness_modify_food`
  that error also says the original entry was removed.

### Fixed

- `fitness_modify_food` with an expired draft, or an out-of-range `option` or
  `serving`, now fails before touching the diary. It used to delete the entry
  first, then fail with an error that didn't mention the deletion. If this
  happened to you, the entry is missing from that day and needs logging again.
- A food search, draft id, or other argument containing a word like "session"
  or "token" no longer sets off a session refresh and a misleading "session
  expired" error. The tool now reports the actual problem, such as no food
  found, an expired draft, or an unknown water unit.
- `fitness_modify_food` no longer loses entries when adding the replacement
  fails after the original was deleted. The error used to name only the
  failed add, and a 403 set off a session refresh that ran the whole
  replacement again, deleting a second identical entry. The error now says
  the original was removed and needs logging again, and nothing is retried.
- `fitness_bulk_export` with `sync_first=true` now gap-fills the requested
  `start`–`end` range. It used to sync the same number of days counting back
  from today, so exporting an older range synced the wrong days.
- Reading weight history stops when a page brings no new weigh-ins, so a
  repeated page can't keep the sync requesting pages forever.
- A malformed `date`, `start` or `end` now gets an error naming the
  `YYYY-MM-DD` format, and a non-numeric `MFP_SYNC_DAYS` an error naming
  the variable, instead of Python's parse errors.

## [0.5.0] - 2026-11-03

### Added

- An icon, a website link and a clearer description in `server.json`, so the
  MCP Registry and the directories that mirror it show the server properly.
- `glama.json`, so the Glama listing can be claimed from the repo.
- `auth --clipboard` waits for the session cookie on the macOS clipboard and
  connects as soon as you copy it, skipping anything that isn't a session
  token (such as the command itself) and any token that doesn't authenticate.

### Changed

- mfp-mcp now runs on the MCP Python SDK 2.x and requires `mcp>=2.1,<3`
  (it required `mcp<2` before). Tools, their arguments and their results are
  unchanged, and tool errors still reach the model with their full message.
  The server now reports its own version to clients instead of the SDK's.
  With `--http`, sessions idle for 30 minutes are closed and the client has
  to initialize again; clients that keep the event stream open, as the SDK's
  own does, aren't affected. On upgrade: nothing to do if you run it through
  `uvx` or in its own environment. If you installed it into an environment
  where something else pins `mcp<2`, that package has to allow mcp 2.x first,
  or stay on mfp-mcp 0.4.x.
- mfp-mcp no longer depends on python-myfitnesspal. The parts the server used
  (signing in with the session cookie and reading the food diary, exercise
  diary, weight history and food details) now live in this repo, trimmed to
  what the server needs and adapted to its `curl_cffi` session; NOTICE keeps
  python-myfitnesspal's MIT license. Installs drop the 19 packages it pulled in
  (among them `cloudscraper`, `browser_cookie3`, `requests` and `sympy`) and
  the caps it put on `lxml` (<6), `rich` (<13) and `typing-extensions`
  (==4.12.2), the last of which kept mcp 2.x from installing next to mfp-mcp.
  MyFitnessPal sees the same requests, minus a redundant page load per weight
  sync. Nothing to do on upgrade.
- `auth --check` renews the session as it checks and saves the cookie
  MyFitnessPal re-issues, and exits 1 when MyFitnessPal won't renew the
  session, so a scheduled check keeps an idle session alive and warns before
  it lapses. Nothing to do on upgrade; scripts that read the exit code now
  also see 1 for a session that is about to lapse.
- `cookies.json` now also holds MyFitnessPal's long-lived remember-me cookies
  next to the session token. The file's format is unchanged.

### Fixed

- A weigh-in MyFitnessPal lists without a value no longer syncs into the
  cache as 0.
- `fitness_get_exercise` no longer fails when an exercise table has a column
  without a heading, such as the delete column.
- Saved sessions no longer stop working within about a day. Building a
  client can sign in again through `/account/login`, which issues a new
  session token and refresh token on every call; the server kept them in
  memory only, so `cookies.json` stayed on the pasted login and later
  processes sent a superseded session until MyFitnessPal rejected it. Client
  builds, tool calls, `auth`, and `auth --check` now save the cookies a
  browser would keep whenever MyFitnessPal re-issues them.
- Sessions no longer lapse 30 days after pasting. Signing in through the
  remember-me cookie never re-issues the session token, so each client build
  now reads `/api/auth/session`, which renews it for another 30 days.
- Pasting the cookie into the `auth` prompt no longer hangs on macOS. The
  prompt read a canonical-mode line, which macOS caps at 1024 bytes; the
  session token is about 1,600 characters, so the paste was cut short and
  Enter was dropped. The prompt now reads with canonical mode off.
- `cookies.json` is replaced atomically, so a process loading it while
  another saves never reads half a file.

## [0.4.3] - 2026-10-22

### Added

- Every tool now has a display title and MCP tool annotations
  (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`).
  Clients that support annotations can skip confirmation for read-only tools
  and warn before deletes and overwrites.
- `llms-install.md`: install steps for AI coding agents.
- A Claude Code plugin in `plugin/`, installable with
  `/plugin install myfitnesspal-mcp --marketplace Mason-Levyy/myfitnesspal-mcp`.
  It uses the session saved by `mfp-mcp auth`.
- One-click install buttons for Cursor, VS Code, and VS Code Insiders, and
  setup commands for Codex CLI and Gemini CLI.

### Fixed

- Reconnect hints now say `uvx mfp-mcp auth`. They named `myfitnesspal-mcp auth`,
  which isn't on the PATH after a `uvx` install and isn't a package on PyPI.
- A tool call that fails after a session refresh no longer repeats the
  reconnect hint twice in its error.

## [0.4.2] - 2026-10-20

### Fixed

- `auth` no longer fails to seed the auto-refresh browser profile when the
  pasted Cookie header includes a `__Host-` cookie (such as
  `__Host-next-auth.csrf-token`). Chrome rejects a `__Host-` cookie that has a
  Domain, and one rejected cookie failed the whole batch with "Invalid cookie
  fields".
- `fitness_delete_food` and `fitness_modify_food` can now remove one of two
  identical diary entries, such as the same food logged twice to one meal.
  Previously no query could tell them apart, so the call always failed with
  "matches multiple diary entries". Entries count as identical only when they
  share a name and meal. MFP's entry name includes the quantity, so the same
  food at different quantities still asks you to pick one. `fitness_delete_exercise` does the
  same for identical exercise rows. (#30)

## [0.4.1] - 2026-09-30

### Added

- `auth --check` reports where the session comes from, whether MyFitnessPal
  still accepts it, and whether auto-refresh is ready. It never prompts or
  saves, and exits 1 when the session needs attention.

### Fixed

- When several tool calls hit an expired session at once, only one
  headless-browser refresh runs and the others reuse it. Previously each call
  launched Chromium against the same profile, and every launch after the
  first failed.
- Food diary reads and writes, and cache syncs, use `/food/diary?date=`
  instead of `/food/diary/{username}?date=`. Since 2026-09-30 MyFitnessPal
  answers the username form with its marketing homepage, which made every
  diary write fail as signed out and let syncs cache days as empty (#24).
- Parallel tool calls on the first request of the day fetch the sync window
  from MyFitnessPal once instead of once per call, and no longer read a day's
  diary while a sync is rewriting it.

## [0.4.0] - 2026-09-28

### Added

- `fitness_get_exercise_entries` lists a day's cardio and strength entries
  with each section's own columns; `fitness_delete_exercise` removes one
  entry by name match, or every match with `all_matches=True` (for syncs that
  split one workout into several same-named rows).
- `fitness_log_water`: add water to MyFitnessPal's water tracker in cups,
  fluid ounces, millilitres, or litres (common spellings accepted), or set the
  day's total with `replace=True`.
- `fitness_draft_food`: numbered food options with every serving size and
  whole-entry macros, ranked deterministically and filtered by optional
  min/max calorie, protein, carb, and fat targets; stored as a 24-hour draft.
- `fitness_log_food` accepts `draft_id` + `option` (+ `serving`) and
  remembers the choice per query; `fitness_list_food_pins` and
  `fitness_clear_food_pin` manage remembered choices.
- Contributor documentation: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`,
  `SECURITY.md`, issue and pull request templates, `CODEOWNERS`.
- Ruff lint and format checks in CI, with a `pre-commit` config.
- Dependabot for GitHub Actions and Python dependencies.
- README wordmark, a link to the launch video, and a GitHub stars badge.
  The wordmark lives in `assets/`, which is left out of the sdist.

### Changed

- `fitness_log_food(query=...)` no longer logs the top search result. It
  logs a remembered food, or a single exact-name match; otherwise it logs
  nothing and returns a draft to choose from. A single exact match is read
  off the search page, with no per-result detail requests.
- `fitness_modify_food` chooses its replacement the same way (remembered
  food, single exact match, or a draft) before deleting anything; an
  ambiguous replacement changes nothing and is confirmed with `draft_id` +
  `option`. Its result reports `logged` (plus `food_id`, `weight_id`,
  `serving`) in place of `added`.
- `fitness_log_food` with `food_id` + `weight_id` now also returns `serving`.

### Fixed

- A session that lapsed while re-syncing the day after `fitness_log_food`,
  `fitness_delete_food` or `fitness_modify_food` retried the whole call, so
  the food was logged (or removed) twice. Only the re-sync is retried now; if
  it still fails, the result carries `refresh_warning` instead of an error.
- Drafts no longer fail outright when one search result has a malformed
  serving size; that serving is skipped.
- Confirming a pinned food whose serving list failed to load no longer
  replaces the pin with the default serving.
- Foods whose serving sizes can't be loaded are ranked on their search
  listing's calories instead of as a full miss against macro targets.

- Gap-fill now keys off an explicit `diary_synced` flag instead of row
  existence. Previously a weight-only row (from `fitness_log_weight` on a past
  date, or from the weigh-in backfill after a failed day fetch) made sync treat
  that day as cached, so its calories and macros were never fetched. Existing
  databases are migrated on first open; weight-only rows are refetched on the
  next sync.
- `fitness_log_food`'s `meal` argument now resolves against the account's
  actual current meal labels (scraped off the diary page), the same way
  `fitness_delete_food`/`fitness_modify_food` already matched entries. It
  previously only recognized the literal keywords `breakfast`/`lunch`/
  `dinner`/`snacks` via a hardcoded 0-3 index and silently fell back to
  meal_id 0 for anything else — misfiling entries for accounts with renamed
  meals or the up to two extra custom meals MyFitnessPal allows. The four
  keywords still reach the first four meals when those were renamed (but
  never a slot now named after a different default meal); any other
  unresolvable `meal` now raises instead of defaulting to meal 0. Matching
  ignores extra and non-breaking spaces, and an unnamed meal section keeps
  its position. A diary page with no meal sections (a lapsed session) now
  triggers the session refresh instead of an unknown-meal error.

## [0.3.0] - 2026-07-26

### Changed

- Diary entry matching for `fitness_delete_food` and `fitness_modify_food`
  disambiguates instead of guessing when several entries match.
- Releases are tagged and published automatically when the version in
  `pyproject.toml` is bumped on `main`.

### Fixed

- `__version__` no longer drifts from `pyproject.toml`.

## [0.2.1] - 2026-07-25

### Fixed

- Weight backfill no longer strands weigh-ins on days that were already cached.

## [0.2.0] - 2026-07-09

### Added

- `fitness_get_note` and `fitness_log_note` for reading and writing the
  MyFitnessPal daily diary note.
- Demo GIF in the README.

## [0.1.3] - 2026-07-08

### Fixed

- MCP registry namespace case (`io.github.Mason-Levyy`).

## [0.1.2] - 2026-07-08

### Added

- Publishing to the MCP Registry (`server.json`, OIDC login).

## [0.1.1] - 2026-07-08

### Added

- `build_client` accepts username and impersonation overrides so the client
  can be embedded in other projects.

## [0.1.0] - 2026-07-08

### Added

- Initial release: MCP server with diary read/write, food search, weight and
  exercise logging, trends, bulk export, cookie auth with optional headless
  auto-refresh, stdio and streamable HTTP transports. Published to PyPI as
  `mfp-mcp`.

[Unreleased]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.7.0...HEAD
[0.7.0]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.4.3...v0.5.0
[0.4.3]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.4.2...v0.4.3
[0.4.2]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.1.3...v0.2.0
[0.1.3]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/Mason-Levyy/myfitnesspal-mcp/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/Mason-Levyy/myfitnesspal-mcp/releases/tag/v0.1.0
