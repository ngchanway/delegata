# Bedrock Support - Implementation Changes

## Summary

The Claude engine now supports **both** direct Anthropic API and AWS Bedrock as backends, with automatic detection based on environment variables. Your existing Bedrock setup (`CLAUDE_CODE_USE_BEDROCK=1`) will work immediately.

## What Changed

### 1. Engine Detection (`delegata/engines/claude.py`)

**Before:**
```python
class ClaudeEngine(BaseEngine):
    def __init__(self, max_retries: int = 3, timeout: int = 300):
        self.max_retries = max_retries
        self.timeout = timeout
```

**After:**
```python
class ClaudeEngine(BaseEngine):
    def __init__(self, max_retries: int = 3, timeout: int = 300):
        self.max_retries = max_retries
        self.timeout = timeout
        self.use_bedrock = os.environ.get("CLAUDE_CODE_USE_BEDROCK") == "1"
```

### 2. API Key Handling

**Before:**
```python
def _get_api_key(self) -> str:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise ValueError("ANTHROPIC_API_KEY is not set")
    return key
```

**After:**
```python
def _get_api_key(self) -> Optional[str]:
    if self.use_bedrock:
        # Bedrock can use IAM roles or bearer token
        return os.environ.get("AWS_BEARER_TOKEN_BEDROCK")
    
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise ValueError("ANTHROPIC_API_KEY is not set")
    return key
```

### 3. Model Resolution

**Added Bedrock model ID mapping:**
```python
def _resolve_model(self, model_name: str) -> str:
    base_model = MODEL_ALIASES.get(model_name.lower(), model_name)
    
    if self.use_bedrock:
        bedrock_mapping = {
            "claude-sonnet-4-6": "us.anthropic.claude-sonnet-4-6",
            "claude-haiku-4-5": "us.anthropic.claude-haiku-4-5",
            "claude-opus-4-8": "us.anthropic.claude-opus-4-8",
            "claude-sonnet-3-5": "anthropic.claude-3-5-sonnet-20241022-v2:0",
            "claude-haiku-3-5": "anthropic.claude-3-5-haiku-20241022-v1:0",
            # ... more mappings
        }
        return bedrock_mapping.get(base_model, base_model)
    
    return base_model
```

### 4. Client Creation

**Before:**
```python
client = Anthropic(api_key=api_key, timeout=self.timeout)
```

**After:**
```python
if self.use_bedrock:
    region = os.environ.get("AWS_REGION", "us-west-2")
    print(f"  Region: {region}")
    client = AnthropicBedrock(aws_region=region, timeout=self.timeout)
else:
    client = Anthropic(api_key=api_key, timeout=self.timeout)
```

### 5. Import Updates

**Added:**
```python
from anthropic import Anthropic, AnthropicBedrock, APIError, ...
```

## Test Changes

### New Tests Added

1. **`test_engine_initialization_bedrock`**
   ```python
   def test_engine_initialization_bedrock():
       with patch.dict(os.environ, {"CLAUDE_CODE_USE_BEDROCK": "1"}):
           engine = ClaudeEngine()
           assert engine.use_bedrock == True
   ```

2. **`test_get_api_key_bedrock`**
   ```python
   def test_get_api_key_bedrock():
       with patch.dict(os.environ, {
           "CLAUDE_CODE_USE_BEDROCK": "1",
           "AWS_BEARER_TOKEN_BEDROCK": "test-token"
       }):
           engine = ClaudeEngine()
           key = engine._get_api_key()
           assert key == "test-token"
   ```

3. **`test_resolve_model_aliases_bedrock`**
   ```python
   def test_resolve_model_aliases_bedrock():
       with patch.dict(os.environ, {"CLAUDE_CODE_USE_BEDROCK": "1"}):
           engine = ClaudeEngine()
           assert engine._resolve_model("sonnet") == "us.anthropic.claude-sonnet-4-6"
   ```

### Existing Tests Updated

All existing tests now use `patch.dict(os.environ, {}, clear=True)` to ensure they run in isolation and don't inherit your Bedrock environment variables.

## Files Created

1. **BEDROCK_SETUP.md** - Complete Bedrock configuration guide
   - Setup instructions
   - Model ID mappings
   - Regional availability
   - Troubleshooting
   - IAM policies
   - VPC endpoints

2. **BEDROCK_QUICK_START.md** - Quick start for users with Bedrock already configured
   - Verification steps
   - Key differences from direct API
   - Cost monitoring
   - Troubleshooting

## Files Updated

1. **delegata/engines/claude.py** - Core engine implementation
2. **tests/test_claude_engine.py** - Test suite (11 → 14 tests)
3. **CLAUDE_INTEGRATION.md** - Added backend selection section
4. **CHANGELOG.md** - Feature list and test count

## Behavior Changes

### No Breaking Changes

The implementation is **fully backward compatible**:

- If `CLAUDE_CODE_USE_BEDROCK` is not set → uses direct API (original behavior)
- If `CLAUDE_CODE_USE_BEDROCK=1` → uses Bedrock (new feature)

### User-Visible Changes

**Console Output:**

Before:
```
[Claude] Starting agent...
  Model: claude-sonnet-4-6
  Run ID: claude-abc12345
```

After (Bedrock mode):
```
[Claude] Starting agent...
  Backend: Bedrock
  Region: us-west-2
  Model: us.anthropic.claude-sonnet-4-6
  Run ID: claude-abc12345
```

**Run Logs:**

Model field now shows Bedrock-specific IDs:
```yaml
model: us.anthropic.claude-sonnet-4-6  # Bedrock
# vs
model: claude-sonnet-4-6  # Direct API
```

## How It Detects Bedrock

**Detection Logic:**
```python
use_bedrock = os.environ.get("CLAUDE_CODE_USE_BEDROCK") == "1"
```

**Your Environment:**
```bash
$ env | grep BEDROCK
CLAUDE_CODE_USE_BEDROCK=1  # ← Bedrock mode enabled
```

**Result:** Engine automatically uses `AnthropicBedrock` client

## Migration Path

### For Existing Users (Direct API)

No action needed. Everything works as before if `CLAUDE_CODE_USE_BEDROCK` is not set.

### For New Users (Want Bedrock)

1. Set environment variable:
   ```bash
   export CLAUDE_CODE_USE_BEDROCK=1
   export AWS_REGION=us-west-2
   ```

2. Configure AWS credentials (one of):
   - IAM role (EC2, Lambda, ECS)
   - Bearer token (`AWS_BEARER_TOKEN_BEDROCK`)
   - Access keys (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`)

3. Enable models in Bedrock console

4. Run tasks normally

### For You (Already Using Bedrock)

**Status:** ✅ Ready to use immediately!

Your environment:
```bash
CLAUDE_CODE_USE_BEDROCK=1
AWS_REGION=us-west-2
AWS_BEARER_TOKEN_BEDROCK=<set>
```

Just run:
```bash
uv run delegata run --task 2026-06-03-test-claude-integration
```

## Cost Implications

### Pricing

Same pricing for both backends:
- Bedrock billed through AWS account
- Direct API billed through Anthropic

Both show same cost calculations in run logs (tokens × price = USD).

### Cost Tracking

**Local Run Logs:** Same format, includes `cost_usd` field

**External Billing:**
- Direct API: Anthropic dashboard
- Bedrock: AWS Cost Explorer (filter by "Amazon Bedrock")

## Testing

### Test Coverage

| Category | Direct API | Bedrock | Total |
|----------|-----------|---------|-------|
| Initialization | ✅ | ✅ | 3 tests |
| API Key | ✅ | ✅ | 3 tests |
| Model Resolution | ✅ | ✅ | 2 tests |
| Cost Calculation | ✅ | N/A | 2 tests |
| Error Handling | ✅ | N/A | 2 tests |
| Execution | ✅ | N/A | 2 tests |
| **Total** | **11** | **3** | **14 tests** |

### Running Tests

```bash
# All tests (includes Bedrock)
uv run python -m pytest tests/test_claude_engine.py -v

# Bedrock-specific tests only
uv run python -m pytest tests/test_claude_engine.py -v -k bedrock
```

All 14 tests pass ✅

## Architecture

```
┌─────────────────────────────────────────────┐
│         delegata run command                │
└──────────────────┬──────────────────────────┘
                   │
                   v
┌─────────────────────────────────────────────┐
│       ClaudeEngine.__init__()               │
│  Checks: CLAUDE_CODE_USE_BEDROCK == "1"?   │
└───────────┬──────────────┬──────────────────┘
            │              │
    NO ─────┘              └───── YES
    │                             │
    v                             v
┌──────────────────┐    ┌──────────────────┐
│   Anthropic()    │    │ AnthropicBedrock()│
│                  │    │                  │
│ Model:           │    │ Model:           │
│ claude-sonnet-   │    │ us.anthropic.    │
│ 4-6              │    │ claude-sonnet-4-6│
│                  │    │                  │
│ Auth:            │    │ Auth:            │
│ ANTHROPIC_API_KEY│    │ AWS credentials  │
└────────┬─────────┘    └────────┬─────────┘
         │                       │
         v                       v
    api.anthropic.com      AWS Bedrock
    (Internet)             (VPC/IAM)
```

## Rollback Plan

If issues arise, revert to direct API:

```bash
# Disable Bedrock
unset CLAUDE_CODE_USE_BEDROCK

# Set Anthropic key
export ANTHROPIC_API_KEY="sk-ant-..."

# Continue working
uv run delegata run --task <task-id>
```

No code changes needed for rollback.

## Future Enhancements

Potential additions:

- [ ] Cross-region failover
- [ ] VPC endpoint configuration helper
- [ ] CloudWatch metrics integration
- [ ] Bedrock guardrails support
- [ ] Model customization (fine-tuned models)
- [ ] Provisioned throughput support

## Questions?

**Quick Start:** [BEDROCK_QUICK_START.md](BEDROCK_QUICK_START.md)  
**Full Setup Guide:** [BEDROCK_SETUP.md](BEDROCK_SETUP.md)  
**Integration Docs:** [CLAUDE_INTEGRATION.md](CLAUDE_INTEGRATION.md)  
**Test Your Setup:**
```bash
uv run delegata run --dry-run --task 2026-06-03-test-claude-integration
```
