#!/usr/bin/env python
"""
MCP Server for stdio mode
This script runs the KAIT MCP server in stdio mode for MCP clients
"""

import logging

# Suppress ALL logging output to prevent interference with JSON-RPC
logging.basicConfig(level=logging.CRITICAL)
logging.getLogger().setLevel(logging.CRITICAL)

# Specifically suppress SQLAlchemy logging
logging.getLogger("sqlalchemy").setLevel(logging.CRITICAL)
logging.getLogger("sqlalchemy.engine").setLevel(logging.CRITICAL)
logging.getLogger("sqlalchemy.pool").setLevel(logging.CRITICAL)

# Suppress all other loggers
for name in logging.root.manager.loggerDict:
    logging.getLogger(name).setLevel(logging.CRITICAL)

from kait_os_main.run_mcp_server import run_mcp_server

if __name__ == "__main__":
    # Run in stdio mode (default for MCP)
    run_mcp_server(transport="stdio")
