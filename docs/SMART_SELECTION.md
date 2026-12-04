# Smart Engine & Model Selection

Delegata automatically selects the best available AI engine and model for each task based on:
- API key availability
- Task complexity
- Cost optimization
- Agent preferences

## How It Works

### 1. Engine Selection

Engines are selected in order of preference, filtered by availability:

1. **Claude (Anthropic API)** - Highest quality, best for production
   - Requires: `ANTHROPIC_API_KEY`
   - Best for: Streaming output, cost tracking, retry logic

2. **Antigravity (Google Gemini API)** - Fast and reliable
   - Requires: `GEMINI_API_KEY` or `ANTIGRAVITY_API_KEY`
   - Best for: Task decomposition, quick responses

3. **Codex (OpenAI API)** - Alternative backend
   - Requires: `OPENAI_API_KEY`
   - Best for: OpenAI-specific integrations

4. **Cursor (Local)** - Always available
   - Requires: Nothing (local only)
   - Best for: Node/TS development tasks

**Fallback Logic:**
- If an agent specifies `engine: claude` but `ANTHROPIC_API_KEY` is not configured, Delegata falls back to the next available engine (typically Antigravity)
- The system logs which engine was selected and why

### 2. Task Complexity Assessment

Tasks are automatically assessed for complexity based on keywords and characteristics:

#### Flagship Complexity
**Indicators:**
- Keywords: architecture, design, security, audit, review, refactor, optimize, migrate, scale
- Keywords: distributed, performance, algorithm, concurrent, cryptography
- Keywords: auth, compliance, GDPR, HIPAA
- Task type: ops (requires careful reasoning)
- Long task descriptions (>500 chars)

**Model Selection:**
- Claude: Opus 4.8
- Gemini: gemini-2.5-pro (via `opus` alias)
- OpenAI: GPT-4

**Examples:**
- "Design distributed authentication system with OAuth2 and GDPR compliance"
- "Refactor payment processing architecture for better scalability"
- "Security audit of authentication middleware"

#### Balanced Complexity
**Indicators:**
- Task type: knowledge (research benefits from good reasoning)
- Medium task descriptions (100-500 chars)
- Standard development work

**Model Selection:**
- Claude: Sonnet 4.6
- Gemini: gemini-3.5-flash (via `composer-2` alias)
- OpenAI: GPT-4 Turbo

**Examples:**
- "Implement user profile page with React"
- "Add pagination to API endpoint"
- "Deploy chatbot application to production"

#### Fast Complexity
**Indicators:**
- Keywords: fix typo, update doc, add comment, format, lint, rename
- Keywords: move file, delete, cleanup, simple, quick, minor, small change
- Short task descriptions (<100 chars)

**Model Selection:**
- Claude: Haiku 4.5
- Gemini: gemini-2.5-flash (via `sonnet` alias)
- OpenAI: GPT-3.5 Turbo

**Examples:**
- "Fix typo in README file"
- "Add JSDoc comments to utility functions"
- "Rename variable for clarity"

#### Ultra-Fast Complexity
**Indicators:**
- Very simple, routine operations

**Model Selection:**
- Claude: Haiku 4.5
- Gemini: gemini-3.1-flash-lite (via `haiku` alias)
- OpenAI: GPT-3.5 Turbo

### 3. Agent Preferences

Agents can specify preferences in their profile:

```yaml
---
# agents/my-agent.md
---

## Runtime

engine: claude
model: sonnet
```

**Preference Behavior:**
- **Engine preference:** Used if the engine is available (API key configured)
  - If unavailable, falls back to best available engine
- **Model preference:** Always respected when specified
  - Allows agents to override complexity-based selection
  - Useful for specialized agents (e.g., always use flagship for security work)

**Override Smart Selection:**
To let smart selection choose the model based on complexity, omit the `model` field or set it to `null`.

## Cost Optimization

The system optimizes for cost by:

1. **Using fast models for simple tasks**
   - "Fix typo" uses Haiku (~$0.80/M input tokens)
   - Instead of Opus (~$15/M input tokens)
   - **19x cheaper** for straightforward work

2. **Reserving flagship models for complex reasoning**
   - Architecture design uses Opus/gemini-2.5-pro
   - Ensures quality where it matters most

3. **Balanced models for standard work**
   - Most development tasks use Sonnet/gemini-3.5-flash
   - Good balance of quality and cost

## Viewing Engine Status

```bash
# See which engines are available
uv run delegata engines
```

Output shows:
- ✓ Available engines (API keys configured)
- ✗ Not configured engines (needs API key)
- Model options for each engine
- Setup instructions

Example output:
```
AI Engines:

  claude (Anthropic API)
    Status: ✓ Available
    Models: opus (4.8), sonnet (4.6), haiku (4.5)
    Use for: Streaming output, cost tracking, retry logic

  antigravity (Google Gemini API)
    Status: ✓ Available
    Models: gemini-3.5-flash, gemini-2.5-pro, gemini-2.5-flash
    Use for: Task decomposition, fast responses

  codex (OpenAI API)
    Status: ✗ Not configured
    Models: gpt-4, gpt-4-turbo, gpt-3.5-turbo
    Use for: Alternative LLM backend
    Setup: delegata config credentials set OPENAI_API_KEY
```

## Dry Run

Test smart selection without running the task:

```bash
uv run delegata run --dry-run --task 2026-06-06-my-task
```

Output shows:
- Task complexity assessment
- Selected engine and model
- Agent preferences
- Available engines
- Reasoning for selection

Example output:
```
Dry run — no agent invoked

  task:       2026-06-06-design-auth-system
  agent:      research-default (local)
  complexity: flagship
  engine:     gemini (agent preference: claude)
  model:      opus (agent preference: composer-2)
  cwd:        /path/to/project
  policy:     ok to run
  prompt:     937 chars

  Selected gemini/opus for complex task requiring advanced reasoning
  (available engines: gemini, codex)
```

This shows:
- Task is **flagship** complexity
- Agent preferred **claude** engine, but it's not available
- Fell back to **gemini**
- Agent preferred **composer-2** model, but was overridden to **opus** for complex task
- **opus** maps to **gemini-2.5-pro** on the Gemini engine

## Configuration Examples

### Minimal Setup (Single Engine)
```bash
# Just configure Gemini
uv run delegata config credentials set GEMINI_API_KEY

# All tasks will use Antigravity (Gemini) with smart model selection
```

### Recommended Setup (Two Engines)
```bash
# Configure both Claude and Gemini
uv run delegata config credentials set ANTHROPIC_API_KEY
uv run delegata config credentials set GEMINI_API_KEY

# System will prefer Claude for production tasks
# Falls back to Gemini if Claude is unavailable
```

### Full Setup (All Engines)
```bash
# Configure all three AI engines
uv run delegata config credentials set ANTHROPIC_API_KEY
uv run delegata config credentials set GEMINI_API_KEY
uv run delegata config credentials set OPENAI_API_KEY

# Maximum flexibility with multiple fallback options
```

## Programmatic Access

The selector module can be used directly in Python:

```python
from delegata.engines.selector import (
    get_available_engines,
    select_engine,
    smart_select_engine_and_model,
    assess_task_complexity,
)

# Check which engines are available
engines = get_available_engines()
# Returns: ['claude', 'antigravity', 'codex']

# Select best engine for task type
engine = select_engine(
    preferred_engine="claude",
    task_type="code",
    runtime="local"
)
# Returns: 'claude' if available, else falls back

# Smart selection (engine + model)
engine, model = smart_select_engine_and_model(
    task=task_obj,
    preferred_engine="claude",
    preferred_model="composer-2",
    runtime="local"
)
# Returns: ('claude', 'sonnet') for balanced task

# Assess complexity
complexity = assess_task_complexity(task_obj)
# Returns: 'flagship' | 'balanced' | 'fast' | 'ultra-fast'
```

## Best Practices

1. **Configure at least two engines** for redundancy
   - Recommended: Claude + Gemini
   - Ensures tasks can always run

2. **Let smart selection choose models** for most agents
   - Only override when you have specific requirements
   - Trust the complexity assessment

3. **Use dry-run to verify selection**
   - Check that the right engine/model is selected
   - Understand cost before running expensive tasks

4. **Monitor costs** in run logs
   - Each run logs token usage and cost (for Claude)
   - Review `runs/` directory for cost tracking

5. **Adjust task descriptions** to improve complexity detection
   - Use keywords like "complex", "architecture", "security" for flagship
   - Use "simple", "quick", "minor" for fast tasks

## Troubleshooting

### "No AI engines configured"
**Problem:** No API keys are set up

**Solution:**
```bash
uv run delegata config credentials set GEMINI_API_KEY
```

### Task uses wrong model
**Problem:** Agent has explicit model preference

**Solution:** Edit agent profile to remove `model:` field, or set to appropriate tier:
```yaml
model: opus      # Flagship tasks
model: sonnet    # Balanced tasks
model: haiku     # Fast tasks
```

### Expensive tasks
**Problem:** Simple tasks using flagship models

**Solution:** Update task title/description with keywords like "simple", "quick", or "minor"

### Engine fallback not working
**Problem:** Task fails instead of using fallback engine

**Solution:** Check that at least one engine is configured:
```bash
uv run delegata engines
```

## Model Mapping Reference

### Delegata Model Aliases
- `opus` - Flagship quality, high cost
- `sonnet` - Balanced quality/speed, medium cost
- `composer-2` - Fast, lower cost
- `haiku` - Ultra-fast, lowest cost

### Engine-Specific Mappings

**Claude (Anthropic):**
- `opus` → `claude-opus-4-8` ($15/M input, $75/M output)
- `sonnet` → `claude-sonnet-4-6` ($3/M input, $15/M output)
- `haiku` → `claude-haiku-4-5` ($0.80/M input, $4/M output)
- `composer-2` → `claude-sonnet-4-6` (alias)

**Antigravity (Gemini):**
- `opus` → `gemini-2.5-pro` (high quality)
- `sonnet` → `gemini-2.5-flash` (balanced)
- `composer-2` → `gemini-3.5-flash` (fast, latest)
- `haiku` → `gemini-3.1-flash-lite` (ultra-fast)
- `antigravity-2b` → `antigravity-preview-05-2026` (Antigravity Agent preview)

**Codex (OpenAI):**
- `opus` → `gpt-4`
- `sonnet` → `gpt-4-turbo`
- `composer-2` → `gpt-4-turbo` (alias)
- `haiku` → `gpt-3.5-turbo`
