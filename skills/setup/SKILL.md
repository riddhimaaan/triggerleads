---
name: setup
description: Set up TriggerLeads. Choose offers and buying triggers, save search inputs and spend limits, add the keys of the user (Treg, Composio, Google PageSpeed) and make the Google Sheet for the leads. Use this skill when the user runs /triggerleads:setup, asks to set up or change TriggerLeads, adds or replaces a key, or connects a sheet.
argument-hint: "[the part to change, for example 'keys' or 'limits']"
allowed-tools: Bash(uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/tl.py" *), Read, Write
---

# TriggerLeads setup

## Language: ASD-STE100 (strict)
You must write all text for the user in ASD-STE100 Simplified Technical English. This includes questions, tables, reports, notes and drop reasons.
1. Use short, common words. Use one word for one meaning. Do not use idioms or slang.
2. Write one instruction or one fact in each sentence.
3. Keep a step to 20 words or fewer. Keep other sentences to 25 words or fewer.
4. Use the active voice. Write instructions in the imperative ("Run /triggerleads:setup").
5. Use the simple present, simple past or future tense. Do not use "-ing" words, except in technical names.
6. Put a condition before the action ("If the key is not set, add it").
7. Write a procedure as numbered steps, with one action in each step.
8. Put a WARNING or CAUTION before the step that it applies to.
9. Do not put more than 3 nouns together.
10. Keep technical names exactly as they are: commands, key names, trigger IDs, URLs, file paths and tool names.

## About TriggerLeads
TriggerLeads finds buying triggers for the offer of the user. Each trigger has a proof link and a date. The leads go into the Google Sheet of the user. The user gives their own keys and pays their own tool costs. Thus, always show the cost before you spend money.

In this skill, TL is this command. Use it exactly:

    uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/tl.py"

Run each TL command alone and exactly as written. Do not put a variable, a pipe or another command with it. Get all data from the TL output. Do not read the run files and do not use other tools for the data.

If `uv` is not installed, tell the user that TriggerLeads needs uv (https://docs.astral.sh/uv/). Ask before you install it.
The first command can take 1 minute, because uv downloads the Python packages of the engine.

If $ARGUMENTS names one part, do only that part. If not, do all the steps.

## 0. Current setup
Run `TL status`. If offers are set, show the summary. Ask what to change.

## 1. Offers
1. Run `TL recipes`. It shows the 4 offers and their triggers.
2. Ask which offers the user sells (AskUserQuestion, multiSelect).
3. Save the offers: `TL set --offers slug1,slug2`.

## 2. Triggers (one offer at a time)
1. Run `TL --json recipes --offer SLUG`.
2. Show a short table: ID, name, `plain`, cost level and `needs`.
3. Tell the user what the marks mean:
   - `$`: free, or almost free.
   - `$$`: paid for each run. It needs a Treg key. TL shows the cost before each run.
   - "(needs more review)": the trigger works, but Claude must review more of its rows.
4. Ask for the IDs to use, or "all".
5. If the user does not say "all", save the IDs: `TL set --triggers SLUG=ID,ID`.

## 3. Search inputs
Ask only for the inputs in the "Still needed" line of `TL status`:
- **YouTube niche keywords** (YouTube triggers and VE-4): 2 to 6 niches of the buyers, for example "real estate investing; fitness coach". Save them: `TL set --queries "a; b; c"`.
- **A list of business websites** (WD-1, WD-2): one website on each line. If the user pastes a list, write it to `sites.txt` in the data folder. `TL where` shows the data folder. Save the list: `TL set --sites PATH`. Do not make up websites.

## 4. Spend limits
1. Show the limits from `TL status`. The defaults are 1 USD for each run, 2 USD for each day and 40 USD for each month. A run stops at a limit.
2. Ask if the user wants different limits. Save them: `TL set --limit per_run=1 --limit per_day=2 --limit per_month=40`.
3. Tell the user that each run finds the contacts of all qualified rows. The paid part needs a yes each time.

## 5. Keys
Ask only for the keys that the triggers need.

| Key name | Use | Where to get it |
|---|---|---|
| `COMPOSIO_API_KEY` | Writes leads into the Google Sheet (free) | The API key of the Composio account. A Composio Connect key starts with `ck_`. A developer project key also works. Connect Google Sheets in that Composio account first. |
| `TREG_TOKEN` | Paid triggers ($$) and the email search | The API key from treg.to. Treg is prepaid. A few dollars are sufficient for many runs. |
| `PAGESPEED_KEY` | Speed scores for WD-2 (free) | Google Cloud console: enable "PageSpeed Insights API", make an API key, and limit the key to that API. |

WARNING: Do not show, repeat or log a key. Do not ask for a key in a way that shows it on the screen.

Give the user two ways to add a key. Recommend the first way.
1. **In their own terminal.** The key does not go into this chat. Give the exact command with the real plugin path: `uv run --quiet --script "<plugin path>/scripts/tl.py" key TREG_TOKEN`. The command asks for the key and does not show it. Then it saves and checks the key. Wait until the user says that it is done.
2. **In this chat.** First, tell the user that the chat history keeps all pasted text. Then save the key with a pipe, so that it does not show again: `printf '%s' 'THE_KEY' | TL key TREG_TOKEN`.

`TL key` checks the key with a free call. If the tool does not accept the key, TL does not save it. To check all keys, run `TL keys --test`.

## 6. Google Sheet
1. If there is no Composio key, tell the user that the leads go to CSV files. These files also work with Apollo or Clay. Go to step 7.
2. If the user has a TriggerLeads sheet already, run `TL sheet --use URL`.
3. If not, ask for a title (the default is "TriggerLeads"). Run `TL sheet --create --title "..."`.
4. The output shows the Google account that TL used. If it says that more than one Google account is connected, ask which email to use. Then run the command again with `--account EMAIL`.

## 7. End
1. Run `TL status` and show the result.
2. Tell the user the next steps. `/triggerleads:leads` finds leads. `/triggerleads:spend` shows the money spent.
