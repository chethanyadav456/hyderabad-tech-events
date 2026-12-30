# Event Sources

## Collection order of preference

The implementation prefers, in order:

1. Official APIs
2. RSS, Atom, and iCalendar feeds
3. JSON-LD and Schema.org structured data
4. Permitted public JSON endpoints
5. Static HTML scraping
6. Browser automation only if a future source genuinely requires it

No current adapter requires Playwright or a paid API.

## Source matrix

| Source | Status | Method used | Notes and limitations |
| --- | --- | --- | --- |
| Luma | Implemented and live-validated | Public paginated discovery endpoint, public calendar endpoint, event endpoints, and embedded page data | Public undocumented endpoints can change. UTC times are converted correctly. Pagination, detail fetches, and automatic public calendar expansion are supported and live-validated. |
| Meetup | Implemented and live-validated | Public group, topic, and event pages with embedded Apollo or Next.js state | No official API key is used. Public page structure can change. Group discovery is automatic and seed groups are also supported. Group upcoming-event index pages expose more active events than landing-page previews. Cursor pagination requires the robots-disallowed GraphQL endpoint, so only static public pages are used. Detail fetching is capped. |
| Eventbrite | Implemented and live-validated | Public listing pages, embedded destination-search rows, and JSON-LD on event detail pages | Eventbrite robots.txt disallows the RSS and Atom event paths, so those paths are not used. If a category listing is unavailable to a runner, the adapter tries public upcoming-events and things-to-do pages before degrading. Detail-page failures fall back to the embedded listing facts without inventing price or organizer data. Listing discovery can include commercial training advertisements. Repetitive course-demo and training-advertising patterns are excluded by configurable filtering rather than treated as community events. |
| Unstop | Implemented and live-validated | Public search endpoint plus public competition detail endpoint | `/api/public/*` is explicitly allowed by robots.txt. Server-side Hyderabad query parameters are ignored, so the adapter pre-filters locally. Top-level dates can be registration windows. The adapter prefers explicit event dates or round dates. Date-only finals may have unknown exact times. |
| Devfolio | Implemented | Public hackathon search endpoint | The generic robots.txt policy allows crawling, while named AI-training crawlers are disallowed. This adapter performs narrow operational event lookup, not model training or bulk collection. Many hackathons omit city or are online/global. Conservative Hyderabad filtering means some valid events may be skipped. |
| HackerEarth | Implemented | Public featured-events JSON used by the browser extension, plus the public community challenges endpoint | Most results are global online hackathons without a Hyderabad connection, so few survive filtering. |
| GDG Hyderabad | Implemented | Public chapter page embedded prerender data | `/api/` and `/gql/` are disallowed by robots.txt and are not used. Upcoming events are extracted when present in public page data. Empty output is valid when no upcoming events are embedded. |
| AWS User Group Hyderabad | Implemented with limitations | Public EventON-powered website HTML | Static markup did not expose event data during validation. AWS events are often found through the AWS Meetup group instead. |
| T-Hub | Implemented | Public Webflow events-calendar cards | Static cards can be duplicated for responsive layouts. Some cards have no detail URL. The adapter deduplicates repeated cards. |
| HYSEA | Implemented | Public event listing popup markup and structured date boxes | Registration links sometimes point to Zoho Backstage. Expired or non-tech events may be filtered. |
| TiE Hyderabad | Implemented with limitations | Public Next.js events page | The page displayed no events during validation. The adapter handles empty output but needs a future populated fixture for stronger coverage. |
| CIE IIIT Hyderabad | Implemented | Public listing links plus visible detail-page date, time, location, and registration text | Detail pages usually do not expose schema.org Event data. Parser coverage depends on consistent visible text. |
| IIIT Hyderabad | Implemented and live-validated | Public WordPress events-category HTML plus visible detail-page text | The unauthenticated WordPress REST API is disabled. The adapter uses only explicit dates with years and does not infer event dates from article publication metadata. Undated or ambiguous posts are skipped rather than guessed. |
| Microsoft Reactor | Implemented and live-validated | Public JSON API backing the Reactor catalog | The worldwide catalog is currently small, so all formats are requested and Hyderabad relevance is applied locally. Series parent entries are expanded only from explicit child sessions or first-upcoming date fields. Pagination is supported through the `page` parameter. |
| RSS, Atom, iCal | Implemented | Generic feed parser | No feeds are enabled by default. Configure trusted feeds under `sources.feeds.feeds`. RSS items without real event start fields are skipped rather than treating publication dates as event dates. |
| Manual events | Implemented | `data/manual-events.json` | First-class curated input for events not discoverable elsewhere. |

## Luma behavior

The Luma adapter uses public discovery data for technology-related events near Hyderabad. It follows pagination up to the configured page limit. Detail fetching enriches descriptions, ticket state, price, organizer, venue, registration status, cross-platform links, and images. Public HTML pages are disabled by default because the JSON detail endpoint already provides those fields; set `fetch_event_pages: true` as a compatibility fallback if Luma changes that endpoint. Public non-personal calendars and collaborating calendars found in those details are expanded through Luma's paginated calendar endpoint. Newly discovered calendar identifiers are persisted in `data/state.json`, while `max_calendars`, `max_calendar_pages`, and `max_detail_events` bound runtime cost.

The public endpoints are not a stable documented API. `api.lu.ma/robots.txt` disallows only `/insights/`, which this adapter does not use. The adapter isolates failures, uses conservative rate limiting, and can be disabled independently if access changes.

## Meetup behavior

Meetup public pages embed structured application state. The adapter extracts event, group, venue, and photo records from that state. Discovery combines:

- Hyderabad topic pages
- Automatically discovered relevant groups
- Configured seed groups
- Previously discovered groups persisted in state

Event detail pages are fetched up to `max_event_details` per run. This is intentionally conservative because Meetup pages are relatively large. Detail pages provide end times, cancellation status, venue details, and richer photo URLs. Meetup topic and group pagination expose cursors in embedded page data, but using those cursors requires the `/gql` endpoint disallowed by robots.txt. The adapter therefore treats static first-page discovery plus many automatically discovered group upcoming-event pages as the compliant alternative.

## IIIT Hyderabad behavior

IIIT Hyderabad exposes event posts as ordinary WordPress HTML. The adapter reads the public events category, follows a bounded number of article detail pages, and extracts explicit dates, times, rooms, registration links, descriptions, and images when visible. It requires a four-digit year in the event date. Publication timestamps are metadata about the article, not evidence of when the event occurs, so they are never used as event start times. This conservative behavior can miss posts with incomplete dates, but it avoids fabricating schedules.

The unauthenticated WordPress REST endpoints returned HTTP 401 during validation and are not used. The public pages themselves are allowed by the site's robots.txt policy. The adapter does not fetch image assets or disallowed `wp-content` paths; it only stores public image URLs exposed by the page metadata.

## Unstop date semantics

Unstop top-level `start_date` and `end_date` often describe registration or online assessment windows. The adapter uses this priority:

1. Exact dated offline or finale rounds, using explicit detail text to select the correct round when available
2. Explicit event or finale dates in detail text
3. Important dates exposed by the platform
4. Top-level competition dates as a fallback

This prevents an online qualifier window from being presented as the physical Hyderabad finale date when better information exists. When a dated offline round supplies exact times and venue text, those values override the qualifier-centric top-level region and organization fallback. A competition with an online qualifier and an on-ground final is marked hybrid. If only a date is known, the record is marked with `time_precision: date` and displays as time TBA rather than presenting midnight as an exact start time.

End-of-day registration sentinels are omitted and marked internally as `end_at_availability: not_published` when they do not represent a real session end.

## robots.txt and access policy

The adapters use public pages and endpoints, send a descriptive user agent, rate-limit requests, honor timeouts, and avoid disallowed Eventbrite feed paths. If a platform begins blocking public access or changes its terms, disable the affected source and document the restriction rather than bypassing access controls.

## Source failure behavior

Every adapter is isolated. A source exception produces a failed health record for that source but does not stop other adapters. Missing source output never causes existing events to be marked cancelled by itself.
