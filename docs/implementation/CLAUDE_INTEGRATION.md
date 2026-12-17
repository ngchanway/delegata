# Claude API Integration

## Overview

The Claude engine provides production-ready integration with Anthropic's Claude API, enabling delegata to execute tasks using Claude's powerful language models.

**Backend Support:**
- ✅ **Direct Anthropic API** - Simple setup with API key
- ✅ **AWS Bedrock** - Enterprise features (VPC, IAM, CloudWatch)

The engine automatically detects which backend to use based on environment variables.

## Features

### ✅ Implemented

- **Streaming Output**: Real-time token streaming to console for immediate feedback
- **Token Tracking**: Detailed input/output token counts logged per run
- **Cost Calculation**: Accurate USD cost tracking based on current pricing
- **Error Handling**: Graceful failure with clear error messages
- **Retry Logic**: Exponential backoff for transient failures (network, timeouts, rate limits)
- **Model Aliasing**: Human-friendly model names (`opus`, `sonnet`, `haiku`)
- **Timeout Protection**: Configurable timeout (default 5 minutes)
- **Comprehensive Testing**: 11 unit tests covering all major functionality

### Architecture

```
delegata/engines/
├── base.py          # EngineResult TypedDict with token/cost fields
├── claude.py        # Claude API implementation (NEW)
├── index.py         # Engine registry (updated)
└── antigravity.py   # Mock engine (unchanged)
```

## Implementation Details

### Token Usage Tracking

Every run logs:
```yaml
tokens_input: 1234      # Prompt tokens
tokens_output: 567      # Completion tokens  
tokens_total: 1801      # Sum
cost_usd: 0.0121       # Calculated cost
model: claude-sonnet-4-6
```

### Cost Calculation

Pricing per million tokens (as of January 2025):

| Model | Input | Output |
|-------|-------|--------|
| Opus 4.8/4.7/4.6 | $15.00 | $75.00 |
| Sonnet 4.6/4.5/4.0/3.7/3.5 | $3.00 | $15.00 |
| Haiku 4.5/4.0/3.5 | $0.80 | $4.00 |

Formula:
```python
cost = (input_tokens / 1M * input_price) + (output_tokens / 1M * output_price)
```

### Error Handling & Retries

**Retryable Errors** (max 3 attempts with exponential backoff):
- `APIConnectionError` - Network failures
- `APITimeoutError` - Request timeouts
- `RateLimitError` - Rate limit exceeded
- `APIError` with 5xx status - Server errors

**Non-Retryable Errors** (fail immediately):
- `APIError` with 4xx status - Client errors (bad request, auth, etc.)
- Missing `ANTHROPIC_API_KEY`
- Other exceptions

Backoff schedule: 2s → 4s → 8s (capped at 60s)

### Model Resolution

The engine resolves model aliases to full IDs:

```python
"opus" → "claude-opus-4-8"
"sonnet" → "claude-sonnet-4-6"
"haiku" → "claude-haiku-4-5"
"composer-2" → "claude-sonnet-4-6"
```

Full model IDs also accepted: `claude-sonnet-4-6`, etc.

### Streaming

Uses Anthropic SDK's streaming API:
```python
with client.messages.stream(...) as stream:
    for text in stream.text_stream:
        print(text, end="", flush=True)  # Real-time output
```

Final message includes usage statistics for token/cost tracking.

## Backend Selection

### Direct Anthropic API (Default)

```bash
export ANTHROPIC_API_KEY="sk-ant-..."
```

### AWS Bedrock

```bash
export CLAUDE_CODE_USE_BEDROCK=1
export AWS_REGION=us-west-2
# Set AWS credentials (IAM role, bearer token, or access keys)
```

See [BEDROCK_SETUP.md](BEDROCK_SETUP.md) for complete Bedrock configuration.

## Configuration

### Agent Profiles

Add `engine: claude` to agent Runtime blocks:

```yaml
## Runtime

```yaml
runtime: local
cwd: ${task.repo}
model: sonnet
engine: claude
```
```

### Model Selection

Choose models based on task complexity:

```yaml
# Fast and cheap (~$0.004 per 1K output tokens)
model: haiku

# Balanced - best for most tasks (~$0.015 per 1K output tokens)  
model: sonnet
model: composer-2

# Most capable (~$0.075 per 1K output tokens)
model: opus
```

### Timeout Adjustment

Default timeout is 5 minutes. For long-running tasks:

```python
# In delegata/engines/index.py
def get_engine(engine_name: str) -> BaseEngine:
    if name == "claude":
        return ClaudeEngine(timeout=600)  # 10 minutes
```

### Retry Configuration

Default is 3 retry attempts. To adjust:

```python
return ClaudeEngine(max_retries=5, timeout=300)
```

## Usage

### 1. Set API Key

```bash
export ANTHROPIC_API_KEY="sk-ant-..."
```

### 2. Create Task

```bash
cat > work/my-task.md << 'EOF'
---
id: 2026-06-03-my-task
title: My task
type: knowledge
status: queued
priority: normal
agent: research-default
approval: auto
created: 2026-06-03
---

Task description here...
EOF
```

### 3. Run Task

```bash
# Dry run (verify routing)
uv run delegata run --dry-run --task 2026-06-03-my-task

# Actual run
uv run delegata run --task 2026-06-03-my-task
```

### 4. Check Results

```bash
# View run log with metrics
cat runs/2026-06-03-my-task-*.md

# Check task status
uv run delegata status
```

## Run Log Format

Example output in `runs/`:

```markdown
---
task_id: 2026-06-03-test-task
run_id: claude-a1b2c3d4
agent_id: claude-agent-research-default
status: completed
created: 2026-06-03T14:23:45.123456
tokens_input: 1234
tokens_output: 567
tokens_total: 1801
cost_usd: 0.0121
model: claude-sonnet-4-6
---

# Run: Test Task

## Metrics

- **Model:** claude-sonnet-4-6
- **Tokens:** 1,234 input + 567 output = 1,801 total
- **Cost:** $0.0121 USD

## Summary

[Claude's response appears here...]
```

## Testing

### Run Unit Tests

```bash
uv run python -m pytest tests/test_claude_engine.py -v
```

### Test Coverage

- ✅ Engine initialization (default and custom params)
- ✅ API key retrieval from environment
- ✅ Model alias resolution
- ✅ Cost calculation (all model tiers)
- ✅ Retry logic for different error types
- ✅ Successful execution with mocked API
- ✅ Error handling with mocked failures
- ✅ Missing API key validation

### Integration Test

See [TESTING_CLAUDE.md](TESTING_CLAUDE.md) for full integration test guide.

Quick test:
```bash
export ANTHROPIC_API_KEY="sk-ant-..."
uv run delegata run --task 2026-06-03-test-claude-integration
```

## Cost Monitoring

### View Recent Costs

```bash
# Extract cost from recent runs
grep "cost_usd:" runs/*.md | tail -10
```

### Calculate Total Spend

```bash
# Sum all costs
awk '/^cost_usd:/ { sum += $2 } END { printf "Total: $%.4f\n", sum }' runs/*.md
```

### Per-Agent Cost Breakdown

```bash
# Group by agent
awk '/^agent_id:/ { agent=$2 } /^cost_usd:/ { cost[agent]+=$2 } END { for(a in cost) printf "%s: $%.4f\n", a, cost[a] }' runs/*.md
```

## Troubleshooting

### Issue: "ANTHROPIC_API_KEY is not set"

**Solution:** Export your API key before running tasks:
```bash
export ANTHROPIC_API_KEY="sk-ant-..."
```

Make it permanent:
```bash
echo 'export ANTHROPIC_API_KEY="sk-ant-..."' >> ~/.zshrc
source ~/.zshrc
```

### Issue: Rate limit errors

**Solution:** The engine retries automatically with backoff. If persistent:
- Reduce task frequency
- Use cheaper models (Haiku instead of Opus)
- Check your API limits at console.anthropic.com

### Issue: Timeout errors

**Solution:** Increase timeout for long-running tasks:
```python
# In delegata/engines/index.py
return ClaudeEngine(timeout=600)  # 10 minutes
```

### Issue: Unexpected costs

**Causes:**
- Using Opus when Sonnet would suffice
- Large prompts (check agent preambles and project context)
- Failed runs still consume input tokens

**Solutions:**
- Review agent profiles and switch expensive models to Sonnet/Haiku
- Minimize project context files
- Check run logs: `grep "cost_usd:" runs/*.md`

### Issue: Tasks fail silently

**Debug:**
```bash
# Check run logs for errors
cat runs/<task-id>-*.md

# Run with dry-run first
uv run delegata run --dry-run --task <task-id>

# Check task status
uv run delegata status
```

## Best Practices

### 1. Choose the Right Model

- **Haiku**: Simple Q&A, straightforward edits, fast tasks
- **Sonnet**: Default choice - excellent balance of capability and cost
- **Opus**: Complex reasoning, creative work, critical tasks

### 2. Monitor Costs Regularly

```bash
# Daily cost check
awk '/^cost_usd:/ { sum += $2 } END { printf "$%.4f\n", sum }' runs/$(date +%Y-%m-%d)-*.md
```

### 3. Test with Dry Runs

Always verify routing before running:
```bash
uv run delegata run --dry-run --task <task-id>
```

### 4. Set Budget Alerts

Track cumulative spend:
```bash
# Add to cron or run manually
total=$(awk '/^cost_usd:/ { sum += $2 } END { print sum }' runs/*.md)
if (( $(echo "$total > 50" | bc) )); then
  echo "Warning: Total spend exceeds $50"
fi
```

### 5. Use Approval Gates for Ops

Ops tasks with Claude should require approval:
```yaml
type: ops
approval: required  # Human review before execution
```

### 6. Keep Prompts Concise

- Trim project context to essentials
- Keep agent preambles focused
- Break large tasks into smaller ones

## Future Enhancements

Potential improvements:

- [x] Prompt caching to reduce input token costs (#36)
- [ ] Batch API support for non-urgent tasks
- [ ] Tool use / function calling
- [ ] Multi-turn conversations (maintain context)
- [x] Cost budget enforcement (halt at threshold) (#36 daemon `max_daily_cost_usd`)
- [ ] Structured output validation
- [ ] JSON mode for data extraction
- [ ] Vision API for image tasks
- [ ] Artifact extraction from responses

## API Reference

### ClaudeEngine Class

```python
class ClaudeEngine(BaseEngine):
    def __init__(self, max_retries: int = 3, timeout: int = 300)
    
    async def run(
        task: TaskFile,
        profile: AgentProfile,
        prompt: str,
        options: Optional[dict] = None
    ) -> EngineResult
```

### EngineResult TypedDict

```python
{
    "status": "completed" | "error",
    "summary": str,              # Agent output
    "error": Optional[str],      # Error message if failed
    "runId": str,                # Unique run identifier
    "agentId": str,              # Agent identifier
    "tokens_input": int,         # Input tokens used
    "tokens_output": int,        # Output tokens generated
    "tokens_total": int,         # Sum of input + output
    "cost_usd": float,           # Cost in USD
    "model": str                 # Model ID used
}
```

## Contributing

When modifying the Claude engine:

1. Update pricing in `PRICING` dict if models/rates change
2. Add model aliases to `MODEL_ALIASES` for new models
3. Run tests: `uv run python -m pytest tests/test_claude_engine.py`
4. Update this documentation

## Resources

- [Anthropic API Documentation](https://docs.anthropic.com/)
- [Anthropic Pricing](https://www.anthropic.com/pricing)
- [Python SDK GitHub](https://github.com/anthropics/anthropic-sdk-python)
- [API Console](https://console.anthropic.com/)
