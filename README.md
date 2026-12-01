# Internship Eligibility Screening & Audit Trail

A Python tool that helps internship applicants review eligibility requirements in job postings. It uses the OpenAI Responses API to extract **14 types of requirements** into structured JSON, checks those requirements against the source text and a local profile, and records the evidence behind each decision.

**The offline demo screens 11 fictional postings from 5 employers and produces 60 audit records.** The project includes two Power BI pages, five DAX measures, and 19 automated tests. [View the sample screening report](sample-report.md)

## How it works

1. **Extract.** A versioned prompt reads numbered posting excerpts and returns requirements and graduation windows with source line references. Replay mode uses saved extraction records.
2. **Validate.** Python checks the cited lines, restores explicitly stated dates and durations, and distinguishes internship seasons from graduation windows.
3. **Screen.** Local rules compare the extracted requirements with enrollment, availability, and other facts in the applicant profile. Unresolved conditions are flagged for review.
4. **Report.** The tool writes Markdown and JSON. Power Query loads the screening and evidence tables into Power BI, and DAX measures summarize outcomes.

In the **Quality Analytics Intern** example, the saved extraction misses the work term. The date validator reads the explicit start and end dates from lines L2 and L3 and restores the range. The report records that correction and flags the separate experience requirement for review because the sample profile leaves it unconfirmed. [See the example](sample-report.md#quality-analytics-intern)

## Run the offline demo

Download and extract the full project. It includes the prompts, fixtures, tests, configuration examples, and the Power BI Desktop project. [Download the complete project](internship-screening-audit-portfolio.zip)

Python 3.10 or later is required. The demo and tests use the Python standard library and can run without an API key.

```sh
python3 screen.py --mode replay --as-of 2030-11-30 --output build/demo
python3 -m unittest -v
```

The public examples use fictional employers, an illustrative applicant profile, and synthetic extraction records that reproduce common model errors. The example date is fixed to make the results reproducible. The tests cover date normalization, evidence references, graduation windows, simulated API responses, and Power BI data generation.

## Explore the Power BI report

Open `power-bi/Screening.pbip` in **Power BI Desktop for Windows** and select **Home → Refresh**. The project includes the offline demo data. [Microsoft Power BI Desktop documentation](https://learn.microsoft.com/en-us/power-bi/fundamentals/desktop-get-the-desktop)

- **Overview** filters by employer and screening outcome. It shows posting counts and graduation window recommendations.
- **Audit evidence** filters by posting, entry type, and outcome. It shows the rule, decision, and cited lines.

To update the report from a new screening run, regenerate the embedded tables with the command below. Reopen the project and refresh it in Power BI Desktop.

```sh
python3 power_bi.py build/demo/screening-results.json
```

## Screen your own postings

Copy the posting and profile examples into a local folder, fill in your own information, and set `OPENAI_API_KEY` in your environment. Live requests send the posting title, country, and numbered text to the API. Profile checks run locally. The sample posting input and applicant profile are in the archive’s `fixtures` folder.

```sh
python3 screen.py --mode live --as-of 2031-02-01 \
  --input local-data/jobs.json --profile local-data/profile.json --output build/live
```

Use `--model` or `OPENAI_MODEL` to select the model. Live mode saves extraction records with source and prompt hashes. To replay a batch, keep the original posting input and pass `--mode replay --replay build/live/extractions.json` with the same screening date and profile.

Each posting supplies a unique ID, title, source URL, country, review date, source coverage, and nonempty source lines. An optional employer name groups postings in Power BI. An optional `source_title` is cited as line L0. Body lines start at L1, and optional `line_context` tags identify dates and other relevant sections. When only excerpts are available, the tool treats an undocumented graduation window as unresolved unless the input records a separate review of that condition.

The Power BI base theme comes from the Microsoft Business Central samples and is redistributed with its license. The license is included in the archive.
