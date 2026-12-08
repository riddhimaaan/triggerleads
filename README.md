# TriggerLeads

TriggerLeads finds companies and creators at the time when they are likely to buy. Each lead has a proof link and a date. TriggerLeads is a Claude Code plugin. It puts the leads into your own Google Sheet.

- **You use your own keys.** Most triggers are free. The paid triggers use your own Treg balance.
- **You see the cost first.** Each run shows an estimate before it starts. It stops at your spend limits and it keeps a receipt.
- **Accuracy is more important than the number of leads.** TriggerLeads drops a lead that has no proof. It never guesses a website or an email. Each contact has a label: Verified, Risky or Not found.
- **Claude uses simple English.** When Claude uses this plugin, it writes in ASD-STE100 Simplified Technical English. (This is a close match to STE, not a certified STE text.)

## What it finds

There are 4 offers and 20 buying triggers:

| Offer | Triggers (examples) |
|---|---|
| YouTube video editing | no new video for 3 or more weeks, views drop, just passed 10k or 100k subscribers, job post for a video editor, founder posts videos on LinkedIn but has no YouTube |
| YouTube thumbnails | views under 10% of subscribers, one video got many views and then views fell back, plain thumbnails, asks for thumbnail feedback on X or Reddit |
| Cold email agency | job post for a first SDR, new lookalike sending domains, launched on Product Hunt, new VP Sales, founder asks how to get first customers |
| Web design | footer copyright 2 or more years old, slow on phones, raised Series A but still on Wix, new name or new logo, "coming soon" page |

To see all triggers, with what each trigger means and what it needs, run `/triggerleads:triggers`.

## How a run works

1. **Find.** Each trigger searches its sources: YouTube, job boards, Product Hunt, Google News, lists of new domains, company websites, and X, Reddit and LinkedIn through Treg.
2. **Website.** Each company row must have a website. If TriggerLeads cannot find the website, it drops the row and counts it as "Website not found". Creator triggers (VE-1, VE-2, VE-3, VE-4, VE-6, TH-1, TH-2, TH-3, TH-4) keep rows without a website, because the channel is the contact point.
3. **Check.** Each row must have a proof link and a date in the time window of the trigger. Claude reviews the rows that need a decision (for example, "is this a staffing agency?"). TriggerLeads keeps a record of each lead that Claude drops for 90 days. Claude does not review that lead again.
4. **Score.** Each row gets a score: Hot, Warm or Cold. The score uses the strength of the trigger, the age of the trigger, and other triggers for the same company.
5. **Contacts.** TriggerLeads finds contacts for each qualified row. First, it gets free data from the website and the channel: public emails, contact pages, LinkedIn, X and Instagram. Then, for each row with a website, a paid Treg search finds a person and a checked email. You see the cost first, and this part runs only after your yes. You can also use only the free data.
6. **Deliver.** Ready rows go into your sheet, with Hot rows first and with their contacts. TriggerLeads never delivers a lead two times.

## Install

You need Claude Code and [uv](https://docs.astral.sh/uv/). The first time the plugin runs, uv installs Python and the packages of the engine.

```
/plugin marketplace add riddhimaaan/triggerleads
/plugin install triggerleads@triggerleads-marketplace
```

Then run `/triggerleads:setup`.

## Commands

| Command | What it does | Cost |
|---|---|---|
| `/triggerleads:setup` | Select offers and triggers, search inputs, spend limits and keys. Make the sheet. | free |
| `/triggerleads:triggers` | Show or change the triggers that run | free |
| `/triggerleads:leads` | Run the triggers, review rows, find contacts, deliver to the sheet | free, or the estimate that you see first |
| `/triggerleads:enrich` | Find the contacts of a run again, for example a run delivered without contacts | paid part after you agree |
| `/triggerleads:spend` | Show the money spent today, this month, for each provider and for each run. Change the limits. | free |

## Keys

TriggerLeads asks only for the keys that your triggers need.

| Key | Use | Cost | Where to get it |
|---|---|---|---|
| Composio (`COMPOSIO_API_KEY`) | Writes leads into your Google Sheet | free | Your Composio account. A Composio Connect key (`ck_...`) and a developer project key both work. Connect Google Sheets in Composio first. |
| Treg (`TREG_TOKEN`) | Paid triggers (`$$`) and the email search | prepaid, you pay for each call | [treg.to](https://treg.to) |
| Google PageSpeed (`PAGESPEED_KEY`) | Speed scores for WD-2 | free | Google Cloud console: enable "PageSpeed Insights API", make an API key, and limit the key to that API |

If there is no Composio key, TriggerLeads writes the leads to CSV files. These files also work with Apollo or Clay.

**Where the keys are.** The keys are in `~/.triggerleads/keys.env`. Only you can read this file. TriggerLeads never shows or logs a key, and never writes a key into run files or into the sheet. The safest way to add a key is in your own terminal. Then the key does not go into the chat:

```
uv run --quiet --script ~/.claude/plugins/.../triggerleads/scripts/tl.py key TREG_TOKEN
```

`/triggerleads:setup` shows you the exact path. The command asks for the key and does not show it on the screen. It checks the key with a free call. It saves the key only if the key works.

## Costs and limits

- Before a run: you see the usual cost and the maximum cost for each tool.
- During a run: TriggerLeads records each paid call. It does not make a call that can go over your limit.
- Limits: the defaults are $1 for each run, $2 for each day and $40 for each month. Change them with `/triggerleads:setup` or `/triggerleads:spend`.
- After a run: you get a receipt. The **Spend** tab of the sheet gets one line for each run and each enrich, with the cost for each lead.

Usual costs: a run of all paid triggers costs about $0.22. A person and an email for one company cost $0.008 or less. A tool that finds nothing costs nothing.

## The sheet

Each offer has its own tab, with these columns:

Heat · Delivered · Trigger · Company / channel · Why now · Proof · Trigger date · Website · How to reach · Contact · Person · Email · Other ways · Notes · Lead ID · Run

- The **Seen** tab lists each lead that TriggerLeads delivered. Thus, no lead goes into the sheet two times.
- The **Spend** tab has one line for each run and each enrich.
- If you run `/triggerleads:enrich` for rows that are already in the sheet, TriggerLeads updates the contact cells of these rows.
- A sheet made by an older TriggerLeads version has other columns. Make a new sheet with `/triggerleads:setup`.
- TriggerLeads writes all cells as plain text. Thus, scraped text that starts with `=` cannot run as a formula.

## Permissions

The skills pre-approve only one command: the engine of the plugin (`uv run --quiet --script "<plugin>/scripts/tl.py" ...`). To approve this command outside the skills too, add this to `.claude/settings.json`:

```json
{ "permissions": { "allow": ["Bash(uv run --quiet --script *triggerleads*)"] } }
```

Each step that spends money also needs your yes in the chat. Your permission settings do not change this.

## Your data

All data stays on your computer, in `~/.triggerleads/`: your settings (`my-profile.yaml`), keys, the spend ledger, run files and CSV files. To use a different folder, set `TRIGGERLEADS_HOME`. If you remove the plugin, this folder stays. Thus, your spend history and your Seen list stay.

## Problems

- **"skipped. It needs a Treg key"**: add a Treg key with `/triggerleads:setup`, or run only the free triggers.
- **"YouTube triggers skipped: there are no niche keywords"**: add niches with `/triggerleads:setup`.
- **Treg 402**: your Treg balance is empty. Add money at treg.to.
- **More than one Google account**: `/triggerleads:setup` asks which email the sheet must use.
- **Check the engine**: run `uv run --script <plugin>/scripts/tl.py check` and `... keys --test`.

## For developers

```
uv run --python 3.12 --with pyyaml python -m unittest discover -s tests
uv run --script scripts/tl.py --help
```

- Each trigger is a YAML recipe in `recipes/`. The offers are in `offers/`.
- The prices are in `prices/treg.yaml`. The engine does not make a paid call that has no price.
- The engine is in `engine/`. The skills are in `skills/`.

## License

MIT
