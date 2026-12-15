# Job watcher

Checks company job boards every 5 minutes on GitHub Actions and posts new matching roles to a Discord channel.

## Setup

1. **Create a Discord webhook.** In Discord: channel settings → Integrations → Webhooks → New Webhook → Copy Webhook URL.
2. **Push this folder to a GitHub repository.** Use a **public** repository: Actions minutes are free there. A private repository would use more than the free 2,000 minutes a month at this schedule.
3. **Add the secret.** In the repository: Settings → Secrets and variables → Actions → New repository secret.
   - Name: `JOB_WEBHOOK_URL`
   - Secret: the webhook URL from step 1
4. **Run the first seed.** Actions tab → Job watcher → Run workflow. This first run records the roles that are already posted and sends no alerts. It commits the result to `seen_jobs.json`.

From then on the workflow runs by itself and alerts only on roles it has not seen before.

## Changing what it watches

Edit the lists at the top of `job_watcher.py`:

- `BOARDS`: the companies. A newly added company is seeded silently on its first run.
  A company must use a system the script can read: Greenhouse, Ashby, Pinpoint or Workday. Apple, Google, BCG and Applied Materials have their own readers.
- `INCLUDE` and `EXCLUDE`: the title keywords. They are set to internships and co-ops only, and they skip terms that are already filled.
- `US_ONLY`: set to `False` to get roles in every country.

## Running it locally

```
pip install -r requirements.txt
python job_watcher.py
```

Without `JOB_WEBHOOK_URL` set, it prints new matches instead of sending them. Set `POLL_INTERVAL_SECONDS` to a number above 0 to keep it running and re-checking.

## Notes

- For the very large boards (NVIDIA, Samsung, Applied Materials, Apple, Google, BCG) only the newest postings are read on each run.
- Apple, Google and BCG are read from their web pages, not from a published feed. If one of them changes its page, that company stops working and the run log shows a warning for it.
- Tesla, Bain, McKinsey and TSMC are not monitored: their sites block automated requests or have no usable feed.
- GitHub can delay scheduled runs by several minutes when it is busy.
- If a board cannot be fetched, the run log shows a warning and the other boards continue. If an alert fails to send, the run is marked failed and the missed roles are retried on the next run.
