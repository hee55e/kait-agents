"""
OutputBuffer - Circular buffer for terminal output with offset tracking.

Enables reconnection by replaying missed output (like tmux scrollback).
"""

import asyncio


class OutputBuffer:
    """
    Circular buffer for terminal output with offset-based reading.

    Features:
    - Max size configurable (default 100KB)
    - Global offset tracking for resumption
    - Thread-safe with asyncio lock
    - Automatic trimming when exceeds max size

    Usage:
        buffer = OutputBuffer(max_size=100000)

        # Write output
        offset = await buffer.write(b"Hello World")

        # Read from offset (for reconnection)
        data, next_offset = await buffer.read_from(offset)
    """

    def __init__(self, max_size: int = 100_000):
        """
        Initialize output buffer.

        Args:
            max_size: Maximum buffer size in bytes (default 100KB)
        """
        self._buffer: bytearray = bytearray()
        self._max_size = max_size
        self._total_bytes_written: int = 0  # Global offset counter
        self._lock = asyncio.Lock()

    @property
    def total_bytes_written(self) -> int:
        """Total bytes written since buffer creation (global offset)."""
        return self._total_bytes_written

    @property
    def current_size(self) -> int:
        """Current buffer size in bytes."""
        return len(self._buffer)

    @property
    def buffer_start_offset(self) -> int:
        """Offset of the first byte in the current buffer."""
        return self._total_bytes_written - len(self._buffer)

    async def write(self, data: bytes) -> int:
        """
        Write data to buffer and return starting offset.

        Args:
            data: Bytes to write

        Returns:
            Starting offset of this write (for client tracking)
        """
        async with self._lock:
            offset = self._total_bytes_written
            self._buffer.extend(data)
            self._total_bytes_written += len(data)

            # Trim if exceeds max size (FIFO)
            if len(self._buffer) > self._max_size:
                trim_amount = len(self._buffer) - self._max_size
                self._buffer = self._buffer[trim_amount:]

            return offset

    async def read_from(self, offset: int) -> tuple[bytes, int]:
        """
        Read from specified offset, return (data, next_offset).

        For reconnection:
        1. Client sends last known offset
        2. Returns all data from that offset
        3. Returns next_offset for continued reading

        Args:
            offset: Starting offset to read from

        Returns:
            Tuple of (data bytes, next offset)
        """
        async with self._lock:
            buffer_start = self._total_bytes_written - len(self._buffer)

            # Case 1: Requested offset is before buffer start (data was trimmed)
            if offset < buffer_start:
                # Return entire buffer from start
                return bytes(self._buffer), self._total_bytes_written

            # Case 2: Requested offset is within buffer
            if offset < self._total_bytes_written:
                start_idx = offset - buffer_start
                return bytes(self._buffer[start_idx:]), self._total_bytes_written

            # Case 3: Offset is at or beyond current position (no new data)
            return b"", self._total_bytes_written

    async def read_all(self) -> tuple[bytes, int]:
        """
        Read entire buffer content.

        Returns:
            Tuple of (all data in buffer, next offset)
        """
        async with self._lock:
            return bytes(self._buffer), self._total_bytes_written

    async def clear(self) -> None:
        """Clear buffer but keep offset counter."""
        async with self._lock:
            self._buffer.clear()

    def __repr__(self) -> str:
        return f"OutputBuffer(size={len(self._buffer)}/{self._max_size}, total_written={self._total_bytes_written})"
