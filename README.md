<p align="center">
  <img src="brand/reach-logo.svg" alt="Reach" width="600">
</p>

# Reach

**A research and coding agent that runs at home, with its own client.**

Reach gives you the kind of workflow you get from cloud-based coding agents that work directly on your own computer: it reads, edits and runs files in your project on the machine you are working on. The difference is that the model runs on your own PC, and your files and chats are stored on your own computers. Only what a web search, a page visit, a picture search, a download or an update check needs goes out to the internet. One computer on your home network is the server: it runs the model and the agent. Every other device on your network can then use it for research or coding.

## Two files in every release

| File | Install it on | What it is |
|---|---|---|
| `Reach-Server-Setup-x.y.z.exe` | the one PC that runs the model (ideally the one with the best NVIDIA graphics card) | **Reach Server**: the model, its tools, saved chats and notebooks, and the web page every device opens |
| `Reach-App-Setup-x.y.z.exe` | each Windows computer you code on | **Reach App**: the desktop app that lets the agent read, edit and run files in your project on that computer |

Each release also has `manifest.json`, which lists the size and SHA-256 of both files and of each add-on's zip.

## Two ways to use it

- **Research**: just a browser. Open `http://<server-pc>:8080` on any phone, tablet or computer at home, sign in, and ask. Reach searches the web, reads pages and PDFs, runs deep research jobs, keeps a notebook per chat and remembers what you ask it to.
  - **Quick or deep:** when a question first needs the web, two buttons ask how far to go. *Quick* uses at most 4 searches and 4 pages and stops as soon as the sources agree. *Deep* makes a plan, opens the pages, checks that each quote really stands on its page, and leaves out what isn't confirmed. The check shows that a page says something, not that it is true. It takes up to 30 minutes by default. It goes on when you close the page: its answer then appears in the chat, on every device, with a notice. So does an ordinary answer, also when you open another chat while it is written. You can change the limit or switch these checks off on the Account page. Say "quick" or "thoroughly" in your question, or set a default on the Account page, and it doesn't ask.
  - **Leak protection:** once a chat has read something from outside, such as a web page or a file, Reach checks each search and page visit: when it would send out a piece of your memory, instructions, project files or something like a password, the chat shows you the exact text first. It doesn't notice reworded text.
  - **Watches:** give Reach a page or a topic and what matters to you, and it checks every 6 hours, daily, on weekdays or weekly. When something that matters changes, you get a chat and a notice with what's new, what it was before, and the source.
  - **Save as Word or PDF:** one answer or a whole chat, with the web links as numbered sources at the end.
  - **Help page:** "What can Reach do?" in the menu lists the features, with examples you can try.
  - **Open sources, no key needed:** papers and books (Crossref, DOAJ), the Library of Congress, the saved copies of a page or a whole site (Internet Archive, Common Crawl), and free CC0 textures, 3D models and skies from Poly Haven.
  - **Search by meaning (optional):** an admin can switch it on on the Account page (one 146 MB download). Memory, notebooks, earlier chats and project files are then also found when they use other words than your question. It runs on the processor and uses no graphics memory.
- **Coding**: install the Reach App on the computer you work on, point it at the server, choose a project folder, and Reach works in it: reading, editing, running commands and tests, with your approval as you choose (ask every time, accept edits, or plan first).
  - **Code navigation for Python (optional add-on):** Reach finds where a name is defined and everywhere it is used, and lists problems in a file, with a language server that understands the code. Install it with the Reach App button at the top of a chat (one 16 MB download).
  - **Checks its own work:** a syntax error is pointed out right after the edit that made it, and Reach is told to run your project's tests or build, and to have a larger change reviewed by a helper, before it calls the work done. `"selfCheck": false` in a settings file (`.reach\settings.json` in the project) switches this off.
  - **Thorough, for one message at a time:** Reach makes several separate attempts in temporary copies of your project, checks them with the project's own tests or build, compares them and shows you one change to approve. It takes up to 45 minutes by default. Choose it in the Reach App bar; switch it off or change the time limit in the **Reach App** panel.

## What Reach is not

Reach is similar in purpose to cloud-based coding agents that have desktop coding functionality on your local machine, but it is not any of them. It does not use or contain any of their models, and it is not affiliated with, made by or endorsed by any of those companies or products. It is an independent application that runs a local open model on your own hardware.

## The default model

The installer downloads **Qwen3.6-35B-A3B-Fable-5-Distill-heretic** (IQ4_XS quantisation, about 19 GB, plus its 0.6 GB picture reader), exactly as published by [mradermacher/Qwen3.6-35B-A3B-Fable-5-Distill-heretic-GGUF](https://huggingface.co/mradermacher/Qwen3.6-35B-A3B-Fable-5-Distill-heretic-GGUF) on Hugging Face, under the Apache-2.0 licence.

**Please note: this is an uncensored community fine-tune.** Its publisher describes it as "heretic": the base model's refusal behaviour was removed by directional ablation ("abliteration"). It will answer requests that other models refuse. You are responsible for how you use it. Reach does not add a content filter of its own.

You can run any other GGUF model that llama.cpp supports with tool calling: set `model` (and `mmproj`, or leave it empty) in `server.ini` (Start menu: Reach Server > Reach settings). No other model is bundled or recommended.

## Requirements

- **Server PC:** 64-bit Windows 10 or 11; 32 GB of memory or more; about 30 GB free disk space (the model is 19 GB; the research tools' container images about 7 GB more). An NVIDIA graphics card with 6 GB or more and driver 551.61 or newer is strongly recommended; without one Reach runs on the processor, slowly. Reach fits itself to the card and the free memory on every start.
- **Optional, for web search, deep research, page and PDF reading, the browser and the code sandbox:** Docker Desktop (the installer can install it; you accept Docker's own licence in Docker's installer).
- **Reach App:** 64-bit Windows 10 or 11 with the Microsoft Edge WebView2 Runtime (built into Windows 11 and current Windows 10).

## Installing

### Reach Server (on the server PC)

1. Download `Reach-Server-Setup-x.y.z.exe` and `manifest.json` from the [latest release](https://github.com/Dude37Vibes/Reach-Code-Research/releases/latest). Optionally check the file: `Get-FileHash .\Reach-Server-Setup-x.y.z.exe` should print the `sha256` in `manifest.json`.
2. Run it. It checks the PC, then asks for the program and data folders, your Reach user name and password, whether other devices may connect (one Windows Firewall rule, Private networks only) and whether to use Docker.
3. It lists every download with its size, source and licence before starting. If you already have the model files (for example on a USB drive), use **Use files from a folder**: they are checked by SHA-256 and copied instead of downloaded. Downloads resume if interrupted.
4. At the end it loads the model once to check it fits, and offers to start Reach.
5. Open `http://localhost:8080` on the server, or `http://<server-pc-name-or-address>:8080` on other devices at home, and sign in. Add more accounts on the Account page.

### Reach App (on each computer you code on)

1. Download `Reach-App-Setup-x.y.z.exe` from the same release and run it. It installs for your Windows account only (no administrator rights needed) and adds Start menu and desktop shortcuts.
2. Enter the server's address (for example `my-server-pc:8080`) and sign in with your Reach account.
3. In a chat, choose the project folder with the folder button, pick a permission mode, and ask. The app also reads a `REACH.md` in the project (and the project-instruction file used by some other coding agents, if present) as standing instructions.

## Updates

Both parts update themselves from this repository's GitHub releases, and only from there:

- **Reach Server** checks every 6 hours. A newer server installer is downloaded, checked against the release's `manifest.json`, and installed the next time nobody is using Reach. If the new version doesn't start, it goes back to the previous one by itself. The Account page shows the installed version and the result of the last update. Set `[updates] mode` in `server.ini`, or use the Account page: `auto` (default), `ask` (shows an Install button), or `off`.
- **Add-ons** are optional extras a release may bring. After an update, one you don't have is offered once; "No thanks" lasts until the next version. Install or remove them any time with the **Reach App** button. The first is the **CS2 map builder**: Reach builds a Counter-Strike 2 map in Blender while you watch, then writes and compiles it. It can agree on a plan with you first, build stairs, ramps and arches besides rooms, change what you have selected in Blender, put in textures and props from your own copy of the game or free ones from Poly Haven and ambientCG (you pick from pictures; Reach downloads only what you picked), check whether players can walk the map, and open it in the game. If this PC can't bake the light, the Reach Server's PC can: click **Bake map lighting (CS2)** in its Start menu. **The map builder is partly tested:** building in Blender 4.5, writing the map file and compiling it without lighting work, but baked lighting (it needs a graphics card with ray tracing) and playing a map in Counter-Strike 2 have not been tried yet. It is optional, and nothing is installed without your click. It needs Blender 4.5 LTS, Counter-Strike 2 and its Workshop Tools on the PC with the Reach App. You install those yourself (all are in Steam); the add-on's list shows what is found and what is still missing. Each map is a project of its own that Reach sets up, saves after each step and opens again when you go on, and you can keep named versions of it.
- **Reach App** checks at start and every few hours and installs when it has not been used for five minutes. Click **Reach App** in the chat's tool bar for its version and the same three choices.

**What you are trusting.** Updates and installs trust exactly two things: this GitHub repository's releases (over HTTPS, from GitHub's own servers), and the SHA-256 values in the release's `manifest.json`. Releases are not separately code-signed. Everything the installer fetches from elsewhere (llama.cpp, the CUDA runtime, Python, the model, the container images) is pinned by SHA-256 or digest in [`server/externals.json`](server/externals.json) and [`server/research/docker-compose.yml`](server/research/docker-compose.yml), which ship inside the program files, and is fetched only from the hosts listed there. The code sandbox is the exception: it is built on your PC from Docker's current `python:3.13-slim` image and the current versions of its Python packages. Two downloads are optional and start only when you switch them on: the small model for search by meaning, pinned in the same `externals.json`, and the code checker `ty` of the Python navigation add-on, pinned in [its `addon.json`](addons/python-navigation/addon.json). Docker Desktop's installer changes with every Docker release, so it is checked by its Windows code signature (Docker Inc) instead.

## What the installer downloads

| What | From | Size | Licence |
|---|---|---|---|
| llama.cpp b13171, CUDA 12.4 build (or the CPU build without an NVIDIA card) | github.com/ggml-org/llama.cpp releases | 378 MB (CPU: 26 MB) | MIT |
| CUDA 12.4 runtime for llama.cpp (NVIDIA cards only) | the same llama.cpp release | 391 MB | NVIDIA CUDA runtime redistribution terms |
| Python 3.15.0 embeddable package | python.org | 14 MB | PSF License |
| The model and its picture reader | huggingface.co, mradermacher's repository | 18.9 GB + 0.6 GB | Apache-2.0 |
| Docker Desktop (optional, if not installed) | docker.com | about 600 MB | Docker Subscription Service Agreement |
| Container images, after Docker runs (optional) | Docker Hub, Microsoft Container Registry | about 6.5 GB | see Credits |

Inside the containers, a few Python packages are installed from PyPI on first use (the research helpers' `mcp`, `mcp-server-fetch` and `pypdf`; the code sandbox's data and document libraries).

## Where things live

- **Program files:** `%LOCALAPPDATA%\Programs\Reach Server` by default: `versions\<x.y.z>\` (Reach itself; updates add a new folder and keep the previous one for going back), `llama\`, `python\`, and `reach.ps1`, which the shortcuts run.
- **Data:** `%LOCALAPPDATA%\Reach` by default: `models\`, `reach-data\` (accounts, chats, memory, skills, keys and logs), `notebook\`, `settings\server.ini` and `backups\`. Updates never touch your chats, notebooks or `server.ini`.
- **Reach App:** `%LOCALAPPDATA%\Programs\ReachCode` (program) and `%APPDATA%\ReachCode`, `%LOCALAPPDATA%\ReachCode` (settings, sessions, checkpoints). Your sign-in to the server is stored encrypted for your Windows account.
- Passwords are stored only as salted hashes. Reach's internal keys are created on first start, readable only by your Windows account, and never shown.

## Getting a backup back

Reach Server backs up accounts, chats, notebooks and settings every night to `backups\` in its data folder, one folder per day for 14 days. Keys and the model are not in it. To unpack one into a new folder and check it, open PowerShell in Reach's program folder and run, with your own paths:

```powershell
.\python\python.exe .\versions\<version>\app\reach_backup.py restore "<data folder>\backups\<date>" "D:\Reach restored"
```

This never writes over the data Reach is using. To go back to that state: stop Reach, rename `reach-data` and `notebook` in the data folder to keep them, copy the two restored folders in their place, copy the files with `key` or `secret` in their name from the old `reach-data`, and start Reach. Everyone signs in again.

## Uninstalling

Windows Settings > Apps lists **Reach Server** and **Reach App**. Reach Server's uninstaller stops Reach and removes its program files, shortcuts and firewall rule, then asks separately whether to delete the downloaded models and your data (both kept unless you tick them). Docker Desktop and its Reach containers are left alone; remove Docker Desktop from Apps if you no longer need it.

## Building from source

On any Windows 10 or 11 PC, with nothing to install: clone the repository and run

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

It uses the C# compiler that comes with Windows (.NET Framework 4.8) and writes both installers and `manifest.json` to `dist\`. See [RELEASING.md](RELEASING.md) for the release checklist.

## Licence

Reach's own code and its logo (original artwork for this project, in `brand/`) are released under the [MIT licence](LICENSE). Third-party software keeps its own licence; see [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

## Credits

Reach stands on the work of many people who chose to share it. Thank you to every one of the projects below; Reach would not exist without them.

See [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) for each project's authors, links and licence.
