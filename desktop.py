from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from library import (
    add_note,
    add_paper,
    attach_file,
    create_collection,
    delete_collection,
    delete_paper,
    edit_note,
    edit_paper,
    export_citation,
    get_annotations,
    get_fulltext,
    get_introduction,
    get_notes,
    get_paper,
    list_attachments,
    list_collections,
    list_groups,
    list_tags,
    search_papers,
    sync_changes,
    update_collection,
)

ALL_TOOLS = (
    search_papers,
    get_paper,
    add_paper,
    edit_paper,
    delete_paper,
    export_citation,
    sync_changes,
    list_collections,
    create_collection,
    update_collection,
    delete_collection,
    list_tags,
    list_groups,
    get_notes,
    add_note,
    edit_note,
    get_annotations,
    get_fulltext,
    get_introduction,
    list_attachments,
    attach_file,
)
WRITE_TOOLS = {
    add_paper,
    edit_paper,
    delete_paper,
    create_collection,
    update_collection,
    delete_collection,
    add_note,
    edit_note,
    attach_file,
}
DESTRUCTIVE_TOOLS = {delete_paper, delete_collection}


def make_server(**settings):
    server = FastMCP("Zotero", **settings)
    for tool in ALL_TOOLS:
        server.tool(
            annotations=ToolAnnotations(
                readOnlyHint=tool not in WRITE_TOOLS,
                destructiveHint=tool in DESTRUCTIVE_TOOLS,
            )
        )(tool)
    return server


if __name__ == "__main__":
    make_server().run()
