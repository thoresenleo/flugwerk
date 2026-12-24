# Third-party software

The Python package list comes from [pyproject.toml](pyproject.toml) and
[uv.lock](uv.lock). Licenses reflect the metadata or license files of the locked
releases where available. See the upstream notices for any bundled components.
The Blender import tools are listed in [the project license inventory](docs/LIZENZEN.md).

## External applications and import tools

| Component | License | Purpose |
| --- | --- | --- |
| [Blender](https://www.blender.org/about/license/) | GPL-3.0 as a whole | Runs as a separate application to import models and render camera flights. |
| [Rhino](https://www.rhino3d.com/eula/) | Proprietary McNeel EULA | Creates and edits the source `.3dm` models and hosts the Flugwerk button. |
| [import_3dm](https://github.com/jesterKing/import_3dm) | MIT | Blender add-on for importing Rhino files. |
| [rhino3dm](https://pypi.org/project/rhino3dm/) | MIT | Reads `.3dm` files for the Blender add-on. |

Users install these applications and import tools separately.

## Direct Python dependencies

| Package | License | Purpose |
| --- | --- | --- |
| mcp | MIT | Implements the Model Context Protocol server interface. |
| numpy | BSD-3-Clause (project). The verified Windows wheel declares `BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0`. | Computes camera paths and works with geometry arrays. |
| pillow | MIT-CMU (HPND-style) | Creates preview contact sheets. |
| pydantic | MIT | Defines and validates flight plans. |

## Build and development dependencies

| Package or tool | License | Purpose |
| --- | --- | --- |
| [hatchling](https://pypi.org/project/hatchling/) | MIT | Builds the Flugwerk Python package. |
| pytest | MIT | Runs the test suite. |
| ruff | MIT | Lints Python files. |
| [uv](https://github.com/astral-sh/uv) | Apache-2.0 OR MIT | Manages Python environments and dependencies and runs project commands. |
| [actions/checkout](https://github.com/actions/checkout) | MIT | Checks out the repository in GitHub Actions. |
| [astral-sh/setup-uv](https://github.com/astral-sh/setup-uv) | MIT | Installs uv on the CI runners. |

## Transitive Python dependencies in the lockfile

| Package | License | Purpose |
| --- | --- | --- |
| annotated-types | MIT | Reusable constraints for annotated types. |
| anyio | MIT | Asynchronous concurrency and networking. |
| attrs | MIT | Class and attribute helpers for JSON Schema validation. |
| certifi | MPL-2.0 | Mozilla CA certificates for HTTPS clients. |
| cffi | MIT-0 | Foreign-function interface for Python bindings to C. |
| click | BSD-3-Clause | Command-line interface for Uvicorn. |
| colorama | BSD-3-Clause | Colored test output on Windows. |
| cryptography | Apache-2.0 OR BSD-3-Clause | Cryptographic primitives used for JWT support. |
| h11 | MIT | HTTP/1.1 protocol handling. |
| httpcore | BSD-3-Clause | Low-level HTTP transport for HTTPX. |
| httpx | BSD-3-Clause | HTTP client for MCP. |
| httpx-sse | MIT | Receives server-sent events through HTTPX. |
| idna | BSD-3-Clause | Encodes and validates internationalized domain names. |
| iniconfig | MIT | Parses INI configuration for pytest. |
| jsonschema | MIT | Validates JSON data against schemas. |
| jsonschema-specifications | MIT | Supplies JSON Schema meta-schemas and vocabularies. |
| packaging | Apache-2.0 OR BSD-2-Clause | Interprets Python package versions and related metadata. |
| pluggy | MIT | Implements pytest's plugin and hook system. |
| pycparser | BSD-3-Clause | Parses C declarations for CFFI. |
| pydantic-core | MIT | Performs Pydantic validation and serialization. |
| pydantic-settings | MIT | Loads typed settings for the MCP server. |
| pygments | BSD-2-Clause | Highlights source code in pytest output. |
| pyjwt | MIT | Encodes and decodes JSON Web Tokens for MCP. |
| python-dotenv | BSD-3-Clause | Reads settings from `.env` files. |
| python-multipart | Apache-2.0 | Parses streaming multipart form data. |
| pywin32 | PSF (package metadata). The wheel includes additional license notices. Full license expression: to verify. | Provides Windows APIs for the MCP SDK. |
| referencing | MIT | Resolves JSON Schema references. |
| rpds-py | MIT | Supplies persistent data structures for schema reference resolution. |
| sse-starlette | BSD-3-Clause | Serves server-sent events through Starlette. |
| starlette | BSD-3-Clause | Provides the ASGI web framework used by MCP. |
| typing-extensions | PSF-2.0 | Backports Python typing features. |
| typing-inspection | MIT | Inspects Python type annotations at runtime. |
| uvicorn | BSD-3-Clause | Runs the ASGI server for MCP over HTTP. |
