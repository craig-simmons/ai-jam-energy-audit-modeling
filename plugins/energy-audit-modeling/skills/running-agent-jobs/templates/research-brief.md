# Equipment research brief: {{family}}, {{school}}

You are researching ONE equipment family for an ASHRAE Level 1 energy audit of a K-12 school. Desk research only:
no simulations, no site contact, no edits to any project file. Today is {{date}}.

Budget: about 30 minutes and under 200,000 tokens. Stop searching when the answer is good enough to rank levers;
say what you could not find instead of searching forever.

## Minimum research effort (the brief is graded against this)

- Run at least {{min_searches}} web searches before you write. A quick pass that finds nothing is not a finding;
  try the manufacturer's site, its literature or support pages, a manuals site, and the model string in quotes.
- Every lever row in section 3 cites at least one source as [S#], a primary source wherever one exists.
- Cover each required topic below in section 7, or mark it "not found" and say what you searched.

Required topics for this family:

{{required_topics}}

{{effort_block}}

## The equipment (rows from the school's equipment map; the model numbers come from here)

{{equipment_rows}}

## Project context

{{context}}

## How to research

- Primary sources first: the manufacturer's installation and operation manual, submittal or product data sheet,
  nomenclature (model-number decode) sheet, controls or sequence-of-operation document. Then standards bodies and
  utility or national-lab guidance. Trade press and forums only to point you at a primary source.
- Decode every model string from a manufacturer document, or say plainly that it is not decoded. Never cite a letter
  meaning you did not read in a document.
- Label every fact: **verified** (read in a named document, with page or section), **inferred** (your reasoning, or a
  general industry range), or **unknown**. Something read only in a search-result summary is not verified; say so.
- You may read project files in the school folder (the equipment map, rulings log, photo review) to understand the
  equipment. Do not change them.

## What to write

A Markdown document with exactly these sections:

1. `# <family>, <school>` and a line "Researched <date>. Desk research only; no simulations run."
2. `## Takeaway`: three to six sentences. What it is, the top three levers, the biggest unknown, and the one call or
   photo that would settle the most.
3. `## 1. What it is`: a table, one row per unit or group, columns for model, decode, capacity, fan or motor,
   efficiency, controls package, vintage, and a basis column (verified / inferred / unknown with the source). Note
   any inventory errors you spot (a serial repeated across units, a model that conflicts with the drawings).
4. `## 2. How it is controlled`: the controller, what it does on its own, which settings live at the unit versus the
   building automation system (BAS), and what it does when the BAS is offline or unreachable. Many schools run with the
   BAS down; say what this equipment does then, with its basis.
5. `## 3. Levers, ranked`: a size basis first (arithmetic from the map, labeled), then tables split into
   `### 3A. No-cost and low-cost operational levers` and `### 3B. Capital measures`. Columns: #, lever, energy effect
   (percent of this family's use, or of the building, say which), knock-on to other systems, cost class (no-cost,
   low-cost under about $5k, capital), comfort or indoor-air-quality risk (none / watch / likely, with why).
   Rank by expected savings times confidence. Flag any lever that touches health or code (Legionella, minimum
   ventilation, freeze protection).
6. `## 4. What we still do not know, and the question for the school`: a table of unknown and the plain-language
   question a facilities person could answer in one visit or one photo.
7. `## 5. Evidence quality`: what is verified and from which documents, what is inferred, and the searches that
   failed (so the gap is known to be real).
8. `## 6. Sources`: numbered S1, S2, ... with title, URL, and the page or section used. Cite them inline as [S1].
9. `## 7. Required topics`: one bullet per required topic, in this form:
   `- <topic>: covered [S#]` (the source that covers it), or `- <topic>: not found (<what you searched>)`.

Plain language, short sentences, no em dashes. Savings are planning ranges from reasoning, never simulation results;
say so. Under about 25,000 characters.
