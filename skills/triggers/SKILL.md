---
name: triggers
description: Show or change the TriggerLeads buying triggers for each offer, with what each trigger means, what it costs and what it needs. Use this skill when the user runs /triggerleads:triggers, asks which triggers there are or what a trigger does, or wants to turn triggers on or off.
argument-hint: "[offer slug or trigger ID]"
allowed-tools: Bash(uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/tl.py" *)
---

# TriggerLeads triggers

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

1. Run `TL status` to see the triggers that are picked now. Run `TL --json recipes` to see all triggers for each offer.
2. If $ARGUMENTS names an offer or a trigger ID, show only that offer or trigger.
3. Show one table for each offer: ID, name, `plain`, cost level, `needs`, and if the trigger is picked. Tell the user what the marks mean:
   - `$`: free, or almost free.
   - `$$`: paid for each run. TL shows the cost before each run.
   - "(needs more review)": the trigger works, but Claude reviews more of its rows.
4. If the user wants changes, save them: `TL set --triggers OFFER=ID,ID`. Give the full list for that offer.
5. If the user adds a trigger from an offer that they do not sell, TL adds that offer too. Tell the user.
6. Run `TL status` again. If it shows "Still needed" or a missing key, tell the user what is missing. Offer `/triggerleads:setup`.
