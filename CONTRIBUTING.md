# Contributing to Hyderabad Tech Events

Thank you for helping keep Hyderabad's technology event list accurate and useful.

## Ways to contribute

### Report or submit an event with an issue

1. Open [Issues](../../issues).
2. Choose the **Add Event** template.
3. Fill in the event name, link, location, date, and time.
4. Submit the issue.

A maintainer can convert correct submissions into manual entries.

### Add a manual event with a pull request

Manual events belong in `data/manual-events.json`, not directly in the generated `data/events.json`. The generated file is overwritten by the aggregation pipeline.

1. Fork and clone the repository.
2. Create a branch.
3. Edit `data/manual-events.json`.
4. Validate locally:

   ```bash
   python -m pip install -r requirements.txt
   python -m src.cli validate
   python -m src.cli generate-readme
   ```

5. Commit and open a pull request.

## Manual event format

Use ISO 8601 datetimes. Include the `+05:30` offset for Hyderabad local time.

```json
[
  {
    "id": "manual-example-python-meetup-2027-01-10",
    "title": "Hyderabad Python Developers Meetup",
    "description": "Python talks, networking, and community announcements.",
    "start_at": "2027-01-10T18:30:00+05:30",
    "end_at": "2027-01-10T20:30:00+05:30",
    "timezone": "Asia/Kolkata",
    "venue": "T-Hub",
    "address": "HITEC City, Hyderabad",
    "format": "in-person",
    "organizer": "HydPy",
    "registration_url": "https://example.com/register",
    "source_url": "https://example.com/event",
    "tags": ["python", "community"],
    "price_status": "free",
    "registration_status": "open"
  }
]
```

### Field guidance

| Field | Required | Notes |
| --- | --- | --- |
| `title` | Yes | Exact public event title |
| `start_at` | Yes | ISO datetime with timezone offset |
| `end_at` | No | ISO datetime with timezone offset when known |
| `registration_url` or `link` | Yes | Public event or registration page |
| `venue` | Yes for physical events | Do not invent a venue |
| `address` | No | Full address when publicly available |
| `format` | Yes | `in-person`, `online`, or `hybrid` |
| `organizer` | No | Community, company, or institution |
| `description` | No | Short factual description |
| `tags` | No | Relevant technology topics |
| `price_status` | No | `free`, `paid`, or `unknown` |
| `registration_status` | No | `open`, `closed`, `sold_out`, `waitlist`, or `unknown` |

Legacy keys such as `name`, `link`, `location`, `datetime`, `end_time`, and `type` are still accepted by the manual adapter for compatibility, but new entries should use the format above.

## Event criteria

Accepted events are:

- Related to software, AI, data, cloud, cybersecurity, developer tools, open source, product engineering, startups, hackathons, or technical networking
- Located in Hyderabad, Secunderabad, HITEC City, Madhapur, Gachibowli, Financial District, Kondapur, or nearby metropolitan areas
- Online events with a clear Hyderabad community connection
- Publicly verifiable through a stable event link
- Scheduled in the future or currently active

Rejected content includes:

- Spam, scams, or misleading promotions
- Non-technical lifestyle, religious, dating, sports, medical, or general business events
- Events outside Hyderabad without a relevant Hyderabad community connection
- Children's-only classes or unrelated school programs
- Duplicate entries
- Pure course advertising with no meaningful community or event value

## Review process

Automated checks validate JSON syntax, schema shape, duplicate source identities, and deterministic tests. Maintainers also review:

- Whether the event is genuinely technology or startup related
- Whether the Hyderabad connection is accurate
- Whether dates and times are correct
- Whether the link is public and stable
- Whether the event duplicates an automated source record

Most submissions are reviewed within 24 to 48 hours.

## Code contributions

Before opening a pull request:

```bash
python -m pip install -r requirements.txt
pytest -m "not live"
python -m src.cli validate
```

Read [docs/architecture.md](docs/architecture.md) and [docs/adding-sources.md](docs/adding-sources.md) before changing the pipeline or adding a source adapter.

## Community standards

Be respectful and constructive. Do not intentionally submit false information, spam, malicious links, or promotional content unrelated to the Hyderabad technology community.
