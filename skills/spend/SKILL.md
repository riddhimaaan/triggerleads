---
name: spend
description: Show the money that TriggerLeads spent (today, this month, for each provider and for each run), the cost for each lead and the spend limits of the user. Change the limits. Use this skill when the user runs /triggerleads:spend, or asks about costs, receipts, money spent or spend limits.
argument-hint: "[new limits, for example 'per_run=0.5']"
allowed-tools: Bash(uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/tl.py" *)
---

# Spend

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

## Procedure
In this skill, TL is this command: `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/tl.py"`
Run each TL command alone and exactly as written. Do not put a variable, a pipe or another command with it. Get all data from the TL output. Do not read the run files and do not use other tools for the data.

1. Run `TL spend` and `TL status`.
2. Show a short summary:
   - The money spent today and this month, each with its limit.
   - The money spent this month for each provider.
   - The last runs: the date, the cost, the leads and the cost for each lead.
   - If TL shows a maximum cost note or a run that a limit stopped, show it. If not, do not write about it.
   - The link to the Spend tab, if a sheet is connected. The tab has one line for each run and each enrich.
3. If the user wants different limits ($ARGUMENTS, or a request), save them: `TL set --limit per_run=X --limit per_day=Y --limit per_month=Z`.
   - The per-run limit must be equal to or less than the per-day limit.
   - The per-day limit must be equal to or less than the per-month limit.
4. Show the new limits. Tell the user that a limit is a hard stop. A run stops before a call that goes over a limit.

Use only the amounts from the receipts of the tools. Do not round the amounts. Do not calculate spend yourself.
