# Possible Features

## Website Cache & Public API Integration
- **Command:** `!bookinfo <ISBN or Title>`
- **Description:** First checks your personal website's cache (`amosquet/personal-website`) for books you already plan to read. If it's a new book, it gracefully falls back to an open API (like Open Library) so you can preview the synopsis and cover in Discord.
- **Workflow:** This allows you to preview *any* book. If you like it and use `!addbook`, the bot can then save that new metadata directly into your self-hosted website cache.

## PocketBase Note-Taking & Quotes
- **Command:** `!quote "The text..." - Page 42`
- **Description:** Quickly log reading notes and favorite quotes directly into a new collection in your self-hosted PocketBase. Keeps all your reading data local and entirely under your control, unlike relying on Notion or Evernote.

## Shisho Web Dashboard
- **Description:** Expand the lightweight web server you were considering for the Suggestion Form into a full self-hosted local dashboard.
- **Features:** View your reading stats, active reminders, PocketBase book suggestions, and manage your bot's whitelist from a private web interface hosted entirely on your own machine.

## Local Focus / Pomodoro Timer
- **Command:** `!focus 25`
- **Description:** A simple, completely offline focus timer that runs in the bot's memory and DMs you when it's time to take a break. No external services required.

## Author / Series Tracking
- **Description:** A feature that tracks your favorite authors or series based on your reading history and notifies you via DM when a new book is coming out soon.
- **Workflow:** Runs a weekly background task that checks an API like Google Books or OpenLibrary for upcoming releases related to authors in your `reading.json`.

## Personal Notes & Media
- **Commands:** `!note <text> [attachment]` to add, `!notes` to list.
- **Description:** A quick way to save personal thoughts, ideas, or media (images, links). 
- **Storage:** Notes are saved in a dedicated `notes` collection in your self-hosted PocketBase database for easy retrieval and management.

## Summary / Review Generation
- **Description:** Whenever you mark a book as `read`, the bot automatically DMs you asking if you'd like to write a quick review, summary, or final thoughts.
- **Workflow:** Your responses are saved alongside the book's entry in your database, allowing you to build a personal catalog of book reviews over time.

## AI Book Concierge
- **Commands:** `!recommend <prompt>` or `!ask <question>`
- **Description:** Integrates an LLM (like Gemini or Claude) to provide highly specific book recommendations based on natural language queries (e.g., "I want a fast-paced sci-fi book similar to Project Hail Mary, but shorter").
- **Workflow:** The AI provides a curated list, and you can instantly add any of the suggested books to your reading list.

## AI Movie Concierge
- **Commands:** `/movie [query] [media_type]` or `!movie [query]` (aliases: `!movierecommend`, `!movierec`)
- **Description:** Watchlist-aware Gemini AI concierge that delivers tailored movie and TV show recommendations using your watch history and ratings for personalization while automatically excluding titles already on your watchlist.
- **Features:**
  - **Threaded Follow-Ups:** Refine or steer recommendations conversationally inside a dedicated thread.
  - **1-Click Watchlist Adding:** Add any recommended title directly to your `Planned` watchlist with automatic TMDB, iTunes, and TVMaze metadata and poster fetching.
  - **Plex Availability Indicator:** Optionally flags when a recommended movie or show is already available in your Plex library.

## General AI Chat
- **Command:** `!gemini <prompt>` or `/gemini`
- **Description:** A simple passthrough command to send general prompts and questions to the Gemini API right from within Discord. 
- **Workflow:** Useful as a quick assistant without having to open the browser, easily accessible by you and any friends you whitelist.

## Anki Flashcards & Spaced Repetition (.apkg)
- **Commands:** `/flashcards create`, `/flashcards from_note`, `!flashcards <prompt>`
- **Description:** Generate structured Anki flashcards (`.apkg` format) and Obsidian Spaced Repetition markdown notes from uploaded PDFs, documents, Obsidian vault notes, or prompts.
- **Workflow:** Gemini extracts key facts and definitions into atomic flashcards, builds a custom-styled `.apkg` package using `genanki`, attaches it to Discord for instant download/import into Anki, and optionally writes a spaced repetition markdown note to your Obsidian vault.

## Obsidian Vault Integration & Vault Printing
- **AI Tools:** `vault_read_note`, `vault_write_note`, `vault_patch_note`, `vault_append_note`, `vault_search`, `vault_list_files`, `vault_delete_note`, `vault_move_note`, `vault_get_backlinks`
- **Printing:** Direct printing from your local Obsidian vault to the physical printer via PocketBase Realtime queue or email fallback (e.g. "can you print my biology lecture note from today?", "print note X from my vault").
- **Permissions:** Whitelist management via `!whitelist add vault <user_id>` / `!whitelist remove vault <user_id>`, `WHITELIST_VAULT=...` in `.env`, or owner bypass via `OWNER_ID`.

## iCalendar (.ics) Event & Task Generation (RFC 5545 / RFC 7986)
- **Commands:** `/calendar create`, `/calendar create_task`, `/calendar export_reminders`, `!ical "Title" "When" [Location]`, `!ical export`
- **AI Tools:** `create_ical_event`, `create_ical_todo`, `export_reminders_ical`
- **Description:** Generates RFC 5545 and RFC 7986 compliant `.ics` calendar invite files (`VEVENT`) and to-do/checklist task files (`VTODO`) for 1-click import into Apple Calendar, Apple Reminders, Google Calendar, and Microsoft Outlook / To-Do.
- **Features:**
  - **Events (`VEVENT`):** Supports timed and all-day events, timezone conversions with embedded `VTIMEZONE`, recurring events (`RRULE`), reminder popups (`VALARM` with 15-minute default for timed events), attendee RSVPs, organizer info, and video conference URLs (`CONFERENCE`).
  - **To-Do / Tasks (`VTODO`):** Supports action items with due dates, start times, completion status (`NEEDS-ACTION`, `COMPLETED`), percent complete, priority levels (1=High, 5=Medium, 9=Low), and reminder alarms.
  - **Reminders Export:** Dual-mode export of PocketBase reminders either as calendar events or as checklists for Apple Reminders / Microsoft To-Do.

## Reading Pacing Schedule Generator
- **Commands:** `/calendar reading_plan`
- **AI Tools:** `generate_reading_plan`
- **Description:** Computes an optimized, day-by-day reading schedule for any book and outputs a complete `.ics` calendar schedule (or task checklist) with page ranges and milestones.
- **Features:**
  - **Flexible Pacing:** Supports deadlines (target completion date), durations (e.g. 20 days), daily page budgets (e.g. 25 pages/day), and day filters (every day, weekdays only, weekends only).
  - **Progress Continuity:** Automatically offsets from current progress (e.g. "I'm on page 120, schedule the remaining pages").
  - **Milestone Checkpoints:** Automatically calculates 25%, 50%, 75%, and 100% completion dates with visual progress bars in event descriptions.
  - **Dual Output Format:** Exports either as daily calendar timeblocks (`VEVENT` with 15-minute reminder alarms) or as checklist tasks (`VTODO` for Apple Reminders and Microsoft To-Do).
## Batch Database Reminders
- **AI Tools:** `batch_set_reminders`
- **Description:** Allows scheduling multiple reminders directly into the PocketBase database in a single tool call.
- **Features:**
  - **Reading Schedule Integration:** Follow up on any generated reading plan by saying *"Schedule reminders for this reading plan in the database"*, and Shisho persists each session into PocketBase with one call.
  - **Atomic In-Memory Scheduling:** Resolves user timezone, computes UTC timestamps, validates against past dates, persists records to PocketBase, and arms in-memory timer tasks immediately.
  - **Multi-Task Support:** Schedules up to 100 reminders at once for study routines, chore lists, or project milestones.

## Persistent User Feedback & AI Memory
- **Commands:** `/reset_ai_preferences`, `!reset_ai_preferences`
- **AI Tools:** `update_user_preference`
- **Description:** Allows users to provide natural language feedback, formatting instructions, and behavioral preferences that persist across conversations and bot restarts.
- **Features:**
  - **Structured JSON Array Storage:** Rules are stored in the PocketBase `shisho_users` table (`bot_instructions` field) as a structured array `[{"id": 1, "rule": "..."}]`.
  - **Memory Manager Subroutine:** Uses Gemini structured JSON output (`temperature=0.0`) to handle deterministic rule appending, auto-compaction (keeping rules concise and under 10), and intelligent contradiction resolution (overwriting opposing rules).
  - **Zero-Latency In-Memory TTL Cache:** 10-minute cache with negative caching for unregistered users, plus instant invalidation when preferences are updated.
  - **Prompt Placement Weight:** Custom instructions are injected at the absolute bottom of the system prompt to maximize LLM attention and prevent the "Lost in the Middle" phenomenon.
  - **Emergency Reset Command:** Instant `/reset_ai_preferences` slash and prefix command to completely wipe custom rules and reset AI behavior without needing to go through the LLM.

## Plex Media Server & Library Integration (Music, Movies & TV Shows)
- **Commands:** `/nowplaying`, `/nowwatching`
- **HTTP Endpoints:** `GET /api/plex/now-playing`, `GET /api/plex/now-watching` (`/api/now-watching`), `GET /api/plex/watch-history` (`/api/plex/watched`), `GET /api/plex/video` (`/api/plex/movie`, `/api/plex/show`), `GET /api/plex/video-stats`, `GET /api/plex/cover`, `GET /api/plex/crate`, `GET /api/plex/album`, `GET /api/plex/artist`, `GET /api/plex/suggestions`, `POST /api/plex/suggest`
- **AI Tools:** `get_plex_status`, `search_plex_music`, `get_plex_album_details`, `get_plex_artist_details`, `get_plex_library_stats`, `get_plex_watch_history`, `search_plex_video`, `get_plex_video_details`, `get_plex_video_library_stats`, `manage_plex_playlist`, `rate_plex_music`, `update_plex_metadata`, `match_plex_media`, `get_plex_sonic_similar`, `get_music_suggestions`, `add_music_suggestion`, `delete_music_suggestion`
- **Description:** Deep integration with Plex Media Server for monitoring real-time music, movie, and TV show playback, browsing watch history and On Deck queues, searching and inspecting personal audio and video libraries, modifying media metadata and artwork, fixing metadata agent matches, managing audio playlists, rating tracks/albums, finding sonically similar music, and collecting community recommendations.
- **Features:**
  - **Now Playing & Audio Quality:** Real-time music playback tracking displaying track title, artist, album, audio format (e.g. `FLAC 24-bit/96kHz`), playback progress bar, player device, and cover art proxy. `/nowplaying` also automatically falls back to active or last-watched movie/TV playback when music is idle.
  - **Now Watching (Movies & TV Shows):** Real-time movie and TV episode playback tracking via `/nowwatching` and `GET /api/plex/now-watching` with show/episode codes (`S02E05`), year, tagline, directors, playback progress bar, player device, video quality, and poster art proxy.
  - **Watch History & On Deck / Continue Watching:** Inspect recently watched movies, TV episodes, shows, and On Deck / Continue Watching items via `get_plex_watch_history` and `GET /api/plex/watch-history` (`?type=all|movie|show|episode&limit=15&on_deck=true`).
  - **Video Library Search, Details & Stats:** Search movies, shows, seasons, and episodes (`search_plex_video`), inspect full metadata details (`get_plex_video_details` / `GET /api/plex/video?id=<rating_key>`), and view video library counts and statistics (`get_plex_video_library_stats` / `GET /api/plex/video-stats`), optionally scoped via `PLEX_MOVIE_LIBRARY` and `PLEX_TV_LIBRARY`.
  - **Music Library Search:** Search tracks, albums, and artists in your personal Plex music library with play count and audio format details.
  - **Album & Artist Deep Inspection:** View tracklists with durations and play counts, artist biography, top played tracks in your library, owned discography, and direct external streaming links (YouTube Music & Qobuz).
  - **Sonic Similarity & Acoustic Matching:** Query Plex Sonic Analysis (`GET /library/metadata/{id}/nearest`) to find acoustically closest tracks or albums in your library with distance scores, or auto-generate a Plex Sonic Mix playlist from matching tracks.
  - **Library Statistics:** View total artists, albums, tracks, top played artists, top genres, and recently added albums.
  - **Audio Playlist Management:** List, inspect, create, append tracks to, edit, or delete Plex audio playlists through natural language (write actions gated to bot owner).
  - **Track & Album Rating:** Rate currently playing or specified tracks and albums directly on Plex (1-5 star scale mapped to Plex 0-10, owner only).
  - **Metadata & Artwork Modification:** Edit titles, sort titles, artists, album artists, summaries/bios, release dates/years, studios/record labels, track/disc numbers, tags (genres, styles, moods, collections, labels, countries, similar artists, directors, writers, producers—supporting add, remove, or full replacement), custom cover/poster or backdrop artwork (via URL or Discord attachment), field locking/unlocking, and metadata refreshes across Plex media items (owner/admin only).
  - **Fix Match & Agent Association:** Search Plex metadata agents (`GET /library/metadata/{id}/matches` across Plex Music, MusicBrainz, Last.fm, TMDb, IMDb, TheTVDB, etc.), inspect candidate matches with confidence scores and GUIDs, apply specific or automatic agent matches (`PUT /library/metadata/{id}/match`), or unmatch items (`PUT /library/metadata/{id}/unmatch`). Prioritized first by Shisho when correcting or fixing misidentified media so official GUIDs, tracklists, release dates, genres, and cover art are retrieved before falling back to manual field overrides.
  - **Community Recommendations & Library Matching:** Collect music suggestions via Discord or web form with automatic YouTube Music / Qobuz links, and automatically cross-reference against your Plex library to indicate whether a suggestion is already owned.

## Reading List Progress, Ratings & Open Library Fallback
- **Commands:** `/addbook`, `/editbook`, `/bookinfo`, `/force_sync`
- **AI Tools:** `add_book`, `get_reading_list`, `update_book`
- **Features:**
  - **Progress Tracking & Star Ratings:** Tracks `currentPage`, `totalPages`, `rating` (0–5 stars clamped), and `imageUrl` on `shisho_books` records.
  - **Automatic Transitions:** Automatically sets `totalPages` from book metadata when adding or syncing books, sets `startDate` when transitioning to `reading`, and sets `endDate` + `currentPage = totalPages` when marked `read`.
  - **Reading Stats Summary:** `get_reading_list` reports aggregate counts (`reading`, `read`, `total pages read`) plus per-book percentage progress and ratings.
  - **Zero-Config Open Library Fallback:** `utils/google_books.py` (`fetch_open_library_data`) automatically falls back to Open Library Search (`https://openlibrary.org/search.json`) when `GOOGLE_BOOKS_API_KEY` is absent or Google Books returns no match.

## Cross-Feature Book Linking (Notes & Reminders)
- **Commands:** `/note`, `/notes`, `/remind`, `/reminders`, `/editreminder`
- **AI Tools:** `add_note`, `get_notes`, `update_note`, `set_reminder`, `batch_set_reminders`, `list_reminders`, `update_reminder`
- **Features:**
  - **Relation Resolution:** Notes and reminders accept an optional `book` parameter (ID, title, author, or ISBN) resolved to the user's `shisho_books` record ID (`resolve_user_book_id`), with Discord slash command autocomplete.
  - **Filtering & Unlinking:** Filter `/notes`, `/reminders`, `get_notes`, and `list_reminders` by linked book, display linked book titles (`📚`), and pass `"none"` / `"unlink"` when updating to clear a link.

## Movie & TV Show Logging (Watchlist)
- **Commands:** `/watch log`, `/watch edit`, `/watch list`, `/watch delete`, `/watch info`
- **AI Tools:** `add_media`, `get_watchlist`, `update_media`, `delete_media`
- **Features:**
  - **Personal Multi-User Logging:** Stores each user's movies and TV shows in PocketBase (`shisho_media` collection) scoped by `owner`, public-by-default for any `/register`-linked user.
  - **Half-Star Ratings (`0.5–5.0`):** Supports Letterboxd-style half-star ratings (`0.5` increments, `0` to clear) across slash commands and natural language AI logging.
  - **TV Progress & Rewatches:** Tracks `currentSeason`, `currentEpisode`, `totalSeasons`, `totalEpisodes`, `runtime`, `rewatchCount` (with `/watch log rewatch:True` incrementing existing entries), `review`, `startDate`, and `endDate`.
  - **TMDB + Zero-Config Fallbacks:** `utils/tmdb.py` fetches metadata and posters from TMDB (supporting v3 API keys and v4 Bearer tokens) with local caching (`data/media_cache.json`), and automatically falls back to TVMaze (TV shows) and iTunes Search (movies) when `TMDB_API_KEY` is omitted.




