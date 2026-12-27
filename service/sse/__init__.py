"""HTTP tool definitions and their SDK boundary.

The local mcp directory must not shadow the installed mcp package. The service loads
mcp/sse_server.py by path; its supporting modules live in this importable package.
"""
