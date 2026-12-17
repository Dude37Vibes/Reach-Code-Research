# Credits and third-party notices

Reach stands on the work of many people who chose to share it. Thank you to every project below: Reach would not exist without you.

Authors are named exactly as each project's own licence file or package page names them, with a link to the project's own page. Licences are as each project states them (checked on its own page, December 2026). Only the WebView2 libraries are inside Reach's files (the Reach App carries them); everything else is downloaded by the installer, by Docker, or by pip inside a container, from its own publisher, and keeps its own licence.

## The model

| What | By | Link | Licence |
|---|---|---|---|
| Qwen3.6-35B-A3B-Fable-5-Distill-heretic GGUF files (the quantised model and picture reader Reach downloads) | mradermacher | [huggingface.co/mradermacher/Qwen3.6-35B-A3B-Fable-5-Distill-heretic-GGUF](https://huggingface.co/mradermacher/Qwen3.6-35B-A3B-Fable-5-Distill-heretic-GGUF) ([publisher](https://huggingface.co/mradermacher)) | Apache-2.0 |
| Qwen3.6-35B-A3B-Fable-5-Distill-heretic (the uncensored fine-tune, by directional ablation) | Authereon | [huggingface.co/Authereon/Qwen3.6-35B-A3B-Fable-5-Distill-heretic](https://huggingface.co/Authereon/Qwen3.6-35B-A3B-Fable-5-Distill-heretic) ([author](https://huggingface.co/Authereon)) | Apache-2.0 |
| Qwen3.6-35B-A3B-Fable-5-Distill (the fine-tune it is based on) | armand0e | [huggingface.co/armand0e/Qwen3.6-35B-A3B-Fable-5-Distill](https://huggingface.co/armand0e/Qwen3.6-35B-A3B-Fable-5-Distill) ([author](https://huggingface.co/armand0e)) | Apache-2.0 |
| Qwen3.6-35B-A3B (the base model) | Qwen | [huggingface.co/Qwen/Qwen3.6-35B-A3B](https://huggingface.co/Qwen/Qwen3.6-35B-A3B) ([Qwen](https://huggingface.co/Qwen)) | Apache-2.0 |

## Search by meaning (optional)

Downloaded only when an admin switches it on on the Account page. It runs on the processor.

| What | By | Link | Licence |
|---|---|---|---|
| nomic-embed-text-v1.5, Q8_0 GGUF | Nomic AI | [huggingface.co/nomic-ai/nomic-embed-text-v1.5-GGUF](https://huggingface.co/nomic-ai/nomic-embed-text-v1.5-GGUF) | Apache-2.0 |

## Running the model

| What | By | Link | Licence |
|---|---|---|---|
| llama.cpp (llama-server, the model runtime) | The ggml authors (ggml-org) | [github.com/ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp) | MIT |
| llama.cpp's web UI (the chat page Reach builds on) | The ggml authors (ggml-org) | [github.com/ggml-org/llama.cpp/tree/master/ui](https://github.com/ggml-org/llama.cpp/tree/master/ui) | MIT |
| CUDA runtime libraries (shipped in llama.cpp's release) | NVIDIA Corporation | [developer.nvidia.com/cuda-toolkit](https://developer.nvidia.com/cuda-toolkit) | NVIDIA CUDA Toolkit EULA (redistributable runtime) |
| Python (runs Reach's gateway and tools) | Python Software Foundation | [python.org](https://www.python.org/) | [PSF License](https://www.python.org/psf/license/) |

## Research tools (optional, in Docker)

| What | By | Link | Licence |
|---|---|---|---|
| Local Deep Research | LearningCircuit | [github.com/LearningCircuit/local-deep-research](https://github.com/LearningCircuit/local-deep-research) | MIT |
| SearXNG (private metasearch) | SearXNG, maintained by Markus Heiser and contributors (a fork of searx) | [github.com/searxng/searxng](https://github.com/searxng/searxng) ([docs.searxng.org](https://docs.searxng.org)) | AGPL-3.0 (used unmodified, as its published image) |
| Playwright MCP (the browser tool, mcr.microsoft.com/playwright/mcp) | Microsoft Corporation | [github.com/microsoft/playwright-mcp](https://github.com/microsoft/playwright-mcp) | Apache-2.0 |
| Playwright | Microsoft Corporation | [github.com/microsoft/playwright](https://github.com/microsoft/playwright) ([playwright.dev](https://playwright.dev)) | Apache-2.0 |
| Model Context Protocol Python SDK (`mcp`) | Anthropic, PBC (licence file); published on PyPI by Model Context Protocol, a Series of LF Projects, LLC | [github.com/modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk) ([modelcontextprotocol.io](https://modelcontextprotocol.io)) | MIT |
| mcp-server-fetch (the page reader), from the Model Context Protocol reference servers | Anthropic, PBC | [github.com/modelcontextprotocol/servers/tree/main/src/fetch](https://github.com/modelcontextprotocol/servers/tree/main/src/fetch) | MIT, moving to Apache-2.0 (as stated in that repository's LICENSE) |
| pypdf (the PDF reader) | Mathieu Fenniak and contributors (py-pdf) | [github.com/py-pdf/pypdf](https://github.com/py-pdf/pypdf) | BSD-3-Clause |
| Docker Desktop | Docker, Inc. | [docker.com/products/docker-desktop](https://www.docker.com/products/docker-desktop/) | [Docker Subscription Service Agreement](https://docs.docker.com/subscription/desktop-license/) (accepted in Docker's own installer) |

## Online sources

Reach asks these public services directly when a question needs them. Nothing of theirs is included, and none needs a key. Each service's own terms apply to what it returns.

| What | By | Link |
|---|---|---|
| Crossref (papers and books) | Crossref | [crossref.org](https://www.crossref.org) |
| Directory of Open Access Journals | DOAJ | [doaj.org](https://doaj.org) |
| Library of Congress collections | Library of Congress | [loc.gov](https://www.loc.gov) |
| Saved copies of web pages | Internet Archive | [web.archive.org](https://web.archive.org) |
| Index of crawled web pages | Common Crawl Foundation | [commoncrawl.org](https://commoncrawl.org) |
| Reddit posts and comments | PullPush | [pullpush.io](https://pullpush.io) |
| Reddit posts and comments | Arctic Shift | [arctic-shift.photon-reddit.com](https://arctic-shift.photon-reddit.com) |
| Textures, 3D models and skies, all CC0 | Powered by Poly Haven | [polyhaven.com](https://polyhaven.com) |

## The code sandbox (optional, in Docker)

Built from the `python:3.13-slim` Docker Official Image ([docker-library/python](https://github.com/docker-library/python), by Docker, Inc., MIT for the image packaging; [hub.docker.com/_/python](https://hub.docker.com/_/python)) with these packages from PyPI:

| What | By | Link | Licence |
|---|---|---|---|
| NumPy | NumPy Developers | [numpy.org](https://numpy.org) | BSD-3-Clause (with bundled MIT, 0BSD, Zlib, CC0-1.0 parts) |
| pandas | The pandas Development Team (AQR Capital Management, Lambda Foundry, PyData Development Team and open source contributors) | [pandas.pydata.org](https://pandas.pydata.org) | BSD-3-Clause |
| Matplotlib | Matplotlib Development Team (John D. Hunter, Michael Droettboom) | [matplotlib.org](https://matplotlib.org) | Matplotlib License (PSF-based) |
| Pillow | Jeffrey A. Clark and contributors (Secret Labs AB, Fredrik Lundh: the original PIL) | [python-pillow.org](https://python-pillow.org) | MIT-CMU |
| python-docx | Steve Canny | [github.com/python-openxml/python-docx](https://github.com/python-openxml/python-docx) | MIT |
| openpyxl | the openpyxl authors (see its AUTHORS file) | [openpyxl.readthedocs.io](https://openpyxl.readthedocs.io) | MIT |
| python-pptx | Steve Canny | [github.com/scanny/python-pptx](https://github.com/scanny/python-pptx) | MIT |
| XlsxWriter | John McNamara | [github.com/jmcnamara/XlsxWriter](https://github.com/jmcnamara/XlsxWriter) | BSD-2-Clause |
| ReportLab | Andy Robinson, Robin Becker, the ReportLab team and the community | [reportlab.com](https://www.reportlab.com/) | BSD |
| lxml | lxml dev team (Infrae) | [lxml.de](https://lxml.de/) | BSD-3-Clause |

## The Reach App

| What | By | Link | Licence |
|---|---|---|---|
| Microsoft Edge WebView2 SDK 1.0.4370.26 (Microsoft.Web.WebView2.Core.dll, .WinForms.dll and WebView2Loader.dll, embedded in the app) | Microsoft Corporation | [nuget.org/packages/Microsoft.Web.WebView2](https://www.nuget.org/packages/Microsoft.Web.WebView2) ([WebView2](https://developer.microsoft.com/en-us/microsoft-edge/webview2/)) | BSD-3-Clause style; full text in [app/lib/webview2-1.0.4370.26/LICENSE.txt](app/lib/webview2-1.0.4370.26/LICENSE.txt), notices in [NOTICE.txt](app/lib/webview2-1.0.4370.26/NOTICE.txt) |

## The CS2 map builder add-on

The add-on is Reach's own code; nothing below is included. The layout of the map file was learned from the first three projects and their test files; Blender and the CS2 Workshop Tools are programs you install yourself.

| What | By | Link | Licence |
|---|---|---|---|
| Valve Resource Format (map and mesh layout, the game's file formats) | Valve Resource Format contributors | [github.com/ValveResourceFormat/ValveResourceFormat](https://github.com/ValveResourceFormat/ValveResourceFormat) | MIT |
| meshoptimizer (the vertex and triangle coding in the game's models) | Arseny Kapoulkine | [github.com/zeux/meshoptimizer](https://github.com/zeux/meshoptimizer) | MIT |
| Datamodel.NET (the DMX text format) | Tom Edwards, Valve Resource Format contributors | [github.com/ValveResourceFormat/Datamodel.NET](https://github.com/ValveResourceFormat/Datamodel.NET) | MIT |
| Blender | Blender Foundation and contributors | [blender.org](https://www.blender.org) | GPL-3.0-or-later |
| Poly Haven (textures and models; online, only what you pick is downloaded into your project) | Poly Haven and its authors | [polyhaven.com](https://polyhaven.com) | [CC0](https://polyhaven.com/license) |
| ambientCG (textures; online, only what you pick is downloaded into your project) | Lennart Demes and contributors | [ambientcg.com](https://ambientcg.com) | [CC0](https://docs.ambientcg.com/license/) |
| Counter-Strike 2 and its Workshop Tools | Valve Corporation | [store.steampowered.com/app/730](https://store.steampowered.com/app/730/CounterStrike_2/) | Steam Subscriber Agreement |

## The Python code navigation add-on

The program below is fetched from its maker's own release only when you install the add-on, and checked against a fixed checksum.

| What | By | Link | Licence |
|---|---|---|---|
| ty 1.4.0 (Python language server) | Astral Software Inc. | [github.com/astral-sh/ty](https://github.com/astral-sh/ty) | MIT |

## Reach itself

- Reach logo: original artwork for this project ([brand/](brand/)), MIT.
- Built with the C# compiler and .NET Framework 4.8 that come with Windows.
