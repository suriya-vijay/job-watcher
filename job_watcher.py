"""Watch startup job boards and post new matching roles to Discord.

Environment variables:
  JOB_WEBHOOK_URL        Discord webhook URL. If unset, matches are only printed.
  POLL_INTERVAL_SECONDS  0 (default) = check once and exit; >0 = keep checking.
"""

import html
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

# (provider, company name, board token/slug)
BOARDS = [
    ("greenhouse", "Anduril", "andurilindustries"),
    ("greenhouse", "Redwood Materials", "redwoodmaterials"),
    ("greenhouse", "Fervo Energy", "fervoenergy"),
    ("greenhouse", "Antora Energy", "antora"),
    ("greenhouse", "Sila Nanotechnologies", "silananotechnologies"),
    ("greenhouse", "Lila Sciences", "lilasciences"),
    ("greenhouse", "Ursa Major", "ursamajor"),
    ("ashby", "Base Power", "base-power"),
    ("ashby", "Orbital Materials", "orbitalindustries"),
    ("ashby", "Saronic", "saronic"),
    ("pinpoint", "Impulse Space", "impulsespace"),
    ("greenhouse", "SpaceX", "spacex"),
    ("ashby", "Periodic Labs", "periodic-labs"),
    # The companies below have very large boards, so only their newest postings are read.
    ("workday", "NVIDIA", "nvidia.wd5.myworkdayjobs.com/nvidia/NVIDIAExternalCareerSite"),
    ("workday", "Samsung", "sec.wd3.myworkdayjobs.com/sec/Samsung_Careers"),
    ("eightfold", "Applied Materials", "careers.appliedmaterials.com/appliedmaterials.com"),
    ("apple", "Apple", "apple"),
    ("google", "Google", "google"),
    ("bcg", "BCG", "bcg"),
    # Not possible: Tesla, Bain and McKinsey block automated requests,
    # and TSMC has no feed that lists its newest jobs.
]

# Only student roles alert. Regex fragments, matched case-insensitively on whole words in the title.
INCLUDE = [
    r"intern(s|ship|ships)?", r"co-?ops?", "student",
    r"summer (associate|analyst|consultant)",
]
# Roles that cannot be taken: wrong degree level, or a term that is already filled
# (summer 2027 is taken; open terms are fall 2027, spring 2028, summer 2028 and fall 2028).
EXCLUDE = [
    r"ph\.?d", "doctoral", "postdoc(toral)?", "mba", "recruiter",
    "2026", r"(spring|summer|winter)\W*2027", r"2027\W*(spring|summer|winter)",
]
INCLUDE_RE = re.compile(r"\b(" + "|".join(INCLUDE) + r")\b", re.IGNORECASE)
EXCLUDE_RE = re.compile(r"\b(" + "|".join(EXCLUDE) + r")\b", re.IGNORECASE)

US_ONLY = True  # set to False to get roles in every country
US_COUNTRY_NAMES = {"us", "usa", "united states", "united states of america"}
US_STATES = (
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ "
    "NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC"
).split()
US_STATE_NAMES = (
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|"
    "Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|"
    "Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|"
    "New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|"
    "Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|"
    "West Virginia|Wisconsin|Wyoming"
)
US_TEXT_RE = re.compile(
    r"\b(USA|US|U\.S\.A?\.?|United States|" + US_STATE_NAMES + r")\b"
    r"|,\s*(" + "|".join(US_STATES) + r")\b"
)

SEEN_FILE = Path(__file__).with_name("seen_jobs.json")
TIMEOUT = 30
EMBEDS_PER_MESSAGE = 10  # Discord's limit
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}


def request(url, body=None):
    """GET the url (or POST the JSON body), with three attempts."""
    last_error = None
    for attempt in range(3):
        try:
            if body is None:
                response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
            else:
                response = requests.post(url, json=body, headers=HEADERS, timeout=TIMEOUT)
            response.raise_for_status()
            return response
        except requests.RequestException as error:
            last_error = error
            too_many = getattr(error.response, "status_code", None) == 429
            time.sleep((10 if too_many else 2) * (attempt + 1))
    raise last_error


def get_json(url, body=None):
    return request(url, body).json()


def embedded_json(page, marker):
    """Decode the JSON value that follows `marker` inside an HTML page."""
    start = page.index(marker) + len(marker)
    return json.JSONDecoder().raw_decode(page[start:].lstrip())[0]


def newest_only(jobs):
    """For sources read newest-first, a few pages deep.

    Only the newer half can alert. The older half is just remembered, so a job
    that moves up the list when another one is removed is not reported as new.
    """
    for job in jobs[len(jobs) // 2 :]:
        job["quiet"] = True
    return jobs


def fetch_greenhouse(token):
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs")
    return [
        {
            "id": job["id"],
            "title": job["title"],
            "location": (job.get("location") or {}).get("name"),
            "url": job["absolute_url"],
        }
        for job in data["jobs"]
    ]


def fetch_ashby(slug):
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
    return [
        {
            "id": job["id"],
            "title": job["title"],
            "location": job.get("location"),
            "countries": [
                ((place.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
                for place in [job] + (job.get("secondaryLocations") or [])
            ],
            "url": job.get("jobUrl") or job.get("applyUrl"),
        }
        for job in data["jobs"]
        if job.get("isListed", True)
    ]


def fetch_pinpoint(subdomain):
    data = get_json(f"https://{subdomain}.pinpointhq.com/postings.json")
    jobs = []
    for job in data["data"]:
        location = job.get("location") or {}
        place = ", ".join(p for p in (location.get("city"), location.get("province")) if p)
        jobs.append(
            {
                "id": job["id"],
                "title": job["title"],
                "location": place or location.get("name"),
                "url": job["url"],
            }
        )
    return jobs


def fetch_workday(board):
    host, tenant, site = board.split("/")
    jobs = []
    for page in range(10):  # 20 per page is Workday's maximum
        try:
            data = get_json(
                f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
                {"appliedFacets": {}, "limit": 20, "offset": page * 20, "searchText": ""},
            )
        except requests.RequestException:
            if not jobs:
                raise
            break  # rate limited part-way: the newest pages are enough
        time.sleep(1)
        for job in data["jobPostings"]:
            path = job.get("externalPath")
            if not path or not job.get("title"):
                continue
            place = job.get("locationsText") or ""
            if re.fullmatch(r"\d+ Locations", place):
                # Workday hides the places; the link names the first one, e.g. /job/US-CA-Santa-Clara/
                place = path.split("/")[2].replace("-", ", ") + " + more"
            jobs.append(
                {
                    "id": (job.get("bulletFields") or [path])[0],
                    "title": job["title"],
                    "location": place,
                    "url": f"https://{host}/en-US/{site}{path}",
                }
            )
        if len(data["jobPostings"]) < 20:
            break
    return newest_only(jobs)


def fetch_eightfold(board):
    host, domain = board.split("/")
    jobs = []
    for page in range(6):
        data = get_json(
            f"https://{host}/api/pcsx/search?domain={domain}&query=&location="
            f"&start={page * 10}&sort_by=timestamp"
        )
        positions = data["data"]["positions"]
        for job in positions:
            jobs.append(
                {
                    "id": job["id"],
                    "title": job["name"],
                    "location": "; ".join(job.get("locations") or []),
                    "url": f"https://{host}{job['positionUrl']}",
                }
            )
        if len(positions) < 10:
            break
    return newest_only(jobs)


def fetch_apple(_):
    jobs = []
    for page in range(1, 7):
        text = request(f"https://jobs.apple.com/en-us/search?sort=newest&page={page}").text
        raw = embedded_json(text, "window.__staticRouterHydrationData = JSON.parse(")
        results = json.loads(raw)["loaderData"]["search"]["searchResults"]
        for job in results:
            jobs.append(
                {
                    "id": job["positionId"],
                    "title": job["postingTitle"],
                    "location": "; ".join(place["name"] for place in job.get("locations") or []),
                    "countries": [place.get("countryName") for place in job.get("locations") or []],
                    "url": f"https://jobs.apple.com/en-us/details/{job['positionId']}",
                }
            )
        if len(results) < 20:
            break
    return newest_only(jobs)


def fetch_google(_):
    base = "https://www.google.com/about/careers/applications/jobs/results/"
    jobs = []
    for page in range(1, 5):
        text = request(f"{base}?sort_by=date&page={page}").text
        start = text.index("AF_initDataCallback({key: 'ds:1'")
        results = embedded_json(text[start:], "data:")[0] or []
        for job in results:
            jobs.append(
                {
                    "id": job[0],
                    "title": job[1],
                    "location": "; ".join(place[0] for place in job[9] or []),
                    "countries": [place[5] for place in job[9] or [] if len(place) > 5],
                    "url": f"{base}{job[0]}",
                }
            )
        if len(results) < 20:
            break
    return newest_only(jobs)


def fetch_bcg(_):
    jobs = []
    for page in range(6):
        text = request(
            f"https://careers.bcg.com/global/en/search-results?sortBy=Most%20recent&from={page * 10}"
        ).text
        data = (embedded_json(text, "phApp.ddo =").get("eagerLoadRefineSearch") or {}).get("data")
        if not data or data.get("jobs") is None:
            if not jobs:
                raise ValueError("BCG page had no job list")
            break  # a later page came back empty: the newest pages are enough
        results = data["jobs"]
        for job in results:
            jobs.append(
                {
                    "id": job["jobId"],
                    "title": job["title"],
                    "location": job.get("location"),
                    "countries": [job.get("country")],
                    "url": html.unescape(job.get("applyUrl") or "")
                    or f"https://careers.bcg.com/global/en/job/{job['jobId']}",
                }
            )
        if len(results) < 10:
            break
    return newest_only(jobs)


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "ashby": fetch_ashby,
    "pinpoint": fetch_pinpoint,
    "workday": fetch_workday,
    "eightfold": fetch_eightfold,
    "apple": fetch_apple,
    "google": fetch_google,
    "bcg": fetch_bcg,
}


def title_matches(title):
    return bool(INCLUDE_RE.search(title)) and not EXCLUDE_RE.search(title)


def in_us(job):
    """True if the job is in the US, or if its location does not say."""
    countries = [c for c in job.get("countries") or [] if c]
    if countries:
        return any(c.strip().lower() in US_COUNTRY_NAMES for c in countries)
    location = job.get("location") or ""
    if US_TEXT_RE.search(location):
        return True
    return "," not in location  # "City, Country" is foreign; a bare "Remote" or city is kept


def wanted(job):
    return bool(job["url"]) and title_matches(job["title"]) and (not US_ONLY or in_us(job))


def load_seen():
    try:
        return set(json.loads(SEEN_FILE.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return set()


def save_seen(seen):
    SEEN_FILE.write_text(json.dumps(sorted(seen), indent=0) + "\n", encoding="utf-8")


def send_alerts(webhook_url, jobs, heading):
    """Post one Discord message (up to 10 jobs). Raises if Discord rejects it."""
    payload = {
        "content": f"**{heading}**",
        "embeds": [
            {
                "title": job["title"][:256],
                "url": job["url"],
                "color": 0x2ECC71,
                "fields": [
                    {"name": "Company", "value": job["company"], "inline": True},
                    {"name": "Location", "value": job["location"] or "Not listed", "inline": True},
                    {"name": "Apply", "value": job["url"]},
                ],
            }
            for job in jobs
        ],
        "allowed_mentions": {"parse": []},
    }
    for _ in range(5):
        response = requests.post(webhook_url, json=payload, timeout=TIMEOUT)
        if response.status_code == 429:  # rate limited: wait as told, then retry
            try:
                wait = float(response.json().get("retry_after", 2))
            except ValueError:
                wait = 2
            time.sleep(min(wait, 30) + 0.5)
            continue
        response.raise_for_status()
        return
    raise RuntimeError("Discord kept rate limiting the webhook")


def check_once(webhook_url):
    """Check every board once. Returns False if alerts could not be delivered."""
    seen = load_seen()
    ok = True
    failed_boards = 0
    new_jobs = []

    for provider, company, token in BOARDS:
        board = f"{provider}:{token}"
        try:
            jobs = FETCHERS[provider](token)
        except Exception as error:  # one broken board must not stop the others
            print(f"::warning::{company}: could not fetch jobs ({type(error).__name__}: {error})")
            failed_boards += 1
            continue

        matches = [job for job in jobs if wanted(job)]
        seeded_marker = f"{board}:seeded"
        if seeded_marker not in seen:
            # First time we see this board: remember what is there, alert on nothing.
            seen.update(f"{board}:{job['id']}" for job in matches)
            seen.add(seeded_marker)
            print(f"{company}: {len(jobs)} jobs, seeded {len(matches)} matching (no alerts)")
            continue

        unseen = [job for job in matches if f"{board}:{job['id']}" not in seen]
        fresh = [job for job in unseen if not job.get("quiet")]
        seen.update(f"{board}:{job['id']}" for job in unseen if job.get("quiet"))
        for job in fresh:
            job["company"] = company
            job["key"] = f"{board}:{job['id']}"
        new_jobs.extend(fresh)
        print(f"{company}: {len(jobs)} jobs, {len(matches)} matching, {len(fresh)} new")

    for job in new_jobs:
        print(f"NEW  {job['company']} | {job['title']} | {job['location']} | {job['url']}")

    if new_jobs and not webhook_url:
        # Leave them unseen so they are alerted once the webhook is configured.
        print("::warning::JOB_WEBHOOK_URL is not set, so no Discord alerts were sent")
        ok = False
    else:
        total = len(new_jobs)
        messages = -(-total // EMBEDS_PER_MESSAGE)
        for start in range(0, total, EMBEDS_PER_MESSAGE):
            batch = new_jobs[start : start + EMBEDS_PER_MESSAGE]
            heading = f"{total} new matching role{'s' if total != 1 else ''}"
            if messages > 1:
                heading += f" (message {start // EMBEDS_PER_MESSAGE + 1} of {messages})"
            try:
                send_alerts(webhook_url, batch, heading)
            except Exception as error:
                # Not marked as seen, so the next run retries these.
                # Only the error type is printed: the message can contain the webhook URL.
                print(f"::error::Discord alert failed ({type(error).__name__})")
                ok = False
                break
            seen.update(job["key"] for job in batch)
            time.sleep(1)

    save_seen(seen)
    if failed_boards == len(BOARDS):
        ok = False
    return ok


def main():
    webhook_url = os.environ.get("JOB_WEBHOOK_URL", "").strip()
    interval = int(os.environ.get("POLL_INTERVAL_SECONDS", "0") or 0)

    if interval <= 0:
        return 0 if check_once(webhook_url) else 1
    while True:
        check_once(webhook_url)
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
