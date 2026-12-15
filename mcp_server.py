from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.prompts import base
from pydantic import Field

mcp = FastMCP("DocumentMCP", log_level="ERROR")


docs = {
    "deposition.md": "This deposition covers the testimony of Angela Smith, P.E.",
    "report.pdf": "The report details the state of a 20m condenser tower.",
    "financials.docx": "These financials outline the project's budget and expenditures.",
    "outlook.pdf": "This document presents the projected future performance of the system.",
    "plan.md": "The plan outlines the steps for the project's implementation.",
    "spec.txt": "These specifications define the technical requirements for the equipment.",
}

# Tool: read the contents of a document
@mcp.tool(
    name="read_doc_contents",
    description="Read the contents of a document and return it as a string."
)
def read_document(
    doc_id: str = Field(description="Id of the document to read")
):
    if doc_id not in docs:
        raise ValueError(f"Doc with id {doc_id} not found")

    return docs[doc_id]


# Tool: edit a document by replacing text in it
@mcp.tool(
    name="edit_document",
    description="Edit a document by replacing a string in the documents content with a new string."
)
def edit_document(
    doc_id: str = Field(description="Id of the document that will be edited"),
    old_str: str = Field(description="The text to replace. Must match exactly, including whitespace."),
    new_str: str = Field(description="The new text to insert in place of the old text.")
):
    if doc_id not in docs:
        raise ValueError(f"Doc with id {doc_id} not found")

    # Reject an empty old_str. str.replace("", new_str) inserts new_str
    # between every character, which silently corrupts the whole document.
    if not old_str:
        raise ValueError("old_str must not be empty. Give the exact text to replace.")

    if old_str not in docs[doc_id]:
        raise ValueError(
            f"Text not found in doc {doc_id}, so nothing was changed. old_str must match exactly, including whitespace."
        )

    docs[doc_id] = docs[doc_id].replace(old_str, new_str)


# Resource: list all document ids
@mcp.resource(
    "docs://documents",
    mime_type="application/json"
)
def list_docs() -> list[str]:
    return list(docs.keys())


# Resource: return the contents of one document
@mcp.resource(
    "docs://documents/{doc_id}",
    mime_type="text/plain"
)
def fetch_doc(doc_id: str) -> str:
    if doc_id not in docs:
        raise ValueError(f"Doc with id {doc_id} not found")
    return docs[doc_id]


# Prompt: rewrite a document in Markdown format
@mcp.prompt(
    name="format",
    description="Rewrites the contents of the document in Markdown format."
)
def format_document(
    doc_id: str = Field(description="Id of the document to format")
) -> list[base.Message]:
    prompt = f"""
Your goal is to reformat a document to be written with markdown syntax.

The id of the document you need to reformat is:
<document_id>
{doc_id}
</document_id>

Add in headers, bullet points, tables, etc as necessary. Feel free to add in structure.
Use the 'edit_document' tool to edit the document. After the document has been edited, respond with the final version of the doc. Don't explain your changes.
"""

    return [
        base.UserMessage(prompt)
    ]


# Prompt: summarize a document
@mcp.prompt(
    name="summarize",
    description="Summarizes the contents of the document in a few short bullet points."
)
def summarize_document(
    doc_id: str = Field(description="Id of the document to summarize")
) -> list[base.Message]:
    prompt = f"""
Your goal is to summarize a document.

The id of the document you need to summarize is:
<document_id>
{doc_id}
</document_id>

Use the 'read_doc_contents' tool to read the document.
If the tool returns an error, say that the document could not be read and stop.

Then write a summary of at most 5 short bullet points that cover the main ideas.
Use fewer bullet points for a short document; one is fine for a single sentence.
Use only information from the document. Do not change the document.
Reply with the bullet points only, without an introduction.
"""

    return [
        base.UserMessage(prompt)
    ]


if __name__ == "__main__":
    mcp.run(transport="stdio")
