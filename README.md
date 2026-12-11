# Paper to Recipe

Turns open-access research papers on bio-based packaging films into structured, reproducible recipes, and answers questions over them with every fact cited to its source paper.

![Process Flow](docs/figures/how_it_works.png)

**Status:** version 1. 300 papers read, 257 recipes extracted across starch, chitosan and alginate films.

**Live demo:** https://paper-to-recipe.streamlit.app

## What it does

Each paper is reduced to one recipe: the film the authors present as their best, with

- ingredients and amounts
- ordered process steps with temperature, time and pH
- measured properties (tensile strength, water vapour permeability, colour and more)
- what the paper leaves out, such as a missing volume or drying time

Every value carries the exact quote it came from, so it can be checked against the paper.

You can then ask questions such as:

| question | how it is answered |
|---|---|
| Which starch film stretches the most before breaking? | SQL ranking over measured values, compared within one unit |
| How do I make an edible film from fruit or vegetable waste? | search over the extracted recipes |
| Why does adding glycerol make films more flexible? | search over the papers' own text |
| What materials does this cover? | the project description plus live figures from the database |

## What it Looks like:
Ask a question about starch, chitosan or alginate films and get an answer with its sources.
![Main Screen](docs/figures/homepage.png)

Browse every extracted recipe, filtered by base polymer and keyword, and sorted by a measured property.
![Browse Recipes](docs/figures/browse_recipes.png)

## How it works
![Architecture](docs/figures/architecture.png)

```
PubMed Central XML
  → extract.py      Gemini + Pydantic schema: one validated recipe per paper, with quotes
  → build_db.py     SQLite: papers, recipes, ingredients, steps, properties, gaps,
                    full-text indexes, and paper text split into chunks
  → agent.py        LangGraph agent: route → sql / search / explain / about
                    → answer → citation check (retry once if a citation is wrong)
  → app.py          Streamlit: ask questions, or browse and filter every recipe
```

### Extraction

- Gemini returns JSON against a schema generated from Pydantic models; every field is required, so nothing is skipped silently.
- Validators enforce consistency: an in-scope paper has exactly one best recipe, with steps and ingredients, unless it records a critical gap.
- The prompt is a short set of general rules: values exactly as written, never calculated or converted; one sentence gives at most one step; only what the paper states.
- The best film is chosen in a fixed order: stated by the authors, reported in the abstract, best meets the paper's aim, or the main new formulation.

### Question answering

- **route**: a small structured-output call picks one of four routes.
- **sql**: the model fills a form (property, polymer, order, limit) with names that exist in the database; the code builds a parameterised query. Values are compared only within the most common unit, and doubtful values are left out of rankings.
- **search**: SQLite FTS5 finds the best-matching recipes and passes them to the model as text records.
- **explain**: FTS5 over paragraphs and tables from the papers, at most two per paper.
- **answer → check**: every fact must cite a paper. The code checks the citations and retries once with the problem attached. Notes that must appear, such as which values were left out, are printed by code rather than left to the model.

## Evaluation

A hand-labelled gold set of 15 papers (9 development, 6 test), graded with written rules.

| blind test (6 held-out papers) | recall |
|---|---|
| ingredients | 93% |
| steps | 95% |
| properties | 94% |
| values correct in matched fields | ~96% |

Prompt rules were revised after the test run. Scores after that revision are higher but no longer blind, so the table above reports the blind run. The current prompt was then simplified into general principles and checked on development papers for regressions. Full grading rules and results are in [docs/results.md](docs/results.md).

## Data cleaning

- **Units:** placeholders such as `dimensionless` or an empty string are stored as NULL; spelling variants are unified (`Mpa` → `MPa`, `µm` → `μm`). The original text is kept in `unit_raw`.
- **Scale factors:** values reported under table headers such as "WVP × 10¹⁰" lost their superscript in parsing. These were checked by hand and their units restated with the usual sign (`UNIT_FIXES` in `build_db.py`).
- **Doubtful values:** a value copied correctly but implausible, or reported differently in two places in the paper, is kept as written and flagged (`FLAGGED` in `build_db.py`). Flagged values are excluded from rankings and shown with a note.

## Project layout

| file | purpose |
|---|---|
| `schema.py` | Pydantic models and validators for one paper's extraction |
| `extract.py` | sends a paper to Gemini with the rules and saves the validated JSON |
| `build_db.py` | builds `data/recipes.db` from the extractions: tables, unit cleaning, flags, search indexes |
| `chunks.py` | splits each paper's XML into paragraph and table chunks, and searches them |
| `rag.py` | recipe search and answer writing |
| `sql_query.py` | ranking questions as safe, parameterised SQL |
| `agent.py` | the LangGraph agent joining the routes |
| `app.py` | Streamlit app: Ask and Browse tabs |
| `check_units.py` | lists units with a suspicious positive power of ten |
| `tests/` | schema tests |
| `evals/` | gold labels and comparison sheets |
| `docs/results.md` | evaluation details |

## Setup

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```powershell
git clone https://github.com/koustubhprem/paper-to-recipe
cd paper-to-recipe
uv sync
```

Create a `.env` file with your Gemini API key:

```
GEMINI_API_KEY=your-key-here
```

## Usage

```powershell
# extract one paper
uv run extract.py PMC7465515

# build the database from all extractions
uv run build_db.py

# ask a question from the command line
uv run agent.py "Which chitosan film has the highest tensile strength?"

# save the agent graph as an image
uv run agent.py --png

# run the app
uv run streamlit run app.py
```

Search and ranking can be tested without an API call:

```powershell
uv run rag.py "chitosan film with essential oil" --context
uv run sql_query.py --property tensile_strength --polymer chitosan --order highest
```

## Limitations

- Only the best film of each paper is stored, not every formulation.
- Values are as reported by the authors. Some papers contradict themselves; those values are flagged where found, but not every error is caught.
- Units differ between papers, especially for barrier properties, and are compared only within the same unit.
- Search is keyword-based, so a synonym the paper does not use may be missed.
- The citation check confirms that cited papers were retrieved, not that each fact matches its source exactly.
- The gold set has one annotator, and the blind test covers 6 papers.
- Sources are open-access papers; the mix of journals reflects what is openly available.

## Next

- an evaluation set for the question answering, with scores for route, retrieval, facts and citations
- embeddings and hybrid search
- tracing of tokens, latency and cost per call
- follow-up questions in the app
- more material families, starting with gelatin and pectin

## Licence

Code: MIT. Extracted data comes from open-access papers; each record links to its source.