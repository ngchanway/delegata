# Testing Claude API Integration

## Setup

1. **Set your Anthropic API key:**
   ```bash
   export ANTHROPIC_API_KEY="sk-ant-..."
   ```

   Or add it to your shell profile (~/.zshrc, ~/.bashrc):
   ```bash
   echo 'export ANTHROPIC_API_KEY="sk-ant-..."' >> ~/.zshrc
   source ~/.zshrc
   ```

2. **Verify the integration is installed:**
   ```bash
   uv sync
   ```

## Test 1: Simple Knowledge Task (Recommended First Test)

A lightweight test to verify basic API connectivity and streaming:

```bash
uv run delegata init
uv run delegata capture "Summarise this repository in three bullets"
uv run delegata triage
uv run delegata run --dry-run
uv run delegata run
uv run delegata status
ls -la "$DELEGATA_HOME/runs"
```

Expected behavior:
- Streaming output appears in real-time
- Token usage and cost displayed at completion
- Run log created under `$DELEGATA_HOME/runs/` with metrics
- An auto-approved knowledge task moves to `done`

## Test 2: Code Task

Create a code task that operates on a real repository:

```bash
# Point the example project at a real checkout, then capture a code task.
# Edit $DELEGATA_HOME/projects/registry.yaml so delegata.repo is absolute and exists.
uv run delegata capture "[delegata] Add a docstring to one function in delegata/tasks.py"
uv run delegata triage
uv run delegata run
```

## Test 3: Error Handling

Test retry logic with an invalid API key:

```bash
# Temporarily use invalid key
export ANTHROPIC_API_KEY="sk-ant-invalid"

# This should fail gracefully with error handling
uv run delegata run

# Restore your real key
export ANTHROPIC_API_KEY="sk-ant-..."
```

## Verifying Results

### Check run logs:
```bash
# List all runs
ls -la "$DELEGATA_HOME/runs"

# View the latest run (includes token metrics)
cat "$(ls -t "$DELEGATA_HOME"/runs/*.md | head -1)"
```

### Check token usage and cost:
The run log includes:
- Model used (e.g., claude-sonnet-4-6)
- Input tokens
- Output tokens  
- Total tokens
- Cost in USD

Example:
```yaml
---
tokens_input: 1234
tokens_output: 567
tokens_total: 1801
cost_usd: 0.0121
model: claude-sonnet-4-6
---
```

## Features Implemented

✅ **Streaming output** - Real-time token streaming to console  
✅ **Token tracking** - Input/output/total tokens logged  
✅ **Cost calculation** - Accurate USD cost per run  
✅ **Error handling** - Graceful failures with error messages  
✅ **Retry logic** - Exponential backoff for transient failures  
✅ **Model aliasing** - Use `composer-2` → `claude-sonnet-4-6`  
✅ **Timeout protection** - 5-minute default timeout  

## Troubleshooting

### "ANTHROPIC_API_KEY is not set"
Set your API key as shown in Setup step 1.

### Rate limit errors
The engine automatically retries with exponential backoff (up to 3 attempts).

### Timeout errors
For long-running tasks, the default timeout is 5 minutes. You can adjust in code:
```python
ClaudeEngine(timeout=600)  # 10 minutes
```

### High costs
Check run logs for token usage. Consider:
- Using Haiku for simple tasks (`model: haiku` in agent profile)
- Reducing prompt size
- Breaking large tasks into smaller ones

## Model Configuration

Change models in agent profiles (`agents/*.md`):

```yaml
# Fast and cheap
model: haiku

# Balanced (default)
model: sonnet
model: composer-2

# Most capable
model: opus
```

Full model names also work:
```yaml
model: claude-sonnet-4-6
model: claude-haiku-4-5
model: claude-opus-4-8
```

## Next Steps

Once basic tests pass:

1. **Create project-specific agents** with domain knowledge
2. **Add more code tasks** to test repository operations
3. **Monitor costs** by reviewing run logs regularly
4. **Tune prompts** in agent profiles for better results
5. **Set up task dependencies** for multi-step workflows
