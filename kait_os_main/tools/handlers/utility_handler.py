# 파일명: kait_os_main/tools/handlers/utility_handler.py
"""
Utility tools handler for basic functions like wait, etc.
"""

import asyncio
import logging

logger = logging.getLogger(__name__)

async def wait(amount: float, unit: str = "seconds", **kwargs):
    """
    Delays execution for the specified amount of time.

    Args:
        amount: Duration to wait.
        unit: Time unit ('seconds', 'minutes', 'hours', 'days').
    """
    try:
        # Convert to seconds
        seconds = float(amount)
        if unit == "minutes":
            seconds *= 60
        elif unit == "hours":
            seconds *= 3600
        elif unit == "days":
            seconds *= 86400

        if seconds < 0:
            return {
                "success": False,
                "error_code": "INVALID_ARGUMENT",
                "error_message": f"Negative wait duration not allowed: {amount} {unit}"
            }

        # Actual delay
        logger.info(f"[Wait] Sleeping for {seconds} seconds...")
        await asyncio.sleep(seconds)

        return {
            "success": True,
            "data": {
                "waited": amount,
                "unit": unit,
                "seconds": seconds
            },
            "message": f"Waited for {amount} {unit}."
        }
    except ValueError as e:
        return {
            "success": False,
            "error_code": "INVALID_TYPE",
            "error_message": f"Invalid amount type: {e}"
        }
    except Exception as e:
        logger.error(f"[Wait] Unexpected error: {e}")
        return {
            "success": False,
            "error_code": "EXECUTION_ERROR",
            "error_message": str(e)
        }
