# WaterlooWorks Computer Use Agent

This PySide6 desktop application uses the official OpenAI Agents SDK. WaterlooWorks
interaction has one production path:

```text
OpenAI Agent -> Agents SDK ComputerTool -> generic local Computer -> visible browser
```

The computer-use model visually navigates with screenshots and chooses mouse/keyboard actions.
For discovery, program code screens each visible title against the configured role terms first.
Only matching listings are opened and copied to the local clipboard; program code stores that
text and sends one compact text payload to the separate analysis agent.
There are no WaterlooWorks selectors, button-image clicking, template matching, OCR-clicking,
fixed coordinates, PyAutoGUI workflows, Playwright, or Selenium. An optional node-based
knowledge graph provides application guidance without observing the user's desktop actions.

Program code separately owns candidate facts, preferences, deterministic matching,
document metadata, cover-letter generation, approvals, and durable SQLite state.

## Capabilities

- Visually discovers WaterlooWorks postings from the current authenticated browser.
- Processes one job through analysis and application before discovering another; saves the
  current job across restarts and waits on questions, approval, errors, or uncertain submission.
- Provides a draggable, always-on-top monitor with elapsed time, current job/activity,
  Pause/Resume, Stop, and Skip current job.
- Provides a node-based workflow knowledge editor with natural-language instructions,
  routes, and any number of text or image examples.
- Screens visible titles first and leaves excluded or unrelated listings unopened.
- Deduplicates postings by WaterlooWorks ID, URL, or stable posting fingerprint.
- Applies hard exclusions and deterministic role/location/candidate scoring.
- By default, immediately prepares a suitable job before scanning another listing; optional
  manual mode presents it for APPLY/SKIP. SKIP never starts application Computer Use.
- Permanently deletes a selected scanned job from local storage without changing WaterlooWorks
  or deleting files from disk.
- **Clear all jobs** in **Job queue** removes every local job and its saved history, including
  agent sessions, and resets queue progress after confirmation. Stop the agent first; settings,
  document files, and WaterlooWorks applications are kept.
- Selects the most relevant existing resume and relevant supporting documents.
- Maps local document paths to existing WaterlooWorks display names to avoid re-uploading.
- Provides editors for personal information, preferences, document mappings, cover-letter
  settings, and approved pre-screening answers.
- Can send a user-selected resume to the configured OpenAI model and place structured personal
  information, candidate facts, and preference suggestions into editable fields for review.
- Reuses an approved pre-screening answer only when its normalized question matches;
  otherwise the application pauses instead of guessing.
- Generates a provenance-checked PDF cover letter only when the posting requires one.
- Pauses for missing facts, sensitive/legal questions, CAPTCHA, MFA, anti-bot challenges,
  unexpected authentication, and human intervention.
- Persists selected documents, generated letters, progress, pending questions, Agents SDK
  `RunState`, results, errors, and an event log across restarts.

## Setup

### Launch on Windows

Double-click **Application Assistant.exe** in the project folder. The executable includes
Python and the application's dependencies; no terminal or virtual-environment activation is
needed. You can also create a Windows shortcut to this file. Allow a few seconds for startup.

Keep the executable in this folder to use your existing settings, API key, documents, and
saved jobs. All editable files and `data/` are resolved beside the executable, even when
launched through a shortcut. The EXE does not contain your API key or personal data.
Launching it opens the interface; the queue starts only when you choose **Start / Continue queue**.

To move an existing installation, copy the executable together with `.env`, `app_config.json`,
`candidate_profile.json`, `preferences.json`, `documents.json`, `prompts/`, and `data/` to a
writable folder. Any absolute document paths may need updating. An EXE copied on its own
starts a fresh installation and creates the default cover-letter prompt and preferences template.

### Run from source

1. Use Python 3.11 or newer and install `requirements.txt` in a virtual environment.
2. In **Preferences and personal info**, enter personal application information manually or
   choose **Auto-fill from resume with AI…**, review the extracted values, and save. This data
   is stored locally in `candidate_profile.json`.
3. Create the private document directories and put your files beneath:

   ```text
   data/documents/
   data/cover_letters/generated/
   ```

   Resume, portfolio, transcript, and other application files can all share the single
   `data/documents/` folder. Legacy subfolders are also scanned.

4. Run `python main.py`. In **Settings**, enter the OpenAI API key and save. It is stored
   locally in the Git-ignored `.env` file; `OPENAI_MODEL` defaults to `gpt-5.6`.
5. In **Pre-screening answers**, enter reusable questions and answers. Check **Approved**
   only after verifying the answer, then save. When the agent pauses for a new screening
   question, the answer you provide is saved as approved and shown as **Learned**.
6. In **Documents**, put files under the configured document root and click **Auto-detect
   documents**. Choose **Resume** or **Other**, enter the exact WaterlooWorks uploaded-document
   name when known, and save. For Other files, choose **Send if necessary** to attach only when
   explicitly requested, or **Send if it helps the application** to permit relevant supporting
   material even when it is optional.
7. Configure the job-preference fields in **Preferences and personal info** and edit the prompt
   in **Cover-letter settings**. Optionally build and save application guidance in
   **Workflow knowledge**.
8. Sign in to WaterlooWorks manually in a visible browser and leave it ready. The current
   local harness controls the primary Windows desktop.

The Settings option **Automatically prepare and apply to jobs that pass suitability analysis**
is enabled by default. Disable it when you want every suitable job to pause for the APPLY/SKIP
decision before preparation. Final submission remains governed separately by Approval policy.

Keep the target browser visible and do not use the mouse or keyboard while Computer Use
is active. Never provide credentials to the model. Complete CAPTCHA, MFA, login, and
security challenges yourself when the application pauses.

## Workflow knowledge editor

Use **Workflow knowledge** to describe how an already-authorized application should be
completed without recording or watching your actions. Its light visual canvas shows draggable
node cards and curved route connections; double-click a node to edit its details. Add nodes,
connect route outcomes, choose one entry node, and save the graph. Major functions include navigate, read, click,
copy, answer a page of questions, enter text, select an option, upload a document, write and save as PDF, wait, decide,
request user input, review, approval-gated submission, and verify the result.

Every node accepts any number of natural-language examples and optional images. Decision
nodes also require a natural-language rule, at least two route outcomes, and can associate
each example with an expected outcome. Images are copied under the Git-ignored `data/`
directory and are sent to the selected model only when it asks to view that example. Do not
attach passwords, MFA codes, CAPTCHA responses, API keys, or private messages.

Navigate and Click nodes require a visible target or destination, exact action details, and
visible success evidence. Describe controls by their text, page section, icon meaning, and
nearby labels rather than screen coordinates, DOM selectors, or assumed positions.

This graph is optional application-execution guidance. It cannot score jobs, choose APPLY or
SKIP, change preferences, invent factual answers, or authorize final submission. The live
page wins when an example no longer matches, and submission nodes still use the configured
approval policy and final-submission tool.

## Approval policies

- `PREPARE_ONLY`: fills and reviews but programmatically forbids final submission.
- `APPROVE_THEN_SUBMIT`: default; a suitable job may be prepared automatically, then the
  persisted run pauses at `READY_TO_SUBMIT` until the user presses SUBMIT.
- `APPLY_AUTHORIZES_SUBMISSION`: a suitable job may also proceed through final submission;
  exceptional or unknown questions still pause. In manual mode, the APPLY confirmation grants
  the same authorization.

## Sequential workflow

Click **Start / Continue queue** with WaterlooWorks open. The queue resumes an unfinished
application first, or screens visible titles and copies one matching posting. After analysis,
a rejected job records its reasons and advances. By default, a suitable job immediately enters
document preparation and browser application; with automatic application disabled, choose
**APPLY** or **SKIP**. The next job is not opened until this job is filtered out, explicitly
skipped, or its submission is confirmed. After confirmed submission, the queue continues
automatically to the next posting, up to the configured discovery job limit.

Use **Answer / Submit / Resume** for a question or final approval. The queue stays on that
application until it is resolved. Under `PREPARE_ONLY`, it remains on the prepared job; use
Skip when you want to move on. A model's final text claiming success cannot mark a job submitted:
the submission-recording tool must have recorded nonempty visible confirmation first.

The floating monitor shows the current employer/role and short activity labels. **Pause**
takes effect at the next browser action, tool, or model-request boundary; an in-flight request
may finish. **Resume** continues the same run. **Stop agent** cancels the run and keeps saved
progress. **Retry current** checks the interrupted application in the browser before continuing.
Stop cannot undo a click or submission that has already occurred. **Skip current job** stops
any running work before abandoning that local job and continuing the queue.

Restarting the app does not automatically operate the browser. Click **Start / Continue queue**
to restore the current job, then answer, retry, apply, or skip as indicated. Questions and SDK
interruptions retain their saved state; recovery after Stop uses stored progress and a fresh
visual inspection. **Show monitor** brings the floating widget back after it has been hidden.
The monitor's **Run / Continue** starts the queue or routes the current job to its APPLY
approval, pending question, or recovery action. It is disabled during an active run.
If discovery returns early after skipping titles, it continues with the same context,
up to three attempts. An actual blocker or verified end stops immediately; repeated early
exits show an actionable message instead of claiming discovery completed.
If copied job text is missing, too short, too large, or cannot be read from the Windows
clipboard, Activity shows a `CAPTURE ERROR` with the safe mechanical reason. The agent stays
on that job, selects and copies the complete description again, and retries. Three failed
captures pause the queue with instructions instead of silently repeating the same tool call.

The **Activity** tab shows timestamped events during the run: the current job, title-screening
decisions and matching terms, analysis scores, document selection, model request timing/token
usage, tool activity, queue transitions, and reasons for waiting or stopping. It retains the
latest 10,000 lines for the current app session. Model/tool content, copied descriptions, and
typed answers are omitted from diagnostic events; configured API keys are redacted.

Activity is also written immediately to `data/logs/application-<timestamp>-<pid>.log`
beside the EXE, including worker errors with tracebacks, unhandled exceptions, and Qt
warnings. Each run has its own files; an activity file rotates at 2 MB with three backups.
Use **Activity → Open log folder** to find them after restarting. Logs are local files and
are not uploaded automatically.

`crash-<timestamp>-<pid>.log` captures fatal Python/native error stacks and thread stacks
when the GUI event loop stops responding for 30 seconds. Ordinary API waiting in a worker
does not trigger this watchdog while the interface remains responsive. A crash file with
only its startup header means no fatal error or prolonged UI stall was captured in that run.
If Windows forcibly closes the process before capture, its Event Viewer **Application** log
may be the only record. A missing shutdown line in the activity log indicates an incomplete
shutdown, but does not by itself identify the cause.

## Queue performance

The application supplies the current job, candidate profile, and workflow together when
starting or retrying an application, removing three required setup tool round trips.
Screening questions visible on one page can be looked up in a single batch; each answer
still requires an exact normalized match to an approved stored answer. Existing hard
preference exclusions run before AI analysis. A low preliminary score alone never skips
analysis.

Discovery loads a small index of processed jobs once per run, instead of repeatedly loading
all postings or including the full processed-job list in model prompts. Queue refresh uses
one joined query, excludes saved agent conversations, and preserves the selected job while
updating the table. Computer agents and resume import retain the SDK's model-specific
reasoning and verbosity defaults when applying their own settings. Browser actions remain
serial and the configured submission approval policy still applies.

To benchmark local queue data loading against the previous per-job-query path:

```powershell
python -m scripts.benchmark_queue --jobs 100 --iterations 9
```

The benchmark creates a temporary synthetic database; it does not read or change your queue.
Use `--saved-state-bytes 200000` to simulate paused conversations. Timings cover database
loading only, not rendering, API responses, or website navigation. The Activity tab's model
request timings help distinguish these remaining sources of delay during real runs.

## Important files

- `backend/agents/orchestrator.py`: analysis, discovery, application manager, SDK
  `ComputerTool`, sessions, approval interruptions, and resume logic.
- `backend/computer/local_computer.py`: generic Windows screenshot/input primitives.
- `backend/matching.py`: deterministic preference and candidate matching.
- `backend/documents.py`: local library selection and WaterlooWorks name mappings.
- `backend/cover_letters.py`: editable-prompt generation, provenance validation, and PDF.
- `backend/repository.py`: migrations, workflow state, progress, materials, and audit log.
- `main_window.py`: queue, progress, documents, preferences, cover-letter prompt, and settings.
- `agent_monitor.py`: floating task controls and timer.
- `workflow_knowledge_editor.py` and `backend/workflow_knowledge.py`: node editor, validation,
  routes, examples, and local image storage.
- `backend/agents/control.py`: cooperative cancellation, pause checkpoints, and safe status updates.

## Validation

To rebuild the Windows EXE after changing the code, install both `requirements.txt` and
`requirements-build.txt` in your Windows Python environment, then run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\build_windows.ps1
```

The script uses `.venv\Scripts\python.exe` by default (override with `-Python`), and writes
`Application Assistant.exe` beside the source files. Close the EXE before rebuilding.
Build files live under `build/` and are Git-ignored. The bundle uses
[PyInstaller's executable-directory convention](https://pyinstaller.org/en/stable/runtime-information.html#using-sys-executable-and-sys-argv-0)
to keep saved data outside its temporary extraction directory.

```powershell
python -m ruff format --check .
python -m ruff check .
python -m pytest -q
python -m compileall -q backend main.py main_window.py
```

Tests use `RecordingComputer`; they do not call OpenAI or operate a live browser. Live
WaterlooWorks discovery and submission must be validated carefully with the user's own
authenticated session before relying on it.
