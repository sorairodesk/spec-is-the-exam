# Code structure

This is a map of `src/n1`, the whole application. It uses the Python standard library only (`pyproject.toml` lists no dependencies). The diagrams below are checked against the code: `tests/l1/test_src_readme.py` confirms that every class, base class, listed member and state transition drawn here exists in the source, and that the package arrows match the real imports. `tests/l1/test_layers.py` fails when a package imports one above it.

For what the app does and what it does not claim, see the [top-level README](../README.md).

## 1. Packages and the direction of dependencies

An arrow means "imports". Arrows that follow from others are left out: for example, every package also reaches `contracts`, and `api` also imports `change`, `generation`, `runner` and `core` directly. Dependencies point down only. The full order, top to bottom, is `api`, `web`, `grading`, `specgate`, then `generation` and `mutation`, then `change`, `runner` and `booking`, then `core`, then `contracts`.

```mermaid
flowchart TD
    api["api<br/>HTTP: WSGI app, router, routes, screens' handlers"]
    web["web<br/>HTML: components, pages, strings, templates"]
    grading["grading<br/>scoring, rubric, professor decisions, AI check"]
    specgate["specgate<br/>spec parsing, format gate, trace, intake, freezing"]
    mutation["mutation<br/>mutation quiz from fixed code transforms"]
    change["change<br/>change card, impact prediction, change ticket"]
    generation["generation<br/>code provider (stored artifacts)"]
    booking["booking<br/>oral exam slots"]
    runner["runner<br/>isolated test runs"]
    core["core<br/>canonical JSON, SQLite, Git evidence, attempt state machine"]
    contracts["contracts<br/>shared types and errors"]

    api --> web
    api --> grading
    api --> specgate
    api --> mutation
    api --> booking
    web --> grading
    web --> specgate
    web --> booking
    grading --> specgate
    grading --> runner
    specgate --> mutation
    specgate --> generation
    specgate --> runner
    mutation --> runner
    mutation --> change
    grading --> change
    specgate --> change
    generation --> change
    change --> core
    runner --> core
    booking --> core
    core --> contracts
```

| Package | Responsibility |
| --- | --- |
| `contracts` | Types shared by every layer: `AttemptState`, `RunResult`, and the error classes that carry an HTTP status. |
| `core` | The parts that must not be wrong: canonical JSON, SQLite with append-only evidence and grading records, the Git evidence store, and the attempt state machine. |
| `runner` | Runs student code in a disposable container and compares what happened with what the exam expects. |
| `generation` | Supplies the code for a spec. The only provider is a replay of stored artifacts. |
| `specgate` | Parses the student's spec, runs the 14 format checks (F01 to F14), builds the requirement-to-code trace, reads uploads, and freezes Part 1 and Part 2. |
| `change` | Releases the change card, records the impact prediction, and records the change ticket. |
| `mutation` | Makes the quick-check questions by applying fixed code transforms to the student's own code. |
| `grading` | Machine scores, the rubric and points, written answers, the AI claim check, oral records, and the move to Ready and Final. |
| `booking` | Oral exam slots and the booking rules. |
| `web` | Builds HTML as strings with an escaping renderer. Pages only format what they are given; calls into the backend go through `web/services.py`. The exceptions are the booking pages, which import `booking.service`, and `web/format.py`, which uses the rounding helper in `grading.score`. |
| `api` | Turns HTTP requests into calls on the packages below it and returns responses. It owns routing, sessions, the demo course and the screens' handlers. |

## 2. Main classes

Solid arrows with a triangle are real inheritance. A dotted arrow labeled `satisfies` means the class has the members of a `Protocol` without inheriting from it (Python checks this by structure, so there is no base class to draw).

### HTTP and wiring

```mermaid
classDiagram
    class Config {
        +data_dir
        +runner_mode
        +routers
    }
    class AppContext {
        +config
        +evidence
        +connect()
    }
    class App {
        +ctx
        +routers
        +handle(req)
    }
    class Router {
        +routes
        +add(method, pattern, handler)
        +get(pattern)
        +post(pattern)
        +resolve(method, path)
    }
    class Request {
        +method
        +path
        +body
        +json()
        +multipart()
    }
    class Response {
        +status
        +body
        +json(obj)
        +html(text)
        +redirect(location)
    }
    class EvidenceStore

    App o-- AppContext
    App o-- Router : routers
    AppContext --> Config
    AppContext o-- EvidenceStore
    Router ..> Request : handler takes
    Router ..> Response : handler returns
```

`App` asks each `Router` in turn to `resolve` the request. The routes live in `api/routes_spec.py`, `routes_change.py`, `routes_grading.py` and `routes_ui.py`; `routes_ui.py` finds one router per screen file in `api/ui/`.

### Screens call services through slots

`web/services.py` holds one slot per backend area. A slot is a dataclass of optional callables, so a screen can be tested against a stub, and a missing backend shows "Not connected" instead of crashing.

```mermaid
classDiagram
    class Services {
        +spec
        +generation
        +change
        +quiz
        +grading
        +intake
        +written
        +review
        +claims
        +points
        +slides
        +detect()
    }
    class SpecGateSlot
    class GenerationSlot
    class ChangeSlot
    class QuizSlot
    class GradingSlot
    class IntakeSlot
    class WrittenSlot
    class ReviewSlot
    class ClaimsSlot
    class PointsSlot
    class SlidesSlot

    Services *-- SpecGateSlot
    Services *-- GenerationSlot
    Services *-- ChangeSlot
    Services *-- QuizSlot
    Services *-- GradingSlot
    Services *-- IntakeSlot
    Services *-- WrittenSlot
    Services *-- ReviewSlot
    Services *-- ClaimsSlot
    Services *-- PointsSlot
    Services *-- SlidesSlot
```

### State, errors and evidence

The state machine is a table (`TRANSITIONS`) and one function (`attempts.transition`), not a class. The enum and the errors are what other code touches.

```mermaid
classDiagram
    class AttemptState {
        <<enumeration>>
    }
    class N1Error {
        +status
        +code
    }
    class StateConflict
    class RevisionConflict
    class IdempotencyConflict
    class Forbidden
    class NotFound
    class InvalidRequest
    class EvidenceError
    class RefExists
    class EvidenceStore {
        +put_blob(data)
        +put_tree(files)
        +make_commit(tree_sha, parent, message)
        +publish_ref(attempt_id, phase, commit)
        +read(ref, path)
    }

    N1Error <|-- StateConflict
    N1Error <|-- RevisionConflict
    N1Error <|-- IdempotencyConflict
    N1Error <|-- Forbidden
    N1Error <|-- NotFound
    N1Error <|-- InvalidRequest
    EvidenceError <|-- RefExists
    EvidenceStore ..> EvidenceError : raises
```

`StateConflict`, `RevisionConflict` and `IdempotencyConflict` all map to HTTP 409. `publish_ref` refuses to point an existing evidence ref at a different commit (`RefExists`).

### Running student code

```mermaid
classDiagram
    class Runner {
        <<Protocol>>
        +name
        +run(code_files, cases, limits_id, run_meta, contract, image_digest)
    }
    class PodmanRunner {
        +name
        +run(code_files, cases, limits_id, run_meta, contract, image_digest)
    }
    class FakeRunner {
        +name
        +run(code_files, cases, limits_id, run_meta, contract, image_digest)
    }
    class GenerationProvider {
        <<Protocol>>
        +name
        +generate(spec_json, attempt_id, phase, request_id)
    }
    class ReplayProvider {
        +name
        +generate(spec_json, attempt_id, phase, request_id)
    }
    class GenerationArtifact

    PodmanRunner ..> Runner : satisfies
    FakeRunner ..> Runner : satisfies
    ReplayProvider ..> GenerationProvider : satisfies
    ReplayProvider ..> GenerationArtifact : returns
```

`make_runner` in `runner/service.py` picks `PodmanRunner` or `FakeRunner` from the `--runner` option, or takes any object with the same shape. `PodmanRunner` either calls the supervisor in this process or, if a socket is configured, asks a separate runner process (`runner/remote.py`) to do it.

### The AI claim check

`grading/claims.py` and `grading/claims_base.py` are plain functions plus one error class, so they are drawn as a flow rather than a class diagram.

```mermaid
flowchart LR
    prof["professor presses<br/>the AI check"] --> run["claims.run_check"]
    run --> input["claims_base.build_input<br/>frozen code + the student's answer"]
    input --> checker["checker<br/>replay_checker reads a stored file<br/>named by the input's SHA-256"]
    checker --> verify["claims_base.verify<br/>do the cited lines exist in the code?"]
    verify --> store[("claim_checks<br/>append-only row")]
    store --> screen["shown next to the professor's<br/>Right / Partly / Wrong choice"]
    verify -. "bad shape" .-> err["ClaimCheckError<br/>stored as unavailable"]
```

- The only checker in the app is `replay_checker`. It looks up a stored result; it never calls an AI. The `live` mode is a reserved name and raises `ValueError`.
- `verify` is ordinary code. A claim marked Supported or Contradicted keeps that mark only if a cited line is found in the frozen code and the quoted words are in the student's answer. Otherwise it is shown as Unverifiable.
- The check writes to its own table. Points come from the professor's decision (`record_decision` in `grading/written.py`), never from this result.

## 3. One submission, from first draft to final grade

States come from `AttemptState`; the arrows are the rows of `TRANSITIONS` in `core/attempts.py`. Each move is checked against recorded evidence, and a missing record gives a 409 (`StateConflict`).

```mermaid
stateDiagram-v2
    [*] --> DRAFT
    DRAFT --> AUTHORING : student saves a first draft
    AUTHORING --> FROZEN : student freezes Part 1
    FROZEN --> CHANGE_OPEN : professor releases the change card
    CHANGE_OPEN --> REVISING : student submits the impact prediction
    REVISING --> PREDICTING : student freezes Part 2
    PREDICTING --> ORAL_PENDING : student submits the quick-check answers
    ORAL_PENDING --> READY : professor marks it ready
    READY --> FINAL : professor finalizes
    FINAL --> [*]
```

| Move | Where it happens | What must already be recorded |
| --- | --- | --- |
| DRAFT to AUTHORING | `api/app.py` (`save_draft`) | A snapshot of the first draft |
| AUTHORING to FROZEN | `specgate/service.py` (`freeze_p1`) | The Part 1 snapshot, a decision, a format-gate run and a contract run |
| FROZEN to CHANGE_OPEN | `change/publication.py` | A released change card for this exam version |
| CHANGE_OPEN to REVISING | `change/prediction.py` | The student's prediction |
| REVISING to PREDICTING | `specgate/service.py` (`freeze_p2`) | The change ticket, the Part 2 snapshot and two valid quiz problems with their keys |
| PREDICTING to ORAL_PENDING | `mutation/answers.py` | An answer to each quiz problem |
| ORAL_PENDING to READY | `grading/grade.py` | Scored quiz answers and an oral record |
| READY to FINAL | `grading/grade.py` | A grade with a finalizing professor, plus the M8 results and M9 classifications |

The write for each move happens in one SQLite transaction together with the audit event and the idempotency record. The Git objects are written first, but they count as evidence only after that transaction commits. A repeated request with the same request ID returns the stored response; a stale revision number gives `RevisionConflict`.

## 4. Where to change things

**A new way to run tests** (for example another sandbox). Write a class with a `name` and a `run(...)` method that matches `Runner` in `runner/service.py`, then return it from `make_runner` or pass the object in. Callers depend only on that shape. Add the mode name to `RUNNER_MODES` in `contracts` if it should be selectable with `--runner`. `FakeRunner` in `runner/fake.py` is the smallest example.

**A new code provider.** Match `GenerationProvider` in `generation/provider.py` (`name` and `generate`) and return it from `n1.generation.default_provider`, or pass it through `GenerationSlot`.

**A new screen.**

1. Add `api/ui/<screen>.py` with a module-level `router = Router()` and its handlers. `routes_ui.py` finds it by name; no registration is needed.
2. Add the page's HTML in `web/pages/<screen>.py` and re-export it from `web/views.py`.
3. Add the visible text to one of the `web/strings*.py` files.
4. If it needs a backend call, add a slot to `web/services.py` so the screen can run without it.

**A new rule or transition.** Add the row to `TRANSITIONS` and `EVIDENCE_REQUIREMENTS` in `core/attempts.py`; the transition function then enforces it for every caller.

## 5. Why it is built this way

- **No dependencies.** The server is `wsgiref`, the database is SQLite, the evidence store calls `git`, and pages are built from `string.Template`. There is nothing to install, so a reviewer can run it from a clone.
- **Student code is isolated.** The web process never imports or runs it. Each run gets a disposable rootless container (`--network=none`, read-only filesystem, all capabilities dropped, CPU, memory and process limits), and the supervisor checks the result's shape and IDs before using it. Real runs need podman; `--runner fake` uses `FakeRunner`, which executes nothing.
- **Evidence is not rewritten afterwards.** Evidence and grading records are append-only (SQLite triggers refuse `UPDATE` and `DELETE`), and a frozen snapshot is a Git commit whose ref cannot be moved to another commit. A correction is a new row, not an edit. A few tables that hold current state, such as attempts, exam versions, quizzes and bookings, allow limited updates.
- **The AI judges claims; the professor decides points.** The AI gives the verdicts, as stored output that the app replays. The program checks that the quoted lines exist in the code. It has no path into the score. The professor can grade without it.
- **Layers meet at narrow seams.** Shared types live in `contracts`, screens reach backends through slots, and runners and providers are `Protocol` shapes. That is what lets the same code run under the fake runner in tests and the container runner in the demo.
