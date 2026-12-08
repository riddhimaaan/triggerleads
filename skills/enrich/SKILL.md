---
name: enrich
description: Find the contacts of the qualified rows of a TriggerLeads run again, for example for a run that was delivered without contacts. Free website data first, then a paid search for a person and a checked email for each row with a website. Show the cost and get a yes first. Use this skill when the user runs /triggerleads:enrich, or asks to find emails or contacts for leads.
argument-hint: "[run ID]"
allowed-tools: Bash(uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/tl.py" *)
---

# Find contacts for a run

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

## Main rules
In this skill, TL is this command: `uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/tl.py"`
Run each TL command alone and exactly as written. Do not put a variable, a pipe or another command with it. Get all data from the TL output. Do not read the run files and do not use other tools for the data.

WARNING: This step spends money from the Treg balance of the user. Do not run it before you show the cost and get a yes.

Tools find and check the emails. Do not guess, make or change an email or a name.

`/triggerleads:leads` finds the contacts before it delivers. Use this skill for a run that has rows without contacts, for example a run delivered before the contact search.

## 1. Select the run
1. If $ARGUMENTS has a run ID, use it (`--run ID`). If not, TL uses the last run.
2. TL uses all qualified rows of the run. The user does not select rows.

## 2. Show the cost first
1. Run the dry run: `TL enrich --dry-run`. Add `--run ID` if selected. The dry run spends no money.
2. If the output says "Nothing to enrich", tell the user and stop.
3. If the output has a note that there is no Treg key, run `TL enrich --free`. Tell the user that a Treg key gives a person and an email. Offer `/triggerleads:setup`. Go to part 4 (Report).
4. Show the number of rows, the usual cost and the maximum cost.
5. Ask (AskUserQuestion): "Find contacts" / "Use only the free contact data" / "Cancel".

## 3. Run
1. For "Find contacts", run the same command without `--dry-run`. The command stops at the spend limits of the user.
2. For "Use only the free contact data", run the same command with `--free` and without `--dry-run`.

## 4. Report
- The results for each label:
  - **Verified**: a tool checked the email, and the email can receive mail.
  - **Risky**: the domain accepts all emails, or the result is not known. The email can bounce. Tell the user this clearly.
  - **Not found**.
- The real cost and the estimate.
- If a sheet is connected: TL updated the rows that are in the sheet. If the rows are not in the sheet yet, run `TL deliver --run ID`.
- The notes, for example a stop at a limit or an empty Treg balance. If the balance is empty, the user can add money at treg.to.
