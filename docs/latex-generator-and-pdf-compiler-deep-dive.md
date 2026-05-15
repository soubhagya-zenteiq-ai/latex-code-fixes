# LaTeX Generator and PDF Compiler Deep Dive

This document explains, in detail, how the two core services work together:

- [`app/services/latex_generator.py`](../app/services/latex_generator.py)
- [`app/services/pdf_compiler.py`](../app/services/pdf_compiler.py)

Together they form the pipeline that turns a structured concept brief into a compiled PDF slide deck and stores the resulting artifacts.

---

## 1. Big Picture

The system has two distinct responsibilities:

1. **`LatexGeneratorService`** creates valid LaTeX source from a concept brief by prompting an LLM.
2. **`PDFCompilerService`** takes that LaTeX source, compiles it into a PDF using `latexmk`, and uploads both source and output to object storage.

That split matters because generation and compilation solve very different problems:

- Generation is a language problem: it needs prompt engineering, data shaping, and cleanup of model output.
- Compilation is a systems problem: it needs a temporary workspace, local assets, a TeX toolchain, and storage integration.

Separating them keeps each service focused and easier to debug.

---

## 2. Where These Services Fit In The Repository

### 2.1 Generator

[`app/services/latex_generator.py`](../app/services/latex_generator.py) is the orchestration layer.

It:

- loads the base prompt from `app/prompts/base_latex_prompt.md`
- builds a concept-specific user prompt
- calls the OpenAI client in non-local environments
- falls back to `app/prompts/sample.tex` in local development
- removes markdown fences from the model response
- hands the resulting LaTeX to the compiler

### 2.2 Compiler

[`app/services/pdf_compiler.py`](../app/services/pdf_compiler.py) is the execution layer.

It:

- verifies `latexmk` is installed at startup
- creates a temporary working directory for each compilation
- copies the contents of `app/latex_assets/` into that workspace
- writes the generated `.tex` file
- runs `latexmk -pdf`
- validates the PDF output
- uploads the `.tex` and `.pdf` files to `StorageClient`

### 2.3 Supporting Types And Clients

These files depend on a few nearby modules:

- [`app/schemas/latex.py`](../app/schemas/latex.py) defines `ConceptData` and request/response shapes.
- [`app/infra/clients/storage_client.py`](../app/infra/clients/storage_client.py) abstracts MinIO vs GCS.
- [`app/core/config.py`](../app/core/config.py) exposes environment flags such as `ENVIRONMENT_LOCAL`.
- [`app/prompts/base_latex_prompt.md`](../app/prompts/base_latex_prompt.md) provides the base system instructions.
- [`app/prompts/sample.tex`](../app/prompts/sample.tex) is the local fallback deck.

---

## 3. The Data Flow

The end-to-end flow looks like this:

1. A caller provides `concept_id`, `course_id`, `actor_id`, and `concept_data`.
2. `LatexGeneratorService.generate_latex()` constructs a prompt from that data.
3. The generator either:
   - calls the LLM and receives LaTeX text, or
   - reads `sample.tex` locally.
4. The generator strips code fences and minor formatting noise.
5. The cleaned LaTeX string is passed to `PDFCompilerService.compile_latex_to_pdf()`.
6. The compiler checks the source, copies assets, writes the `.tex` file, and runs `latexmk`.
7. If compilation succeeds, the `.tex` and `.pdf` are uploaded.
8. The compiler returns storage paths such as `minio://...` or `gs://...`.

The important detail is that the generator does **not** compile anything itself. It only produces LaTeX and hands the result to the compiler.

---

## 4. `LatexGeneratorService`: What It Does

`LatexGeneratorService` is the service that converts structured concept metadata into a detailed Beamer presentation.

Its job is not merely to ask the model for LaTeX. It also:

- enforces slide structure
- encodes compilation-safe rules into the prompt
- removes model formatting artifacts
- supports regeneration with reviewer feedback
- delegates compilation and storage to the PDF service

That makes it the “writer” and coordinator in the pipeline.

---

## 5. `LatexGeneratorService`: Constructor And Startup Behavior

### 5.1 Constructor

```python
def __init__(self, openai_client: OpenAIClient, storage_client: StorageClient):
```

The constructor receives two dependencies:

- `openai_client` for LLM calls
- `storage_client` for downstream PDF upload through the compiler

It then initializes:

- `self.latex_prompt` by loading the base prompt file
- `self.system_prompt` by wrapping that base prompt
- `self.pdf_compiler` by creating a `PDFCompilerService`

### 5.2 Why This Happens In `__init__`

The prompt is loaded eagerly because the service expects to use the same baseline instructions for every generation request.

The compiler is also created eagerly so that `latexmk` availability is checked when the service starts, not halfway through a user request. That gives faster failure feedback in broken environments.

### 5.3 Design Tradeoff

This startup validation is useful, but it also means the service may fail to initialize if `latexmk` is missing. That is intentional because a missing TeX toolchain is a deployment problem, not a per-request problem.

---

## 6. `load_latex_prompt()`: Where The Base Instructions Come From

```python
prompt_path = Path(__file__).parent.parent / "prompts" / "base_latex_prompt.md"
```

This function looks up the shared prompt file relative to the service module.

### 6.1 Why The File Is External

Keeping the prompt in a markdown file instead of hardcoding it in Python gives a few benefits:

- prompt text can be edited without touching logic
- long instructions stay readable
- prompt iterations do not make the Python file harder to maintain

### 6.2 Fallback Behavior

If the prompt file is missing, the service logs a warning and uses a fallback text block.

That fallback is intentionally simple. It avoids total failure when the prompt asset is absent, but it also makes the output much less constrained. In practice, the real prompt file is the important path.

### 6.3 Why Logging Matters Here

If the prompt file disappears or gets renamed, the log warning helps explain why output quality suddenly degrades.

---

## 7. `_build_system_prompt()`: Why It Exists

```python
def _build_system_prompt(self) -> str:
    base_prompt = self.latex_prompt
    return base_prompt
```

Right now this method is a simple wrapper.

### 7.1 Why Keep A Wrapper If It Only Returns The Same String?

Because it creates a stable extension point.

If later the team wants to:

- prepend environment-specific instructions
- inject safety constraints
- combine multiple prompt fragments
- add dynamic policy text

then this method is already the place for it.

That keeps the constructor and the rest of the code unchanged.

---

## 8. `_build_user_prompt()`: The Heart Of The Generator

This method builds the concept-specific prompt that gets sent to the model.

```python
def _build_user_prompt(self, concept_id: str, concept_data: ConceptData, regeneration: bool = False, feedback: str | None = None) -> str:
```

It is the most important method in the generator because it translates structured app data into instructions the model can follow.

### 8.1 Inputs

- `concept_id`: identifies the concept being generated
- `concept_data`: the typed payload with title, domain, duration, etc.
- `regeneration`: indicates whether this is a retry attempt
- `feedback`: reviewer comments to apply during regeneration

### 8.2 Derived Strings

The method first prepares a few display-friendly values:

- `prerequisites_str`
- `next_concepts_str`
- `domain_hierarchy`

#### `prerequisites_str`

If the concept has prerequisites, they are joined with commas. Otherwise the string becomes `None`.

#### `next_concepts_str`

The same logic applies to next concepts.

#### `domain_hierarchy`

The domain is split on `›` and rejoined using LaTeX `$\triangleright$`.

This is done because the prompt explicitly forbids Unicode special characters and wants the hierarchy rendered in a TeX-safe form.

### 8.3 Regeneration Feedback Block

If `regeneration` is `True` and `feedback` is present, the prompt injects a prominent warning section.

That matters because regeneration is not just “try again.” It is a corrective pass where the model must address the previous failure.

### 8.4 What The Prompt Is Trying To Force

The prompt is intentionally strict. It tells the model:

- what kind of document to generate
- what slide sequence to follow
- what LaTeX constructs to avoid
- which package to use
- how to structure the title and course information slides
- how many slides to produce
- how to validate the output before returning it

This is less about creativity and more about reliability.

### 8.5 Why The Prompt Is So Specific

LaTeX generation fails in small, annoying ways:

- a single wrong command can break compilation
- Unicode can cause engine issues
- `\subtitle` may introduce formatting problems
- stray `\\` in the wrong place can break Beamer slides
- missing slide structure can make the deck look inconsistent

So the prompt aggressively codifies those constraints up front.

### 8.6 The “Course Information” Slide

One especially important instruction is to avoid `\subtitle` and instead create a dedicated “Course Information” frame as the third slide.

That is a design choice with two benefits:

- it avoids subtitle-related compilation issues
- it creates a structured place to show domain, prerequisites, and next concepts

That information becomes visually consistent and less likely to break a title slide command.

### 8.7 Final Prompt Output

The method returns one large multi-line string. That string is passed directly to the model as the user prompt.

---

## 9. `generate_latex()`: Full Generation Workflow

```python
async def generate_latex(...)
```

This is the public entry point used by the rest of the app.

### 9.1 Step 1: Log The Request

The service logs that generation has started for a specific `concept_id`.

This is important for traceability because the pipeline can be long and failure-prone.

### 9.2 Step 2: Build The Prompts

The method creates:

- `system_prompt`
- `user_prompt`

The system prompt comes from the shared prompt file. The user prompt is concept-specific.

### 9.3 Step 3: Choose Production Or Local Mode

```python
if not settings.ENVIRONMENT_LOCAL:
```

This branch determines whether the service actually calls the model.

#### Non-local mode

In non-local environments:

- it constructs the chat message list
- it calls `self.openai_client.chat_completion(...)`
- it passes temperature, top-p, and token limits
- it reads the generated text from `response.choices[0].message.content`

#### Local mode

In local development:

- it reads `app/prompts/sample.tex`
- it uses that file as the raw LaTeX source

### 9.4 Why Local Mode Uses A Sample File

This is a practical development shortcut.

It avoids:

- OpenAI usage cost
- model latency
- dependency on live API connectivity

That lets developers test the compiler and storage path without generating new content every time.

### 9.5 Step 4: Clean The Model Output

The method then calls `_extract_latex_content(raw_content)`.

This is necessary because LLMs often wrap code in markdown fences such as:

```latex
...latex code...
```

The compiler needs raw `.tex`, not a markdown response.

### 9.6 Step 5: Compile And Upload

Once the LaTeX text is cleaned, the generator passes it to:

```python
self.pdf_compiler.compile_latex_to_pdf(...)
```

This is where the generator hands off responsibility. It no longer cares how PDF compilation works internally.

### 9.7 Step 6: Return Storage Paths

The compiler returns a dictionary with:

- `tex_gcs_path`
- `pdf_gcs_path`

The generator returns those paths unchanged.

### 9.8 Error Handling

The method wraps the full process in a try/except block.

If anything fails:

- it logs the error
- it re-raises the exception

That means upstream callers can decide whether to retry, publish to a dead-letter queue, or surface the error to a user.

---

## 10. `_extract_latex_content()`: Cleaning LLM Output

```python
def _extract_latex_content(self, raw_response: str) -> str:
```

This helper strips away model wrapper text and returns the actual LaTeX source.

### 10.1 Why It Exists

LLMs frequently return output in one of these forms:

- plain text with explanation around the code
- fenced markdown blocks
- ` ```latex ... ``` `
- escaped newline sequences

The compiler cannot tolerate that noise.

### 10.2 What The Function Does

It:

1. trims whitespace
2. checks whether the output starts with code fences
3. removes the first and last fence block
4. removes a leading `latex` fence label if present
5. replaces literal `\n` strings with actual newlines

### 10.3 Why Replacing `\\n` Matters

Sometimes model output contains escaped newline sequences instead of real line breaks.

If those survive into the `.tex` file, the file becomes harder to read and can sometimes break formatting expectations. Converting them back to actual newlines makes the content more usable.

### 10.4 Limitation

This helper is intentionally lightweight. It does not parse arbitrary markdown or try to understand nested fences. It assumes the model output is mostly sane and only needs cleanup.

---

## 11. `PDFCompilerService`: What It Does

`PDFCompilerService` transforms raw LaTeX into a compiled PDF and stores the results.

Its responsibilities are lower-level than the generator’s responsibilities.

It is concerned with:

- filesystem setup
- TeX asset management
- compiler invocation
- output validation
- storage upload

Where the generator thinks in terms of concepts and prompts, the compiler thinks in terms of files and processes.

---

## 12. `PDFCompilerService`: Constructor And Startup Validation

```python
def __init__(self, storage_client: Optional[StorageClient] = None):
```

The constructor accepts an optional `StorageClient`.

### 12.1 `latex_assets_dir`

```python
self.latex_assets_dir = Path(__file__).parent.parent / "latex_assets"
```

This is where the service expects style files, logos, themes, and custom `.sty` assets to live.

### 12.2 `compilation_timeout`

The timeout is set to 30 seconds.

That is a deliberate operational guardrail:

- enough time for most Beamer decks
- short enough to prevent a stuck TeX process from hanging forever

### 12.3 `_verify_latexmk_installed()`

The constructor calls `_verify_latexmk_installed()` immediately.

This means the service will fail fast if the machine lacks a TeX toolchain.

That is better than discovering the problem only after a request is already in progress.

---

## 13. `_verify_latexmk_installed()`: Environment Readiness Check

This helper runs:

```python
latexmk --version
```

### 13.1 Why `latexmk`

`latexmk` is preferred over manual repeated `pdflatex` runs because it can determine whether additional passes are actually necessary.

That reduces wasted work and keeps the pipeline cleaner.

### 13.2 Success Path

If the command exits with status 0, the service logs that `latexmk` is available.

### 13.3 Failure Paths

- If `latexmk` is missing, it raises a `RuntimeError` with installation guidance.
- If some other exception occurs, it logs a warning instead of immediately failing in that block.

This gives the deployment a clear signal when the toolchain is incomplete.

---

## 14. `compile_latex_to_pdf()`: The Compiler’s Main Workflow

```python
async def compile_latex_to_pdf(...)
```

This method is the top-level compiler pipeline.

### 14.1 Step 1: Log The Request

The method logs the concept ID being compiled.

### 14.2 Step 2: Validate The LaTeX Before Compiling

```python
self._validate_latex_content(latex_content, concept_id)
```

This is a pre-flight safety check for common LLM mistakes.

### 14.3 Why Validate Early

Compilation errors from TeX can be noisy and expensive to debug.

Catching obvious mistakes before spawning `latexmk` saves time and produces clearer error messages.

### 14.4 Step 3: Create A Temporary Working Directory

```python
with tempfile.TemporaryDirectory() as temp_dir:
```

Each compilation gets its own isolated workspace.

That isolation prevents:

- file collisions between concurrent requests
- leftover aux files from contaminating future builds
- accidental dependency on state from a previous compile

### 14.5 Step 4: Copy LaTeX Assets

If `app/latex_assets/` exists, every file and subdirectory is copied into the temp workspace.

That workspace therefore contains everything the compiler needs locally:

- `.sty` files
- logos
- theme files
- any other static TeX resources

### 14.6 Why Copy Assets Instead Of Referencing Them In Place

Copying makes the compilation self-contained.

That is valuable because:

- the temp directory becomes a reproducible build unit
- `latexmk` can resolve assets from a known local directory
- the build is less dependent on the original repository layout

### 14.7 Step 5: Write The `.tex` File

The LaTeX source is written to:

```python
{concept_id}.tex
```

inside the temp directory.

This is the canonical source file that `latexmk` will compile.

### 14.8 Step 6: Run `latexmk`

The service then calls `_compile_with_latexmk(...)`.

This is where the actual PDF build happens.

### 14.9 Step 7: Upload Results

Once the PDF bytes are available, `_upload_to_storage(...)` uploads both the source and compiled output.

### 14.10 Step 8: Return The Storage Paths

The method returns the paths generated by the storage client.

That means the caller can persist, display, or emit them in an event without needing to know whether the backend was MinIO or GCS.

---

## 15. `_compile_with_latexmk()`: The Actual TeX Build

This helper is the subprocess wrapper around `latexmk`.

### 15.1 Command Shape

The compiler runs:

```bash
latexmk -pdf -interaction=nonstopmode -halt-on-error -file-line-error <texfile>
```

### 15.2 What Each Flag Means

- `-pdf` tells `latexmk` to produce a PDF.
- `-interaction=nonstopmode` prevents interactive pauses.
- `-halt-on-error` makes compilation stop on the first serious error.
- `-file-line-error` produces error messages with file and line numbers.

### 15.3 Why This Is Better Than A Blind Double Pass

Instead of always running the compiler twice, `latexmk` decides whether additional passes are necessary.

That matters because:

- many Beamer decks do not need multiple passes
- extra passes cost CPU
- automatic dependency tracking is more robust

### 15.4 Subprocess Settings

The compiler runs the command with:

- `cwd=working_dir`
- `capture_output=True`
- `text=True`
- `timeout=self.compilation_timeout`

This ensures:

- all output is captured for debugging
- the process cannot hang forever
- the build happens in the isolated temp directory

### 15.5 Failure Handling

If `latexmk` exits non-zero:

- the service logs the tail of stdout
- it raises a `RuntimeError`

If the process exceeds the timeout:

- the service raises a timeout-specific `RuntimeError`

If any other unexpected issue occurs:

- the service wraps it in a generic failure message

### 15.6 Output Validation

After `latexmk` succeeds, the service checks:

- whether the PDF file exists
- whether the file is non-empty

This is important because a zero exit code is not always enough to trust the result.

### 15.7 Why Read The PDF Back Into Memory

The upload layer expects bytes.

So the compiler reads the generated `.pdf` file into `pdf_bytes` before returning it.

That makes the next upload step easy and keeps the temporary workspace ephemeral.

---

## 16. `_upload_to_storage()`: Persisting The Artifacts

This helper uploads both the `.tex` source and the compiled `.pdf`.

### 16.1 Path Structure

The storage path is built as:

```python
{actor_id}/{course_id}/concepts/{concept_id}/{concept_id}.tex
{actor_id}/{course_id}/concepts/{concept_id}/{concept_id}.pdf
```

This gives a predictable hierarchy with three useful levels:

- actor
- course
- concept

### 16.2 Why This Hierarchy Is Useful

It makes object storage easy to browse and reason about.

It also keeps artifacts naturally partitioned by owner and course context.

### 16.3 Uploading The `.tex`

The original LaTeX string is uploaded with content type:

```python
application/x-tex
```

### 16.4 Uploading The `.pdf`

The compiled bytes are uploaded with content type:

```python
application/pdf
```

### 16.5 Why Store Both Files

Keeping both artifacts is useful for:

- debugging compilation issues later
- auditing what the model produced
- reproducing generated slides
- allowing downstream tools to inspect either source or output

### 16.6 Error Behavior

If either upload fails, the method logs the failure and raises a `RuntimeError`.

That is deliberate because a compile that cannot be stored is not a successful end-to-end generation.

---

## 17. `_validate_latex_content()`: Early Safety Checks

This method is short but important.

### 17.1 What It Checks

It currently looks for empty `\titleframe{}` patterns.

That is a common failure mode when LLM output is malformed or one of the required title arguments gets lost.

### 17.2 Why This Matters

An empty title frame can break the expected structure of the deck and may also trigger LaTeX errors.

Checking for it before compilation makes the failure message more direct and easier to understand.

### 17.3 Design Philosophy

This is a “cheap guardrail” rather than a full LaTeX parser.

It is intentionally narrow:

- fast
- easy to understand
- focused on a known LLM mistake

That is a good fit for a pre-flight validation layer.

---

## 18. How The Two Services Work Together

The generator and compiler are tightly connected, but they do not overlap in responsibility.

### 18.1 Generator Responsibilities

`LatexGeneratorService`:

- understands concept data
- writes prompts
- handles model interaction
- cleans response text
- decides when to use local sample content

### 18.2 Compiler Responsibilities

`PDFCompilerService`:

- verifies environment tooling
- manages files and temp workspace
- invokes the TeX toolchain
- validates output
- uploads artifacts

### 18.3 Why That Boundary Is Good

This boundary makes the system easier to:

- debug
- test
- replace
- extend

If prompt rules change, only the generator changes.

If TeX or storage behavior changes, only the compiler changes.

---

## 19. Failure Modes And What They Usually Mean

### 19.1 Prompt File Missing

If `base_latex_prompt.md` is missing, generation falls back to a simple prompt.

That usually means the repo was packaged incorrectly or assets were moved.

### 19.2 Sample File Missing In Local Mode

If `sample.tex` is absent in local mode, the generator raises `FileNotFoundError`.

That means local test mode is incomplete.

### 19.3 OpenAI Response Issues

If the model call fails or returns malformed content, the generator logs the error and re-raises.

### 19.4 LaTeX Validation Failure

If `_validate_latex_content()` finds a bad title frame, compilation stops before `latexmk` runs.

### 19.5 Missing `latexmk`

If `latexmk` is not installed, the compiler cannot function and raises a startup error.

### 19.6 `latexmk` Compilation Failure

This usually means:

- malformed LaTeX
- missing asset
- unsupported command
- bad package usage

### 19.7 Storage Upload Failure

If upload fails, the deck may have compiled successfully but the pipeline still fails because the result is not safely persisted.

---

## 20. Why The Current Design Is Structured This Way

The implementation reflects a few practical priorities.

### 20.1 Reliability Over Pure Creativity

The prompt is highly constrained because generated LaTeX must compile.

### 20.2 Reproducibility

The compiler uses a temp directory and copies assets so each build is isolated.

### 20.3 Environment Awareness

Local mode uses `sample.tex`, while non-local mode uses the model.

### 20.4 Operational Safety

Timeouts, startup checks, and output validation prevent the pipeline from silently failing.

### 20.5 Observability

The service logs important steps so operators can trace a request through generation, compilation, and upload.

---

## 21. Mental Model: “Writer” And “Compiler”

If you want a simple way to remember the split:

- `LatexGeneratorService` is the **writer**
- `PDFCompilerService` is the **compiler**

The writer produces intent.

The compiler turns that intent into a real artifact.

That separation keeps the system clean and makes the whole pipeline much easier to understand.

---

## 22. Quick Summary

- `LatexGeneratorService` loads prompt rules, shapes concept data into a strict instruction set, calls the model or local sample, cleans the result, and hands it off.
- `PDFCompilerService` validates the LaTeX, compiles it with `latexmk`, verifies the PDF, and uploads both source and output.
- `StorageClient` hides whether the files go to MinIO or GCS.
- `ConceptData` defines the structured input that drives the whole process.

In short, the generator creates the `.tex`, and the compiler turns the `.tex` into a durable PDF artifact.

