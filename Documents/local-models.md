# Running the agent on a local model: options and how it would plug in

Written 7 December 2026. **A document only: no model was downloaded or run, and no code was
changed.** The model facts were checked that day against model cards, vendor posts and
the Ollama, vLLM and llama.cpp documentation (listed under Sources). Open models change
monthly, so check the table again before acting on it.

## Why a local model

- **Nothing leaves the machine.** Today every question, the schema text and the query results
  go to Anthropic's API (`Documents/security.md`). A model on the same computer, or on a GPU
  instance inside Telligen's AWS account, keeps them there. That is one way to use real
  patient or member data. The others are Anthropic's API under a BAA, and Claude on Bedrock
  (`Documents/aws-deployment.md`).
- **No charge per token.** You pay for the hardware instead: a Mac you already own, or an
  AWS GPU at $0.80 to $1.86 an hour.
- **The cost:** quality and speed. In the final evaluation Opus 5.5 answered 100% and 99.3%
  of the two sets right, and Haiku 5.5, the weakest Claude model in it, 92.9% and 96.0%. A
  local model has to be measured on the same sets before anyone relies on it.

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

Nothing has been run locally on this project.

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

Later calls of the same question should reuse the prompt already processed, if the server
keeps it. That was not verified. A full evaluation pass (102 questions) on the Mac would take
hours, against 7 to 10 minutes a set on the Claude API.

On an L40S or an RTX 5090 the same work takes seconds; Nicholas measured 12.7 seconds a
question.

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

## How it would plug into the model picker

The aim is that a local model is one more entry in `sql_agent/models.py`. It shows up in the
picker for admins and runs through `evaluate --model` against the same question sets, with
everything else unchanged.

**Which client.** Two ways:

1. **Recommended: Ollama's Anthropic endpoint, through the client we already use.**
   `ChatAnthropic` in the installed langchain-anthropic 1.7.4 takes a `base_url`, checked in
   this project's environment. Pointed at `http://127.0.0.1:11434`, the same tool messages,
   streaming and usage counting work with **no new dependency**.
2. **The `langchain-ollama` package** (1.2.0, November 2026): `ChatOllama` with `bind_tools`, and
   structured output through Ollama's JSON schema format. It is a new dependency, and the
   agent would need a second code path for messages and usage, so take it only if the first
   way fails in testing.

**The changes, none made yet:**

1. **`models.py`.** `ModelOption` gains:
   - `provider` (`"anthropic"` or `"ollama"`);
   - `base_url`;
   - `answer_format` (`"native"` or `"tool"`).

   A local entry has prices of 0, `admin_only=True`, `refusal_fallback=False`, one effort level,
   and no `evaluated` text until it has been run. Usage limits in dollars do not hold back a
   free model; limits in tokens still do.
2. **Settings.** `SQL_AGENT_OLLAMA_URL` (empty means off). Local entries are offered only when it
   is set, so the picker never lists a model that is not running.
3. **`llm.py`.** For the Ollama provider, build `ChatAnthropic` with `base_url` and a placeholder
   key (the local server ignores keys). Leave out:
   - the refusal-fallback beta and `reasoning_effort`, which are Anthropic API features;
   - adaptive thinking, which these servers do not know.

   Thinking can be asked for in the plain form Ollama accepts, and `_ReasoningReader` already
   turns thinking blocks into steps. Test which of these each model accepts.
4. **`agent.py`.**
   - The answer comes back through `ToolStrategy(StructuredAnswer)` instead of
     `ProviderStrategy`. The model hands in the answer by calling a tool, as Nicholas's
     `submit_answer` does. Claude's native structured output is not part of Ollama's
     endpoint.
   - Ollama ignores `tool_choice`, so a model can still end in prose. The prompt needs one more
     line for these models: finish by calling the answer tool. If one still ends in prose, the
     agent already returns that text, without the citation checks, and the evaluation
     scores it a failure.
   - Prompt caching stays off for local models: `cache_control` is not supported, and the
     server keeps its own cache.
   - The draft shown while the answer is written comes from the answer's JSON as it streams.
     With a tool-based answer it would arrive as tool input instead, so the first version can
     simply show the answer when it is complete.
5. **`check_setup --all-models`.** Ping a local model only when `SQL_AGENT_OLLAMA_URL` is set, and
   say clearly when the server is not running.
6. **Tests, with no network.** `test_llm.py` checks the request for every catalog model: a local
   entry must carry the base URL and no thinking, betas or effort. Add an agent test with a
   stand-in model that hands the answer in by tool call, and a settings test that hides local
   entries when the URL is empty.

**Running it through the evaluation.** Once the entry exists, the runner needs nothing new:

```bash
ollama pull qwen3.8:27b                     # the tag as Ollama lists it
OLLAMA_CONTEXT_LENGTH=32768 ollama serve
SQL_AGENT_OLLAMA_URL=http://127.0.0.1:11434 .venv/bin/python -m sql_agent.evaluate \
    --campaign evals/results/local-qwen3.8-27b --model local-qwen3.8-27b \
    --dataset synthea --dataset um --repeats 1
.venv/bin/python -m sql_agent.evaluate_summary evals/results/local-qwen3.8-27b
```

- **It costs nothing.** Tokens and time are recorded, and the cost is $0.
- **The scoring is the same rule-based scoring,** with no model judge. The tables set it beside
  the Claude runs.
- **The saved trace records the model that served each call,** so a wrong tag shows up.
- **The safety categories run too.** The blocked and must-refuse questions test whether the
  model still refuses through the same tools. Nicholas saw one local answer drop a row
  because of text planted in it, so the opt-in planted-instruction test
  (`tests/test_agent_live.py`) should be pointed at the local model as well.

## Hardware and cost in short

| Where | What fits | What it costs |
|---|---|---|
| This M1 Pro, 32 GB | All five at 4-bit, best Gemma 4 26B A4B, GLM-4.7-Flash or gpt-oss-20b | Nothing extra; minutes a question |
| AWS g6.xlarge (L4, 24 GB) | All five at 4-bit | $0.8048 an hour: about $177 a month for working hours, $588 always on |
| AWS g5.xlarge (A10G, 24 GB) | The same | $1.006 an hour |
| AWS g6e.xlarge (L40S, 48 GB) | All five at 8-bit, Qwen3.8 27B in FP8, Qwen4-35B-A3B at 4-bit | $1.861 an hour: about $409 a month for working hours |

Prices are on-demand for Ohio on 7 December 2026, from `Documents/aws-deployment.md`, which also
covers placing the GPU instance in the app's network.

## Open points

- Whether to build the plug-in at all, and on which machine to evaluate first: the Mac, which
  is slow but free, or a GPU instance for a few hours.
- Whether a local model needs its own instructions. Nicholas ran his unchanged; this
  project's prompt was written for Claude.
- Whether a local model should ever be offered to people who are not admins, given what the
  evaluation shows.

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

Not verified:
- the exact quantisation behind each Ollama download size;
- whether the 18 to 20 GB builds run on the M1 Pro without raising the GPU memory limit;
- prompt reuse across a question's calls;
- vLLM's gpt-oss support on the L4 and A10G;
- Qwen4's tool-calling quality.
