from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from library import edit_paper, get_introduction, get_paper, search_papers, sync_changes

def make_server(**settings):
    server = FastMCP("Zotero", **settings)
    for tool in (search_papers, get_paper, edit_paper, sync_changes, get_introduction):
        server.tool(annotations=ToolAnnotations(readOnlyHint=tool != edit_paper))(tool)
    return server


if __name__ == "__main__":
    make_server().run()
