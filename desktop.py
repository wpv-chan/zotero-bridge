from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from library import edit_paper, get_introduction, get_paper, search_papers, sync_changes

mcp = FastMCP("Zotero")
for tool in (search_papers, get_paper, edit_paper, sync_changes, get_introduction):
    mcp.tool(annotations=ToolAnnotations(readOnlyHint=tool != edit_paper))(tool)

if __name__ == "__main__":
    mcp.run()
