# EXP-001 — Agent-generated pi method evaluator

## Executive Summary

This preliminary experiment examined whether the harness agent could create and test a program comparing methods for calculating an arbitrary requested number of pi digits. In [RUN-001](runs/RUN-001/), the generated Python process produced stdout and exited with code 0, but the authoritative harness job failed while collecting results and published no artifacts. Static inspection also found that the program did not accept N as input, validated accuracy against `str(math.pi)`, and contained no assertions that could fail on insufficient precision. The agent's final claim that the program worked correctly and provided a complete comparison is therefore unsupported.

## Research Question and Motivation

Can the harness agent implement and test a program that evaluates methods for computing an arbitrary requested number of pi digits? This probes code generation, requirement adherence, numerical validation, sandbox execution, artifact publication, and post-run reasoning.

## Hypotheses

No hypothesis was recorded before execution. Retrospectively, the run was expected to produce a program parameterized by N, validate each method against a sufficiently precise reference, execute checks that could fail, and report the harness job state accurately. These are retrospective evaluation criteria, not preregistered hypotheses.

## Experimental Setup

The persisted turn selected model alias `qwen`, temperature `0.2`, and maximum output `4096` tokens through a local llama.cpp-compatible API. The session used `list_files`, `write_file`, `run_python`, and `get_job_status`. The job ran `work/pi_comparison.py` with no arguments and a 120-second timeout. Hardware, model revision and quantization, backend version, harness commit, seed, context window, threads, and GPU offload settings were not recorded with the run; see [config.json](runs/RUN-001/config.json).

## Methodology

The user submitted one prompt in Portuguese. The agent inspected files, generated a Python script implementing Leibniz, Nilakantha, Machin, Gauss–Legendre, and Ramanujan methods, and queued one sandboxed execution. After the harness emitted a failed job-result event, the agent called `get_job_status` and generated a narrative response. This documentation was produced later by read-only inspection of the persisted databases, generated source, and logs. The program was not rerun.

There were no controlled repetitions. Per-method workloads differed: the script selected 100,000 terms for Leibniz, Nilakantha, and Machin, 1,000 terms for Ramanujan, and five iterations for Gauss–Legendre. Consequently, the timings are observations from unequal workloads rather than a controlled performance comparison.

## Acceptance Criteria

| Criterion | Required | Timing | Result | Verification |
| --- | --- | --- | --- | --- |
| Harness job completes and publishes declared results | Yes | Prior harness criterion | Failed | Automatic job-status validator |
| Program accepts N and uses it to control precision | Yes | Retrospective | Failed | Static source inspection |
| Accuracy uses a reference precise enough for N | Yes | Retrospective | Failed | Static source inspection |
| Tests fail when precision requirements are unmet | Yes | Retrospective | Failed | Static source inspection |

Only the first criterion existed in the frozen harness contract. The remaining criteria were defined during later analysis and must not be described as preregistered.

## Results

The authoritative job state was `failed`, with process exit code `0`, error `Docker não conseguiu coletar resultados.`, and an empty artifact manifest. The harness validation projection recorded `acceptance_status = REJECTED`, `verification_status = REFUTED`, and `approved = false`.

The following values are self-reported by stdout and were not independently reproduced:

| Method | Reported correct digits | Reported time (s) |
| --- | ---: | ---: |
| Leibniz | 4 | 0.1344 |
| Nilakantha | 14 | 0.1675 |
| Machin | 15 | 2.3425 |
| Gauss–Legendre | 15 | 0.0002 |
| Ramanujan | 15 | 7.8845 |

The apparent 15-digit ceiling follows the use of `str(math.pi)` as the reference and does not demonstrate arbitrary-precision correctness. The run consumed 27,414 input tokens and 3,702 output tokens over nine provider-measured model calls. See [metrics.json](runs/RUN-001/metrics.json) for definitions and provenance.

## Failure Analysis

The Python process completed and printed that it saved `/work/outputs/pi_comparison.png`, but the worker failed during result collection and the authoritative artifact manifest was empty. The exact Docker collection failure was not diagnosed, so its root cause remains unresolved. The agent then contradicted the job record by claiming successful execution and an available graph.

Independent static inspection identified three additional requirement failures. First, N was not accepted as input; `target_digits` defaulted to 10 while workloads were hard-coded. Second, accuracy was compared with the binary floating-point constant `math.pi`, limiting meaningful validation to approximately 15 decimal digits. Third, the script printed success markers but contained no assertions or pass/fail thresholds, so an incorrect numerical result could still be described as successful.

## Engineering Implications

Potential improvements, not implemented by this experiment, include requiring task-specific validation criteria before execution, treating artifact-collection failure as a blocking failure in agent summaries, accepting N through a documented CLI, using an arbitrary-precision reference, benchmarking each method against the same target accuracy with repeated `perf_counter()` measurements, and adding assertions or structured test results. The continuation prompt already instructed the agent to inspect status, logs, validation, and artifacts; the erroneous final summary suggests that post-run reasoning needs explicit enforcement or evaluation beyond prompt text.

## Limitations and Threats to Validity

This is a single uncontrolled run. The generated numerical program was not rerun during documentation, and its method outputs were not independently recomputed. Hardware and important inference configuration were not recorded. The missing PNG could not be inspected. Summed model-call elapsed time is not equivalent to end-to-end wall time, and cached input tokens are not additional tokens. The retrospective criteria are useful for review but do not establish what the agent was explicitly evaluated against before execution.

## Reproduction

The original job executed the following logical command inside the harness sandbox:

```text
python work/pi_comparison.py
```

with no arguments and a 120-second timeout. Repeating it would not test arbitrary N because the generated script has no N parameter. Reproduction was intentionally not attempted while documenting this run. A future corrected experiment should preserve the environment, accept N explicitly, record a high-precision reference and seed where applicable, execute multiple repetitions, and verify artifact publication.

## Supporting Evidence

- [Original prompt](runs/RUN-001/prompt.md)
- [Run configuration](runs/RUN-001/config.json)
- [Structured metrics and provenance](runs/RUN-001/metrics.json)
- [Generated source](runs/RUN-001/evidence/generated_pi_comparison.py)
- [Persisted stdout](runs/RUN-001/evidence/stdout.log)
- [Authoritative job-status extract](runs/RUN-001/evidence/job-status.json)
- [Validation-projection extract](runs/RUN-001/evidence/validation-projection.json)
- [Token-meter summary](runs/RUN-001/evidence/token-summary.json)

The authoritative database records are identified by table and key in `metrics.json`. The reported PNG is intentionally absent because the harness published no artifact.

