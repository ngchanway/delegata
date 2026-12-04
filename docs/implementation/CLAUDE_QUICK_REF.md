# Claude Engine - Quick Reference

## Setup (One-Time)

```bash
# Get your API key from https://console.anthropic.com/
export ANTHROPIC_API_KEY="sk-ant-..."

# Add to shell profile for persistence
echo 'export ANTHROPIC_API_KEY="sk-ant-..."' >> ~/.zshrc
source ~/.zshrc

# Install dependencies
uv sync
```

## Basic Usage

```bash
# 1. Create task (or use existing)
uv run delegata capture "Write a summary of quantum computing"
uv run delegata triage

# 2. Verify routing (no API call)
uv run delegata run --dry-run --task <task-id>

# 3. Run the task
uv run delegata run --task <task-id>

# 4. Check results
cat runs/<task-id>-*.md
```

## Agent Configuration

Add to agent profile (`agents/*.md`):

```yaml
## Runtime

```yaml
runtime: local
cwd: ${task.repo}
model: sonnet       # or: opus, haiku, composer-2
engine: claude      # REQUIRED
```
```

## Model Selection

| Model | Best For | Cost (per 1K output) | Speed |
|-------|----------|----------------------|-------|
| `haiku` | Simple tasks, Q&A | $0.004 | ⚡⚡⚡ |
| `sonnet` | Most tasks (default) | $0.015 | ⚡⚡ |
| `opus` | Complex reasoning | $0.075 | ⚡ |

**Recommendation:** Start with `sonnet`, use `haiku` for simple tasks, reserve `opus` for critical work.

## Cost Monitoring

```bash
# View last 10 costs
grep "cost_usd:" runs/*.md | tail -10

# Total spend
awk '/^cost_usd:/ { sum += $2 } END { printf "Total: $%.4f\n", sum }' runs/*.md

# Today's spend
awk '/^cost_usd:/ { sum += $2 } END { printf "$%.4f\n", sum }' runs/$(date +%Y-%m-%d)-*.md
```

## Run Log Fields

```yaml
---
tokens_input: 1234       # Prompt tokens
tokens_output: 567       # Completion tokens
tokens_total: 1801       # Sum
cost_usd: 0.0121        # USD cost
model: claude-sonnet-4-6
---

## Metrics
- **Tokens:** 1,234 input + 567 output = 1,801 total
- **Cost:** $0.0121 USD
```

## Common Patterns

### Knowledge Task
```yaml
type: knowledge
agent: research-default
approval: auto
```
Uses: `claude-sonnet-4-6` by default

### Code Task
```yaml
type: code
agent: code-default
repo: /absolute/path/to/repo
approval: auto
```
Requires: `repo` field for cwd

### Ops Task
```yaml
type: ops
agent: ops-default
approval: required  # Needs explicit approval
```
Run: `uv run delegata approve <task-id>` first

## Error Handling

| Error | Behavior |
|-------|----------|
| Network failure | Retry up to 3x with backoff |
| Timeout | Retry up to 3x |
| Rate limit | Retry up to 3x |
| 5xx server error | Retry up to 3x |
| 4xx client error | Fail immediately (no retry) |
| Missing API key | Fail immediately |

Backoff schedule: 2s → 4s → 8s

## Troubleshooting

### "ANTHROPIC_API_KEY is not set"
```bash
export ANTHROPIC_API_KEY="sk-ant-..."
```

### Task fails silently
```bash
# Check run logs
cat runs/<task-id>-*.md

# Verify routing
uv run delegata run --dry-run --task <task-id>
```

### Unexpected costs
```bash
# Check recent runs
grep -A 3 "cost_usd:" runs/*.md | tail -20

# Switch to cheaper model in agent profile
model: haiku  # instead of opus
```

### Rate limit errors
- Engine retries automatically (3x)
- If persistent: reduce task frequency or upgrade API tier

## Testing

```bash
# Run unit tests
uv run python -m pytest tests/test_claude_engine.py -v

# Test with real API
uv run delegata run --task 2026-06-03-test-claude-integration

# Expected: streaming output + metrics
```

## Files

| File | Purpose |
|------|---------|
| `delegata/engines/claude.py` | Engine implementation |
| `tests/test_claude_engine.py` | Test suite |
| `CLAUDE_INTEGRATION.md` | Complete guide |
| `TESTING_CLAUDE.md` | Testing instructions |

## API Reference

```python
from delegata.engines.claude import ClaudeEngine

engine = ClaudeEngine(
    max_retries=3,    # Retry attempts (default: 3)
    timeout=300       # Timeout in seconds (default: 5 min)
)

result = await engine.run(task, profile, prompt)

# result = {
#     "status": "completed" | "error",
#     "summary": str,
#     "error": Optional[str],
#     "runId": str,
#     "agentId": str,
#     "tokens_input": int,
#     "tokens_output": int,
#     "tokens_total": int,
#     "cost_usd": float,
#     "model": str
# }
```

## Pricing (Current)

| Model | Input | Output |
|-------|-------|--------|
| Opus 4.8/4.7/4.6 | $15/M | $75/M |
| Sonnet 4.6/4.5/4.0/3.7/3.5 | $3/M | $15/M |
| Haiku 4.5/4.0/3.5 | $0.80/M | $4/M |

M = million tokens

## Quick Wins

1. **Use Haiku for simple tasks** → 80% cost reduction
2. **Monitor costs daily** → `grep cost_usd runs/*.md`
3. **Trim agent preambles** → Reduce input tokens
4. **Break large tasks** → Better error recovery
5. **Dry-run first** → Verify routing before API calls

## Support

- [CLAUDE_INTEGRATION.md](CLAUDE_INTEGRATION.md) - Complete guide
- [TESTING_CLAUDE.md](TESTING_CLAUDE.md) - Testing guide
- [Anthropic Docs](https://docs.anthropic.com/)
- [API Console](https://console.anthropic.com/)
