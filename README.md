# Internship Eligibility Screening & Audit Trail

A Python tool that helps internship applicants review eligibility requirements in job postings. It uses the OpenAI Responses API to extract **14 types of requirements** into structured JSON, checks those requirements against the source text and a local profile, and records the evidence behind each decision.

**The offline demo screens 18 composite Canadian internship and co-op postings across 8 anonymized employer groups and produces 87 audit records.** It covers 2027 winter, summer, and fall placements. [View the sample screening report](docs/sample-report.md)

[Python entry point](screen.py) · [Screening tests](test_screening.py) · [Power BI tests](test_power_bi.py) · [Power BI project](power-bi)

## How it works

1. **Extract.** A versioned prompt reads numbered posting excerpts and returns requirements and graduation windows with source line references. Replay mode uses saved extraction records.
2. **Validate.** Python checks the cited lines, restores explicitly stated dates and durations, and distinguishes internship seasons from graduation windows.
3. **Screen.** Local rules compare the extracted requirements with enrollment, availability, and other facts in the applicant profile. Unresolved conditions are flagged for review.
4. **Report.** The tool writes Markdown and JSON. Power Query loads the screening and evidence tables into Power BI, and DAX measures summarize outcomes.

In the **Workflow Automation Intern** example, the saved extraction misses the work term. The validator restores the start and end dates from lines L2 and L3. The required prompt automation experience still needs review because the sample profile leaves it unconfirmed. [See the example](docs/sample-report.md#workflow-automation-intern)

## Run the offline demo

Python 3.10 or later is required. The demo and tests use the Python standard library and can run without an API key.

```sh
python3 screen.py --mode replay --as-of 2026-12-01 --output build/demo
python3 -m unittest -v
```

The fixed screening date makes the report reproducible. With the fictional applicant profile, 8 postings meet the checked conditions, 6 need review, and 4 have a hard mismatch. [Demo postings](fixtures/jobs-canada-demo.json) · [Demo applicant profile](fixtures/profile-canada-demo.json) · [Replay records](fixtures/extractions-canada-demo.json)

### Demo data provenance

The demo combines patterns observed in public Canadian job ads and application forms. The excerpts are newly written, employer names are sector aliases, and all applicant details are fictional. The source links in the demo report point to the corresponding fixture records. The replay extractions were authored to exercise the screening and source-validation rules.

The references illustrate 12-week cohorts and graduation windows, 8-month work terms, applications that offer a choice of term lengths, transcript requirements, and part-time bilingual roles. The outcome counts describe this demo profile. [Amazon internship](https://www.amazon.jobs/en/jobs/10553947/software-development-engineer-intern-summer-2027-can) · [Teck co-op](https://jobs.teck.com/job/Business-Insights-Co-op/54584-en_US/) · [Kepler application](https://jobs.lever.co/kepler/5514238a-8301-49f1-8116-26d38ea0900c/apply) · [Beedie application](https://jobs.lever.co/beedie/1eb1d55c-e93e-4752-8a49-d94276067ea3/apply) · [SIA internship](https://job-boards.greenhouse.io/siainnovationsinc/jobs/5473532008)

## Explore the Power BI report

Open `power-bi/Screening.pbip` in **Power BI Desktop for Windows** and select **Home → Refresh**. The project includes the offline demo data. [Microsoft Power BI Desktop documentation](https://learn.microsoft.com/en-us/power-bi/fundamentals/desktop-get-the-desktop)

- **Overview** filters by employer and screening outcome. It shows posting counts and graduation window recommendations.
- **Audit evidence** filters by posting, entry type, and outcome. It shows the rule, decision, and cited lines.

To update the report from a new screening run, regenerate the embedded tables with the command below. Reopen the project and refresh it in Power BI Desktop.

```sh
python3 power_bi.py build/demo/screening-results.json
```

## Screen your own postings

Copy the posting and profile examples into a local folder, fill in your own information, and set `OPENAI_API_KEY` in your environment. Live requests send the posting title, country, and numbered text to the API. Profile checks run locally. [Posting input example](fixtures/jobs-canada-demo.json) · [Applicant profile example](fixtures/profile-canada-demo.json)

```sh
python3 screen.py --mode live --as-of 2026-12-01 \
  --input local-data/jobs.json --profile local-data/profile.json --output build/live
```

Use `--model` or `OPENAI_MODEL` to select the model. Live mode saves extraction records with source and prompt hashes. To replay a batch, keep the original posting input and pass `--mode replay --replay build/live/extractions.json` with the same screening date and profile.

Each posting supplies a unique ID, title, source URL, country, review date, source coverage, and nonempty source lines. An optional employer name groups postings in Power BI. An optional `source_title` is cited as line L0. Body lines start at L1, and optional `line_context` tags identify dates and other relevant sections. When only excerpts are available, the tool treats an undocumented graduation window as unresolved unless the input records a separate review of that condition.

The Power BI base theme comes from the Microsoft Business Central samples and is redistributed with its license. [Theme license](power-bi/Microsoft-theme-LICENSE.txt)
