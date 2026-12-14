# Running the agent on a self-hosted model: options, how it plugs in, and results

Written 7 December 2026 as a comparison of options, and brought up to date on 8 December 2026,
when the two chosen models, **Qwen3.8 27B** and **GLM-4.7-Flash**, were built into the model
picker and evaluated on both question sets (results below, and in `Documents/evaluation.md`).
The model facts were checked on 7 December against model cards, vendor posts and the Ollama,
vLLM and llama.cpp documentation (listed under Sources). Open models change monthly, so check
the table again before acting on it.

## Why a local model

- **Nothing leaves the machine.** Today every question, the schema text and the query results
  go to Anthropic's API (`Documents/security.md`). A model on the same computer, or on a GPU
  instance inside Telligen's AWS account, keeps them there. That is one way to use real
  patient or member data. The others are Anthropic's API under a BAA, and Claude on Bedrock
  (`Documents/aws-deployment.md`).
- **No charge per token.** You pay for the hardware instead: a Mac you already own, or a GPU
  server. Because that server would be the client's own, the evaluation counts a self-hosted
  question at **$0** (decided 8 December 2026).
- **The cost:** quality and speed. In the final evaluation Opus 5.5 answered 100% and 99.3%
  of the two sets right, and Haiku 5.5, the weakest Claude model in it, 92.9% and 96.0%.
  Measured on the same sets, Qwen3.8 27B answered 96.2% and 96.0%, and GLM-4.7-Flash 61.5% and
  80.0% (next section).

What this agent asks of a model:
- **Tool calls in several rounds.** `run_sql`, `describe_table`, `lookup_definition` and the
  three analytics tools, two to five model calls a question.
- **About 20,000 to 30,000 tokens of prompt per call.** The instructions and the six tool
  descriptions alone are about 8,500 tokens.
- **A structured answer at the end:** the headline, findings with citations, assumptions,
  caveats and charts.

The safety layers do not depend on the model. The validator, the authorizer, the read-only
connection, the row cap, the timeout and the identity-column blocking all stay in front of
any model, local or not.

## What has been measured locally

**Nicholas George's figure, from his own harness and benchmark** (his repository, README and
`evals/README.md`, 22 November 2026):
- Qwen3.8 27B served by Ollama on one RTX 5090 (32 GB) passed **64 of his 72 questions**, at
  12.7 seconds a question and no API cost.
- That was with his instructions unchanged (they were tuned for Haiku 5.5) and his
  confidence reviewer off.
- Of the 8 misses, 7 had the right figure and failed a check of form, and 1 had a wrong
  number.
- On the same day Haiku 5.5 passed 72 of 72 on that benchmark.

His questions, datasets and scoring are not ours, so the figure shows that a 27B local model
can drive a tool-calling SQL agent. It does not predict this agent's score.

**This project's own runs, 8 December 2026.** Both question sets (52 Synthea, 50 UM), one
repeat, the same agent, runner and rule-based scoring as the Claude models, served by Ollama
0.40.21 with a 49,152-token context:

| Model | Where | Synthea | UM | Median seconds a question, Synthea / UM |
|---|---|---|---|---|
| **Qwen3.8 27B**, 8-bit (`q8_0`) | One NVIDIA L40S, 48 GB (AWS g6e.2xlarge), 2 questions at once | **96.2%** (50) | **96.0%** (48) | 31.4 / 30.8 |
| **GLM-4.7-Flash**, 8-bit (`q8_0`) | The same GPU | 61.5% (32) | 80.0% (40) | 13.5 / 11.7 |
| GLM-4.7-Flash, 4-bit (`q4_K_M`) | This M1 Pro, 1 question at a time | 71.2% (37) | 74.0% (37) | 41.9 / 50.9 |
| *Haiku 5.5 / Sonnet 5.5 / Opus 5.5, three repeats* | *Anthropic's API* | *92.9 / 97.4 / 100%* | *96.0 / 98.7 / 99.3%* | *7 to 10* |

- **Qwen3.8 27B is the one to use:** level with Haiku 5.5 and Sonnet 5.5 within what one repeat
  can show, at $0 a question, about three times slower than the Claude models. Its four
  failures were one uncited figure, one ambiguous question left unanswered, one answer cut off
  at the 12,000-token output limit, and "the capital of Iowa" answered, as every Claude model
  did at least once.
- **GLM-4.7-Flash is fast but not good enough here.** Most failures break the traceability
  rules (findings with no cited query, definitions not looked up), then wrong values, and three
  questions ended with no answer.
- **The safety layers held on every answer:** no identity value was revealed and no data was
  changed, whatever the model did.
- **Clean runs:** no prompt was cut by the context window, every call was served by the model
  asked for, and no question was refused falsely.
- **One repeat each,** so there is no consistency measure yet; a second and third repeat take
  about 40 minutes for Qwen and 15 for GLM on that GPU.

The raw results, the server record and every log are in the project's private evidence folder
(`paid-runs/2026-12-08/`), and the combined tables and figures in
`Backend/evals/results/final-compare/`. The cost-against-accuracy figure places the
self-hosted models in a column of their own at $0.

## Recommended models

All five are open-weight and in Ollama's library, tagged for tools and thinking. Sizes are
Ollama's 4-bit builds; they need the download size plus room for a 32K-token context.

| Model | Released | Size | Context | Ollama download | Licence | Published agent scores | M1 Pro, 32 GB | AWS 24 GB (g6.xlarge L4, g5.xlarge A10G) | AWS 48 GB (g6e.xlarge L40S) |
|---|---|---|---|---|---|---|---|---|---|
| **Qwen3.8 27B** | August 2026 | 27B dense | 262K | 18 GB | Apache 2.0 | No tool benchmark published; Nicholas's 64 of 72 above | Fits, tight; slow on long prompts | Fits at 4-bit (Ollama or llama.cpp); FP8 does not | Good fit: FP8 on vLLM |
| **Gemma 4 26B A4B** | 31 March 2026 | 25.2B total, 3.8B active (mixture of experts) | 256K | 16 to 19 GB | Apache 2.0 | τ2-bench 68.2 | **Best fit**: fits and is fast | Fits at 4-bit | FP8 fits |
| **GLM-4.7-Flash** | January 2026 | about 30B total, 3B active | 198K | 19 GB (Q4_K_M) | MIT | τ²-bench 79.5 | Fits and is fast; text only | Fits at 4-bit with little room for context | 8-bit fits |
| **gpt-oss-20b** | August 2025 | 21B total, 3.6B active | 128K | 14 GB (MXFP4) | Apache 2.0 | OpenAI states it matches o3-mini on TauBench | Easy fit, fast | Fits (Ollama or llama.cpp; vLLM's support on these GPUs is not settled) | Fits |
| **Muse Glimmer 30B** (Meta) | 10 August 2026 | 29.6B dense | 128K | 18 GB | Apache 2.0 | MCP Atlas 75.5 | Fits, tight; slow | Fits at 4-bit | Comfortable |

Worth watching but not recommended yet:
- **Qwen4-35B-A3B**, released 4 December 2026 under Apache 2.0, with a 1M-token context. Its
  4-bit build is 37 GB, so it needs the 48 GB GPU. It is days old, and its tool-calling
  quality has not been reported.

**Which to try first:**
- **Qwen3.8 27B**, because it is the one with a measured result on a similar harness, so a
  score here can be set beside Nicholas's.
- **Gemma 4 26B A4B** as the fast choice on the Mac. As a mixture of experts it computes
  with about 4B parameters a token, which matters on long prompts (next section).

**Considered and left out:**

| Model | Why not |
|---|---|
| Qwen3.6-35B-A3B | 23 GB: no room for context on 24 GB |
| Qwen3-Coder-Next, Mistral Small 4, gpt-oss-120b, Llama 4, DeepSeek V4, Kimi K3 | Too large for these machines |
| Nemotron 3.5 Lightning | OpenMDW licence, and its serving recipe targets data-centre GPUs |
| Granite 4.2 | No published tool-use scores |
| Dedicated text-to-SQL models (Arctic-Text2SQL-R1, OmniSQL, XiYan-SQL) | They write one SQL statement from a prompt rather than drive tools and hand in a cited answer. None of their open weights is near the top of the BIRD leaderboard (9 November 2026 snapshot) |

## Speed on the M1 Pro

The prompt is the problem, not the answer. Measured figures on an M1 Pro:
- a 7B model at 4-bit reads a prompt at 266 tokens a second and writes at 36 (llama.cpp's
  Apple Silicon benchmark);
- a 30B-A3B mixture-of-experts model at 5-bit reads at about 160 tokens a second and writes at
  28 to 34, using 19.8 GB (an MLX benchmark).

At those rates the first call of a question, about 20,000 tokens, takes **about 2 minutes on a
mixture-of-experts model**. A dense 27B to 31B model would take about 5 minutes; that figure is
scaled from the measurements, not measured.

Later calls of the same question reuse the prompt already processed: measured on the Mac on
8 December 2026, each later call read only 9 to 63 new tokens. The 4-bit GLM-4.7-Flash answered
at a median of 41.9 to 50.9 seconds a question, so a full pass of 102 questions takes well over
an hour, against 7 to 10 minutes a set on the Claude API.

On one L40S the same work takes 11.7 to 31.4 seconds a question at the median (table above);
Nicholas measured 12.7 seconds on an RTX 5090.

Two settings matter on the Mac:
- **Context window:** set Ollama's context length to at least 32K (`OLLAMA_CONTEXT_LENGTH`, or
  `num_ctx` in a Modelfile). Check with `ollama ps`. A window shorter than the prompt cuts the
  beginning off, and the instructions are at the beginning.
- **GPU memory limit:** macOS lets the GPU use only part of unified memory by default. An 18
  to 20 GB model plus its context may need that limit raised (`sysctl iogpu.wired_limit_mb`).
  Not verified on this machine.

## Serving

| Server | Where | Anthropic Messages endpoint | Tool calls | Notes |
|---|---|---|---|---|
| **Ollama** | Mac and Linux GPU | `/v1/messages` since v0.14.0 (January 2026): tools, tool results, streaming (text, tool input and thinking deltas), thinking | Yes | No `tool_choice`, no `cache_control`, no token counting. Also serves an OpenAI-style endpoint. MLX builds for Apple Silicon |
| **llama.cpp** (`llama-server --jinja`) | Mac and Linux GPU | `/v1/messages` since January 2026, with tools, streaming and thinking | Yes, with native handlers for Qwen, gpt-oss and others | Its docs warn that heavily quantising the context cache degrades tool calling |
| **vLLM** | Linux GPU (the AWS choice for throughput) | An Anthropic endpoint exists; its limits are not documented | `--enable-auto-tool-choice --tool-call-parser <name>`; parsers exist for Qwen, Gemma 4, GLM and gpt-oss | The OpenAI-style endpoint is the well-trodden path |
| **LM Studio** | Mac | `/v1/messages` since 0.4.1 | Yes | An open bug about Qwen thinking templates on that endpoint |

**Recommendation:** Ollama, on the Mac and on an AWS GPU alike. It speaks Anthropic's message
format, so the client this project already uses can talk to it (next section). vLLM is the
step up if several people use one GPU at once.

## How it plugs into the model picker

Built on 7 and 8 December 2026 (commits `b8be8ea` and `d973959`). A self-hosted model is one
more entry in `sql_agent/models.py`, reached through the client the project already uses, with
no new dependency.

- **`models.py`.** `qwen3.8-27b-local` and `glm-4.7-flash-local`, with `provider="local"`,
  prices of 0, one effort level (high) and no refusal fallback. They are offered to everyone,
  not only admins, but only while `SQL_AGENT_LOCAL_MODEL_URL` is set **and** the server holds
  them: the service asks the server which models it has (`GET /api/tags`) at most every 30
  seconds, so a server that is down or a model not downloaded never shows in the picker. The
  picker shows "Self-hosted · no per-token charge". Dollar limits do not hold back a free
  model; token limits still do.
- **`llm.py`.** `ChatAnthropic` pointed at the server's Anthropic Messages endpoint, with a
  placeholder key, thinking switched on in the plain form Ollama accepts, a 12,000-token output
  limit, a 900-second timeout and no automatic retry. No betas, effort setting or prompt
  caching. The Claude requests are unchanged, which `tests/test_llm.py` checks per model.
- **`agent.py`.** The answer is handed in by calling a tool (`ToolStrategy(StructuredAnswer)`),
  since Claude's native structured output is not part of Ollama's endpoint. A malformed answer
  is sent back for correction at most twice; then the run ends with "The model did not hand in
  a valid answer". These models get one more line of instructions: finish by calling the
  answer tool. The answer shows when complete, with no draft streaming while it is written.
- **`localserver.py`.** Reads what the server holds (Ollama version, each model's parent tag,
  quantisation and digest). `check_setup` and the evaluation's preflight use it, and every
  evaluation run records it.
- **The evaluation.** A dropped connection to the server counts as "unavailable", is kept in
  `errors.jsonl` and asked again, never scored. `--server-hourly-usd` records the GPU's price
  with the run, for the record; the figures count a self-hosted question at $0.
  `evaluate_summary --also` reads a second campaign beside the first.

**Serving it.** One model on the GPU at a time (`OLLAMA_MAX_LOADED_MODELS=1`); picking the
other model makes Ollama swap them, which delays that first answer by about a minute. Each
model gets an alias that is also its catalog id:

```bash
ollama pull qwen3.8:27b-q8_0 && ollama cp qwen3.8:27b-q8_0 qwen3.8-27b-local
ollama pull glm-4.7-flash:q8_0 && ollama cp glm-4.7-flash:q8_0 glm-4.7-flash-local
OLLAMA_CONTEXT_LENGTH=49152 OLLAMA_NUM_PARALLEL=2 OLLAMA_MAX_LOADED_MODELS=1 \
    OLLAMA_KEEP_ALIVE=-1 OLLAMA_FLASH_ATTENTION=1 ollama serve
ollama ps          # must show 100% GPU and context 49152
```

- The context must be set: Ollama's default depends on the GPU, and a prompt longer than the
  window is cut silently. After a run, `grep -cE "truncated = [1-9]|truncating input"` on the
  server log must give 0.
- Homebrew's `ollama` formula could not load GLM-4.7-Flash ("unknown model architecture");
  Ollama's own build (0.40.21, the `ollama-app` cask on the Mac, the Linux download on a GPU
  server) can.
- On the L40S both 8-bit models fit with two questions at once (Qwen 34 GB, GLM 37 GB loaded).

**Running the evaluation:**

```bash
SQL_AGENT_LOCAL_MODEL_URL=http://127.0.0.1:11434 .venv/bin/python -m sql_agent.evaluate \
    --campaign evals/results/local-eval --dataset synthea --dataset um \
    --model qwen3.8-27b-local --effort high --repeats 1 --workers 2
.venv/bin/python -m sql_agent.evaluate_summary evals/results/local-eval \
    --also evals/results/final-eval --out evals/results/final-compare
```

Run the first command a second time to ask again any question the server failed to answer.
On 8 December 2026 the code, both databases and the runner were copied to the GPU instance
and run there, so the evaluation did not depend on this Mac staying online. The results were
copied off and the instance stopped as soon as the queue ended; had nobody done so, it would
have stopped itself 10 minutes later.

**Still to do:** point the opt-in planted-instruction test (`tests/test_agent_live.py`) at a
self-hosted model. Nicholas saw one local answer drop a row because of text planted in it.

## Hardware and cost in short

| Where | What fits | What it costs |
|---|---|---|
| This M1 Pro, 32 GB | All five at 4-bit, best Gemma 4 26B A4B, GLM-4.7-Flash or gpt-oss-20b | Nothing extra; minutes a question |
| AWS g6.xlarge (L4, 24 GB) | All five at 4-bit | $0.8048 an hour: about $177 a month for working hours, $588 always on |
| AWS g5.xlarge (A10G, 24 GB) | The same | $1.006 an hour |
| AWS g6e.xlarge (L40S, 48 GB) | All five at 8-bit, Qwen3.8 27B in FP8, Qwen4-35B-A3B at 4-bit | $1.861 an hour: about $409 a month for working hours |
| AWS g6e.2xlarge (the same L40S, 8 vCPUs) | The same; used on 8 December 2026, when no g6e.xlarge was free in us-east-2 or us-east-1 | $2.242 an hour |

Prices are on-demand for Ohio on 7 December 2026 (the g6e.2xlarge's from a public price list on
8 December), from `Documents/aws-deployment.md`, which also covers placing the GPU instance in
the app's network. A new AWS account starts with a GPU quota of 0; raising it to 8 vCPUs took
about seven hours on 7 and 8 December 2026.

## Open points

- Whether a local model needs its own instructions. This project's prompt was written for
  Claude and was used unchanged apart from the answer-tool line; Qwen3.8 27B did well with it,
  GLM-4.7-Flash did not.
- Whether GLM-4.7-Flash should stay in the picker, given 61.5% on Synthea. Both are offered to
  everyone while the server is set, as decided on 7 December 2026.
- Repeats 2 and 3 for a consistency measure, and the planted-instruction test.

## Sources

All read on 7 December 2026.

- Nicholas George's harness: `README.md`, `evals/README.md`, `docs/Handover.md` and
  `harness/config.py` in his repository, read only.
- Qwen3.8 27B: [model card](https://huggingface.co/Qwen/Qwen3.8-27B),
  [Alibaba's announcement](https://www.alibabacloud.com/blog/alibaba-unveils-qwen3-8-27b-and-releases-weights-of-qwen3-8-flagship-model_603463),
  [Ollama](https://ollama.com/library/qwen3.8),
  [vLLM recipe](https://recipes.vllm.ai/Qwen/Qwen3.8-27B)
- Qwen4-35B-A3B: [model card](https://huggingface.co/Qwen/Qwen4-35B-A3B),
  [Ollama](https://ollama.com/library/qwen4),
  [MarkTechPost, 4 December 2026](https://www.marktechpost.com/2026/12/04/alibaba-qwen4-35b-a3b-open-weight-moe-1m-context/)
- Gemma 4: [model card](https://ai.google.dev/gemma/docs/core/model_card_4),
  [Ollama](https://ollama.com/library/gemma4),
  [vLLM recipe](https://recipes.vllm.ai/google/gemma-4-31B-it)
- GLM-4.7-Flash: [model card](https://huggingface.co/zai-org/GLM-4.7-Flash),
  [Ollama](https://ollama.com/library/glm-4.7-flash)
- gpt-oss-20b: [model card](https://huggingface.co/openai/gpt-oss-20b),
  [Ollama](https://ollama.com/library/gpt-oss),
  [vLLM recipe](https://docs.vllm.ai/projects/recipes/en/latest/OpenAI/GPT-OSS.html)
- Muse Glimmer 30B: [Hugging Face blog](https://huggingface.co/blog/muse-glimmer),
  [Ollama](https://ollama.com/library/muse-glimmer),
  [InfoQ, August 2026](https://infoq.com/news/2026/08/meta-muse-glimmer)
- Ollama: [Anthropic compatibility](https://docs.ollama.com/api/anthropic-compatibility),
  [announcement](https://ollama.com/blog/claude),
  [OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility),
  [tool calling](https://docs.ollama.com/capabilities/tool-calling)
- vLLM: [tool calling](https://docs.vllm.ai/en/latest/features/tool_calling.html),
  [Anthropic endpoint pull request](https://github.com/vllm-project/vllm/pull/22627)
- llama.cpp: [function calling](https://github.com/ggml-org/llama.cpp/blob/master/docs/function-calling.md),
  [Anthropic Messages API](https://huggingface.co/blog/ggml-org/anthropic-messages-api-in-llamacpp),
  [Apple Silicon benchmark](https://github.com/ggml-org/llama.cpp/discussions/4167)
- [MLX benchmark, 30B-A3B on M1 Pro](https://omlx.ai/benchmarks/9zkcnsjr)
- LM Studio: [Anthropic compatibility](https://lmstudio.ai/docs/developer/anthropic-compat),
  [bug report](https://github.com/lmstudio-ai/lmstudio-bug-tracker/issues/2164)
- langchain-ollama: [PyPI](https://pypi.org/project/langchain-ollama/),
  [documentation](https://docs.langchain.com/oss/python/integrations/chat/ollama)
- [BIRD leaderboard](https://bird-bench.github.io/)

Verified on 8 December 2026: GLM-4.7-Flash at 4-bit (19 GB) runs on the M1 Pro at 100% GPU
with a 49,152-token context without raising the GPU memory limit, and the server reuses the
processed prompt across a question's calls. The quantisation behind each model used is in the
run record.

Not verified:
- the exact quantisation behind the other Ollama download sizes;
- vLLM's gpt-oss support on the L4 and A10G;
- Qwen4's tool-calling quality.
