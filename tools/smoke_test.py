# Smoke test: runs the IRC MCP server over stdio and calls every tool.
# Usage: /opt/irc-agent/venv/bin/python /opt/irc-agent/tools/smoke_test.py
import asyncio, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
async def main():
    p = StdioServerParameters(command="/opt/irc-agent/venv/bin/python", args=["-I", "/opt/irc-agent/server/irc_mcp.py"],
                              env={"IRC_DB": "/opt/irc-agent/data/irc.db"})
    async with stdio_client(p) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        print([t.name for t in (await s.list_tools()).tools])
        for name, args in [("find_publication", {"query": "flexible pavement design"}),
                           ("find_publication", {"query": "SP:72"}),
                           ("search_pages", {"query": "minimum thickness cement treated sub-base CTSB", "limit": 3}),
                           ("search_pages", {"query": "lateral distribution factor dual carriageway", "code": "IRC 37", "limit": 2}),
                           ("read_pages", {"code": "IRC:37", "start": 26, "end": 27}),
                           ("render_page", {"code": "37", "page": 46})]:
            res = await s.call_tool(name, args)
            for c in res.content:
                if c.type == "text": print(f"\n## {name} {args}\n{c.text[:900]}")
                else: print(f"\n## {name}: {c.type} {c.mimeType} {len(c.data)} b64 chars"); pass
asyncio.run(main())
