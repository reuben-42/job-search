# job-search

Every 6 hours this reads the public GitHub internship lists, picks Summer 2027 jobs in Canada that fit,
opens each posting to save the details, adds them to the Job Tracker in Notion as **Found**, and sends
a Discord message about new jobs and upcoming deadlines.

## Set it up (about 15 minutes, once)

**1. Make this repository private.** Settings, General, then Change visibility at the bottom. After each run the
script saves `state.json` here, which lists the jobs it added to your tracker, and run logs show them too.

**2. Get a Notion token.** In Notion's Developer portal, open Connections and create an **internal** connection
called "Job finder" that uses an API token. Copy the token. Then open your Job Tracker page, choose ••• at the
top right, find **Add connections**, and pick "Job finder". It can only see pages you add it to.

**3. Get a Discord webhook.** In your own private server, open a channel's settings, then Integrations, then
Webhooks. Create one and copy its URL.

**4. Save both as secrets.** In the GitHub repository: Settings, Secrets and variables, Actions, New repository secret.

| Name | Value |
|---|---|
| `NOTION_TOKEN` | the Notion token |
| `DISCORD_WEBHOOK_URL` | the webhook URL |

Never put either one in a file, a commit or a chat.

**5. Test it.** Open the Actions tab, choose **Find jobs**, then **Run workflow**, and do these in order:

1. `test Discord` sends one hello message.
2. `dry run` reads your tracker and lists what it would add, without changing anything.
3. `real run` adds the jobs. The first one is long, because it opens every matching posting since the start date.

After that it runs by itself at about 2:23 and 8:23, morning and evening, Toronto time. GitHub can start it late.

## Using it

- New jobs appear in Notion under the **New finds** tab. Change a job's status to **To apply** if you want it, or **Not applying** if you don't.
- To add a job yourself, make a row, paste the **Posting link** and leave the status on **To apply**. The next run fills in what it can. It never changes something you typed.
- Each deadline gets two reminders: 3 days before and the day before.

## What it remembers

`start_date` in `config.yaml` is the earliest posting date it considers. `state.json` lists every job it has already added
or ruled out after opening, so later runs only open new ones. Don't delete `state.json`.

## Changing things

Everything adjustable is in `config.yaml`: job titles to keep or skip, US jobs, the start date, reminder timing and the lists.

## Good to know

- Some career sites block scripts or need a full browser. Those jobs are still added with their link, just without details.
- When a posting gives two deadlines, the earlier one is used and the other goes in Notes. Always confirm on the posting itself.
- If a run fails, open it in the Actions tab. The line marked `error` says what to fix.

## Run it on your computer

```bash
pip install -r requirements.txt pytest
python -m finder.main --dry-run
python -m pytest
```
