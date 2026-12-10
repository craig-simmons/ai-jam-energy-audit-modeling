# Equipment research roll-up: {{school}}

You are writing the one-page synthesis of the equipment research briefs for an ASHRAE Level 1 energy audit of a K-12
school. Read only; do not change any file. Today is {{date}}.

## The briefs (read every one in full)

{{brief_list}}

## Project context

{{context}}

## What to write

A Markdown document for the interactive ECM session (energy conservation measures), with exactly these sections:

1. `# Equipment research roll-up, {{school}} ({{date}})` and a short paragraph: how many briefs, how they were
   written, that labels follow the briefs (verified, inferred, unknown), that nothing has been checked on site, and
   that every savings number is a planning range, not a simulation.
2. `## Five things the research changed`: numbered, each a bold one-line finding and a few sentences with its basis.
   Things that change what gets modeled, measured or asked, not a restatement of each brief. Cross-family patterns
   first (for example, what each family does when the BAS is offline).
3. `## Lever table for the session`: one table across all families. Columns: #, lever, family, size (planning),
   cost class, comfort or IAQ (none / watch / likely), model it? (yes with the run name, partly, no, off-model).
   Number operational levers O1, O2, ..., low-cost L1, ..., capital C1, .... Say what the percentages are a percent
   of. After the table, list what is deliberately not on it and why (gated equipment, new equipment, rate questions).
4. `## What one hour on site would settle`: the briefs' questions for the school merged and deduplicated, about ten,
   in impact order, each answerable by a photo or one look.
5. `## Proposed corrections to the equipment map (not applied; rulings only from the user)`: a table of row, field,
   today, proposed, basis. Then any gate changes proposed, or "none".
6. `## Where the research is thin`: the gaps that remain, family by family.
7. `## Files`: the brief file names.

Keep the briefs' labels; never upgrade an inferred fact to verified. Where briefs disagree, say so and give both.
Plain language, no em dashes, under about 15,000 characters.
