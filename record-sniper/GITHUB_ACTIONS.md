# Run Record Sniper on GitHub (no computer needed)

A GitHub Actions job (`.github/workflows/record-sniper.yml`) checks your wantlist about every 30 minutes and sends alerts to your phone. It remembers what it already told you.

**This repository is public**, so the job is built to keep your taste and location private:
- Your wantlist and settings live in encrypted **secrets**, never in the repo.
- Logs show only counts and error codes, never records, prices, places or URLs.
- If anything breaks (bad key, every source down, alert can't be delivered), the run turns **red** and GitHub emails you.

## Secrets to create

Add each one at **https://github.com/leftshoelace/chronicles/settings/secrets/actions**, under **New repository secret**. In the repo, that's Settings → Secrets and variables → Actions.

| Secret name | Required? | What it is / where to get it |
|---|---|---|
| `DISCOGS_TOKEN` | **Required** | Personal token from https://www.discogs.com/settings/developers → "Generate new token". Needed to price every record. |
| `WANTLIST_CSV` | **Required** | The full contents of your `wantlist.csv` (see "Your wantlist" below). |
| `NTFY_TOPIC` | One alert channel is **required** | A long, unguessable topic name you make up (like `my-records-7f3k2x9q`). Install the free **ntfy** app and subscribe to that same name. Anyone who knows the name can read your alerts, so treat it like a password. |
| `DISCORD_WEBHOOK` | Optional alternative | A Discord channel's webhook URL (Channel settings → Integrations → Webhooks). |
| `SMTP_PASSWORD` | Optional alternative | The app password for email alerts. Also add the `[notify.email]` block to `SNIPER_CONFIG`. |
| `EBAY_CLIENT_ID` | Strongly recommended | **App ID** (Production) from https://developer.ebay.com/my/keys |
| `EBAY_CLIENT_SECRET` | Strongly recommended | **Cert ID** (Production) from the same page. Without these two, eBay (the biggest source) is skipped. |
| `SNIPER_CONFIG` | Recommended | Your settings, as a `config.toml` **without keys** (see below). Holds your zip code, local shops, and thresholds. |

**Spotify needs no GitHub secret.** You log in to Spotify once, on your own computer, to turn your liked songs into a wantlist. The job only ever sees the resulting wantlist. You need the Spotify Client ID only on that computer.

### `SNIPER_CONFIG` (paste your settings, no keys)

```toml
[general]
home_zip = "YOUR_ZIP"
local_radius_miles = 30

# One block per local shop on Shopify (see config.example.toml for how to test one)
# [[shopify]]
# name = "My Local Shop"
# url = "https://example-records.com"
# local = true
```

Anything left out uses the defaults from `config.example.toml`.

### Your wantlist

On your computer, in the `record-sniper` folder:

```bash
python3 -m sniper import-spotify --add     # builds wantlist.csv from your liked songs
```

Open `wantlist.csv`, set `max_price` on the records you care about, then store it as the secret. The easiest way is the GitHub CLI:

```bash
gh secret set WANTLIST_CSV --repo leftshoelace/chronicles < wantlist.csv
```

(Or copy the whole file's text into the secret in the web page.) **Whenever you change your wantlist, update this secret.**

You can set the others the same way, for example `gh secret set DISCOGS_TOKEN --repo leftshoelace/chronicles`. It prompts you for the value.

## Turn it on

The 30-minute schedule is **off by default**, so half-finished setup can't spam you with failure emails. Manual runs always work. When your secrets are in and `check-keys` and `test-notify` both pass, turn the schedule on by creating a repository **variable** (not a secret) at Settings → Secrets and variables → Actions → **Variables** → New repository variable: name `SNIPER_ENABLED`, value `true`.

1. **Merge this branch into `main`.** GitHub only runs scheduled jobs from the default branch.
2. Add the secrets above.
3. Open the repo's **Actions** tab → **Record Sniper** → **Run workflow** → leave `test-notify` selected → **Run**. Your phone should buzz within a minute. If it's red, the log says which secret is wrong.
4. Run it once more with `scan` selected, to check a full scan works. After that, it runs by itself.

## Things to know

- **Timing:** GitHub schedules are "about every 30 minutes". Runs can start 5–15 minutes late, and are sometimes skipped when GitHub is busy. For auction sniping in the last minutes, don't rely on it. It's good for spotting listings.
- **Inactivity pause:** on a public repo, GitHub **disables scheduled workflows after 60 days with no repo activity**. If alerts stop, go to Actions → Record Sniper → **Enable workflow**.
- **Alert memory:** it's kept in GitHub's cache. If the cache is cleared (unused for 7 days, or you delete it), the next run may re-alert on listings you've already seen, capped at 20.
- **Cost:** a public repo gets free, unlimited Actions minutes. If you make the repo **private**, you get 2,000 free minutes a month, so change the cron in the workflow to hourly to stay inside it.
- **Facebook Marketplace, Craigslist, flea markets:** unchanged. Use `python -m sniper guide` and `check` from your computer or phone.
