# AWS Bedrock - Quick Start

## Your Current Setup ✅

You're already configured for Bedrock! Here's what's set:

```bash
CLAUDE_CODE_USE_BEDROCK=1
AWS_REGION=us-west-2
AWS_BEARER_TOKEN_BEDROCK=<set>
```

## Verify It Works

```bash
# 1. Check environment
env | grep -E "BEDROCK|AWS"

# 2. Dry run (no API call)
uv run delegata run --dry-run --task 2026-06-03-test-claude-integration

# Expected output:
#   Backend: Bedrock
#   Region: us-west-2
#   Model: us.anthropic.claude-sonnet-4-6

# 3. Run actual task
uv run delegata run --task 2026-06-03-test-claude-integration

# 4. Check results
cat runs/2026-06-03-test-claude-integration-*.md
```

## How It Works

The engine automatically detects Bedrock mode and:
- Uses `AnthropicBedrock` client instead of `Anthropic`
- Converts model names to Bedrock format (e.g., `sonnet` → `us.anthropic.claude-sonnet-4-6`)
- Authenticates via AWS credentials (bearer token, IAM, or access keys)
- Logs to CloudWatch (if enabled in AWS)

## Model Names

Your agent profiles use friendly names that work with both backends:

```yaml
model: sonnet      # → us.anthropic.claude-sonnet-4-6 (Bedrock)
model: haiku       # → us.anthropic.claude-haiku-4-5 (Bedrock)
model: opus        # → us.anthropic.claude-opus-4-8 (Bedrock)
```

## Key Differences from Direct API

| Feature | Direct API | Bedrock (Your Setup) |
|---------|-----------|----------------------|
| **Auth** | `ANTHROPIC_API_KEY` | AWS credentials |
| **Model IDs** | `claude-sonnet-4-6` | `us.anthropic.claude-sonnet-4-6` |
| **Network** | Internet | Can use VPC endpoints |
| **Logging** | None | CloudWatch (if enabled) |
| **Billing** | Anthropic | AWS account |
| **Access Control** | API key | IAM policies |

## Troubleshooting

### Issue: "Model not found"

**Solution:** Enable model in Bedrock console
```bash
# 1. Go to https://console.aws.amazon.com/bedrock/
# 2. Click "Model access" in left sidebar
# 3. Click "Request access"
# 4. Enable: Claude 3.5 Sonnet, Claude 3.5 Haiku, etc.
# 5. Wait 5-10 minutes for activation
```

### Issue: "Access denied"

**Solution:** Check your AWS credentials/permissions
```bash
# Test AWS access
aws bedrock list-foundation-models --region us-west-2 | grep claude

# If this fails, your bearer token may have expired
# Contact your AWS admin for a new token
```

### Issue: Want to switch back to direct API temporarily

```bash
# Disable Bedrock
unset CLAUDE_CODE_USE_BEDROCK

# Set Anthropic key
export ANTHROPIC_API_KEY="sk-ant-..."

# Run task (uses direct API)
uv run delegata run --task <task-id>

# Re-enable Bedrock
export CLAUDE_CODE_USE_BEDROCK=1
```

## View Costs

### In AWS Cost Explorer

```bash
# AWS Console: Cost Explorer → Filter by Service → Amazon Bedrock
# https://console.aws.amazon.com/cost-management/home#/cost-explorer
```

### In Run Logs (Local)

```bash
# Same as direct API - costs calculated per run
grep "cost_usd:" runs/*.md | tail -10

# Total spend
awk '/^cost_usd:/ { sum += $2 } END { printf "Total: $%.4f\n", sum }' runs/*.md
```

## Testing

```bash
# Run test suite (includes Bedrock-specific tests)
uv run python -m pytest tests/test_claude_engine.py -v

# Should see:
# - test_engine_initialization_bedrock PASSED
# - test_get_api_key_bedrock PASSED
# - test_resolve_model_aliases_bedrock PASSED
# ... (14 total)
```

## Next Steps

1. **Run your first real task:**
   ```bash
   uv run delegata capture "Summarize the key features of AWS Bedrock"
   uv run delegata triage
   uv run delegata run
   ```

2. **Check CloudWatch logs** (if enabled in AWS):
   ```bash
   aws logs tail /aws/bedrock/modelinvocations --follow
   ```

3. **Monitor costs** in AWS Cost Explorer

4. **Read full docs:**
   - [BEDROCK_SETUP.md](BEDROCK_SETUP.md) - Complete Bedrock guide
   - [CLAUDE_INTEGRATION.md](CLAUDE_INTEGRATION.md) - Full integration docs

## Questions?

- Bedrock setup: See [BEDROCK_SETUP.md](BEDROCK_SETUP.md)
- General usage: See [CLAUDE_INTEGRATION.md](CLAUDE_INTEGRATION.md)
- Quick reference: See [CLAUDE_QUICK_REF.md](CLAUDE_QUICK_REF.md)
