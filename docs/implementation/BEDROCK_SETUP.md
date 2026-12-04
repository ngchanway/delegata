# AWS Bedrock Integration

## Overview

The Claude engine supports both **direct Anthropic API** and **AWS Bedrock** as backends. Bedrock provides enterprise features like VPC endpoints, CloudWatch logging, and AWS IAM-based access control.

## When to Use Bedrock

✅ **Use Bedrock if:**
- You have an AWS account with Bedrock access
- You need VPC/private networking
- You want AWS CloudWatch logging
- You prefer AWS IAM over API keys
- You need AWS compliance/governance

❌ **Use Direct API if:**
- You want simplest setup
- You don't have AWS Bedrock access
- You prefer direct Anthropic billing

## Setup

### 1. Enable Bedrock Mode

Set environment variable:
```bash
export CLAUDE_CODE_USE_BEDROCK=1
```

Make it permanent:
```bash
echo 'export CLAUDE_CODE_USE_BEDROCK=1' >> ~/.zshrc
source ~/.zshrc
```

### 2. Configure AWS Credentials

**Option A: AWS Bearer Token (Current Setup)**
```bash
export AWS_REGION=us-west-2
export AWS_BEARER_TOKEN_BEDROCK="your-bearer-token"
```

**Option B: AWS IAM Credentials**
```bash
export AWS_REGION=us-west-2
export AWS_ACCESS_KEY_ID="your-access-key"
export AWS_SECRET_ACCESS_KEY="your-secret-key"
```

**Option C: AWS Profile**
```bash
export AWS_REGION=us-west-2
export AWS_PROFILE="your-profile-name"
```

### 3. Verify Setup

```bash
# Check environment
env | grep -E "BEDROCK|AWS_REGION"

# Should show:
# CLAUDE_CODE_USE_BEDROCK=1
# AWS_REGION=us-west-2
# AWS_BEARER_TOKEN_BEDROCK=... (or other AWS credentials)
```

### 4. Test Integration

```bash
# Dry run to verify Bedrock mode is active
uv run delegata run --dry-run --task 2026-06-03-test-claude-integration

# Run actual task (uses Bedrock)
uv run delegata run --task 2026-06-03-test-claude-integration
```

Expected output:
```
[Claude] Starting agent...
  Backend: Bedrock
  Region: us-west-2
  Model: us.anthropic.claude-sonnet-4-6
  Run ID: claude-abc12345
```

## Model ID Mapping

The engine automatically converts model names to Bedrock format:

| Alias | Direct API | Bedrock (may lag first-party) |
|-------|-----------|---------|
| `opus` | claude-opus-5-5 | anthropic.claude-opus-5-5 |
| `sonnet` | claude-sonnet-5-5 | anthropic.claude-sonnet-5-5 |
| `haiku` | claude-haiku-5-5 | anthropic.claude-haiku-5-5 |
| `claude-sonnet-3-5` | claude-sonnet-3-5 | anthropic.claude-3-5-sonnet-20241022-v2:0 |
| `claude-haiku-3-5` | claude-haiku-3-5 | anthropic.claude-3-5-haiku-20241022-v1:0 |

**Note:** First-party Claude API IDs are the source of truth (`models.py`). Bedrock / partner IDs often lag and may use different prefixes (`anthropic.*` vs `us.anthropic.*`). Confirm the ID is enabled in your AWS account before relying on Bedrock; this doc does not assert regional availability for 5.x models.

## Regional Availability

Claude models are available in these AWS regions:

| Region | Code | Models Available |
|--------|------|------------------|
| US West (Oregon) | us-west-2 | All models |
| US East (N. Virginia) | us-east-1 | All models |
| Europe (Frankfurt) | eu-central-1 | Claude 3.x only |
| Asia Pacific (Tokyo) | ap-northeast-1 | Claude 3.x only |

**Recommendation:** Use `us-west-2` for access to latest models (Claude 4.x).

## Pricing

Bedrock pricing is similar to direct API but billed through AWS:

| Model | Input (per 1M tokens) | Output (per 1M tokens) |
|-------|----------------------|------------------------|
| Opus 5.5 | $4.00 | $20.00 |
| Opus 4.8/4.7/4.6 | $5.00 | $25.00 |
| Sonnet 5.5 | $2.00 | $10.00 |
| Sonnet 4.6/4.5 | $3.00 | $15.00 |
| Sonnet 3.5 | $3.00 | $15.00 |
| Haiku 5.5 (≤100k prompt) | $0.10 | $0.50 |
| Haiku 4.5 | $1.00 | $5.00 |

First-party Claude API prices shown; Bedrock billing may differ. See https://platform.claude.com/docs/en/about-claude/pricing.

View costs in AWS Cost Explorer under "Amazon Bedrock" service.

## Switching Between Backends

### Use Bedrock
```bash
export CLAUDE_CODE_USE_BEDROCK=1
export AWS_REGION=us-west-2
# Set AWS credentials (bearer token, IAM, or profile)
```

### Use Direct API
```bash
unset CLAUDE_CODE_USE_BEDROCK
export ANTHROPIC_API_KEY="sk-ant-..."
```

No code changes needed — the engine detects the backend automatically.

## Bedrock Features

### CloudWatch Logging

Bedrock automatically logs all API calls to CloudWatch:

```bash
# View logs in AWS Console
aws logs tail /aws/bedrock/modelinvocations --follow
```

### VPC Endpoints

For private networking:
```bash
# Create VPC endpoint for Bedrock
aws ec2 create-vpc-endpoint \
  --vpc-id vpc-xxxxx \
  --service-name com.amazonaws.us-west-2.bedrock-runtime \
  --route-table-ids rtb-xxxxx
```

### IAM Policies

Example policy for Bedrock access:
```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "bedrock:InvokeModel",
        "bedrock:InvokeModelWithResponseStream"
      ],
      "Resource": [
        "arn:aws:bedrock:us-west-2::foundation-model/anthropic.claude-*",
        "arn:aws:bedrock:us-west-2::foundation-model/us.anthropic.claude-*"
      ]
    }
  ]
}
```

## Troubleshooting

### Issue: "Model not found" or "Access denied"

**Cause:** Model not enabled in your AWS account

**Solution:** Enable model access in Bedrock console
```bash
# Open Bedrock console
https://console.aws.amazon.com/bedrock/

# Go to: Model access → Request access
# Enable: Claude 3.5 Sonnet, Claude 3.5 Haiku, etc.
```

Wait 5-10 minutes for activation.

### Issue: "Region not supported"

**Cause:** Model not available in your region

**Solution:** Switch to supported region
```bash
export AWS_REGION=us-west-2
```

### Issue: "Invalid bearer token"

**Cause:** Token expired or malformed

**Solution:** Generate new bearer token or use IAM credentials
```bash
# Option 1: Refresh bearer token
export AWS_BEARER_TOKEN_BEDROCK="new-token"

# Option 2: Use IAM instead
export AWS_ACCESS_KEY_ID="..."
export AWS_SECRET_ACCESS_KEY="..."
```

### Issue: "Throttling" or rate limit errors

**Cause:** Exceeded Bedrock service quotas

**Solution:** 
- Engine retries automatically (up to 3x)
- Request quota increase in AWS Service Quotas console
- Reduce concurrent task execution

### Issue: Tasks work with direct API but fail with Bedrock

**Debug:**
```bash
# 1. Verify Bedrock mode is active
uv run delegata run --dry-run --task <task-id>
# Look for "Backend: Bedrock" in output

# 2. Check model is enabled
aws bedrock list-foundation-models --region us-west-2 | grep claude

# 3. Test with AWS CLI
aws bedrock-runtime invoke-model \
  --model-id us.anthropic.claude-sonnet-4-6 \
  --body '{"anthropic_version":"bedrock-2023-05-31","messages":[{"role":"user","content":"Hi"}],"max_tokens":100}' \
  --region us-west-2 \
  output.json
```

## Testing

### Unit Tests

Tests automatically handle both backends:
```bash
# Run all tests (includes Bedrock mode tests)
uv run python -m pytest tests/test_claude_engine.py -v

# Tests specifically for Bedrock:
# - test_engine_initialization_bedrock
# - test_get_api_key_bedrock  
# - test_resolve_model_aliases_bedrock
```

### Integration Test with Bedrock

```bash
# Set Bedrock mode
export CLAUDE_CODE_USE_BEDROCK=1
export AWS_REGION=us-west-2

# Run test task
uv run delegata run --task 2026-06-03-test-claude-integration

# Verify Bedrock was used (check run log)
cat runs/2026-06-03-test-claude-integration-*.md
# Model should show: us.anthropic.claude-sonnet-4-6
```

## Architecture

```
┌─────────────────┐
│   delegata      │
│   run command   │
└────────┬────────┘
         │
         v
┌─────────────────┐
│  ClaudeEngine   │
│  ____________   │
│ Check:          │
│ BEDROCK=1?      │
└────┬───────┬────┘
     │       │
     │       └──────────────┐
     │                      │
     v                      v
┌──────────────┐    ┌──────────────┐
│  Anthropic   │    │ Anthropic    │
│  (direct)    │    │ Bedrock      │
└──────┬───────┘    └──────┬───────┘
       │                   │
       v                   v
  api.anthropic.com    AWS Bedrock
  (Internet)           (VPC/IAM)
```

## Cost Monitoring

### AWS Cost Explorer

View Bedrock costs:
```bash
# CLI
aws ce get-cost-and-usage \
  --time-period Start=2026-06-01,End=2026-06-30 \
  --granularity DAILY \
  --metrics UnblendedCost \
  --filter file://bedrock-filter.json

# bedrock-filter.json:
# {"Dimensions": {"Key": "SERVICE", "Values": ["Amazon Bedrock"]}}
```

### Local Run Logs

Cost tracking works the same for both backends:
```bash
# Total spend (includes both API and Bedrock)
awk '/^cost_usd:/ { sum += $2 } END { printf "$%.4f\n", sum }' runs/*.md

# Filter by backend (check model field)
grep -l "us.anthropic" runs/*.md  # Bedrock runs
grep -l "claude-sonnet-4-6" runs/*.md | grep -v "us.anthropic"  # Direct API runs
```

## Migration Guide

### From Direct API to Bedrock

1. Enable model access in Bedrock console
2. Set environment variables:
   ```bash
   export CLAUDE_CODE_USE_BEDROCK=1
   export AWS_REGION=us-west-2
   ```
3. Test with dry-run: `uv run delegata run --dry-run --task <id>`
4. Run a simple task to verify
5. Update any automation/scripts to use AWS credentials

### From Bedrock to Direct API

1. Get Anthropic API key from console.anthropic.com
2. Set environment variable:
   ```bash
   unset CLAUDE_CODE_USE_BEDROCK
   export ANTHROPIC_API_KEY="sk-ant-..."
   ```
3. Test with dry-run
4. Run logs will now show direct API model IDs

## Best Practices

### 1. Use IAM Roles When Possible

More secure than long-lived credentials:
```bash
# On EC2, Lambda, ECS - no need to set credentials
# IAM role is automatically used
export CLAUDE_CODE_USE_BEDROCK=1
export AWS_REGION=us-west-2
```

### 2. Monitor CloudWatch Logs

Set up alarms for errors:
```bash
aws logs create-log-group --log-group-name /delegata/bedrock-errors
```

### 3. Use VPC Endpoints in Production

Keeps traffic private:
```bash
# Deploy delegata in VPC with Bedrock endpoint
# No internet egress needed
```

### 4. Request Quota Increases Early

Default limits may be low:
```bash
# Check quotas
aws service-quotas list-service-quotas \
  --service-code bedrock \
  --region us-west-2
```

### 5. Tag Resources for Cost Allocation

Add tags in AWS Console or via IAM policy to track costs by project.

## References

- [AWS Bedrock Documentation](https://docs.aws.amazon.com/bedrock/)
- [Anthropic on Bedrock](https://docs.aws.amazon.com/bedrock/latest/userguide/model-parameters-anthropic-claude.html)
- [Bedrock Pricing](https://aws.amazon.com/bedrock/pricing/)
- [Anthropic SDK Bedrock Guide](https://github.com/anthropics/anthropic-sdk-python#aws-bedrock)
