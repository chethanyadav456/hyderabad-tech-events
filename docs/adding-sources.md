# Adding a New Event Source

## 1. Research the source

Document the best compliant access method before coding:

- Official API documentation
- Feed discovery
- Schema.org or JSON-LD availability
- Public JSON endpoints used by the website
- Static HTML structure
- robots.txt and rate-limit considerations

Do not bypass authentication, access controls, robots.txt restrictions, or paywalls.

## 2. Create the adapter

Add a module in `src/sources/`. Inherit `BaseSource`:

```python
from src.sources.base import BaseSource
from src.sources.normalize import build_event


class ExampleSource(BaseSource):
    name = "example"

    def fetch(self):
        response = self.http.get("https://example.com/events")
        if response.status_code != 200:
            raise RuntimeError(f"example source returned HTTP {response.status_code}")
        return [
            build_event(
                source="example",
                source_event_id="1",
                title="Example Hyderabad Python Event",
                start_at="2027-01-10T10:00:00+05:30",
                end_at=None,
                timezone="Asia/Kolkata",
                source_url="https://example.com/events/1",
                registration_url="https://example.com/events/1",
                venue="T-Hub",
                address="HITEC City, Hyderabad",
                event_format="in-person",
                organizer="Example Community",
                tags=["python"],
            )
        ]
```

Return normalized dictionaries through `build_event`. Do not return source-specific schemas to the pipeline.

## 3. Register the adapter

Add the class to `SOURCE_CLASSES` in `src/pipeline.py` and add a disabled or enabled configuration section in `config/sources.yml`.

Keep expensive detail fetching configurable with limits such as `max_pages` and `fetch_details`.

## 4. Handle source facts conservatively

- Do not fabricate missing end times, venues, prices, or organizer names.
- Parse explicit timezone offsets when present.
- Treat Hyderabad HTML-only times as Asia/Kolkata.
- Separate registration windows from physical event dates when the source exposes both.
- Preserve original source URLs and platform IDs.
- Extract cross-platform registration links into alternative source hints when visible.

## 5. Add fixture tests

Use `tests.conftest.FakeHttp` for deterministic tests. Do not make live network requests in normal tests.

A test should verify:

- Correct number of events
- Platform event ID
- Start and end time conversion
- Venue and organizer extraction
- Price and registration extraction when available
- Empty or malformed input behavior where appropriate

Run:

```bash
pytest -m "not live"
```

Optionally add a separately marked live test only if the source has stable public access.

## 6. Document limitations

Update `docs/sources.md` with:

- Method used
- Access limitations
- Date or timezone caveats
- Known filtering limitations
- Whether empty output can be valid

## 7. Validate end to end

Run:

```bash
python -m src.cli aggregate
python -m src.cli validate
```

Review source health in the generated summary. A healthy adapter can return zero events when the platform genuinely has no matching current events, but parsing errors should not be represented as an empty successful result.
