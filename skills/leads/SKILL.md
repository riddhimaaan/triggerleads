---
name: leads
description: Find new leads with TriggerLeads. Run the buying-trigger search for an offer, review the rows that need a decision, find the contacts of each qualified company, and deliver the ready leads (with proof links, dates and contacts) to the Google Sheet or to CSV files of the user. Use this skill when the user runs /triggerleads:leads, or asks for new leads, a trigger run or the delivery of a run.
argument-hint: "[offer slug] [trigger IDs]"
allowed-tools: Bash(uv run --quiet --script "${CLAUDE_PLUGIN_ROOT}/scripts/tl.py" *), Read
---

# Find leads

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

- **Accuracy is more important than the number of leads.** Each lead must have a real trigger, a proof link and a date. If you are not sure about a row, drop it. Do not guess a website, a person or an email. Do not add facts to a row.
- **Do not spend money without a yes from the user.** A free run can start immediately. If a run costs money, show the estimate and wait for a yes.

## 1. Check the setup
1. Run `TL status`. If TriggerLeads is not set up, offer `/triggerleads:setup` and stop.
2. Select the offer. Use the offer in $ARGUMENTS, or the only offer of the user. If there are more offers, ask (AskUserQuestion).
3. If $ARGUMENTS has trigger IDs, give each ID to the run as `--trigger ID`. If not, the run uses the triggers from the setup.

## 2. Show the cost first
1. Run `TL run --offer SLUG --dry-run`. Add each `--trigger`. This command calls no tool.
2. The output shows the triggers that will run, notes (skipped triggers, missing inputs or keys) and the estimate.
3. If the estimate is 0 USD, tell the user that the run is free. Continue to step 3.
4. If the estimate is more than 0 USD, show the usual cost, the maximum cost and the per-run limit.
5. Ask (AskUserQuestion): "Run it" / "Run only the free triggers" / "Cancel".
6. For "Run only the free triggers", give the IDs of the free triggers with `--trigger`.

## 3. Run
1. Run `TL run --offer SLUG [...]` with `run_in_background: true`. A run takes 1 to 10 minutes. The progress goes to stderr.
2. When the run is complete, show its summary: the leads for each trigger, Hot/Warm/Cold, the cost and the run ID.
3. A company row without a website shows as "website not found". TL does not keep these rows. Give only their number.

## 4. Review the rows "for Claude to review"
These rows need your decision before TL can deliver them. The review costs no tool money, but it uses Claude usage. If there are more than 100 rows, tell the user. Ask if you must review all rows or only the first 50. TL does not deliver rows that are not reviewed.

1. Get a batch: `TL judge --run RUN_ID --max 40`. The list shows the rules of each trigger one time. Then it shows one line for each row.
2. Examine each row against each rule. Use the data on the line:
   - Keep a row only if it clearly meets the trigger. If not, drop it with a short reason (a few words).
   - If a rule tells you to flag a row, keep the row with a note: `--note 32:"outbound tool: also a competitor"`. The note shows in the sheet.
   - If the website of a row is clearly not the site of the company (a link page, a store, a big platform), drop the row. A wrong website gives wrong contacts.
   - Use your own knowledge for clear cases (a big public company, a staffing agency, a well-known brand).
   - If a rule tells you to open an image (TH-2 `thumbnail_image`), open it with the Read tool.
   - Open a proof link (WebFetch) only if you cannot decide without it. Do this rarely.
3. Save the decisions for the batch: `TL judge --run RUN_ID --keep 3,5,8 --drop 4:"staffing agency" --drop 9:"over 200 staff" --note 6:"flag text"`.
4. Do steps 1 to 3 again until the output says 0 left, or until the agreed number is done.

## 5. Find the contacts
TL finds contacts for each qualified row. First, it gets free data from the website and the channels. Then, for each row with a website, a paid Treg search finds a person and an email.

1. Run `TL enrich --run RUN_ID --dry-run`. The dry run spends no money.
2. If the output says "Nothing to enrich", go to part 6 (Deliver).
3. If the paid part costs 0 USD, or the output has a note that there is no Treg key, run `TL enrich --run RUN_ID --free`. Go to part 6 (Deliver).
4. Show the number of rows, the usual cost and the maximum cost.
5. Ask (AskUserQuestion): "Find contacts" / "Use only the free contact data" / "Cancel".
6. For "Find contacts", run `TL enrich --run RUN_ID`.
7. For "Use only the free contact data", run `TL enrich --run RUN_ID --free`.
8. For "Cancel", go to part 6 (Deliver). The rows go into the sheet without contacts.

Tools find and check the emails. Do not guess, make or change an email or a name.

## 6. Deliver
1. Run `TL deliver --run RUN_ID --dry-run`.
2. Run `TL deliver --run RUN_ID`. TL adds only ready rows, with Hot rows first. TL never adds a lead a second time.
3. If no sheet is connected, add `--csv` to the two commands. TL then writes CSV files in the data folder.

## 7. Report
Give the user a short report:
- The number of leads added, the number of Hot leads, and the location (the sheet link or the CSV path).
- The number of rows with "website not found". Do not explain each row.
- The contacts: the number of rows for each label.
  - **Verified**: a tool checked the email, and the email can receive mail.
  - **Risky**: the domain accepts all emails, or the result is not known. The email can bounce.
  - **Not found**.
- The cost of the run and the cost of the contact search, each with its estimate.
- The "Best Hot rows" from the deliver output: the company, why now, and how to reach them.
