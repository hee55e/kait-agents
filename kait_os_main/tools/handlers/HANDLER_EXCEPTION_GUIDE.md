# UTCP Exception Handling Guide

## Problem
Many UTCP tools have bare `except:` blocks that silently swallow errors, making debugging impossible.

## Bad Practice ❌
```python
try:
    result['json'] = response.json()
except:
    pass  # What went wrong? No one knows!
```

## Good Practice ✅
```python
try:
    result['json'] = response.json()
except (json.JSONDecodeError, ValueError) as e:
    # Explicit: JSON parsing failed because response wasn't valid JSON
    pass
```

## Best Practice (when possible) ⭐
```python
import logging
logger = logging.getLogger(__name__)

try:
    result['json'] = response.json()
except (json.JSONDecodeError, ValueError) as e:
    logger.debug(f"Response is not valid JSON: {str(e)[:100]}")
    # Continue execution - JSON parsing is optional
```

## When to Use Silent Failures
Silent failures are acceptable when:
1. The operation is **truly optional** (e.g., JSON parsing when body might be HTML)
2. The error is **expected and normal** (e.g., file not found when checking existence)
3. Logging the error would create **noise** without value

## When to Log Errors
Always log errors when:
1. The error indicates a **bug** or **unexpected state**
2. The error might **block core functionality**
3. The error helps **diagnose user issues**

## Current Status
- `http_request.json`: ✅ Fixed - uses specific exception types
- `filter_array.json`: Needs review
- `add_metadata.json`: Needs review

## Improvement Plan
1. Phase 1: Add specific exception types to all bare `except:` blocks
2. Phase 2: Add logging where errors indicate problems
3. Phase 3: Return error details in tool output for transparency
