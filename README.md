# The Spec Is the Exam

**The spec is the exam.**

| Try it | Code | Demo video |
| --- | --- | --- |
| No hosted demo. [Run it locally](#run-it-locally). | [GitHub](https://github.com/sorairodesk/spec-is-the-exam) | TBD |

A web app for a programming-course project (Python, a small library-lending program). The student's own specification is the answer sheet. Midway, a rule changes, and the student has to direct the change. The goal is to assess that direction, not to detect who typed the code.

The classes, names and data in the demo are synthetic.

## How it works

| Step | Student | What the app keeps |
| --- | --- | --- |
| 1 | Writes a short spec (requirements and acceptance criteria) and decisions | Format-check results and a requirement-to-code trace |
| 2 | Submits code and tests (folder, ZIP or public GitHub URL), then freezes Part 1 | Exact version (commit SHA), contract-test results |
| 3 | Sees one rule change, for example late fees start for new loans (three free days, then 100 yen a day, up to 1,000 yen a book) while books already on loan stay free | |
| 4 | Predicts what changes and what stays, then revises spec, code and tests, and uploads slides | Tests for the new rule and for unchanged behavior |
| 5 | Quick check: one line of the code is changed; what happens now? | Changed code is actually run |
| 6 | Books a slot: 5 minutes of slides, 5 minutes of questions | Professor's record |

The professor gets a one-row-per-student list, a page per student, a booking schedule and a points page, and makes the final decision.

The format checks (F01 to F14) are deterministic. They check the form of a spec, not whether its meaning is right.

## Built as a working tool

- Google sign-in (implemented; see the note under [Run it locally](#run-it-locally))
- Submit by folder, ZIP or public GitHub URL
- Isolated test runs with no network
- Oral exam booking, with Zoom links the professor adds
- Adjustable point values, until the first student freezes Part 1
- Zero Python package dependencies

## Grading (100 points: Part 1 is 40, Part 2 is 60)

| Item | Points | Who decides |
| --- | --- | --- |
| Behavior: contract tests, new-rule tests, unchanged-behavior tests | 20 | Machine |
| Spec: trace links (10), spec revision (5) | 15 | Machine (links), professor (revision) |
| Written: stack rationale, design intent | 20 | Professor, with an AI fact check of the answer |
| Change handling: prediction (10), decision at the change (5) | 15 | Machine (prediction), professor (decision) |
| Quick check | 10 | Machine; the free-text question is scored by the professor |
| Slides | 10 | Professor |
| Oral | 10 | Professor |

- For the two written answers, the professor can open an AI check. The answer is split into claims about the submitted code, and the AI gives each claim a verdict (Supported, Contradicted or Unverifiable) with the file and lines it relies on. The professor decides the points.
- The program, not the AI, checks that the cited lines exist in the frozen submission. A claim with no matching citation is shown as Unverifiable. This proves that the quoted lines are real, not that the AI judged them correctly.
- The check never becomes points. The professor chooses Right, Partly or Wrong, and can do so when no check is available. The app records which check was on screen.
- **The app does not call an AI while grading.** The checks in the demo were created once, by having Claude read the demo code, and are replayed from stored files. An answer or code without a stored result shows "No AI check available".
- **Generated code in the demo is also a replay** of stored files (reference implementations). It is not newly generated.
- The professor can change the seven item weights only before any student has frozen Part 1, and they must total 100.

## Run it locally

Requires Python 3.12 or later and a full git clone (the demo reads course materials from a pinned commit). There are no Python package dependencies.

To look at the screens without podman (no student code is executed):

```sh
# DATA is a new private directory for this run. The server starts only if mktemp succeeds.
DATA="$(mktemp -d)" &&
PYTHONPATH=src python3 -m n1.api.serve --data "$DATA" --port 8765 --runner fake
```

The server stays in the foreground. In another terminal, check that it is up:

```sh
curl http://127.0.0.1:8765/healthz   # {"ok": true}
```

To keep the data, pass a directory under your own home to `--data` instead.

The demo has two rule changes, chosen when the server starts:

| Option | Rule change | What must stay the same |
| --- | --- | --- |
| `--demo-card C7` | Late fees start for new loans | Books already on loan owe no fee |
| `--demo-card C2` (default) | The loan period goes from 14 to 21 days | Due dates already set |

The demo video uses C7. Add `--demo-card C7` to the command above to see the same screens. C7 needs a new data directory: one created by an older version stops with an error that says so.

Open `http://127.0.0.1:8765/` and use the demo sign-in as a student or a professor.

Real test runs need rootless podman (the default runner):

```sh
podman build -t localhost/n1-worker:d3 runner/
```

Current limitation: the demo pins one worker image ID (`DEMO_RUNNER` in `src/n1/api/demo.py`). An image built on another machine is expected to get a different ID, so you would need to put your ID there. We have not tried this on a second machine.

Each test run uses a disposable rootless container with no network. The web process never imports or executes student code. Deployment notes are in [deploy/README.md](deploy/README.md). Google sign-in is implemented. On 2026-12-26, one registered professor account signed in through real Google. Sign-in with a student Google account has not been tested.

Tests:

```sh
python3 tools/run_tests.py l1   # also l3, l5, l6; l2 and l4 need podman, and l3 uses it if the image exists
```

## Walk through the demo

Each demo login creates its own synthetic course with one professor and one student, so you can play both roles yourself. After logging in, use "Switch to professor view" and "Switch to student view" on the screens. The student home is titled "Your exam" and its "Next: ..." button leads to the next step; the last booking screen has "Next: Exam day". The professor side has three screens: Exams, Students and Schedule. The student table is on Students, and Point values opens from Exams. The app enforces the order of the main stages (Part 1, freeze, change request, Part 2, oral exam, finalize); some steps inside a stage are optional. Button names are the English labels on the screens.

| # | Role | Do this | State after |
| --- | --- | --- | --- |
| 1 | Student | "Log in as a student". Write the spec and press "Save first draft", then "Save spec". | AUTHORING |
| 2 | Student | Under "Why this stack?", write your reason and press "Save". Record a design decision with "Record the decision". | AUTHORING |
| 3 | Student | Submit the code: press "Demo: use the stored artifact" (or paste, upload a folder or ZIP, or give a GitHub URL), then "Submit Part 1 and freeze". The "It runs" page shows what was checked. | FROZEN |
| 4 | Professor | "Switch to professor view". On Exams (`/ui/`), press "Release change card ... to the class". | CHANGE_OPEN |
| 5 | Student | "Switch to student view". Read the change card and press "Submit the impact prediction". | REVISING |
| 6 | Student | "Write the change ticket" and press "Submit ticket". Revise the spec and code, upload the slides with "Upload the slides", then press "Submit the code again" to freeze Part 2. | PREDICTING |
| 7 | Student | Open "Quick check", answer one question per page, and press "Submit answers". Optionally book an oral slot with "Book". | ORAL_PENDING |
| 8 | Professor | On Exams, press "Review students" to reach Students, then "Review N pending items" to open the student's page. Record the oral questions ("Record 1", "Record 2"), the quick-check free-text score ("Save Q4") and the professor scores ("Save scores"). For each written answer and each slides item, choose Right, Partly or Wrong; "Check claims against the code" shows the stored AI check first if you want it. | ORAL_PENDING |
| 9 | Professor | On the same page, press "Mark ready". Then open "Points by item, diagnostics and reading record" near the bottom and press "Run reading sample"; "Finalize" stays disabled until this is done. Then press "Finalize" at the top. | READY, then FINAL |

The demo's AI check and generated code are stored files that are replayed, as described under Grading.

## Code structure

The code is plain Python with no package dependencies. [src/README.md](src/README.md) has the class diagrams, the state transitions and where to plug in a new runner or screen; a test checks that its diagrams match the code.

```mermaid
flowchart TD
    browser["Browser"] --> api["api: routes and screens' handlers"]
    api --> web["web: HTML pages"]
    api --> logic["specgate, change, mutation, grading, booking"]
    logic --> runner["runner: isolated test runs"]
    logic --> core["core: canonical JSON, SQLite, Git evidence, state machine"]
    runner --> core
```

## Limits and known failures

- **The late-fee tests do not catch every wrong program.** In a review, we put one mistake at a time into the reference solution. Examples of mistakes that were not caught: checking the return date before checking for a second return, capping the fee per borrower instead of per book, exempting only the first of several existing loans, and being wrong only on the day the fee reaches the cap. The same date-order gap exists in the Part 1 tests.
- **Load can change a score.** On a busy server, a correct answer once hit the 3-second case timeout (3001 ms) and lost points, and a run hit its 30-second CPU limit (`infra_error`). We added one rerun for timed-out cases. It has not been verified under load, and if load continues both attempts can fail.
- **False warnings and misses** of the format checks were measured once on a small independent holdout, and that gate (G1) failed. F08 missed the only positive example left for it (recall 0). F09 and F14 had no positive examples left, so they could not be evaluated, and F14 raised 2 false warnings. See [Evaluation status](#evaluation-status).
- **The trace** does not resolve names bound through `with`, tuple or starred assignment, `:=`, `match` captures, `for` targets or augmented assignment. It marks them as unresolved instead of linking them to a possibly wrong definition. A link shows that names connect, not that the behavior is correct.
- **Mutation questions** are made by four fixed code transforms. If they cannot be verified on a student's code, both questions fall back to an approved reference program, shown with the reason. If that also fails, the quiz is held.
- **`just setup` / `just run`** are only checked statically. The app does not run them, and the screen says "Not checked".
- **Weighting.** Part 1 is 40 points and Part 2 is 60. We found no precedent for a heavier second part. It is a deliberate choice: the response to the change is what we want to assess.
- **The 30-point warnings are pilot values.** They appear when the Part 2 percentage is at least 30 points below Part 1, or when the format check rate is more than 30 points above the Quick check rate. No study we found supports this threshold. A warning only asks the professor to take a look and never deducts points.
- **A flagged grade can become final without a recorded review.** The app marks students who need a closer look, but it does not require the professor to record that check before finalizing. After that, the class list still shows "Flagged".
- **The oral check is short.** Five minutes of questions is not a precise measurement. It is one piece of evidence for the professor.
- **The random sample is small.** In a class of 40, drawing 2 unflagged students can miss problems. It is not a quality guarantee.
- No claim is made about detecting AI use or authorship, or about improving learning. Two-stage exams, requirement notations such as EARS, traceability and oral exams are prior work, not inventions of this project.

## Evaluation status

Four required gates were fixed in the design. **G1 and G6 failed, so we do not claim the project is complete.**

G2, G4 and G6 were judged on 2026-12-27, on commit `dd264aaf2a1651fa31368c2b29ae366636d8e0af`, after the late-fee change (C7) was added. G1 was measured only on 2026-12-26, on commit `2e2c58479d1afe008afd7cb08dbd256bf6a0d9fd`. It was not run again, because the holdout had already been opened. The judges were separate Claude Opus agents that had not worked on the implementation, the course materials or the holdout. They were not human third parties.

| Gate | What it checks | Result |
| --- | --- | --- |
| G1 | Format checks against an independent holdout, sealed until acceptance | **FAIL** (both runs) |
| G2 | 57 fixed cases | PASS (57/57) |
| G4 | 5 fixed mutation examples | PASS (5/5) |
| G6 | One full draft-to-final loop with both roles | **FAIL** overall: 10 items passed, 0 failed, 2 not evaluated |

The two G6 items not evaluated are a human check of the claims in the README and the presentation, and a real browser recording.

**History of G2, G4 and G6.** The results on 2026-12-26 (commit `2e2c584`) were the same as in the table. On 2026-12-27, the first run with C7 (commit `a749ae7`) had one more G6 failure: 9 items passed, 1 failed, 2 not evaluated. The cause was in our acceptance script: Git reported a deleted file as renamed to a similar new C7 file, so the script named the wrong file. We turned rename detection off in that comparison, added a test for it, and ran all three gates again. No expected value was changed.

**The late-fee change (C7) is counted separately** from the 57 fixed cases. On the isolated worker, its reference solution passed 14 of 14 test scripts (6 for the new rule, 8 for unchanged behavior). The Part 1 solution failed the 6 and passed the 8, as intended. G6 itself runs the default change (C2). C7 was also run from draft to final for five synthetic students with the isolated worker when the demo video was recorded; that run is not part of a gate.

**G1, first run.** This was the first opening of the holdout. A field name in the sealed annotations differed from the evaluation script's default, so 0 of the 84 planned judgments could be made.

**G1, second run.** The only change was the script arguments that say how to read the annotations. The rules, dictionary, annotations, evaluation script and candidate were the same. The argument that names the stage (Part 1) was not recorded in the documents written at sealing; it was decided after the first run. All 84 judgments could be made, and the gate still failed:

- In the overlap check, the counts in the ledger published at sealing (146 sentences, 46 structured inputs) did not match a recount (142 and 43). The sealed lists themselves matched the recount. The cause of the discrepancy is unknown.
- F09 and F14 had no positive examples left after overlapping specs were removed, so they could not be evaluated and count as not met.

3 of the 6 holdout specs shared a sentence or an input with the development examples. As decided in advance, each of them was removed as a whole. This left 3 specs and 14 rules, or 42 judgments:

| TP | FP | FN | TN | Precision | Recall |
| --- | --- | --- | --- | --- | --- |
| 15 | 2 | 3 | 22 | 0.882 | 0.833 |

- The 3 misses were one each in F01, F05 and F08. F08 missed the only positive example left for it (recall 0).
- Both false warnings were in F14, which had no positive example among the 3 specs.
- In one F12 case, both the annotation and the evaluation result were positive, but their status values differed. It is counted as a TP.
- With only 3 specs left, these are figures for a small sample. They do not show general accuracy.
- The rules were not changed after the results were seen.

The per-rule table is in [STATUS.md](STATUS.md) (in Japanese).

## Reuse and AI tools

- Reused: UI colors and component values follow a separate project by the same author.
- The history of this repository starts during the competition period. No other pre-existing assets were reused (confirmed by the author).
- Design documents credit Dot and Astra, with Neon and Claude Opus reviews. Implementation, course materials and acceptance tooling were written by Claude agents (Opus and Sonnet). Pull requests got automated review with Codex CLI. The stored AI checks and grading proposals were generated by Claude.

Design: [docs/design/design-v1.2.1.md](docs/design/design-v1.2.1.md) (Japanese), with the scoring amendment in [docs/plan/amendment-2026-12-22.md](docs/plan/amendment-2026-12-22.md) and the AI check in [docs/plan/amendment-2026-12-25.md](docs/plan/amendment-2026-12-25.md).

## License

[MIT](LICENSE)
